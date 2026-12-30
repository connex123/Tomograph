//! Opt-in, fixed-window escalation. One journal per immutable plan.
//! Provider calls must be bounded by the adapter. No background retries.
use super::{Observation, Phase, Provider, ProviderResult, Schedule, Target, fence};
use sha2::{Digest, Sha256};
use std::path::Path;
use tomo_journal::{Command, Error, Journal, Result, Run};

const DOMAIN: &str = "tomo.containment.v1";
const ACTIONS: [&str; 3] = ["pause", "capture", "stop"];

#[derive(Clone, Debug)]
pub struct Plan {
    pub schedule: Schedule,
    /// Absolute cutoff for starting or accepting a capture. Stop from here.
    pub stop_us: u64,
    /// No new mutations at or after this time.
    pub expires_us: u64,
}

impl Plan {
    fn key(&self) -> Result<[u8; 32]> {
        if self.schedule.deadline_us >= self.stop_us || self.stop_us >= self.expires_us {
            return Err(Error::InvalidTransition);
        }
        Ok(Sha256::new()
            .chain_update(DOMAIN)
            .chain_update(self.schedule.digest()?)
            .chain_update(self.stop_us.to_be_bytes())
            .chain_update(self.expires_us.to_be_bytes())
            .finalize()
            .into())
    }
}

/// A fixed-size diagnostic sample from a confirmed paused incarnation.
pub struct Snapshot {
    pub observation: Observation,
    pub cpu_ticks: u64,
}

pub trait Actuator: Provider {
    /// Read only. Return the observed identity and time, not a cached sample.
    fn capture(&mut self, target: &Target, until_us: u64) -> ProviderResult<Snapshot>;
    /// Stop only this incarnation and never retry internally.
    fn stop(&mut self, target: &Target, until_us: u64) -> ProviderResult<()>;
}

#[derive(Debug, PartialEq, Eq)]
pub enum Outcome {
    Waiting,
    Paused,
    Uncertain,
    Stopped,
    Expired,
}

pub struct Containment {
    db: Journal,
    run: Run,
    plan: Plan,
    key: [u8; 32],
    fence: fence::Fence,
}

fn check(condition: bool) -> Result<()> {
    condition.then_some(()).ok_or(Error::InvalidTransition)
}

fn encode(obs: &Observation) -> Vec<u8> {
    let mut bytes = obs.observed_us.to_be_bytes().to_vec();
    bytes.extend(obs.receipt);
    bytes
}

impl Containment {
    pub fn create(path: &Path, plan: Plan) -> Result<Self> {
        let key = plan.key()?;
        let mut db = crate::private::create(path)?;
        let run = db.begin_run(DOMAIN, "plan", &key)?;
        for name in ACTIONS {
            db.submit(&run, name, &key)?;
        }
        crate::private::sync_parent(path)?;
        Ok(Self {
            db,
            run,
            plan,
            key,
            fence: fence::Fence::default(),
        })
    }

    pub fn recover(path: &Path, plan: Plan) -> Result<Self> {
        let key = plan.key()?;
        let mut db = crate::private::recover(path)?;
        let run = db.resume_run(DOMAIN, "plan", &key)?;
        let mut guard = Self {
            db,
            run,
            plan,
            key,
            fence: fence::Fence::default(),
        };
        let (commands, retired) = guard.history()?;
        guard.fence.retired = retired;
        for cmd in commands {
            if let Some(reply) = cmd.reply {
                guard.fence.last = u64::from_be_bytes(reply[..8].try_into().unwrap());
            }
        }
        Ok(guard)
    }

    // All intents precede dispatch. The only permitted skips are an absent
    // pause or capture when their window was missed. No action may go back.
    fn history(&self) -> Result<([Command; 3], bool)> {
        let get = |name| self.db.lookup(&self.run, name, &self.key);
        let commands = [get("pause")?, get("capture")?, get("stop")?];
        let mut expected = vec![(0, "intent"), (1, "intent"), (2, "intent")];
        let mut earliest = self.plan.schedule.deadline_us;
        for (i, c) in commands.iter().enumerate() {
            if c.state == "pending" {
                continue;
            }
            if i == 1 {
                check(commands[0].state == "completed")?;
            }
            expected.push((i, "dispatch"));
            if c.state == "dispatching" {
                continue;
            }
            check(c.state == "completed")?;
            let bytes = c.reply.as_deref().ok_or(Error::InvalidTransition)?;
            let expected_len = if i == 1 { 48 } else { 40 };
            check(bytes.len() == expected_len && bytes[8..40] != [0; 32])?;
            let time = u64::from_be_bytes(bytes[..8].try_into().unwrap());
            check(time >= earliest && (time >= self.plan.stop_us) == (i == 2))?;
            earliest = time;
            expected.push((i, "completed"));
        }
        let (events, retired) = fence::history(&self.db, &self.run, &self.key)?;
        check(events.len() == expected.len())?;
        let mut writer = 1;
        for (n, (event, (i, kind))) in events.iter().zip(expected).enumerate() {
            check(
                event.seq == n as i64 + 1
                    && event.kind == kind
                    && event.request == ACTIONS[i]
                    && event.operation == commands[i].id
                    && event.generation >= writer
                    && event.generation <= self.run.generation(),
            )?;
            writer = event.generation;
        }
        Ok((commands, retired))
    }

