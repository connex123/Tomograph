//! Linux integration exercise. No caller-supplied processes or VM handles.
use super::{Local, Temp, now, require};
use crate::{Limits, Worker};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    io::{Error, Result},
    os::{fd::AsRawFd, unix::fs::DirBuilderExt},
    thread,
    time::Duration,
};
use tomo_controller::deadline::{
    Observation, Phase, Provider, ProviderError, ProviderResult, Schedule, Target,
    containment::{Actuator, Containment, Outcome, Plan, Snapshot},
};

#[derive(Clone, Copy, PartialEq, Debug)]
enum Fault {
    None,
    Pause,
    Capture,
}

struct Trial<'a> {
    local: Local<'a>,
    target: Target,
    fault: Fault,
    captures: usize,
    stops: usize,
    recovering: bool,
    exit_reads: usize,
}

impl Trial<'_> {
    fn exited(&self) -> Result<bool> {
        let mut fd = libc::pollfd {
            fd: self.local.worker.handle.as_raw_fd(),
            events: libc::POLLIN,
            revents: 0,
        };
        // SAFETY: one initialized descriptor, zero timeout. The child is
        // unreaped so the pidfd remains valid after exit.
        if unsafe { libc::poll(&mut fd, 1, 0) } < 0 {
            return Err(Error::last_os_error());
        }
        require(
            fd.revents & (libc::POLLERR | libc::POLLNVAL) == 0,
            "invalid pidfd",
        )?;
        Ok(fd.revents & libc::POLLIN != 0)
    }
}

impl Provider for Trial<'_> {
    fn inspect(&mut self, target: &Target) -> ProviderResult<Observation> {
        if *target != self.target {
            return Err(ProviderError::IdentityChanged);
        }
        // Once stop is sent, wait only for the kernel's exit notification.
        // A zombie has no usable running-state procfs counters.
        if self.stops > 0 {
            // Withhold even an immediate exit notification from the first writer.
            if !self.recovering || !self.exited()? {
                return Err(Error::from(std::io::ErrorKind::WouldBlock).into());
            }
            self.exit_reads += 1;
            let observed_us = now()?;
            return Ok(Observation {
                target: self.target.clone(),
                phase: Phase::Stopped,
                observed_us,
                receipt: Sha256::new()
                    .chain_update(b"pidfd-exit")
                    .chain_update(self.target.machine.as_bytes())
                    .chain_update(self.target.generation.to_be_bytes())
                    .chain_update(observed_us.to_be_bytes())
                    .finalize()
                    .into(),
            });
        }
        self.local.inspect(target)
    }

    fn pause(&mut self, target: &Target, until_us: Option<u64>) -> ProviderResult<()> {
        self.local.preflight(target, until_us)?;
        self.local.calls += 1;
        if self.fault == Fault::Pause {
            return Err(Error::other("simulated pause failure").into());
        }
        self.local.worker.signal(libc::SIGSTOP)?;
        Ok(())
    }
}

impl Actuator for Trial<'_> {
    fn capture(&mut self, target: &Target, until_us: u64) -> ProviderResult<Snapshot> {
        self.captures += 1;
        if self.fault == Fault::Capture {
            return Err(Error::other("simulated capture failure").into());
        }
        let observation = self.inspect(target)?;
        let state = self.local.check_target(target)?;
        require(state.stopped && now()? < until_us, "missed snapshot")?;
        Ok(Snapshot {
            observation,
            cpu_ticks: state.ticks,
        })
    }

    fn stop(&mut self, target: &Target, until_us: u64) -> ProviderResult<()> {
        self.local.preflight(target, Some(until_us))?;
        self.local.worker.signal(libc::SIGKILL)?;
        self.stops += 1;
        Err(Error::other("simulated lost stop reply").into())
    }
}

