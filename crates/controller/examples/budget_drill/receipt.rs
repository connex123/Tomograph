//! Exercise the durable wall deadline with a real stopped child and lost reply.
#[path = "containment.rs"]
pub mod containment;
#[path = "replacement.rs"]
pub mod replacement;
use super::{Reading, Worker, read, require};

use sha2::{Digest, Sha256};
use std::{
    env, fs,
    io::{Error, Result},
    os::unix::fs::DirBuilderExt,
    path::PathBuf,
};
use tomo_controller::deadline::{
    DeadlineGuard, Observation, Phase, Provider, ProviderError, ProviderResult, Schedule, Status,
    Target,
};

pub fn now() -> Result<u64> {
    let mut ts = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    // SAFETY: clock_gettime writes one timespec to this valid stack address.
    if unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts) } != 0 {
        return Err(Error::last_os_error());
    }
    Ok(ts.tv_sec as u64 * 1_000_000 + ts.tv_nsec as u64 / 1000)
}

struct Local<'a> {
    worker: &'a Worker,
    calls: usize,
}

impl Local<'_> {
    fn identity(&self) -> Result<Target> {
        let boot = fs::read_to_string("/proc/sys/kernel/random/boot_id")?;
        let host_boot = u128::from_str_radix(&boot.trim().replace('-', ""), 16)
            .map_err(Error::other)?
            .to_be_bytes();
        Ok(Target {
            machine: format!("child-{}", self.worker.child.id()),
            worker: "local".into(),
            generation: self.worker.binding.pid_start_ticks,
            host_boot,
        })
    }

    fn check_target(&self, target: &Target) -> ProviderResult<Reading> {
        if self.identity()? != *target {
            return Err(ProviderError::IdentityChanged);
        }
        let state = read(self.worker.child.id())?;
        if state.start != target.generation {
            return Err(ProviderError::IdentityChanged);
        }
        Ok(state)
    }

    // Only the owned pidfd is signalled. Check the clock after procfs reads.
    fn preflight(&self, target: &Target, until_us: Option<u64>) -> ProviderResult<()> {
        self.check_target(target)?;
        if let Some(cutoff) = until_us {
            require(now()? < cutoff, "intervention window closed")?;
        }
        Ok(())
    }
}

impl Provider for Local<'_> {
    fn inspect(&mut self, target: &Target) -> ProviderResult<Observation> {
        let state = self.check_target(target)?;
        let observed_us = now()?;
        let receipt = Sha256::new()
            .chain_update(target.host_boot)
            .chain_update(target.machine.as_bytes())
            .chain_update(state.start.to_be_bytes())
            .chain_update(observed_us.to_be_bytes())
            .chain_update([state.stopped as u8])
            .chain_update(state.ticks.to_be_bytes())
            .finalize()
            .into();
        Ok(Observation {
            target: target.clone(),
            observed_us,
            receipt,
            phase: if state.stopped {
                Phase::Paused
            } else {
                Phase::Running
            },
        })
    }

    fn pause(&mut self, target: &Target, until_us: Option<u64>) -> ProviderResult<()> {
        self.preflight(target, until_us)?;
        self.calls += 1;
        self.worker.pause()?;
        Err(Error::new(std::io::ErrorKind::TimedOut, "simulated lost pause reply").into())
    }
}

struct Temp(PathBuf);
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

pub fn exercise(worker: &Worker, deadline_us: u64) -> Result<()> {
    let mut local = Local { worker, calls: 0 };
    let schedule = Schedule {
        target: local.identity()?,
        deadline_us,
    };
    let mut stale = schedule.target.clone();
    stale.generation ^= 1;
    require(
        matches!(
            local.pause(&stale, None),
            Err(ProviderError::IdentityChanged)
        ) && matches!(
            local.pause(&schedule.target, Some(now()?)),
            Err(ProviderError::Io(_))
        ) && local.calls == 0
            && !worker.reading()?.stopped,
        "adapter did not reject stale or expired pause",
    )?;
    let path = env::temp_dir().join(format!(
        "tomo-pause-{}-{}",
        std::process::id(),
        worker.child.id()
    ));
    fs::DirBuilder::new().mode(0o700).create(&path)?;
    let temp = Temp(path);
    let db = temp.0.join("pause.db");
    let mut first = DeadlineGuard::create(&db, schedule.clone()).map_err(Error::other)?;
    require(
        first.step(&mut local).map_err(Error::other)? == Status::Uncertain,
        "expected missing reply",
    )?;
    drop(first);
    let mut replacement = DeadlineGuard::recover(&db, schedule).map_err(Error::other)?;
    require(
        replacement.step(&mut local).map_err(Error::other)? == Status::Confirmed,
        "missing paused observation",
    )?;
    require(local.calls == 1, "wrong pause count")
}
