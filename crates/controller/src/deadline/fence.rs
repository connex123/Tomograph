//! A definite identity change disqualifies this plan for its entire lifetime.
//! An unavailable observation is different: the next poll may try reading again.
use super::{Observation, Provider, ProviderError, ProviderResult, Target};
use tomo_journal::{Error, Event, Journal, Result, Run};

const RETIRED: &str = "target-retired";

#[derive(Default)]
pub(super) struct Fence {
    pub last: u64,
    pub retired: bool,
}

impl Fence {
    pub fn validate(&mut self, target: &Target, observed: &Target) -> Result<()> {
        if observed != target {
            self.retired = true;
        }
        if self.retired {
            return Err(Error::InvalidTransition);
        }
        Ok(())
    }

    pub fn resolve<T>(&mut self, reply: ProviderResult<T>) -> Result<T> {
        match reply {
            Ok(value) => Ok(value),
            Err(ProviderError::Io(error)) => Err(Error::Io(error)),
            Err(ProviderError::IdentityChanged) => {
                self.retired = true;
                Err(Error::InvalidTransition)
            }
        }
    }

    // Lost action replies require readback. A target conflict must propagate
    // before any readback, capture or escalation can occur.
    pub fn attempt<T>(&mut self, reply: ProviderResult<T>) -> Result<Option<T>> {
        match self.resolve(reply) {
            Ok(value) => Ok(Some(value)),
            Err(Error::Io(_)) => Ok(None),
            Err(error) => Err(error),
        }
    }

    pub fn inspect(
        &mut self,
        provider: &mut impl Provider,
        target: &Target,
    ) -> Result<Observation> {
        let obs = self.resolve(provider.inspect(target))?;
        self.validate(target, &obs.target)?;
        if obs.receipt == [0; 32] || obs.observed_us < self.last {
            return Err(Error::InvalidTransition);
        }
        self.last = obs.observed_us;
        Ok(obs)
    }

    // Dispatch closures borrow the journal. Flush immediately after they return,
    // before returning any result to the owner. Even a failed write leaves this
    // writer retired. The marker is a terminal intent, never dispatched.
    pub fn finish<T>(
        &self,
        db: &mut Journal,
        run: &Run,
        key: &[u8; 32],
        result: Result<T>,
    ) -> Result<T> {
        if self.retired {
            db.submit(run, RETIRED, key)?;
            return Err(Error::InvalidTransition);
        }
        result
    }
}

// Validate both the terminal marker and its event, then leave just the normal
// command prefix for the plan-specific history checks.
pub(super) fn history(db: &Journal, run: &Run, key: &[u8; 32]) -> Result<(Vec<Event>, bool)> {
    let mut events = db.events_after(run, 0)?;
    let retired = db.has_request(run, RETIRED)?;
    if retired {
        let cmd = db.lookup(run, RETIRED, key)?;
        let event = events.pop().ok_or(Error::InvalidTransition)?;
        if cmd.state != "pending"
            || cmd.reply.is_some()
            || event.seq != events.len() as i64 + 1
            || event.operation != cmd.id
            || event.request != RETIRED
            || event.kind != "intent"
            || event.generation < events.last().map_or(1, |e| e.generation)
            || event.generation > run.generation()
        {
            return Err(Error::InvalidTransition);
        }
    }
    Ok((events, retired))
}
