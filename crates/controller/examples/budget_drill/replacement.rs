//! Swap two owned pidfds under a stable logical machine name. The controller
//! sees the old binding on its final read. Replacement wins before the pause.
use super::{Local, Temp, now, require};
use crate::{Limits, Worker};
use serde_json::json;
use std::{
    env, fs,
    io::{Error, Result},
    os::unix::fs::DirBuilderExt,
    thread,
    time::Duration,
};
use tomo_controller::deadline::{
    DeadlineGuard, Observation, Phase, Provider, ProviderError, ProviderResult, Schedule, Status,
    Target, slot::Slot,
};

// The slot checks logical identity. Each provider is permanently pinned to
// the physical child it was created for, independently of the logical name.
struct Pinned<'a> {
    child: Local<'a>,
    physical: Target,
    logical: Target,
}

impl<'a> Pinned<'a> {
    fn bind(worker: &'a Worker, generation: u64) -> Result<Self> {
        let child = Local { worker, calls: 0 };
        let physical = child.identity()?;
        let logical = Target {
            machine: "logical-child".into(),
            generation,
            ..physical.clone()
        };
        Ok(Self {
            child,
            physical,
            logical,
        })
    }
    fn check(&self, expected: &Target) -> ProviderResult<()> {
        if self.logical != *expected {
            return Err(ProviderError::IdentityChanged);
        }
        Ok(())
    }
}

impl Provider for Pinned<'_> {
    fn inspect(&mut self, target: &Target) -> ProviderResult<Observation> {
        self.check(target)?;
        let mut obs = self.child.inspect(&self.physical)?;
        obs.target = self.logical.clone();
        Ok(obs)
    }
    fn pause(&mut self, target: &Target, until: Option<u64>) -> ProviderResult<()> {
        self.check(target)?;
        self.child.pause(&self.physical, until)
    }
}

struct Swap<'a> {
    slot: Slot<Pinned<'a>>,
    successor: Option<(Target, Pinned<'a>)>,
    reads: usize,
}
impl Provider for Swap<'_> {
    fn inspect(&mut self, target: &Target) -> ProviderResult<Observation> {
        self.reads += 1;
        (&self.slot).inspect(target)
    }
    fn pause(&mut self, target: &Target, until: Option<u64>) -> ProviderResult<()> {
        let (next, replacement) = self.successor.take().expect("duplicate pause");
        self.slot.replace(target, next, replacement)?;
        (&self.slot).pause(target, until)
    }
}

pub fn run() -> Result<()> {
    let limits = Limits {
        started_us: 0,
        cpu_us: 10_000_000,
        deadline_us: 8_000_000,
        max_interval_us: 1_000_000,
    };
    let a = Worker::spawn(1, limits)?;
    let b = Worker::spawn(2, limits)?;
    let original = Pinned::bind(&a, 1)?;
    let replacement = Pinned::bind(&b, 2)?;
    let old = original.logical.clone();
    let next = replacement.logical.clone();
    let mut lab = Swap {
        slot: Slot::new(old.clone(), original).map_err(Error::other)?,
        successor: Some((next.clone(), replacement)),
        reads: 0,
    };
    let path = env::temp_dir().join(format!(
        "tomo-replace-{}-{}",
        std::process::id(),
        a.child.id()
    ));
    fs::DirBuilder::new().mode(0o700).create(&path)?;
    let temp = Temp(path);
    let db = temp.0.join("old.db");
    let schedule = Schedule {
        target: old,
        deadline_us: now()?,
    };
    let mut guard = DeadlineGuard::create(&db, schedule.clone()).map_err(Error::other)?;
    require(
        guard.step(&mut lab).is_err() && guard.is_retired() && lab.successor.is_none(),
        "stale pause accepted",
    )?;
    drop(guard);
    let mut recovered = DeadlineGuard::recover(&db, schedule).map_err(Error::other)?;
    require(
        recovered.is_retired() && recovered.step(&mut lab).is_err() && lab.reads == 2,
        "old plan rearmed",
    )?;

    let baseline = [a.reading()?.ticks, b.reading()?.ticks];
    let end = now()? + 2_000_000;
    loop {
        let pair = [a.reading()?, b.reading()?];
        require(
            !pair[0].stopped && !pair[1].stopped && now()? < end,
            "stale pause affected a child",
        )?;
        if pair[0].ticks >= baseline[0] + 3 && pair[1].ticks >= baseline[1] + 3 {
            break;
        }
        thread::sleep(Duration::from_millis(5));
    }

    // Positive control: a separately authorized plan for the successor must
    // still pause it. Local intentionally loses its reply.
    let mut current = DeadlineGuard::create(
        &temp.0.join("next.db"),
        Schedule {
            target: next.clone(),
            deadline_us: now()?,
        },
    )
    .map_err(Error::other)?;
    let mut slot = &lab.slot;
    require(
        current.step(&mut slot).map_err(Error::other)? == Status::Uncertain
            && current.step(&mut slot).map_err(Error::other)? == Status::Confirmed
            && slot.inspect(&next).map_err(Error::other)?.phase == Phase::Paused
            && b.reading()?.stopped
            && !a.reading()?.stopped,
        "successor pause failed",
    )?;
    println!(
        "{}",
        json!({"scope":"owned Linux processes","retired_after_recovery":true,
        "both_advanced_after_rejection":true,"successor_pause_confirmed":true})
    );
    Ok(())
}
