//! A real SIGKILL at the reply boundary, with a local file as the fake provider.
use std::{
    fs::{self, File},
    io::Write,
    os::unix::process::ExitStatusExt,
    process::Command,
    time::{Duration, Instant},
};
use tomo_journal::{
    Journal,
    recovery::{Candidate, Evidence, Plan, Status},
};

// A concurrent spawn can inherit another test’s flock until exec. Serialize
// independent campaigns while preserving each parent/child lock contention check.
static PROCESS_TEST: std::sync::Mutex<()> = std::sync::Mutex::new(());

fn step() -> Plan {
    Plan {
        batch: "fork".into(),
        child: 1,
        step: "copy-boot".into(),
        kind: "disk".into(),
        spec: [42; 32],
        budget: 1,
    }
}

#[test]
fn crash_after_creation() {
    let _campaign = PROCESS_TEST.lock().unwrap();
    if std::env::var_os("TOMO_TEST_CHILD").is_some() {
        let mut db = Journal::open("journal.sqlite").unwrap();
        let run = db.begin_run("local", "case", &[1; 32]).unwrap();
        let id = db.plan_effect(&run, &step(), 1).unwrap().owner.operation;
        db.append_native(&run, 1, b"create intent").unwrap();
        db.dispatch_effect(&run, id, |effect| {
            let mut receipt = File::create_new("receipt").unwrap();
            writeln!(receipt, "{} {}", effect.owner.operation, effect.owner.token).unwrap();
            receipt.sync_all().unwrap();
            fs::rename("receipt", "disk").unwrap();
            // Deliberately withhold the provider reply until killed.
            std::thread::sleep(Duration::from_secs(15));
        })
        .unwrap();
        panic!("parent missed crash boundary");
    }
    let root = std::env::temp_dir().join(format!("tomo-crash-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    fs::write(root.join("sentinel"), b"foreign").unwrap();
    let mut child = Command::new(std::env::current_exe().unwrap())
        .current_dir(&root)
        .env("TOMO_TEST_CHILD", "1")
        .args(["--exact", "crash_after_creation"])
        .spawn()
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(10);
    while !root.join("disk").exists() {
        if child.try_wait().unwrap().is_some() || Instant::now() > deadline {
            let _ = child.kill();
            let _ = child.wait();
            panic!("no provider receipt");
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    child.kill().unwrap();
    assert_eq!(child.wait().unwrap().signal(), Some(9));
    let mut db = Journal::open(root.join("journal.sqlite")).unwrap();
    let run = db.begin_run("local", "case", &[1; 32]).unwrap();
    let e = db.plan_effect(&run, &step(), 1).unwrap();
    assert_eq!(e.status, Status::Unknown);
    assert_eq!(db.native_events(&run).unwrap(), [b"create intent"]);
    assert!(db.append_native(&run, 1, b"create intent").is_err());
    db.append_native(&run, 2, b"reopened").unwrap();
    assert_eq!(db.native_events(&run).unwrap()[1], b"reopened");
    let id = e.owner.operation;
    assert_eq!(
        fs::read_to_string(root.join("disk")).unwrap(),
        format!("{} {}\n", id, e.owner.token)
    );
    let row = Candidate {
        id: "disk".into(),
        owner: Some(e.owner),
        kind: "disk".into(),
        spec: [42; 32],
        ready: true,
    };
    assert_eq!(
        db.reconcile(&run, id, Evidence::Inventory(vec![row]))
            .unwrap()
            .status,
        Status::Ready
    );
    assert!(
        db.dispatch_effect(&run, id, |_| panic!("duplicate dispatch"))
            .is_err()
    );
    assert_eq!(db.effects(&run, "fork").unwrap().len(), 1);
    assert_eq!(fs::read(root.join("sentinel")).unwrap(), b"foreign");
    drop(db);
    fs::remove_dir_all(root).unwrap();
}

#[path = "process_crash/campaign.rs"]
mod campaign;
