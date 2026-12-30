//! Disposable single-host drill only. A parent holds the exclusive lab lock.
//! The two provider operations target B's creation receipt, never a process ID.
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    env,
    fs::{self, File},
    io::{Read, Write},
    os::unix::fs::MetadataExt,
    path::Path,
    process::{Command, Stdio},
};
use tomo_collector::shadow::{Binding, Invalid, Sample};
use tomo_controller::identity::DurableGuard;
use tomo_journal::Error;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
fn require(ok: bool) -> Result<()> {
    if !ok {
        return Err("unexpected lab state".into());
    }
    Ok(())
}

fn read(name: &str) -> Result<Value> {
    Ok(serde_json::from_slice(&fs::read(name)?)?)
}

fn publish(name: &str, value: &Value) -> Result<()> {
    let mut f = File::create_new(name)?;
    f.write_all(&serde_json::to_vec(value)?)?;
    f.sync_all()?;
    File::open(".")?.sync_all()?;
    Ok(())
}

fn receipt(name: &str) -> Result<String> {
    let item = read(name)?;
    let id = item["id"].as_str().ok_or("missing machine")?;
    require(id.strip_prefix("mch_").is_some_and(|s| {
        !s.is_empty()
            && s.bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit())
    }))?;
    Ok(id.to_string())
}

fn vx(args: &[&str]) -> Result<Vec<u8>> {
    let output = Command::new("timeout")
        .args(["100", "vx", "machine"])
        .args(args)
        .output()?;
    require(output.status.success())?;
    Ok(output.stdout)
}

fn placement(b: &str, phase: &str) -> Result<()> {
    let data: Value = serde_json::from_slice(&vx(&["get", b, "--json"])?)?;
    let run = env::current_dir()?;
    let name = run
        .file_name()
        .and_then(|s| s.to_str())
        .ok_or("invalid lab")?;
    require(
        name.starts_with("tomo-")
            && data["name"] == format!("{name}-B")
            && data["id"] == b
            && data["phase"] == phase
            && data["wanted"] == phase
            && data["moving"].is_null()
            && data["arriving"].is_null(),
    )?;
    if phase == "running" {
        let worker = data["on"].as_str().ok_or("missing worker")?;
        require(read("bindings.json")?["workers"][worker] == 0 && data["from"].is_null())?;
    } else {
        require(data["on"].is_null())?;
    }
    Ok(())
}

fn confirm(stage: &str, phase: &str, a: &str, b: &str) -> Result<()> {
    vx(&["wait", b, phase])?;
    placement(b, phase)?;
    let probe = env::var("TOMO_IDENTITY_PROBE")?;
    let status = Command::new("timeout")
        .args(["120", "python3", &probe, stage, a, b])
        .stdout(Stdio::null())
        .status()?;
    require(status.success())?;
    placement(b, phase)
}

fn dispatch(action: &str, b: &str) -> Result<()> {
    publish(
        &format!("{action}.intent"),
        &json!({"machine":b,"action":action}),
    )?;
    // The witness owns the timeout here. Keep the actual CLI as a direct
    // child and its output independent of the writer's lifetime.
    if let Some(cut) = env::var_os("TOMO_CLI_CUT") {
        let lost = cut == "reply";
        require(lost || cut == "1")?;
        let mut child = Command::new("vx")
            .args(["machine", action, b])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .spawn()?;
        println!("CLI {action} {} {}", std::process::id(), child.id());
        std::io::stdout().flush()?;
        if lost {
            // Never collect the command result. The witness must adopt the
            // exited CLI and reap it after this writer dies.
            loop {
                std::thread::park()
            }
        }
        child.wait()?;
        return Err("CLI exited before writer interruption".into());
    }
    // Gate between durable intent and dispatch in the orphan drill only.
    if env::var_os("TOMO_ORPHAN_GATE").is_some() {
        println!("READY {action} {}", std::process::id());
        std::io::stdout().flush()?;
        let mut release = [0];
        std::io::stdin().read_exact(&mut release)?;
        require(release == *b"G")?;
        placement(
            b,
            if action == "hibernate" {
                "running"
            } else {
                "hibernated"
            },
        )?;
    }
    vx(&[action, b])?;
    // No wait or completion receipt before the supervisor kills this writer.
    println!("DISPATCHED {action}");
    std::io::stdout().flush()?;
    loop {
        std::thread::park()
    }
}

fn key(ids: &Value, field: &str, alias: u64) -> Result<String> {
    let mut matches = ids[field]
        .as_object()
        .ok_or("missing aliases")?
        .iter()
        .filter(|(_, v)| **v == alias);
    let (name, _) = matches.next().ok_or("unknown alias")?;
    require(matches.next().is_none())?;
    Ok(name.clone())
}

