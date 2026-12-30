//! Exercise process death at acknowledged durability boundaries. The child
//! holds the writer lock until SIGKILL, so recovery never benefits from Drop.
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    io::{self, BufRead, Read, Write},
    os::unix::{fs::DirBuilderExt, process::ExitStatusExt},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::mpsc,
    thread,
    time::Duration,
};
use tomo_collector::shadow::{Binding, Invalid, Sample};
use tomo_controller::identity::DurableGuard;

const SLOT: [u8; 32] = [11; 32];
const BEFORE: Binding = Binding {
    worker: 1,
    boot: 2,
    machine: 3,
    generation: 4,
    cgroup: 5,
    pid: 6,
    pid_start_ticks: 7,
    membership_epoch: 8,
};
// A guest can wake on the same machine with a different host process.
const AFTER: Binding = Binding {
    generation: 5,
    pid: 9,
    pid_start_ticks: 42,
    membership_epoch: 10,
    ..BEFORE
};

fn sample(binding: Binding, seq: u64) -> Sample {
    Sample {
        binding,
        exclusive: true,
        seq,
        monotonic_us: 100 * seq,
        usage_us: 80 * seq,
        dropped: 0,
    }
}

fn prime(guard: &mut DurableGuard, binding: Binding, receipt: u8) -> u64 {
    let epoch = guard.bind(binding, [receipt; 32]).unwrap();
    for seq in 1..=2 {
        guard.observe(epoch, sample(binding, seq), 50, 100).unwrap();
    }
    epoch
}

fn writer(cut: &str, path: PathBuf) -> ! {
    let mut guard = DurableGuard::create(&path, SLOT).unwrap();
    let first = prime(&mut guard, BEFORE, 1);
    let last = match cut {
        "death_with_pending_advice" => first,
        "death_after_retirement_before_replacement" => {
            guard.retire(first).unwrap();
            first
        }
        "death_after_replacement_binding" => {
            guard.retire(first).unwrap();
            prime(&mut guard, AFTER, 2)
        }
        _ => panic!("unknown crash boundary"),
    };
    park(first, last)
}

fn park(first: u64, last: u64) -> ! {
    // Wait for our parent without touching the guard again. EOF is an
    // abnormal parent exit, so a failed test cannot orphan a parked writer.
    println!("\nEPOCH_READY {first} {last}");
    io::stdout().flush().unwrap();
    let _ = io::stdin().read_exact(&mut [0]);
    panic!("parent closed the pipe before killing the writer");
}

