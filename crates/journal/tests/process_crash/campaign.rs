//! The provider knows nothing about SQLite. Its durable receipts are independently
//! enumerated before adoption, before removal, and after the final restart.
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, File},
    io::Write,
    os::unix::process::ExitStatusExt,
    path::PathBuf,
    process::Command,
    time::{Duration, Instant},
};
use tomo_journal::{
    Journal, Run,
    recovery::{Candidate, Effect, Evidence, Plan, Status},
};

const CUT: &str = "TOMO_JOURNAL_TEST_CUT";
const SENTINEL: &str = "local other 1 other-token disk 0";
const STEPS: [&str; 3] = ["copy-boot", "copy-data", "machine"];

struct Lab(PathBuf);

impl Lab {
    fn new(name: &str) -> Self {
        let root = std::env::temp_dir().join(format!("tomo-{name}-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let lab = Self(root);
        fs::create_dir(lab.0.join("objects")).unwrap();
        lab.put("foreign", SENTINEL);
        lab
    }

    fn open(&self) -> (Journal, Run) {
        let mut db = Journal::open(self.0.join("db.sqlite")).unwrap();
        let run = db.begin_run("local", "campaign", &[1; 32]).unwrap();
        (db, run)
    }

    fn put(&self, name: &str, record: &str) {
        let mut f = File::create_new(self.0.join("objects").join(name)).unwrap();
        f.write_all(record.as_bytes()).unwrap();
        f.sync_all().unwrap();
    }

    fn inventory(&self) -> BTreeMap<String, String> {
        let entries = fs::read_dir(self.0.join("objects")).unwrap();
        let rows: BTreeMap<_, _> = entries
            .map(|e| {
                let file = e.unwrap();
                (
                    file.file_name().into_string().unwrap(),
                    fs::read_to_string(file.path()).unwrap(),
                )
            })
            .collect();
        assert_eq!(rows["foreign"], SENTINEL);
        rows
    }

    fn evidence(&self, e: &Effect, ready: bool) -> Evidence {
        let rows = self
            .inventory()
            .into_iter()
            .filter_map(|(id, receipt)| {
                if receipt != record(e) {
                    return None;
                }
                Some(Candidate {
                    id,
                    owner: Some(e.owner.clone()),
                    kind: e.plan.kind.clone(),
                    spec: e.plan.spec,
                    ready,
                })
            })
            .collect();
        Evidence::Inventory(rows)
    }

    // The marker is written by the live child only after the targeted boundary.
    // Parent keeps the child handle and never signals an unrelated PID.
    fn crash(&self, test: &str, cut: &str) {
        let mut child = Command::new(std::env::current_exe().unwrap())
            .args(["--exact", test])
            .env(CUT, cut)
            .current_dir(&self.0)
            .spawn()
            .unwrap();
        let end = Instant::now() + Duration::from_secs(10);
        while !self.0.join(cut).exists() {
            if child.try_wait().unwrap().is_some() || Instant::now() > end {
                let _ = child.kill();
                let _ = child.wait();
                panic!("missing boundary {cut}");
            }
            std::thread::sleep(Duration::from_millis(5));
        }
        let locked = Journal::open(self.0.join("db.sqlite")).is_err();
        child.kill().unwrap();
        assert_eq!(child.wait().unwrap().signal(), Some(9));
        assert!(locked, "concurrent writer entered at {cut}");
        self.inventory();
    }
}

impl Drop for Lab {
    fn drop(&mut self) {
        // Child runs at ".". Only the parent owns a disposable absolute directory.
        if self.0.is_absolute() {
            fs::remove_dir_all(&self.0).unwrap();
        }
    }
}

fn boundary(cut: &str) -> ! {
    File::create_new(cut).unwrap();
    std::thread::sleep(Duration::from_secs(30));
    panic!("no parent kill at {cut}");
}

fn record(e: &Effect) -> String {
    let o = &e.owner;
    format!(
        "{} {} {} {} {} {}",
        o.deployment, o.run, o.operation, o.token, e.plan.kind, e.plan.spec[0]
    )
}

fn fork(lab: &Lab, db: &mut Journal, run: &Run, cut: &str) {
    for child in 0..2 {
        for (i, step) in STEPS.iter().enumerate() {
            let plan = Plan {
                batch: "fanout".into(),
                child,
                step: step.to_string(),
                kind: if i == 2 { "machine" } else { "disk" }.into(),
                spec: [child as u8 * 3 + i as u8; 32],
                budget: 1,
            };
            let effect = db.plan_effect(run, &plan, 1).unwrap();
            let id = effect.owner.operation;
            let target = child == 1 && i == 0;
            if target && cut == "intent" {
                boundary(cut);
            }
            if effect.status == Status::Pending {
                db.dispatch_effect(run, id, |e| {
                    let name = format!("obj-{child}-{i}");
                    if target && cut == "before-send" {
                        boundary(cut);
                    }
                    lab.put(&name, &record(e));
                    if target && cut == "duplicate" {
                        lab.put("ambiguous", &record(e));
                        boundary(cut);
                    }
                    if target && cut == "created" {
                        boundary(cut);
                    }
                })
                .unwrap();
            }
            if target && cut == "waiting" {
                let waiting = db.reconcile(run, id, lab.evidence(&effect, false)).unwrap();
                assert_eq!(waiting.status, Status::Waiting);
                boundary(cut);
            }
            let result = db.reconcile(run, id, lab.evidence(&effect, true)).unwrap();
            if result.status == Status::Quarantined {
                return;
            }
            assert_eq!(result.status, Status::Ready);
            assert_eq!(
                result.observed,
                BTreeSet::from([format!("obj-{child}-{i}")])
            );
        }
    }
}

// The fake's directory listing is authoritative. A real adapter would have to
// establish that separately. Only perform a delete with fresh matching metadata.
fn cleanup(lab: &Lab, db: &mut Journal, run: &Run, cut: &str) {
    let effects = db.effects(run, "fanout").unwrap();
    assert_eq!(effects.len(), 6);
    assert!(effects.iter().all(|e| e.status == Status::Ready));
    for effect in effects.iter().rev() {
        let object = effect.observed.first().unwrap();
        let key = format!("remove/{}/{}", effect.owner.token, object);
        let cmd = db.submit(run, &key, &effect.plan.spec).unwrap();
        if cmd.state == "pending" {
            let expected = record(effect);
            assert_eq!(lab.inventory()[object], expected);
            db.dispatch(run, cmd.id, || {
                fs::remove_file(lab.0.join("objects").join(object)).unwrap();
                if cut == "removed" {
                    boundary(cut);
                }
            })
            .unwrap();
        }
        assert!(!lab.inventory().contains_key(object));
        if cmd.state != "completed" {
            db.complete(run, cmd.id, b"absent").unwrap();
        }
    }
}

#[test]
fn partial_fork_then_interrupted_removal() {
    let _campaign = super::PROCESS_TEST.lock().unwrap();
    if let Ok(cut) = std::env::var(CUT) {
        let lab = Lab(PathBuf::from("."));
        let (mut db, run) = lab.open();
        if cut == "removed" {
            cleanup(&lab, &mut db, &run, &cut);
        } else {
            fork(&lab, &mut db, &run, &cut);
        }
        unreachable!("missing boundary");
    }
    let lab = Lab::new("partial");
    let test = "campaign::partial_fork_then_interrupted_removal";
    for (cut, state, count) in [
        ("intent", Status::Pending, 4),
        ("created", Status::Unknown, 5),
        ("waiting", Status::Waiting, 5),
    ] {
        lab.crash(test, cut);
        let (mut db, run) = lab.open();
        let partial = db.effects(&run, "fanout").unwrap();
        assert_eq!(partial.len(), 4);
        assert!(partial[..3].iter().all(|e| e.status == Status::Ready));
        assert_eq!(partial[3].status, state);
        assert_eq!(lab.inventory().len(), count);
    }
    {
        let (mut db, run) = lab.open();
        fork(&lab, &mut db, &run, "");
        let before = db.events_after(&run, 0).unwrap();
        fork(&lab, &mut db, &run, "");
        assert_eq!(before, db.events_after(&run, 0).unwrap());
        assert_eq!(lab.inventory().len(), 7);
    }
    lab.crash(test, "removed");
    assert_eq!(lab.inventory().len(), 6);
    let events = {
        let (mut db, run) = lab.open();
        let tail = db.events_after(&run, 0).unwrap().pop().unwrap();
        assert_eq!(tail.kind, "dispatch");
        assert!(tail.request.starts_with("remove/"));
        cleanup(&lab, &mut db, &run, "");
        db.events_after(&run, 0).unwrap()
    };
    let (mut db, run) = lab.open();
    cleanup(&lab, &mut db, &run, "");
    assert_eq!(db.events_after(&run, 0).unwrap(), events);
    assert_eq!(lab.inventory().len(), 1);
    let mut histories = BTreeMap::new();
    for (index, e) in events.iter().enumerate() {
        assert_eq!(e.seq, index as i64 + 1);
        histories
            .entry(e.operation)
            .or_insert_with(Vec::new)
            .push(e.kind.as_str());
    }
    assert_eq!(histories.len(), 12);
    assert_eq!(
        histories
            .values()
            .filter(|s| s.as_slice() == ["intent", "dispatch", "ready"])
            .count(),
        5
    );
    assert_eq!(
        histories
            .values()
            .filter(|s| s.as_slice() == ["intent", "dispatch", "waiting", "ready"])
            .count(),
        1
    );
    assert_eq!(
        histories
            .values()
            .filter(|s| s.as_slice() == ["intent", "dispatch", "completed"])
            .count(),
        6
    );
}

#[test]
fn ambiguous_fork_survives_restarts_without_mutation() {
    let _campaign = super::PROCESS_TEST.lock().unwrap();
    if let Ok(cut) = std::env::var(CUT) {
        let lab = Lab(PathBuf::from("."));
        let (mut db, run) = lab.open();
        fork(&lab, &mut db, &run, &cut);
        unreachable!("missing boundary");
    }
    let lab = Lab::new("ambiguous");
    lab.crash(
        "campaign::ambiguous_fork_survives_restarts_without_mutation",
        "duplicate",
    );
    let original = lab.inventory();
    for _ in 0..2 {
        let (mut db, run) = lab.open();
        fork(&lab, &mut db, &run, "");
        let effects = db.effects(&run, "fanout").unwrap();
        assert_eq!(effects.len(), 4);
        let blocked = &effects[3];
        assert_eq!(blocked.status, Status::Quarantined);
        assert_eq!(
            blocked.observed,
            BTreeSet::from(["obj-1-0".into(), "ambiguous".into()])
        );
        assert!(
            db.dispatch_effect(&run, blocked.owner.operation, |_| panic!(
                "duplicate create"
            ))
            .is_err()
        );
        assert_eq!(
            db.events_after(&run, 0)
                .unwrap()
                .iter()
                .filter(|event| event.kind == "quarantined")
                .count(),
            1
        );
        assert_eq!(lab.inventory(), original);
    }
}

#[test]
fn missing_receipt_after_dispatch_never_authorizes_retry() {
    let _campaign = super::PROCESS_TEST.lock().unwrap();
    if let Ok(cut) = std::env::var(CUT) {
        let lab = Lab(PathBuf::from("."));
        let (mut db, run) = lab.open();
        fork(&lab, &mut db, &run, &cut);
        unreachable!("missing boundary");
    }
    let lab = Lab::new("uncertain");
    lab.crash(
        "campaign::missing_receipt_after_dispatch_never_authorizes_retry",
        "before-send",
    );
    let original = lab.inventory();
    assert_eq!(original.len(), 4);
    for _ in 0..2 {
        let (mut db, run) = lab.open();
        let steps = db.effects(&run, "fanout").unwrap();
        assert_eq!(steps.len(), 4);
        let lost = &steps[3];
        assert_eq!(lost.status, Status::Unknown);
        let id = lost.owner.operation;
        let events = db.events_after(&run, 0).unwrap();
        for observation in [Evidence::Incomplete, lab.evidence(lost, true)] {
            assert_eq!(&db.reconcile(&run, id, observation).unwrap(), lost);
        }
        assert!(
            db.dispatch_effect(&run, id, |_| panic!("unsafe retry"))
                .is_err()
        );
        assert_eq!(db.events_after(&run, 0).unwrap(), events);
        assert_eq!(lab.inventory(), original);
    }
}
