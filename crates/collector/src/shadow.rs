//! Pure CPU budget comparison. All binding assertions come from the caller.
//! The doctor snapshot never qualifies as an exclusive machine binding.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Binding {
    pub worker: u64,
    pub boot: u128,
    pub machine: u64,
    pub generation: u64,
    pub cgroup: u64,
    pub pid: u32,
    pub pid_start_ticks: u64,
    /// Change this whenever accounting membership changes, even within a generation.
    pub membership_epoch: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Sample {
    pub binding: Binding,
    pub exclusive: bool,
    pub seq: u64,
    pub monotonic_us: u64,
    pub usage_us: u64,
    pub dropped: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Invalid {
    StaleEpoch,
    AlreadyBound,
    Unattributed,
    BindingChanged,
    Gap,
    CounterReset,
    InvalidBudget,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Decision {
    pub interval_us: u64,
    pub cpu_us: u64,
    pub would_pause: bool,
    pub overshoot_us: u64,
}

/// Compare two adjacent cumulative cpu.stat usage_usec values against the
/// remaining budget. Multiple vCPUs may consume more CPU time than elapsed time.
pub fn evaluate(
    a: Sample,
    b: Sample,
    remaining_us: u64,
    max_interval_us: u64,
) -> Result<Decision, Invalid> {
    if max_interval_us == 0 || remaining_us == 0 {
        return Err(Invalid::InvalidBudget);
    }
    let (interval_us, cpu_us) = interval(a, b, max_interval_us)?;
    Ok(Decision {
        interval_us,
        cpu_us,
        would_pause: cpu_us >= remaining_us,
        overshoot_us: cpu_us.saturating_sub(remaining_us),
    })
}

/// Check continuity separately so a latched breach can still be revoked.
pub(crate) fn interval(a: Sample, b: Sample, max_interval_us: u64) -> Result<(u64, u64), Invalid> {
    if !a.exclusive || !b.exclusive {
        return Err(Invalid::Unattributed);
    }
    if a.binding != b.binding {
        return Err(Invalid::BindingChanged);
    }
    let interval_us = b
        .monotonic_us
        .checked_sub(a.monotonic_us)
        .ok_or(Invalid::Gap)?;
    if interval_us == 0
        || interval_us > max_interval_us
        || b.seq.checked_sub(a.seq) != Some(1)
        || a.dropped != 0
        || b.dropped != 0
    {
        return Err(Invalid::Gap);
    }
    let cpu_us = b
        .usage_us
        .checked_sub(a.usage_us)
        .ok_or(Invalid::CounterReset)?;
    Ok((interval_us, cpu_us))
}

/// In-memory shadow policy for a single controller slot. Never actuates.
///
/// The controller supplies a trusted binding and tags samples with the epoch
/// at collection, never at delivery. Persist the high-water mark outside this
/// guard before enabling each epoch. Reconstruct unbound after a restart.
pub struct Guard {
    epoch: u64,
    binding: Option<Binding>,
    previous: Option<Sample>,
    pending: Option<(Decision, u64)>,
}

impl Guard {
    /// Epoch zero is reserved. Pass the last issued epoch on recovery.
    pub fn new(retired_epoch: u64) -> Self {
        Self {
            epoch: retired_epoch,
            binding: None,
            previous: None,
            pending: None,
        }
    }

    /// Invalidate the old binding before publishing a replacement.
    pub fn bind(&mut self, epoch: u64, binding: Binding) -> Result<(), Invalid> {
        if epoch <= self.epoch {
            return Err(Invalid::StaleEpoch);
        }
        if self.binding.is_some() {
            return Err(Invalid::AlreadyBound);
        }
        self.epoch = epoch;
        self.binding = Some(binding);
        Ok(())
    }

    /// A delayed invalidation cannot retire a newer binding.
    pub fn invalidate(&mut self, epoch: u64) -> Result<(), Invalid> {
        if epoch != self.epoch || self.binding.is_none() {
            return Err(Invalid::StaleEpoch);
        }
        self.binding = None;
        self.previous = None;
        self.pending = None;
        Ok(())
    }

    /// Prime on the first sample. Each subsequent valid sample replaces any
    /// unread advisory. Faults within the current epoch require revalidation
    /// under a fresh epoch, including duplicates and changes of membership.
    pub fn observe(
        &mut self,
        epoch: u64,
        sample: Sample,
        remaining_us: u64,
        max_interval_us: u64,
    ) -> Result<(), Invalid> {
        if epoch != self.epoch || self.binding.is_none() {
            return Err(Invalid::StaleEpoch);
        }
        let next = if Some(sample.binding) != self.binding {
            Err(Invalid::BindingChanged)
        } else if !sample.exclusive {
            Err(Invalid::Unattributed)
        } else if sample.dropped != 0 {
            Err(Invalid::Gap)
        } else if remaining_us == 0 || max_interval_us == 0 {
            Err(Invalid::InvalidBudget)
        } else if let Some(last) = self.previous {
            evaluate(last, sample, remaining_us, max_interval_us).map(Some)
        } else {
            Ok(None)
        };
        match next {
            Ok(decision) => {
                self.previous = Some(sample);
                self.pending = decision.map(|d| (d, max_interval_us));
                Ok(())
            }
            Err(reason) => {
                self.invalidate(epoch)?;
                Err(reason)
            }
        }
    }

    /// Consume the latest advisory once, under the controller's writer lock.
    /// Supply the current authoritative binding and time in the sample's
    /// monotonic clock domain. A clock reversal or expired advisory discards it.
    pub fn take(
        &mut self,
        epoch: u64,
        current: Binding,
        seq: u64,
        now_us: u64,
    ) -> Option<Decision> {
        if self.epoch != epoch {
            return None;
        }
        if self.binding != Some(current) {
            let _ = self.invalidate(epoch);
            return None;
        }
        let last = self.previous?;
        if last.seq != seq {
            return None;
        }
        let (decision, ttl) = self.pending.take()?;
        (now_us.checked_sub(last.monotonic_us)? <= ttl).then_some(decision)
    }
}