fn exercise(index: usize, fault: Fault) -> Result<Value> {
    let limits = Limits {
        started_us: 0,
        deadline_us: 8_000_000,
        cpu_us: 10_000_000,
        max_interval_us: 1_000_000,
    };
    let mut workers = [Worker::spawn(1, limits)?, Worker::spawn(2, limits)?];
    let sibling = &workers[1 - index];
    let local = Local {
        worker: &workers[index],
        calls: 0,
    };
    let target = local.identity()?;
    let dir = env::temp_dir().join(format!(
        "tomo-escalate-{}-{}",
        std::process::id(),
        local.worker.child.id()
    ));
    fs::DirBuilder::new().mode(0o700).create(&dir)?;
    let temp = Temp(dir);
    let db = temp.0.join("plan.db");
    let mut provider = Trial {
        local,
        target: target.clone(),
        fault,
        captures: 0,
        stops: 0,
        recovering: false,
        exit_reads: 0,
    };
    // Exercise the adapter directly before starting the plan. These refusals
    // must leave the owned worker running and consume no signal attempts.
    let mut stale = target.clone();
    stale.generation ^= 1;
    let closed = now()?;
    require(
        matches!(
            provider.pause(&stale, None),
            Err(ProviderError::IdentityChanged)
        ) && matches!(
            provider.stop(&stale, u64::MAX),
            Err(ProviderError::IdentityChanged)
        ) && matches!(
            provider.pause(&target, Some(closed)),
            Err(ProviderError::Io(_))
        ) && matches!(provider.stop(&target, closed), Err(ProviderError::Io(_)))
            && provider.local.calls == 0
            && provider.stops == 0
            && !provider.exited()?
            && !provider.local.worker.reading()?.stopped,
        "adapter did not reject stale or expired action",
    )?;
    let start = now()?;
    let plan = Plan {
        schedule: Schedule {
            target,
            deadline_us: start + 60_000,
        },
        // Setup, durable writes and scheduler stalls consume this same window.
        // Allow the drill to exercise pause and capture even on a busy runner.
        stop_us: start + 1_500_000,
        expires_us: start + 4_000_000,
    };
    let mut guard = Containment::create(&db, plan.clone()).map_err(Error::other)?;
    loop {
        let status = guard.step(&mut provider);
        if provider.stops == 1 {
            require(
                matches!(status, Err(tomo_journal::Error::Io(ref err)) if err.kind()==std::io::ErrorKind::WouldBlock),
                "first writer unexpectedly resolved the stop",
            )?;
            break;
        }
        require(
            status.map_err(Error::other)? != Outcome::Expired && now()? < plan.expires_us,
            "stop expired",
        )?;
        thread::sleep(Duration::from_millis(5));
    }
    drop(guard);
    while !provider.exited()? {
        require(now()? < plan.expires_us, "no exit notification")?;
        thread::sleep(Duration::from_millis(2));
    }
    provider.recovering = true;
    let mut replacement = Containment::recover(&db, plan).map_err(Error::other)?;
    require(
        replacement.step(&mut provider).map_err(Error::other)? == Outcome::Stopped,
        "stop unconfirmed",
    )?;
    let snapshot = replacement.snapshot().map_err(Error::other)?;
    require(
        provider.local.calls == 1
            && provider.stops == 1
            && provider.exit_reads == 1
            && provider.captures == usize::from(fault != Fault::Pause)
            && snapshot.is_some() == (fault == Fault::None),
        &format!(
            "wrong intervention history: target={index} fault={fault:?} pause={} capture={} snapshot={} stop={} exits={}",
            provider.local.calls,
            provider.captures,
            snapshot.is_some(),
            provider.stops,
            provider.exit_reads
        ),
    )?;
    let before = sibling.reading()?.ticks;
    let timeout = now()? + 2_000_000;
    let progress = loop {
        let r = sibling.reading()?;
        require(!r.stopped && now()? < timeout, "sibling stalled")?;
        if r.ticks >= before + 3 {
            break r.ticks - before;
        }
        thread::sleep(Duration::from_millis(10));
    };
    let report = json!({"target":index,"fault":format!("{fault:?}"),"pause_calls":provider.local.calls,
        "capture_calls":provider.captures,"snapshot_ticks":snapshot.map(|s|s.cpu_ticks),
        "stop_calls":provider.stops,"exit_confirmed":true,"sibling_ticks_after_exit":progress});
    use std::os::unix::process::ExitStatusExt;
    let exit = workers[index].child.wait()?;
    require(
        exit.signal() == Some(libc::SIGKILL),
        "target exited unexpectedly",
    )?;
    Ok(report)
}

pub fn run() -> Result<()> {
    let mut trials = Vec::new();
    for index in 0..2 {
        for fault in [Fault::None, Fault::Pause, Fault::Capture] {
            trials.push(exercise(index, fault)?);
        }
    }
    println!(
        "{}",
        json!({"scope":"owned Linux processes","trials":trials})
    );
    Ok(())
}
