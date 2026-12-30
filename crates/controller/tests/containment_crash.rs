//! Kill the controller while an external operation has no committed reply.
//! The provider's write-once markers survive independently of the journal.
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
    Observation, Phase, Provider, ProviderResult, Schedule, Target,
    containment::{Actuator, Containment, Outcome, Plan, Snapshot},
};

fn plan() -> Plan {
    Plan {
        schedule: Schedule {
            target: Target {
                machine: "mch_fixture".into(),
                worker: "worker-0".into(),
                generation: 7,
                host_boot: [3; 16],
            },
            deadline_us: 1_000,
        },
        stop_us: 2_000,
        expires_us: 3_000,
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Cut {
    Capture,
    Stop,
}

struct Fixture<'a> {
    dir: &'a Path,
    now: u64,
    cut: Option<Cut>,
}

impl Fixture<'_> {
    fn mark(&self, name: &str) -> io::Result<()> {
        fs::File::create_new(self.dir.join(name))
            .expect("duplicate provider dispatch")
            .sync_all()
    }

    fn park(&self, cut: Cut) -> io::Result<()> {
        if self.cut == Some(cut) {
            println!("\nAT_BOUNDARY");
            io::stdout().flush()?;
            // EOF also releases the child if a parent assertion fails.
            io::stdin().read_exact(&mut [0])?;
            panic!("unexpected input from test parent");
        }
        Ok(())
    }
}

impl Provider for Fixture<'_> {
    fn inspect(&mut self, target: &Target) -> ProviderResult<Observation> {
        assert_eq!(target, &plan().schedule.target);
        self.now += 1;
        let phase = if self.dir.join("stopped").try_exists()? {
            Phase::Stopped
        } else if self.dir.join("paused").try_exists()? {
            Phase::Paused
        } else {
            Phase::Running
        };
        let mut receipt = [0; 32];
        receipt[..8].copy_from_slice(&self.now.to_be_bytes());
        Ok(Observation {
            target: target.clone(),
            phase,
            observed_us: self.now,
            receipt,
        })
    }

    fn pause(&mut self, target: &Target, until_us: Option<u64>) -> ProviderResult<()> {
        assert_eq!(until_us, Some(plan().stop_us));
        assert!((plan().schedule.deadline_us..plan().stop_us).contains(&self.now));
        assert_eq!(target, &plan().schedule.target);
        self.mark("paused")?;
        Ok(())
    }
}

impl Actuator for Fixture<'_> {
    fn capture(&mut self, target: &Target, until_us: u64) -> ProviderResult<Snapshot> {
        assert!(self.now < until_us && until_us == plan().stop_us);
        let observation = self.inspect(target)?;
        assert_eq!(observation.phase, Phase::Paused);
        self.mark("capture_called")?;
        self.park(Cut::Capture)?;
        Ok(Snapshot {
            observation,
            cpu_ticks: 47,
        })
    }

    fn stop(&mut self, target: &Target, until_us: u64) -> ProviderResult<()> {
        assert_eq!(target, &plan().schedule.target);
        assert!(self.now >= plan().stop_us && self.now < until_us && until_us == plan().expires_us);
        self.mark("stopped")?;
        self.park(Cut::Stop)?;
        Ok(())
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

fn interrupt(test: &str, cut: Cut) {
    if let Some(dir) = env::var_os("TOMO_CONTAINMENT_TEST_DIR") {
        let dir = Path::new(&dir);
        let mut provider = Fixture {
            dir,
            cut: Some(cut),
            now: plan().schedule.deadline_us,
        };
        let mut guard = Containment::create(&dir.join("test.db"), plan()).unwrap();
        for _ in 0..4 {
            guard.step(&mut provider).unwrap();
            if dir.join("capture_called").exists() {
                provider.now = plan().stop_us;
            }
        }
        panic!("missed crash boundary");
    }

    let dir = env::temp_dir().join(format!("tomo-containment-{}-{test}", std::process::id()));
    fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
    let tmp = Temp(dir);
    let db = tmp.0.join("test.db");
    let mut writer = Writer(
        Command::new(env::current_exe().unwrap())
            .args(["--exact", test, "--nocapture"])
            .env("TOMO_CONTAINMENT_TEST_DIR", &tmp.0)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap(),
    );
    let stdout = writer.0.stdout.take().unwrap();
    let (tx, rx) = mpsc::sync_channel(1);
    thread::spawn(move || {
        for line in io::BufReader::new(stdout.take(4096))
            .lines()
            .map_while(Result::ok)
        {
            if line == "AT_BOUNDARY" {
                let _ = tx.send(());
                break;
            }
        }
    });
    rx.recv_timeout(Duration::from_secs(15))
        .expect("writer missed crash boundary");
    assert!(
        Containment::recover(&db, plan()).is_err(),
        "concurrent writer admitted"
    );
    writer.0.kill().unwrap();
    assert_eq!(writer.0.wait().unwrap().signal(), Some(libc::SIGKILL));
    assert!(tmp.0.join("capture_called").exists());
    assert_eq!(tmp.0.join("stopped").exists(), cut == Cut::Stop);

    let mut provider = Fixture {
        dir: &tmp.0,
        cut: None,
        now: 1_500,
    };
    let mut guard = Containment::recover(&db, plan()).unwrap();
    if cut == Cut::Capture {
        // Still within the capture window. A lost capture is a gap, never a retry.
        guard.step(&mut provider).unwrap();
        assert!(guard.snapshot().unwrap().is_none());
        assert!(!tmp.0.join("stopped").exists());
    }
    provider.now = 2_100;
    for _ in 0..3 {
        if matches!(guard.step(&mut provider).unwrap(), Outcome::Stopped) {
            break;
        }
    }
    assert!(provider.now > 2_100, "missing fresh provider read");
    assert!(tmp.0.join("stopped").exists());
    assert!(matches!(
        guard.step(&mut provider).unwrap(),
        Outcome::Stopped
    ));
    drop(guard);
    let mut guard = Containment::recover(&db, plan()).unwrap();
    assert!(matches!(
        guard.step(&mut provider).unwrap(),
        Outcome::Stopped
    ));
    let snapshot = guard.snapshot().unwrap();
    match cut {
        Cut::Capture => assert!(snapshot.is_none()),
        Cut::Stop => {
            let snapshot = snapshot.expect("committed capture lost");
            assert_eq!(snapshot.cpu_ticks, 47);
            assert_eq!(snapshot.observation.target, plan().schedule.target);
            assert_eq!(snapshot.observation.phase, Phase::Paused);
        }
    }
}

#[test]
fn death_during_capture_preserves_gap() {
    interrupt("death_during_capture_preserves_gap", Cut::Capture);
}

#[test]
fn death_after_stop_preserves_snapshot() {
    interrupt("death_after_stop_preserves_snapshot", Cut::Stop);
}
