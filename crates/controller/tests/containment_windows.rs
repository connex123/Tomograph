//! Exercise half-open intervention windows under an operator-controlled clock.
use std::{env, fs, io, os::unix::fs::DirBuilderExt, path::PathBuf};
use tomo_controller::deadline::{
    Observation, Phase, Provider, Schedule, Target,
    containment::{Actuator, Containment, Outcome, Plan, Snapshot},
};

fn plan() -> Plan {
    Plan {
        schedule: Schedule {
            target: Target {
                machine: "fixture".into(),
                worker: "worker".into(),
                generation: 1,
                host_boot: [1; 16],
            },
            deadline_us: 10,
        },
        stop_us: 20,
        expires_us: 30,
    }
}

struct Temp(PathBuf);
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[derive(Default)]
struct Lab {
    now: u64,
    reads: usize,
    replace_on: usize,
    advance_on: usize,
    calls: Vec<&'static str>,
    paused: bool,
    stopped: bool,
    late: bool,
}

impl Provider for Lab {
    fn inspect(&mut self, target: &Target) -> io::Result<Observation> {
        self.reads += 1;
        if self.reads == self.advance_on {
            self.now = plan().expires_us;
        }
        let mut target = target.clone();
        if self.reads == self.replace_on {
            target.generation += 1;
        }
        let phase = if self.stopped {
            Phase::Stopped
        } else if self.paused {
            Phase::Paused
        } else {
            Phase::Running
        };
        Ok(Observation {
            target,
            phase,
            observed_us: self.now,
            receipt: [1; 32],
        })
    }

    fn pause(&mut self, _: &Target) -> io::Result<()> {
        self.calls.push("pause");
        self.paused = self.late;
        Err(io::ErrorKind::TimedOut.into())
    }
}

impl Actuator for Lab {
    fn capture(&mut self, target: &Target, until_us: u64) -> io::Result<Snapshot> {
        self.calls.push("capture");
        assert!(self.paused && self.now < until_us);
        let observation = self.inspect(target)?;
        self.now = until_us; // The sample predates cutoff, but its reply missed it.
        Ok(Snapshot {
            observation,
            cpu_ticks: 5,
        })
    }

    fn stop(&mut self, _: &Target, until_us: u64) -> io::Result<()> {
        assert!((20..until_us).contains(&self.now));
        self.calls.push("stop");
        self.stopped = self.late;
        Err(io::ErrorKind::TimedOut.into())
    }
}

fn setup(name: &str) -> (Temp, Containment, Lab) {
    let dir = env::temp_dir().join(format!("tomo-window-{}-{name}", std::process::id()));
    fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
    let tmp = Temp(dir);
    let guard = Containment::create(&tmp.0.join("db"), plan()).unwrap();
    (tmp, guard, Lab::default())
}

#[test]
fn failed_pause_then_uncertain_stop_never_retries() {
    let (tmp, mut guard, mut lab) = setup("lost");
    for (now, expected) in [
        (9, Outcome::Waiting),
        (10, Outcome::Uncertain),
        (19, Outcome::Uncertain),
        (20, Outcome::Uncertain),
    ] {
        lab.now = now;
        assert_eq!(guard.step(&mut lab).unwrap(), expected);
    }
    drop(guard);
    let mut guard = Containment::recover(&tmp.0.join("db"), plan()).unwrap();
    lab.now = 29;
    assert_eq!(guard.step(&mut lab).unwrap(), Outcome::Uncertain);
    lab.now = 30;
    assert_eq!(guard.step(&mut lab).unwrap(), Outcome::Expired);
    assert!(guard.snapshot().unwrap().is_none());
    assert_eq!(lab.calls, ["pause", "stop"]);
}

#[test]
fn late_capture_leaves_gap_even_after_confirmed_stop() {
    let (_tmp, mut guard, mut lab) = setup("late");
    lab.now = 10;
    lab.late = true;
    assert_eq!(guard.step(&mut lab).unwrap(), Outcome::Stopped);
    assert!(guard.snapshot().unwrap().is_none());
    assert_eq!(lab.calls, ["pause", "capture", "stop"]);
}

#[test]
fn expired_on_entry_skips_all_actions() {
    let (_tmp, mut guard, mut lab) = setup("expired");
    lab.now = 30;
    assert_eq!(guard.step(&mut lab).unwrap(), Outcome::Expired);
    assert!(lab.calls.is_empty());
    assert!(guard.snapshot().unwrap().is_none());
}

#[test]
fn replaced_target_between_stop_intent_and_call_blocks_dispatch() {
    let (_tmp, mut guard, mut lab) = setup("replacement");
    lab.now = 20;
    lab.replace_on = 2;
    assert!(guard.step(&mut lab).is_err());
    assert_eq!(guard.step(&mut lab).unwrap(), Outcome::Uncertain);
    assert!(lab.calls.is_empty());
}

#[test]
fn both_cutoffs_are_immutable_across_restarts() {
    let (tmp, guard, _) = setup("schedule");
    drop(guard);
    let db = tmp.0.join("db");
    for altered in [
        Plan {
            stop_us: 21,
            ..plan()
        },
        Plan {
            expires_us: 31,
            ..plan()
        },
    ] {
        assert!(Containment::recover(&db, altered).is_err());
    }
    Containment::recover(&db, plan()).unwrap();
}

#[test]
fn expiry_during_dispatch_commit_prevents_the_stop_call() {
    let (_tmp, mut guard, mut lab) = setup("commit-expiry");
    lab.now = plan().stop_us;
    lab.advance_on = 2;
    assert_eq!(guard.step(&mut lab).unwrap(), Outcome::Expired);
    assert!(lab.calls.is_empty());
    assert!(guard.snapshot().unwrap().is_none());
}

#[test]
fn late_first_poll_skips_pause_and_capture() {
    let (_tmp, mut guard, mut lab) = setup("late-first");
    lab.now = plan().stop_us;
    lab.late = true;
    assert_eq!(guard.step(&mut lab).unwrap(), Outcome::Stopped);
    assert_eq!(lab.calls, ["stop"]);
    assert!(guard.snapshot().unwrap().is_none());
}