struct Writer(Child);
impl Drop for Writer {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

struct Temp(PathBuf);
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn interrupt(cut: &str) {
    if let Some(path) = env::var_os("TOMO_EPOCH_TEST_DB") {
        writer(cut, path.into());
    }
    let dir = env::temp_dir().join(format!("tomo-epoch-{}-{cut}", std::process::id()));
    fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
    let tmp = Temp(dir);
    let path = tmp.0.join("identity.db");
    let (first, last) = kill_at(&path, cut, 0);
    assert!(first > 0);
    if cut == "death_after_replacement_binding" {
        assert!(last > first);
    } else {
        assert_eq!(last, first);
    }
    let mut guard = DurableGuard::recover(&path, SLOT).unwrap();
    assert_eq!(guard.high_water(), last);
    let old = if cut == "death_after_replacement_binding" {
        AFTER
    } else {
        BEFORE
    };
    assert!(guard.take(last, old, 2, 200).is_none());
    assert_eq!(
        guard.observe(last, sample(old, 3), 50, 100),
        Err(Invalid::StaleEpoch)
    );
    assert!(guard.bind(BEFORE, [1; 32]).is_err());
    if last != first {
        assert!(guard.bind(AFTER, [2; 32]).is_err());
    }
    assert_eq!(guard.high_water(), last);
    // Revalidate the exact same replacement after its writer dies. Even
    // matching bindings must not allow a delayed pair to cross epochs.
    let next = prime(&mut guard, AFTER, 3);
    assert_eq!(next, last + 1);
    for (epoch, binding) in [(first, BEFORE), (last, old)] {
        for seq in 1..=2 {
            assert_eq!(
                guard.observe(epoch, sample(binding, seq), 50, 100),
                Err(Invalid::StaleEpoch)
            );
        }
        assert!(guard.take(epoch, binding, 2, 200).is_none());
    }
    assert!(guard.take(next, AFTER, 2, 200).unwrap().would_pause);
    assert!(guard.take(next, AFTER, 2, 200).is_none());
}

#[test]
fn death_with_pending_advice() {
    interrupt("death_with_pending_advice");
}

#[test]
fn death_after_retirement_before_replacement() {
    interrupt("death_after_retirement_before_replacement");
}

#[test]
fn death_after_replacement_binding() {
    interrupt("death_after_replacement_binding");
}

fn kill_at(path: &Path, cut: &str, attempt: usize) -> (u64, u64) {
    let mut writer = Writer(
        Command::new(env::current_exe().unwrap())
            .args(["--exact", cut, "--nocapture"])
            .env("TOMO_EPOCH_TEST_DB", path)
            .env("TOMO_EPOCH_ATTEMPT", attempt.to_string())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap(),
    );
    let stdout = writer.0.stdout.take().unwrap();
    let (tx, rx) = mpsc::sync_channel(1);
    thread::spawn(move || {
        for line in io::BufReader::new(stdout.take(4096)).lines() {
            let Ok(line) = line else { break };
            if let Some(ready) = line.strip_prefix("EPOCH_READY ") {
                let _ = tx.send(ready.to_owned());
                break;
            }
        }
    });
    let ready = rx
        .recv_timeout(Duration::from_secs(15))
        .expect("writer failed to reach crash boundary");
    let (first, last) = ready.split_once(' ').unwrap();
    let first = first.parse::<u64>().unwrap();
    let last = last.parse::<u64>().unwrap();
    assert!(
        DurableGuard::recover(path, SLOT).is_err(),
        "second writer admitted"
    );
    writer.0.kill().unwrap();
    assert_eq!(writer.0.wait().unwrap().signal(), Some(libc::SIGKILL));

    (first, last)
}

// Public aliases stand in for private host identities. Keep the recorded
// shared group marked unattributed, even for the fresh positive binding.
fn observation(index: usize) -> (Sample, [u8; 32]) {
    let report: serde_json::Value = serde_json::from_str(include_str!(
        "../../../docs/runs/siblings/identity/wake.json"
    ))
    .unwrap();
    let stages = ["resumed", "awake", "restarted", "replacement"];
    let step = &report["steps"][stages[index]];
    let absent = report["steps"]["hibernated"]["host"]["holders"]
        .as_array()
        .unwrap();
    let mut candidates = step["host"]["holders"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|h| !absent.iter().any(|other| h["holder"] == other["holder"]));
    let row = candidates.next().unwrap();
    assert!(candidates.next().is_none());
    let binding = Binding {
        machine: step["b"]["machine"].as_u64().unwrap(),
        worker: step["b"]["worker"].as_u64().unwrap(),
        generation: index as u64 + 1,
        pid: row["holder"].as_u64().unwrap().try_into().unwrap(),
        membership_epoch: row["task_set"].as_u64().unwrap(),
        cgroup: row["scope"].as_u64().unwrap(),
        ..BEFORE
    };
    let sample = Sample {
        binding,
        exclusive: row["members"] == 1,
        seq: 1,
        monotonic_us: step["host"]["end_ns"].as_u64().unwrap() / 1000,
        usage_us: row["group_us"].as_u64().unwrap(),
        dropped: 0,
    };
    (
        sample,
        Sha256::digest(serde_json::to_vec(step).unwrap()).into(),
    )
}

fn advance(path: &Path, index: usize) -> DurableGuard {
    let mut guard = if index == 0 {
        DurableGuard::create(path, SLOT).unwrap()
    } else {
        DurableGuard::recover(path, SLOT).unwrap()
    };
    assert_eq!(guard.high_water(), index as u64);
    let (fresh, receipt) = observation(index);
    for i in 0..index {
        let (_, replay) = observation(i);
        assert!(guard.bind(fresh.binding, replay).is_err());
    }
    let epoch = guard.bind(fresh.binding, receipt).unwrap();
    assert_eq!(epoch, index as u64 + 1);
    for i in 0..index {
        let (old, _) = observation(i);
        assert_eq!(
            guard.observe(i as u64 + 1, old, 1, 100),
            Err(Invalid::StaleEpoch)
        );
    }
    assert_eq!(
        guard.observe(epoch, fresh, 1, 100),
        Err(Invalid::Unattributed)
    );
    assert!(
        guard
            .take(epoch, fresh.binding, 1, fresh.monotonic_us)
            .is_none()
    );
    guard
}

#[test]
fn consecutive_deaths_across_recorded_wake_restart_replacement() {
    if let Some(path) = env::var_os("TOMO_EPOCH_TEST_DB") {
        let i = env::var("TOMO_EPOCH_ATTEMPT")
            .unwrap()
            .parse::<usize>()
            .unwrap();
        let mut guard = advance(Path::new(&path), i);
        let epoch = guard.high_water();
        // Leave a durable open issuance on the second death. The next writer
        // must retire it, even though the in-memory policy already refused it.
        if i != 1 {
            guard.retire(epoch).unwrap();
        }
        park(1, epoch);
    }
    let dir = env::temp_dir().join(format!("tomo-epoch-{}-chain", std::process::id()));
    fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
    let tmp = Temp(dir);
    let path = tmp.0.join("identity.db");
    for i in 0..3 {
        let (_, epoch) = kill_at(
            &path,
            "consecutive_deaths_across_recorded_wake_restart_replacement",
            i,
        );
        assert_eq!(epoch, i as u64 + 1);
    }
    let mut guard = advance(&path, 3);
    guard.retire(4).unwrap();
    drop(guard);
    assert!(DurableGuard::recover(&path, [12; 32]).is_err());
    assert!(DurableGuard::create(&path, SLOT).is_err());
    assert_eq!(DurableGuard::recover(&path, SLOT).unwrap().high_water(), 4);
}