fn observation(stage: &str, b: &str) -> Result<(Sample, [u8; 32])> {
    let ids = read("bindings.json")?;
    let data = read("samples.json")?;
    let step = &data["steps"][stage];
    let target = &step["b"];
    require(
        key(&ids, "machines", 1)? == b
            && target["machine"] == 1
            && target["phase"] == "running"
            && target["worker"] == 0
            && target["disk"] == "B"
            && target["memory"] == 0
            && target == &data["steps"]["resumed"]["b"],
    )?;
    let (expected, generation) = if stage == "resumed" {
        ([0, 1, 2, 3], 1)
    } else {
        ([0, 1, 3, 4], 2)
    };
    let rows = step["host"]["holders"]
        .as_array()
        .ok_or("missing observations")?;
    require(
        rows.len() == 4
            && rows.iter().zip(expected).all(|(row, id)| {
                row["holder"] == id
                    && row["scope"] == 0
                    && row["members"].as_u64().is_some_and(|n| n >= 4)
                    && row["vm"] == 1
                    && row["vcpu"] == 1
            }),
    )?;
    let row = &rows[if generation == 1 { 2 } else { 3 }];
    let identity = key(&ids, "holders", row["holder"].as_u64().ok_or("holder")?)?;
    let (pid, start) = identity.split_once('/').ok_or("invalid holder")?;
    let boot = ids["boot"].as_str().ok_or("boot")?.trim().replace('-', "");
    let binding = Binding {
        worker: 0,
        machine: 1,
        generation,
        boot: u128::from_str_radix(&boot, 16)?,
        pid: pid.parse()?,
        pid_start_ticks: start.parse()?,
        cgroup: key(&ids, "groups", 0)?.parse()?,
        membership_epoch: row["task_set"].as_u64().ok_or("tasks")?,
    };
    let sample = Sample {
        binding,
        exclusive: false,
        seq: 1,
        dropped: 0,
        monotonic_us: step["host"]["end_ns"].as_u64().ok_or("time")? / 1000,
        usage_us: row["group_us"].as_u64().ok_or("counter")?,
    };
    Ok((sample, Sha256::digest(serde_json::to_vec(step)?).into()))
}

fn run(mode: &str) -> Result<()> {
    let dir = env::current_dir()?;
    let lock = fs::metadata(Path::new(&env::var("LAB_ROOT")?).join("native.lock"))?;
    let fd = fs::metadata("/proc/self/fd/9")?;
    require(
        fd.dev() == lock.dev()
            && fd.ino() == lock.ino()
            && fd.is_file()
            && fs::read_to_string("/proc/self/fdinfo/9")?.lines().any(|s| {
                s.starts_with("lock:")
                    && s.split_whitespace()
                        .skip(2)
                        .take(3)
                        .eq(["FLOCK", "ADVISORY", "WRITE"])
            })
            && fs::metadata(&dir)?.mode() & 0o077 == 0
            && fs::read("supervisor.intent")? == b"tomo.supervisor.v1\n",
    )?;
    let a = receipt("A.json")?;
    let b = receipt("B.json")?;
    require(a != b)?;
    let slot = Sha256::digest(fs::read("B.json")?).into();
    let db = dir.join("epoch.db");
    let (old, receipt) = observation("resumed", &b)?;
    if mode == "hibernate" {
        placement(&b, "running")?;
        let mut guard = DurableGuard::create(&db, slot)?;
        require(guard.bind(old.binding, receipt)? == 1)?;
        guard.retire(1)?;
        return dispatch(mode, &b);
    }
    let mut guard = DurableGuard::recover(&db, slot)?;
    require(
        guard.high_water() == 1
            && read("hibernate.intent")? == json!({"machine":b,"action":"hibernate"}),
    )?;
    if mode == "wake" {
        confirm("hibernated", "hibernated", &a, &b)?;
        return dispatch(mode, &b);
    }
    require(mode == "recover" && read("wake.intent")? == json!({"machine":b,"action":"wake"}))?;
    confirm("awake", "running", &a, &b)?;
    let (new, fresh) = observation("awake", &b)?;
    require(matches!(
        guard.bind(new.binding, receipt),
        Err(Error::Conflict)
    ))?;
    require(guard.bind(new.binding, fresh)? == 2)?;
    require(guard.observe(1, old, 60_000, 30_000_000) == Err(Invalid::StaleEpoch))?;
    require(guard.observe(2, new, 60_000, 30_000_000) == Err(Invalid::Unattributed))?;
    require(guard.take(2, new.binding, 1, new.monotonic_us).is_none())?;
    guard.retire(2)?;
    publish(
        "verdict.json",
        &json!({"old":"stale","duplicate":"conflict","fresh":"unattributed","advice":false}),
    )?;
    println!("RECOVERED");
    Ok(())
}

fn main() -> Result<()> {
    let mode = env::args().nth(1).ok_or("expected supervisor mode")?;
    run(&mode)
}
