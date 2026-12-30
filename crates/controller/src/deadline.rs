//! A single immutable wall deadline under a lifecycle writer lock.
//! The caller must preserve the schedule and its journal together and
//! serialize every change to the target. There is no Virtax actuator here.
use sha2::{Digest, Sha256};
use std::{io, path::Path};
use tomo_journal::{Command, Error, Journal, Result, Run};

pub mod containment;
mod fence;

const DOMAIN: &str = "tomo.deadline.v1";
const REQUEST: &str = "pause";

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Target {
    pub machine: String,
    pub worker: String,
    pub generation: u64,
    pub host_boot: [u8; 16],
}

#[derive(Clone, Debug)]
pub struct Schedule {
    pub target: Target,
    /// Absolute monotonic time in this host boot's clock domain.
    pub deadline_us: u64,
}

impl Schedule {
    fn digest(&self) -> Result<[u8; 32]> {
        let t = &self.target;
        if t.generation == 0 || t.host_boot == [0; 16] || self.deadline_us == 0 {
            return Err(Error::InvalidTransition);
        }
        let mut hash = Sha256::new().chain_update(DOMAIN);
        for name in [&t.machine, &t.worker] {
            if name.is_empty() || name.len() > 256 || !name.bytes().all(|c| c.is_ascii_graphic()) {
                return Err(Error::InvalidTransition);
            }
            hash.update((name.len() as u64).to_be_bytes());
            hash.update(name.as_bytes());
        }
        Ok(hash
            .chain_update(t.generation.to_be_bytes())
            .chain_update(t.host_boot)
            .chain_update(self.deadline_us.to_be_bytes())
            .finalize()
            .into())
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Phase {
    Running,
    Paused,
    Stopped,
}

pub struct Observation {
    pub target: Target,
    pub phase: Phase,
    pub observed_us: u64,
    pub receipt: [u8; 32],
}

/// Return a fresh, authoritative read or fail on unknown or moving targets.
/// Pause must target the exact incarnation and never retry internally.
pub trait Provider {
    fn inspect(&mut self, target: &Target) -> io::Result<Observation>;
    fn pause(&mut self, target: &Target) -> io::Result<()>;
}

#[derive(Debug, PartialEq, Eq)]
pub enum Status {
    Waiting,
    /// Dispatch committed. No second call is allowed even after a restart.
    Uncertain,
    /// A historical paused-state observation, not a claim of ongoing containment.
    Confirmed,
}

pub struct DeadlineGuard {
    journal: Journal,
    run: Run,
    schedule: Schedule,
    key: [u8; 32],
    fence: fence::Fence,
}

impl DeadlineGuard {
    /// Use a unique stable path per target generation. Never recreate after loss.
    pub fn create(path: &Path, schedule: Schedule) -> Result<Self> {
        let key = schedule.digest()?;
        let mut journal = crate::private::create(path)?;
        let run = journal.begin_run(DOMAIN, REQUEST, &key)?;
        journal.submit(&run, REQUEST, &key)?;
        crate::private::sync_parent(path)?;
        Ok(Self {
            journal,
            run,
            schedule,
            key,
            fence: fence::Fence::default(),
        })
    }

    pub fn recover(path: &Path, schedule: Schedule) -> Result<Self> {
        let key = schedule.digest()?;
        let mut journal = crate::private::recover(path)?;
        let run = journal.resume_run(DOMAIN, REQUEST, &key)?;
        let mut guard = Self {
            journal,
            run,
            schedule,
            key,
            fence: fence::Fence::default(),
        };
        guard.fence.retired = guard.command()?.1;
        Ok(guard)
    }

    // Require both sides of every journal transition. Never interpret missing
    // command history as permission for a new dispatch.
    fn command(&self) -> Result<(Command, bool)> {
        let cmd = self.journal.lookup(&self.run, REQUEST, &self.key)?;
        let kinds = match cmd.state.as_str() {
            "pending" => &["intent"][..],
            "dispatching" => &["intent", "dispatch"][..],
            "completed" => {
                let reply = cmd.reply.as_deref().ok_or(Error::InvalidTransition)?;
                if reply.len() != 40
                    || reply[8..] == [0; 32]
                    || reply[..8] < self.schedule.deadline_us.to_be_bytes()[..]
                {
                    return Err(Error::InvalidTransition);
                }
                &["intent", "dispatch", "completed"][..]
            }
            _ => return Err(Error::InvalidTransition),
        };
        let (events, retired) = fence::history(&self.journal, &self.run, &self.key)?;
        let mut writer = 1;
        if events.len() != kinds.len() {
            return Err(Error::InvalidTransition);
        }
        for (i, (event, kind)) in events.iter().zip(kinds).enumerate() {
            if event.seq != i as i64 + 1
                || event.operation != cmd.id
                || event.request != REQUEST
                || event.kind != *kind
                || event.generation < writer
                || event.generation > self.run.generation()
            {
                return Err(Error::InvalidTransition);
            }
            writer = event.generation;
        }
        Ok((cmd, retired))
    }

    /// A mismatched incarnation permanently disqualifies the plan.
    pub fn is_retired(&self) -> bool {
        self.fence.retired
    }

    /// Only a pending request can dispatch. Once marked, subsequent steps
    /// reconcile by reading the provider, including after an ambiguous error.
    pub fn step(&mut self, provider: &mut impl Provider) -> Result<Status> {
        if self.is_retired() {
            return Err(Error::InvalidTransition);
        }
        let result = self.advance(provider);
        self.fence
            .finish(&mut self.journal, &self.run, &self.key, result)
    }

    fn advance(&mut self, provider: &mut impl Provider) -> Result<Status> {
        let (cmd, retired) = self.command()?;
        if retired {
            return Err(Error::InvalidTransition);
        }
        let target = &self.schedule.target;
        if cmd.state == "completed" {
            return Ok(Status::Confirmed);
        }
        let mut obs = self.fence.inspect(provider, target)?;
        if obs.observed_us < self.schedule.deadline_us {
            return if cmd.state == "pending" {
                Ok(Status::Waiting)
            } else {
                Err(Error::InvalidTransition)
            };
        }
        if cmd.state == "pending" {
            if obs.phase != Phase::Running {
                return Err(Error::InvalidTransition);
            }
            let reply = self.journal.dispatch(&self.run, cmd.id, || {
                // The durable write can stall. Revalidate after commit, before mutation.
                let fresh = self.fence.inspect(provider, target)?;
                if fresh.phase != Phase::Running {
                    return Err(Error::InvalidTransition);
                }
                provider.pause(target).map_err(Error::Io)
            })?;
            if reply.is_err() {
                return Ok(Status::Uncertain);
            }
            obs = self.fence.inspect(provider, target)?;
        }
        if obs.phase != Phase::Paused {
            return Ok(Status::Uncertain);
        }
        let mut receipt = obs.observed_us.to_be_bytes().to_vec();
        receipt.extend(obs.receipt);
        self.journal.complete(&self.run, cmd.id, &receipt)?;
        Ok(Status::Confirmed)
    }
}
