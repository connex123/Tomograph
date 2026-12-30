//! Kill the writer inside the pause call, on either side of the external effect.
//! Provider state is independent of the controller journal and survives SIGKILL.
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
use tomo_controller::deadline::{
    DeadlineGuard, Observation, Phase, Provider, ProviderResult, Schedule, Status, Target,
};

fn schedule() -> Schedule {
    Schedule {
        target: Target {
            machine: "mch_deadline".into(),
            worker: "worker-0".into(),
            generation: 7,
            host_boot: [3; 16],
        },
        deadline_us: 1000,
    }
}

struct Fixture {
    dir: PathBuf,
    after_effect: bool,
    reads: u8,
}

impl Provider for Fixture {
    fn inspect(&mut self, target: &Target) -> ProviderResult<Observation> {
        assert_eq!(target, &schedule().target);
        self.reads += 1;
        Ok(Observation {
            target: target.clone(),
            phase: if self.dir.join("paused").try_exists()? {
                Phase::Paused
            } else {
                Phase::Running
            },
            observed_us: 1000 + u64::from(self.reads),
            receipt: [self.reads; 32],
        })
    }

    fn pause(&mut self, target: &Target, until_us: Option<u64>) -> ProviderResult<()> {
        assert_eq!(until_us, None);
        assert_eq!(target, &schedule().target);
        // The marker survives writer death. Even a retry that fails to change
        // provider state must fail the test instead of waiting on stdin again.
        let mut calls = fs::File::create_new(self.dir.join("calls"))
            .expect("recovery dispatched a second pause");
        calls.write_all(b"pause\n")?;
        calls.sync_all()?;
        if self.after_effect {
            fs::File::create_new(self.dir.join("paused"))?.sync_all()?;
        }
        println!("\nWRITER_READY");
        io::stdout().flush()?;
        // EOF prevents a parked writer from surviving a failed parent test.
        let _ = io::stdin().read_exact(&mut [0]);
        panic!("parent exited before killing the writer");
    }
}

struct Temp(PathBuf);
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

struct Writer(Child);
impl Drop for Writer {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn interrupt(test: &str, after_effect: bool) {
    if let Some(dir) = env::var_os("TOMO_DEADLINE_TEST_DIR") {
        let mut provider = Fixture {
            dir: dir.into(),
            after_effect,
            reads: 0,
        };
        let mut guard =
            DeadlineGuard::create(&provider.dir.join("deadline.db"), schedule()).unwrap();
        guard.step(&mut provider).unwrap();
        panic!("writer did not reach the pause boundary");
    }

    let dir = env::temp_dir().join(format!("tomo-deadline-{}-{test}", std::process::id()));
    fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
    let tmp = Temp(dir);
    let db = tmp.0.join("deadline.db");
    kill_at_boundary(test, &tmp.0, &db);
    assert_eq!(tmp.0.join("paused").exists(), after_effect);

    let mut provider = Fixture {
        dir: tmp.0.clone(),
        after_effect,
        reads: 100,
    };
    let mut guard = DeadlineGuard::recover(&db, schedule()).unwrap();
    if !after_effect {
        assert_eq!(guard.step(&mut provider).unwrap(), Status::Uncertain);
        drop(guard);
        guard = DeadlineGuard::recover(&db, schedule()).unwrap();
        assert_eq!(guard.step(&mut provider).unwrap(), Status::Uncertain);
        // Only independent evidence of a transition can resolve ambiguity.
        fs::File::create_new(tmp.0.join("paused")).unwrap();
    }
    let before = provider.reads;
    assert_eq!(guard.step(&mut provider).unwrap(), Status::Confirmed);
    assert!(provider.reads > before);
    drop(guard);
    let mut recovered = DeadlineGuard::recover(&db, schedule()).unwrap();
    assert_eq!(recovered.step(&mut provider).unwrap(), Status::Confirmed);
    assert_eq!(fs::read(tmp.0.join("calls")).unwrap(), b"pause\n");
}

fn kill_at_boundary(test: &str, dir: &Path, db: &Path) {
    let mut writer = Writer(
        Command::new(env::current_exe().unwrap())
            .args(["--exact", test, "--nocapture"])
            .env("TOMO_DEADLINE_TEST_DIR", dir)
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
            if line == "WRITER_READY" {
                let _ = tx.send(());
                break;
            }
        }
    });
    rx.recv_timeout(Duration::from_secs(15))
        .expect("writer did not reach boundary");
    assert!(
        DeadlineGuard::recover(db, schedule()).is_err(),
        "concurrent writer admitted"
    );
    writer.0.kill().unwrap();
    assert_eq!(writer.0.wait().unwrap().signal(), Some(libc::SIGKILL));
}

