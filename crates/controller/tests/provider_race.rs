//! Exercise the shared provider slot. The lifecycle writer replaces the VM
//! inside the selected request, after any controller-side preflight has returned.
use std::{
    env, fs,
    os::unix::fs::DirBuilderExt,
    path::PathBuf,
    sync::{Arc, mpsc},
    thread,
    time::Duration,
};
use tomo_controller::deadline::{
    DeadlineGuard, Observation, Phase, Provider, ProviderResult, Schedule, Target,
    containment::{Actuator, Containment, Plan, Snapshot},
    slot::Slot,
};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Operation {
    Inspect,
    Pause,
    Capture,
    Stop,
}

struct Machine {
    target: Target,
    phase: Phase,
    now: u64,
}

// These methods deliberately depend on the slot to check the target before
// forwarding. Each call on a replacement with the old target fails the test.
impl Provider for Machine {
    fn inspect(&mut self, target: &Target) -> ProviderResult<Observation> {
        assert_eq!(*target, self.target);
        Ok(Observation {
            target: self.target.clone(),
            phase: self.phase,
            observed_us: self.now,
            receipt: [1; 32],
        })
    }

    fn pause(&mut self, target: &Target, _: Option<u64>) -> ProviderResult<()> {
        assert_eq!(*target, self.target);
        self.phase = Phase::Paused;
        Ok(())
    }
}

impl Actuator for Machine {
    fn capture(&mut self, _: &Target, _: u64) -> ProviderResult<Snapshot> {
        panic!("capture reached the replacement")
    }

    fn stop(&mut self, _: &Target, _: u64) -> ProviderResult<()> {
        panic!("stop reached the replacement")
    }
}

struct Lab {
    slot: Arc<Slot<Machine>>,
    race: Operation,
    replaced: bool,
    reads: usize,
    pause_cutoff: Option<u64>,
}

impl Lab {
    fn before(&mut self, target: &Target, op: Operation) {
        assert!(!self.replaced, "provider called after identity conflict");
        if op == self.race {
            let expected_reads = match op {
                Operation::Inspect => 0,
                Operation::Pause | Operation::Stop => 2,
                Operation::Capture => 4,
            };
            assert_eq!(self.reads, expected_reads);
            let slot = Arc::clone(&self.slot);
            let expected = target.clone();
            let (tx, rx) = mpsc::channel();
            let writer = thread::spawn(move || {
                let mut next = expected.clone();
                next.generation += 1;
                let replacement = Machine {
                    target: next.clone(),
                    phase: Phase::Running,
                    now: 20,
                };
                let old = slot.replace(&expected, next, replacement).unwrap();
                assert_eq!(old.target, expected);
                tx.send(()).unwrap();
            });
            rx.recv_timeout(Duration::from_secs(10)).unwrap();
            writer.join().unwrap();
            self.replaced = true;
        }
    }
}

impl Provider for Lab {
    fn inspect(&mut self, target: &Target) -> ProviderResult<Observation> {
        self.before(target, Operation::Inspect);
        self.reads += 1;
        self.slot.as_ref().inspect(target)
    }

    fn pause(&mut self, target: &Target, until_us: Option<u64>) -> ProviderResult<()> {
        assert_eq!(until_us, self.pause_cutoff);
        self.before(target, Operation::Pause);
        self.slot.as_ref().pause(target, until_us)
    }
}

impl Actuator for Lab {
    fn capture(&mut self, target: &Target, until_us: u64) -> ProviderResult<Snapshot> {
        assert_eq!(until_us, 20);
        self.before(target, Operation::Capture);
        self.slot.as_ref().capture(target, until_us)
    }

    fn stop(&mut self, target: &Target, until_us: u64) -> ProviderResult<()> {
        assert_eq!(until_us, 30);
        self.before(target, Operation::Stop);
        self.slot.as_ref().stop(target, until_us)
    }
}

struct Temp(PathBuf);
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn run(race: Operation, deadline_only: bool) {
    let dir = env::temp_dir().join(format!(
        "tomo-race-{}-{race:?}-{deadline_only}",
        std::process::id()
    ));
    fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
    let tmp = Temp(dir);
    let db = tmp.0.join("db");
    let schedule = Schedule {
        target: Target {
            machine: "mch_a".into(),
            worker: "worker".into(),
            generation: 1,
            host_boot: [1; 16],
        },
        deadline_us: 10,
    };
    let mut next = schedule.target.clone();
    next.generation += 1;
    let original = Machine {
        target: schedule.target.clone(),
        phase: Phase::Running,
        now: if race == Operation::Stop { 20 } else { 10 },
    };
    let mut lab = Lab {
        slot: Arc::new(Slot::new(schedule.target.clone(), original).unwrap()),
        race,
        replaced: false,
        reads: 0,
        pause_cutoff: (!deadline_only).then_some(20),
    };
    if deadline_only {
        let mut guard = DeadlineGuard::create(&db, schedule.clone()).unwrap();
        assert!(guard.step(&mut lab).is_err());
        assert!(guard.is_retired());
        assert!(guard.step(&mut lab).is_err());
        drop(guard);
        let mut recovered = DeadlineGuard::recover(&db, schedule).unwrap();
        assert!(recovered.is_retired());
        assert!(recovered.step(&mut lab).is_err());
    } else {
        let plan = Plan {
            schedule,
            stop_us: 20,
            expires_us: 30,
        };
        let mut guard = Containment::create(&db, plan.clone()).unwrap();
        assert!(guard.step(&mut lab).is_err());
        assert!(guard.is_retired());
        assert!(guard.step(&mut lab).is_err());
        drop(guard);
        let mut recovered = Containment::recover(&db, plan).unwrap();
        assert!(recovered.is_retired());
        assert!(recovered.step(&mut lab).is_err());
        assert!(recovered.snapshot().unwrap().is_none());
    }
    assert!(lab.replaced);
    let vm = lab.slot.as_ref().inspect(&next).unwrap();
    assert_eq!(vm.target.generation, 2);
    assert_eq!(vm.phase, Phase::Running);
}

#[test]
fn deadline_provider_conflict_retires_plan() {
    for op in [Operation::Inspect, Operation::Pause] {
        run(op, true);
    }
}

#[test]
fn containment_provider_conflict_retires_plan() {
    for op in [
        Operation::Inspect,
        Operation::Pause,
        Operation::Capture,
        Operation::Stop,
    ] {
        run(op, false);
    }
}
