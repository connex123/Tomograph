//! Exercise half-open intervention windows under an operator-controlled clock.
use std::{env, fs, io, os::unix::fs::DirBuilderExt, path::PathBuf};
use tomo_controller::deadline::{
    Observation, Phase, Provider, ProviderResult, Schedule, Target,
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
    replacement: Option<Target>,
    timely_capture: bool,
    advance_on: usize,
    calls: Vec<&'static str>,
    paused: bool,
    stopped: bool,
    late: bool,
}

impl Provider for Lab {
    fn inspect(&mut self, target: &Target) -> ProviderResult<Observation> {
        self.reads += 1;
        if self.reads == self.advance_on {
            self.now = plan().expires_us;
        }
        // A one-read mismatch followed by the original identity simulates ABA.
        let target = if self.reads == self.replace_on {
            self.replacement.clone().unwrap()
        } else {
            target.clone()
        };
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

    fn pause(&mut self, target: &Target, until_us: Option<u64>) -> ProviderResult<()> {
        assert_eq!(until_us, Some(plan().stop_us));
        assert!((plan().schedule.deadline_us..plan().stop_us).contains(&self.now));
        assert_eq!(target, &plan().schedule.target);
        self.calls.push("pause");
        self.paused = self.late;
        Err(io::Error::from(io::ErrorKind::TimedOut).into())
    }
}

impl Actuator for Lab {
    fn capture(&mut self, target: &Target, until_us: u64) -> ProviderResult<Snapshot> {
        assert_eq!(target, &plan().schedule.target);
        assert_eq!(until_us, plan().stop_us);
        self.calls.push("capture");
        assert!(self.paused && self.now < until_us);
        let observation = self.inspect(target)?;
        if !self.timely_capture {
            self.now = until_us; // The sample predates cutoff, but its reply missed it.
        }
        Ok(Snapshot {
            observation,
            cpu_ticks: 5,
        })
    }

    fn stop(&mut self, target: &Target, until_us: u64) -> ProviderResult<()> {
        assert_eq!(target, &plan().schedule.target);
        assert_eq!(until_us, plan().expires_us);
        assert!((plan().stop_us..until_us).contains(&self.now));
        self.calls.push("stop");
        self.stopped = self.late;
        Err(io::Error::from(io::ErrorKind::TimedOut).into())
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

fn assert_retired(tmp: &Temp, mut guard: Containment, lab: &mut Lab, captured: bool) {
    let reads = lab.reads;
    assert_eq!(reads, lab.replace_on, "read beyond identity mismatch");
    let calls = lab.calls.clone();
    lab.now = plan().stop_us;
    for restart in [false, true] {
        if restart {
            drop(guard);
            guard = Containment::recover(&tmp.0.join("db"), plan()).unwrap();
        }
        assert!(guard.is_retired());
        assert!(guard.step(lab).is_err());
        assert_eq!(lab.reads, reads);
        assert_eq!(lab.calls, calls);
        let snapshot = guard.snapshot().unwrap();
        assert_eq!(snapshot.is_some(), captured);
        if let Some(s) = snapshot {
            assert_eq!(s.observation.target, plan().schedule.target);
            assert_eq!(s.observation.observed_us, plan().schedule.deadline_us);
            assert_eq!(s.cpu_ticks, 5);
        }
    }
}

#[test]
fn identity_change_retires_plan_even_if_original_identity_returns() {
    let original = plan().schedule.target;
    for replacement in [
        Target {
            machine: "other".into(),
            ..original.clone()
        },
        Target {
            worker: "elsewhere".into(),
            ..original.clone()
        },
        Target {
            generation: 2,
            ..original.clone()
        },
        Target {
            host_boot: [2; 16],
            ..original.clone()
        },
    ] {
        // First observation, pause preflight/readback, capture preflight,
        // captured observation, capture readback. A late reply still carries
        // identity information even though its sample cannot be committed.
        // Late replies also trigger stop preflight and readback in the same step.
        for (timely, reads) in [(true, 6), (false, 8)] {
            for read in 1..=reads {
                let (tmp, mut guard, mut lab) = setup("replacement");
                lab.now = plan().schedule.deadline_us;
                lab.late = true;
                lab.timely_capture = timely;
                lab.replace_on = read;
                lab.replacement = Some(replacement.clone());
                assert!(
                    guard.step(&mut lab).is_err(),
                    "read {read}, timely {timely}"
                );
                let expected: &[&str] = match read {
                    1 | 2 => &[],
                    3 | 4 => &["pause"],
                    8 => &["pause", "capture", "stop"],
                    _ => &["pause", "capture"],
                };
                assert_eq!(lab.calls, expected);
                assert_retired(&tmp, guard, &mut lab, false);
            }
        }
    }
}

#[test]
fn stop_identity_change_preserves_prior_snapshot_across_recovery() {
    for read in 1..=3 {
        let (tmp, mut guard, mut lab) = setup("stop-replacement");
        lab.now = plan().schedule.deadline_us;
        lab.late = true;
        lab.timely_capture = true;
        assert_eq!(guard.step(&mut lab).unwrap(), Outcome::Paused);
        assert!(!guard.is_retired());
        lab.now = plan().stop_us;
        lab.replace_on = lab.reads + read;
        lab.replacement = Some(Target {
            generation: 2,
            ..plan().schedule.target
        });
        assert!(guard.step(&mut lab).is_err());
        if read == 3 {
            assert_eq!(lab.calls, ["pause", "capture", "stop"]);
        } else {
            assert_eq!(lab.calls, ["pause", "capture"]);
        }
        assert_retired(&tmp, guard, &mut lab, true);
    }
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