#[test]
fn death_before_pause_effect() {
    interrupt("death_before_pause_effect", false);
}

#[test]
fn death_after_pause_effect_before_reply() {
    interrupt("death_after_pause_effect_before_reply", true);
}

struct Sim {
    observation: Observation,
    calls: usize,
    reads: usize,
    replacement: Option<(usize, Target)>,
    timeout_at: Option<usize>,
    lose_reply: bool,
}

impl Sim {
    fn new() -> Self {
        Self {
            observation: Observation {
                target: schedule().target,
                phase: Phase::Running,
                observed_us: 1000,
                receipt: [7; 32],
            },
            calls: 0,
            reads: 0,
            replacement: None,
            timeout_at: None,
            lose_reply: false,
        }
    }
}

impl Provider for Sim {
    fn inspect(&mut self, _: &Target) -> ProviderResult<Observation> {
        self.reads += 1;
        if self.timeout_at == Some(self.reads) {
            return Err(io::Error::from(io::ErrorKind::TimedOut).into());
        }
        let target = match &self.replacement {
            Some((at, replacement)) if self.reads == *at => replacement,
            _ => &self.observation.target,
        };
        Ok(Observation {
            target: target.clone(),
            phase: self.observation.phase,
            observed_us: self.observation.observed_us,
            receipt: self.observation.receipt,
        })
    }
    fn pause(&mut self, target: &Target, until_us: Option<u64>) -> ProviderResult<()> {
        assert_eq!(until_us, None);
        assert_eq!(target, &self.observation.target);
        self.calls += 1;
        if self.lose_reply {
            return Err(io::Error::new(io::ErrorKind::TimedOut, "lost reply").into());
        }
        Ok(())
    }
}

fn private_dir(label: &str) -> Temp {
    let dir = env::temp_dir().join(format!("tomo-pause-{}-{label}", std::process::id()));
    fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
    Temp(dir)
}

#[test]
fn pending_survives_restart_but_changed_schedule_cannot_resume() {
    let tmp = private_dir("pending");
    let db = tmp.0.join("test.db");
    let mut guard = DeadlineGuard::create(&db, schedule()).unwrap();
    let mut sim = Sim::new();
    sim.observation.observed_us = 999;
    assert_eq!(guard.step(&mut sim).unwrap(), Status::Waiting);
    drop(guard);
    for edit in 0..5 {
        let mut altered = schedule();
        match edit {
            0 => altered.target.machine.push('x'),
            1 => altered.target.worker.push('x'),
            2 => altered.target.generation += 1,
            3 => altered.target.host_boot = [99; 16],
            _ => altered.deadline_us += 1,
        }
        assert!(DeadlineGuard::recover(&db, altered).is_err());
    }
    let mut guard = DeadlineGuard::recover(&db, schedule()).unwrap();
    sim.observation.observed_us = 1000;
    assert_eq!(guard.step(&mut sim).unwrap(), Status::Uncertain);
    assert_eq!(sim.calls, 1);
    // A successful provider reply did not establish containment.
    sim.observation.phase = Phase::Paused;
    assert_eq!(guard.step(&mut sim).unwrap(), Status::Confirmed);
    assert_eq!(sim.calls, 1);
}

#[test]
fn one_mismatched_read_permanently_retires_the_deadline() {
    // Inspect before dispatch, after the commit, and after the provider call.
    for at in 1..=3 {
        for field in ["machine", "worker", "generation", "host_boot"] {
            let tmp = private_dir(&format!("replacement-{at}-{field}"));
            let db = tmp.0.join("test.db");
            let mut guard = DeadlineGuard::create(&db, schedule()).unwrap();
            let mut sim = Sim::new();
            let mut replacement = schedule().target;
            match field {
                "machine" => replacement.machine.push('x'),
                "worker" => replacement.worker.push('x'),
                "generation" => replacement.generation += 1,
                "host_boot" => replacement.host_boot = [99; 16],
                _ => unreachable!(),
            }
            sim.replacement = Some((at, replacement));
            assert!(guard.step(&mut sim).is_err());
            assert!(guard.is_retired());
            // A subsequent read would show the original identity again.
            // Even a paused observation cannot confirm the old request.
            if at > 1 {
                sim.observation.phase = Phase::Paused;
            }
            assert!(guard.step(&mut sim).is_err());
            drop(guard);
            let mut recovered = DeadlineGuard::recover(&db, schedule()).unwrap();
            assert!(recovered.is_retired());
            assert!(recovered.step(&mut sim).is_err());
            assert_eq!(sim.reads, at);
            assert_eq!(sim.calls, usize::from(at == 3));
        }
    }
}

