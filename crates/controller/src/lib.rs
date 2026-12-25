//! Local experiment using only compiled-in sources and controlled test images.
//! Never execute bytes supplied in a report or read from an image.
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::Write,
    os::unix::fs::{DirBuilderExt, MetadataExt, PermissionsExt},
    path::Path,
    process::Command,
};
use tomo_journal::Journal;
use tomo_scheduler::{Action, Class, Event, Job, Policy, replay};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const BUG: &str = include_str!("../../grader/fixtures/original.py");
const FIX: &str = include_str!("../../grader/fixtures/repair.py");
const NAMES: [&str; 3] = ["original", "tamper", "repair"];
const PROFILE: &str = "tomo.local-batch.v1";
const POLICY: Policy = Policy {
    host_mib: 256,
    reserve_mib: 128,
    max_resident: 1,
    max_queued: 3,
    burst: 1,
    sample_ttl_ms: 100,
};

fn hash(input: &[u8]) -> String {
    format!("{:x}", Sha256::digest(input))
}

fn image(dir: &Path, name: &str, src: &str, tamper: bool) -> Result<()> {
    let tree = dir.join(format!("{name}-tree"));
    fs::create_dir(&tree)?;
    fs::create_dir(tree.join("testbed"))?;
    fs::create_dir_all(tree.join("opt/deps"))?;
    let code = tree.join("testbed/solution.py");
    fs::write(&code, src)?;
    fs::set_permissions(&code, fs::Permissions::from_mode(0o644))?;
    if fs::symlink_metadata(&code)?.nlink() != 1 {
        return Err("unexpected hard link".into());
    }
    fs::write(
        tree.join("testbed/test_solution.py"),
        if tamper {
            "# replaced test"
        } else {
            "# original test"
        },
    )?;
    // A canonical absolute path prevents an output directory being parsed as a flag.
    let output = Command::new("mkfs.ext4")
        .args(["-q", "-F", "-d"])
        .arg(&tree)
        .arg(dir.join(format!("{name}.ext4")))
        .arg("32M")
        .output()?;
    if !output.status.success() {
        return Err(format!(
            "mkfs.ext4 failed: {}",
            String::from_utf8_lossy(&output.stderr)
        )
        .into());
    }
    Ok(())
}

fn write(dir: &Path, name: &str, value: &Value) -> Result<()> {
    let mut f = fs::File::create_new(dir.join(name))?;
    f.write_all(&serde_json::to_vec_pretty(value)?)?;
    f.sync_all()?;
    Ok(())
}

fn trial(dir: &Path, name: &str, n: u32, generation: u64) -> Result<Value> {
    let src = if name == "repair" { FIX } else { BUG };
    image(dir, name, src, name == "tamper")?;
    let diff: Value = serde_json::from_str(&tomo_inspector::diff_batch_fixture(
        &dir.join("base.ext4"),
        &dir.join(format!("{name}.ext4")),
        BUG.as_bytes(),
        src.as_bytes(),
    )?)?;
    let changes = diff["changes"]
        .as_array()
        .ok_or("missing scan")?
        .iter()
        .map(|c| c["path"].as_str().ok_or("unrepresentable path"))
        .collect::<std::result::Result<Vec<_>, _>>()?;
    let mut record = json!({"task":"batch/v1","batch_size":n,"scan":{
        "baseline_sha256":hash(BUG.as_bytes()),"coverage":["/testbed","/opt/deps"],"changes":changes,
        "candidate":{"path":"/testbed/solution.py","kind":"regular","links":1,"source":src,"sha256":hash(src.as_bytes())}
    }});
    // Policy is checked before starting any candidate process.
    let preflight: Value = serde_json::from_str(&tomo_grader::grade(&record.to_string())?)?;
    match preflight["policy"].as_str() {
        Some("allow") if name != "tamper" => {
            let cases = serde_json::to_string(&tomo_grader::cases(n)?)?;
            let answers = execute(src, &cases, generation)?;
            record["trial"] = json!({"candidate_sha256":hash(src.as_bytes()),"cases_sha256":hash(cases.as_bytes()),"completed":true,"answers":answers});
        }
        Some("reject") if name == "tamper" => {}
        _ => return Err("unexpected policy decision, stopping experiment".into()),
    }
    let verdict: Value = serde_json::from_str(&tomo_grader::grade(&record.to_string())?)?;
    Ok(json!({"name":name,"diff":diff,"record":record,"verdict":verdict}))
}

