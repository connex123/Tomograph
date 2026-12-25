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
    Ok(Decision {
        interval_us,
        cpu_us,
        would_pause: cpu_us >= remaining_us,
        overshoot_us: cpu_us.saturating_sub(remaining_us),
    })
}