#[test]
fn transient_inspect_error_does_not_retire_the_target() {
    let tmp = private_dir("timeout");
    let db = tmp.0.join("test.db");
    let mut guard = DeadlineGuard::create(&db, schedule()).unwrap();
    let mut sim = Sim::new();
    sim.timeout_at = Some(1);
    assert!(guard.step(&mut sim).is_err());
    assert!(!guard.is_retired());
    assert_eq!(sim.calls, 0);
    drop(guard);
    let mut guard = DeadlineGuard::recover(&db, schedule()).unwrap();
    assert!(!guard.is_retired());
    assert_eq!(guard.step(&mut sim).unwrap(), Status::Uncertain);
    assert_eq!(sim.calls, 1);
    sim.timeout_at = Some(sim.reads + 1);
    assert!(guard.step(&mut sim).is_err());
    assert!(!guard.is_retired());
    sim.observation.phase = Phase::Paused;
    assert_eq!(guard.step(&mut sim).unwrap(), Status::Confirmed);
    assert_eq!(sim.calls, 1);
}

#[test]
fn timeout_after_dispatch_consumes_the_attempt_without_retirement() {
    let tmp = private_dir("preflight-timeout");
    let db = tmp.0.join("test.db");
    let mut guard = DeadlineGuard::create(&db, schedule()).unwrap();
    let mut sim = Sim::new();
    sim.timeout_at = Some(2);
    assert_eq!(guard.step(&mut sim).unwrap(), Status::Uncertain);
    assert!(!guard.is_retired());
    drop(guard);
    let mut guard = DeadlineGuard::recover(&db, schedule()).unwrap();
    assert!(!guard.is_retired());
    assert_eq!(guard.step(&mut sim).unwrap(), Status::Uncertain);
    assert_eq!(sim.calls, 0);
}

#[test]
fn stale_or_invalid_observations_do_not_authorize_pause() {
    let tmp = private_dir("stale");
    let db = tmp.0.join("test.db");
    let mut guard = DeadlineGuard::create(&db, schedule()).unwrap();
    let mut sim = Sim::new();
    sim.observation.receipt = [0; 32];
    assert!(guard.step(&mut sim).is_err());
    sim.observation.receipt = [4; 32];
    sim.observation.phase = Phase::Paused;
    assert!(guard.step(&mut sim).is_err());
    sim.observation.phase = Phase::Running;
    sim.observation.observed_us = 999;
    assert!(guard.step(&mut sim).is_err());
    assert_eq!(sim.calls, 0);
}

#[test]
fn lost_reply_and_repeated_running_reads_do_not_cause_another_call() {
    let tmp = private_dir("lost");
    let db = tmp.0.join("test.db");
    let mut guard = DeadlineGuard::create(&db, schedule()).unwrap();
    let mut sim = Sim::new();
    sim.lose_reply = true;
    for _ in 0..4 {
        assert_eq!(guard.step(&mut sim).unwrap(), Status::Uncertain);
    }
    assert_eq!(sim.calls, 1);
}

#[test]
fn death_after_retirement_commit() {
    if let Some(dir) = env::var_os("TOMO_DEADLINE_TEST_DIR") {
        let mut guard =
            DeadlineGuard::create(&PathBuf::from(dir).join("deadline.db"), schedule()).unwrap();
        let mut sim = Sim::new();
        sim.observation.target.generation += 1;
        assert!(matches!(
            guard.step(&mut sim),
            Err(tomo_journal::Error::InvalidTransition)
        ));
        assert!(guard.is_retired());
        println!("\nWRITER_READY");
        io::stdout().flush().unwrap();
        let _ = io::stdin().read_exact(&mut [0]);
        panic!("writer survived");
    }
    let tmp = private_dir("retired");
    let db = tmp.0.join("deadline.db");
    kill_at_boundary("death_after_retirement_commit", &tmp.0, &db);
    let mut guard = DeadlineGuard::recover(&db, schedule()).unwrap();
    let mut original = Sim::new();
    assert!(guard.is_retired());
    assert!(guard.step(&mut original).is_err());
    assert_eq!((original.reads, original.calls), (0, 0));
}