    /// Only a committed capture counts. No inference from a dispatch marker.
    pub fn snapshot(&self) -> Result<Option<Snapshot>> {
        let ([_, capture, _], _) = self.history()?;
        Ok(capture.reply.map(|bytes| Snapshot {
            observation: Observation {
                target: self.plan.schedule.target.clone(),
                phase: Phase::Paused,
                observed_us: u64::from_be_bytes(bytes[..8].try_into().unwrap()),
                receipt: bytes[8..40].try_into().unwrap(),
            },
            cpu_ticks: u64::from_be_bytes(bytes[40..].try_into().unwrap()),
        }))
    }

    /// Historical snapshots remain readable after a target change.
    pub fn is_retired(&self) -> bool {
        self.fence.retired
    }

    /// The owner polls on a timer. A late first tick skips expired stages.
    pub fn step(&mut self, provider: &mut impl Actuator) -> Result<Outcome> {
        check(!self.is_retired())?;
        let result = self.advance(provider);
        self.fence
            .finish(&mut self.db, &self.run, &self.key, result)
    }

    fn advance(&mut self, provider: &mut impl Actuator) -> Result<Outcome> {
        let ([pause, capture, stop], retired) = self.history()?;
        check(!retired)?;
        if stop.state == "completed" {
            return Ok(Outcome::Stopped);
        }
        let target = &self.plan.schedule.target;
        let mut obs = self.fence.inspect(provider, target)?;
        if obs.observed_us >= self.plan.stop_us || stop.state != "pending" {
            return self.stop(provider, stop, obs);
        }
        if obs.observed_us < self.plan.schedule.deadline_us {
            check(pause.state == "pending")?;
            return Ok(Outcome::Waiting);
        }
        let fence = &mut self.fence;
        if pause.state == "pending" {
            check(obs.phase == Phase::Running)?;
            self.db.dispatch(&self.run, pause.id, || -> Result<()> {
                let fresh = fence.inspect(provider, target)?;
                if fresh.phase == Phase::Running && fresh.observed_us < self.plan.stop_us {
                    // A successful reply and a lost reply both require readback.
                    fence.attempt(provider.pause(target, Some(self.plan.stop_us)))?;
                }
                Ok(())
            })??;
            obs = fence.inspect(provider, target)?;
        }
        if obs.observed_us >= self.plan.stop_us {
            return self.stop(provider, stop, obs);
        }
        if obs.phase != Phase::Paused {
            return Ok(Outcome::Uncertain);
        }
        if pause.state != "completed" {
            self.db.complete(&self.run, pause.id, &encode(&obs))?;
        }
        if capture.state == "pending" {
            let cutoff = self.plan.stop_us;
            let sample = self.db.dispatch(&self.run, capture.id, || -> Result<_> {
                let fresh = fence.inspect(provider, target)?;
                if fresh.phase != Phase::Paused || fresh.observed_us >= cutoff {
                    return Ok(None);
                }
                fence.attempt(provider.capture(target, cutoff))
            })??;
            if let Some(sample) = &sample {
                // A late result cannot authorize a stop against a changed target.
                fence.validate(target, &sample.observation.target)?;
            }
            let capture_start = fence.last;
            let after = fence.inspect(provider, target)?;
            if after.observed_us >= cutoff {
                return self.stop(provider, stop, after);
            }
            if after.phase != Phase::Paused {
                return Ok(Outcome::Uncertain);
            }
            if let Some(sample) = sample {
                let s = sample.observation;
                check(
                    s.phase == Phase::Paused
                        && s.receipt != [0; 32]
                        && s.observed_us >= capture_start
                        && s.observed_us <= after.observed_us,
                )?;
                let mut bytes = encode(&s);
                bytes.extend(sample.cpu_ticks.to_be_bytes());
                self.db.complete(&self.run, capture.id, &bytes)?;
            }
        }
        Ok(Outcome::Paused)
    }

    fn stop(
        &mut self,
        provider: &mut impl Actuator,
        cmd: Command,
        mut obs: Observation,
    ) -> Result<Outcome> {
        let until = self.plan.expires_us;
        let target = &self.plan.schedule.target;
        let fence = &mut self.fence;
        check(obs.observed_us >= self.plan.stop_us)?;
        if cmd.state == "pending" {
            if obs.observed_us >= until {
                return Ok(Outcome::Expired);
            }
            check(obs.phase != Phase::Stopped)?;
            self.db.dispatch(&self.run, cmd.id, || -> Result<()> {
                let fresh = fence.inspect(provider, target)?;
                if fresh.phase != Phase::Stopped && fresh.observed_us < until {
                    fence.attempt(provider.stop(target, until))?;
                }
                Ok(())
            })??;
            obs = fence.inspect(provider, target)?;
        }
        if obs.phase == Phase::Stopped {
            self.db.complete(&self.run, cmd.id, &encode(&obs))?;
            return Ok(Outcome::Stopped);
        }
        Ok(if obs.observed_us >= until {
            Outcome::Expired
        } else {
            Outcome::Uncertain
        })
    }
}