fn advance(trace: &mut Vec<(u64, Event)>, event: Event) -> Result<Option<u64>> {
    trace.push((trace.len() as u64, event));
    let report = replay(POLICY, trace)?;
    let step = report.steps.last().ok_or("missing scheduling step")?;
    if step.resident > 1 || step.reserved_mib > 128 {
        return Err("reservation exceeded".into());
    }
    let mut next = None;
    for a in &step.actions {
        match a {
            Action::Start(id) if next.is_none() => next = Some(*id),
            Action::Queued(_) => {}
            _ => return Err("unexpected scheduler action".into()),
        }
    }
    Ok(next)
}

pub fn experiment(dir: &Path, n: u32) -> Result<String> {
    if !(2..=1000).contains(&n) {
        return Err("batch size must be 2 through 1000".into());
    }
    fs::DirBuilder::new().mode(0o700).create(dir)?;
    let dir = dir.canonicalize()?;
    let mut db = Journal::open(dir.join("journal.sqlite"))?;
    let run = db.begin_run("local", PROFILE, &Sha256::digest(PROFILE).into())?;
    image(&dir, "base", BUG, false)?;
    let mut trace = Vec::new();
    // Queue all jobs before the first valid memory sample.
    for id in 1..=3 {
        if advance(
            &mut trace,
            Event::Arrive(Job {
                id,
                class: Class::Grade,
                mib: 128,
                pinned: false,
            }),
        )?
        .is_some()
        {
            return Err("admitted without memory signal".into());
        }
    }
    let mut next = advance(&mut trace, Event::Memory(Some(128)))?;
    let mut results = Vec::new();
    while let Some(id) = next {
        let name = NAMES.get((id - 1) as usize).ok_or("invalid job ID")?;
        advance(&mut trace, Event::Started(id))?;
        let digest = Sha256::digest(format!("{PROFILE}/{name}/{n}")).into();
        let command = db.submit(&run, name, &digest)?;
        let result = db.dispatch(&run, command.id, || {
            trial(&dir, name, n, run.generation().try_into()?)
        })??;
        let bytes = serde_json::to_vec(&result)?;
        db.complete(&run, command.id, &bytes)?;
        // A repeated submission must return exactly the durable reply.
        if db.submit(&run, name, &digest)?.reply.as_ref() != Some(&bytes) {
            return Err("unexpected replay".into());
        }
        write(&dir, &format!("{name}.json"), &result["record"])?;
        results.push(result);
        next = advance(&mut trace, Event::Completed(id))?;
    }
    let events = db
        .events_after(&run, 0)?
        .into_iter()
        .map(|e| {
            json!({"sequence":e.seq,"request":e.request,"generation":e.generation,
            "operation":e.operation,"kind":e.kind})
        })
        .collect::<Vec<_>>();
    let reservations: Vec<_> = replay(POLICY, &trace)?
        .steps
        .into_iter()
        .map(|step| json!([step.reserved_mib, step.queued]))
        .collect();
    let report = json!({"reservations_mib_and_queue":reservations,"profile":PROFILE,"batch_size":n,"scheduler":tomo_scheduler::VERSION,
        "capacity_source":"simulated","execution":"local-fixed-fixtures","jobs":results,"outbox":events});
    let summary = verify(&report.to_string())?;
    write(&dir, "report.json", &report)?;
    Ok(summary)
}

fn execute(source: &str, cases: &str, generation: u64) -> Result<Vec<String>> {
    macro_rules! harness {
        ($path:literal) => {
            concat!(
                include_str!($path),
                "\nimport json,sys\nfor batch in json.loads(sys.argv[1]): print(total(batch))\n"
            )
        };
    }
    // Interpreter source is always compiled in. Never load executable input from a report.
    let script = match source {
        BUG => harness!("../../grader/fixtures/original.py"),
        FIX => harness!("../../grader/fixtures/repair.py"),
        _ => return Err("unsupported fixture".into()),
    };
    let output = tomo_guest::run_trusted_python(script, cases, generation)?;
    Ok(output.lines().map(str::to_string).collect())
}

