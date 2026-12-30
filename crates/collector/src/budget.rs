//! Cumulative advisory policy for a single, already issued controller epoch.
//! No host actions or durable state. A timer must poll even without samples.
use crate::shadow::{Binding, Invalid, Sample, evaluate, interval};

#[derive(Debug, Clone, Copy)]
pub struct Limits {
    pub cpu_us: u64,
    pub started_us: u64,
    pub deadline_us: u64,
    pub max_interval_us: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Breach {
    Cpu { overshoot_us: u64 },
    Deadline,
}

#[derive(Debug)]
enum Cpu {
    Waiting,
    Tracking(Sample),
    Crossed {
        at: u64,
        overshoot_us: u64,
        latest: Sample,
    },
    Lost(Invalid),
}

/// The caller supplies a validated current identity at each poll. Discard this
/// window on retirement. Neither samples nor advice transfer to a new epoch.
#[derive(Debug)]
pub struct BudgetWindow {
    epoch: u64,
    binding: Binding,
    limits: Limits,
    last_now: u64,
    charged: u64,
    cpu: Cpu,
    retired: bool,
    delivered: bool,
}

impl BudgetWindow {
    pub fn new(epoch: u64, binding: Binding, limits: Limits) -> Result<Self, Invalid> {
        if epoch == 0 {
            return Err(Invalid::StaleEpoch);
        }
        if limits.cpu_us == 0
            || limits.max_interval_us == 0
            || limits.deadline_us <= limits.started_us
        {
            return Err(Invalid::InvalidBudget);
        }
        Ok(Self {
            epoch,
            binding,
            limits,
            last_now: limits.started_us,
            charged: 0,
            cpu: Cpu::Waiting,
            retired: false,
            delivered: false,
        })
    }

    /// Charge only verified consecutive intervals through the first crossing.
    /// Missing CPU time before the baseline or after a fault is unknown.
    pub fn charged_us(&self) -> u64 {
        self.charged
    }

    fn validate(&mut self, epoch: u64, binding: Binding, now_us: u64) -> Result<(), Invalid> {
        if epoch != self.epoch || self.retired {
            return Err(Invalid::StaleEpoch);
        }
        if binding != self.binding {
            self.retired = true;
            return Err(Invalid::BindingChanged);
        }
        if now_us < self.last_now {
            self.retired = true;
            return Err(Invalid::Gap);
        }
        self.last_now = now_us;
        Ok(())
    }

    /// Debit during ingestion, independently of how often the controller polls.
    pub fn observe(&mut self, epoch: u64, sample: Sample, now_us: u64) -> Result<(), Invalid> {
        self.validate(epoch, sample.binding, now_us)?;
        if let Cpu::Lost(reason) = self.cpu {
            return Err(reason);
        }
        let next = self.advance(sample, now_us);
        match next {
            Ok(cpu) => {
                self.cpu = cpu;
                Ok(())
            }
            Err(reason) => {
                self.cpu = Cpu::Lost(reason);
                Err(reason)
            }
        }
    }

    fn advance(&mut self, sample: Sample, now_us: u64) -> Result<Cpu, Invalid> {
        if !sample.exclusive {
            return Err(Invalid::Unattributed);
        }
        if sample.dropped != 0
            || sample.monotonic_us < self.limits.started_us
            || now_us
                .checked_sub(sample.monotonic_us)
                .is_none_or(|age| age > self.limits.max_interval_us)
        {
            return Err(Invalid::Gap);
        }
        match self.cpu {
            Cpu::Waiting => Ok(Cpu::Tracking(sample)),
            Cpu::Tracking(previous) => {
                let delta = evaluate(
                    previous,
                    sample,
                    self.limits.cpu_us - self.charged,
                    self.limits.max_interval_us,
                )?;
                // Deltas telescope to the difference of two u64 counter values.
                self.charged += delta.cpu_us;
                if delta.would_pause {
                    Ok(Cpu::Crossed {
                        at: sample.monotonic_us,
                        overshoot_us: delta.overshoot_us,
                        latest: sample,
                    })
                } else {
                    Ok(Cpu::Tracking(sample))
                }
            }
            Cpu::Crossed {
                at,
                overshoot_us,
                latest,
            } => {
                // Continue validating continuity without moving the crossing or its TTL.
                interval(latest, sample, self.limits.max_interval_us)?;
                Ok(Cpu::Crossed {
                    at,
                    overshoot_us,
                    latest: sample,
                })
            }
            Cpu::Lost(reason) => Err(reason),
        }
    }

    /// Emit once. The wall deadline remains available after CPU telemetry
    /// loss, but neither clock reversal nor replacement permits any action.
    pub fn poll(
        &mut self,
        epoch: u64,
        current: Binding,
        now_us: u64,
    ) -> Result<Option<Breach>, Invalid> {
        self.validate(epoch, current, now_us)?;
        if self.delivered {
            return Ok(None);
        }
        let breach = if now_us >= self.limits.deadline_us {
            Breach::Deadline
        } else if let Cpu::Crossed {
            at, overshoot_us, ..
        } = self.cpu
        {
            if now_us - at > self.limits.max_interval_us {
                self.cpu = Cpu::Lost(Invalid::Gap);
                return Ok(None);
            }
            Breach::Cpu { overshoot_us }
        } else {
            return Ok(None);
        };
        self.delivered = true;
        Ok(Some(breach))
    }
}