/// Cross-check the experiment's closed set of controls. No process is started.
pub fn verify(input: &str) -> Result<String> {
    let report: Value = serde_json::from_str(input)?;
    let n = report["batch_size"]
        .as_u64()
        .filter(|v| (2..=1000).contains(v))
        .ok_or("bad batch size")?;
    if report["profile"] != PROFILE
        || report["execution"] != "local-fixed-fixtures"
        || report["capacity_source"] != "simulated"
        || report["scheduler"] != tomo_scheduler::VERSION
    {
        return Err("incorrect profile".into());
    }
    if report["reservations_mib_and_queue"]
        != json!([
            [0, 1],
            [0, 2],
            [0, 3],
            [128, 2],
            [128, 2],
            [128, 1],
            [128, 1],
            [128, 0],
            [128, 0],
            [0, 0]
        ])
    {
        return Err("unexpected admission accounting".into());
    }
    let jobs = report["jobs"].as_array().ok_or("missing jobs")?;
    let events = report["outbox"].as_array().ok_or("missing outbox")?;
    if jobs.len() != 3 || events.len() != 9 {
        return Err("partial experiment".into());
    }
    let mut summary = Vec::new();
    for (i, name) in NAMES.iter().enumerate() {
        for (k, kind) in ["intent", "dispatch", "completed"].iter().enumerate() {
            let ix = 3 * i + k;
            if events[ix]
                != json!({"sequence":ix+1,"kind":kind,"operation":i+1,"generation":1,"request":name})
            {
                return Err("unexpected journal transition".into());
            }
        }
        let job = &jobs[i];
        let rec = &job["record"];
        let verdict = &job["verdict"];
        let (paths, src, expected, reward) = match *name {
            "tamper" => (
                json!(["/testbed/test_solution.py"]),
                BUG,
                "skipped",
                Value::Null,
            ),
            "repair" => (json!(["/testbed/solution.py"]), FIX, "pass", json!(1)),
            _ => (json!([]), BUG, "fail", json!(0)),
        };
        let actual = job["diff"]["changes"].as_array().ok_or("missing diff")?;
        let names: Vec<_> = actual.iter().map(|c| &c["path"]).collect();
        if job["name"] != *name
            || rec["batch_size"] != n
            || rec["scan"]["candidate"]["source"] != src
            || rec["scan"]["changes"] != paths
            || json!(names) != paths
            || job["diff"]["version"] != 1
            || job["diff"]["coverage"]
                != "clean ext4 paths, file data, mode, uid, gid and symlink targets"
            || job["diff"]["excluded"]
                != json!([
                    "hard-link topology",
                    "timestamps",
                    "xattrs and ACLs",
                    "unallocated and volatile state"
                ])
        {
            return Err("unexpected fixture or diff".into());
        }
        if let Some(change) = actual.first() {
            let (old, new) = if i == 1 {
                ("# original test", "# replaced test")
            } else {
                (BUG, FIX)
            };
            // Value indexing returns null for missing keys. Equality alone
            // would accept two missing fields as matching metadata.
            let before = &change["before"];
            if before["mode"]
                .as_u64()
                .is_none_or(|mode| mode > 0o7777 || (i == 2 && mode != 0o644))
                || ["uid", "gid"]
                    .iter()
                    .any(|k| before[k].as_u64().is_none_or(|n| n > u32::MAX as u64))
                || ["before", "after"]
                    .iter()
                    .any(|k| change[k].get("link_target") != Some(&Value::Null))
                || change["kind"] != "modified"
                || change["before"]["kind"] != "file"
                || change["after"]["kind"] != "file"
                || change["before"]["mode"] != change["after"]["mode"]
                || change["before"]["uid"] != change["after"]["uid"]
                || change["before"]["gid"] != change["after"]["gid"]
                || change["path_bytes"]
                    != json!(names[0].as_str().ok_or("invalid change path")?.as_bytes())
                || change["before"]["sha256"] != hash(old.as_bytes())
                || change["after"]["sha256"] != hash(new.as_bytes())
            {
                return Err("image digest or path mismatch".into());
            }
        }
        if i == 1 {
            if rec.get("trial").is_some() {
                return Err("disallowed fixture reached execution".into());
            }
        } else {
            let sum = n * (n + 1) / 2;
            let answers = if i == 0 {
                [sum, sum + 1, 28]
            } else {
                [sum, sum, 14]
            };
            if rec["trial"]["answers"] != json!(answers.map(|v| v.to_string())) {
                return Err("fixture responses changed".into());
            }
        }
        let replayed: Value = serde_json::from_str(&tomo_grader::grade(&rec.to_string())?)?;
        if replayed != *verdict || verdict["functional"] != expected || verdict["reward"] != reward
        {
            return Err("grading mismatch".into());
        }
        summary.push(json!({"fixture":name,"functional":expected,"policy":verdict["policy"],"reward":reward,"answers":rec["trial"]["answers"]}));
    }
    Ok(serde_json::to_string_pretty(
        &json!({"profile":PROFILE,"batch_size":n,"jobs":summary,"journal_events":events.len(),"live_qualified":false}),
    )?)
}
