//! H71 deterministic trace replay. All lifecycle actions are intents, never VM calls.
use std::collections::{BTreeMap, BTreeSet, VecDeque};

pub const VERSION: &str = "h71/1";
pub type Id = u64;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Policy {
    pub host_mib: u64,
    pub reserve_mib: u64,
    pub max_resident: usize,
    pub max_queued: usize,
    /// Number of interactive dispatches allowed before a waiting grade gets priority.
    pub burst: usize,
    pub sample_ttl_ms: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Class {
    Interactive,
    Grade,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Job {
    pub id: Id,
    pub class: Class,
    pub mib: u64,
    pub pinned: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Event {
    /// A workload ceiling including current reservations. None means incomplete data.
    Memory(Option<u64>),
    Arrive(Job),
    Started(Id),
    StartFailed(Id),
    Idle(Id),
    CaptureBegin(Id),
    CaptureEnd(Id),
    /// The machine and its memory have been released.
    Completed(Id),
    HibernateResult {
        id: Id,
        request: usize,
        success: bool,
    },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Action {
    Queued(Id),
    QueueFull(Id),
    Start(Id),
    Hibernate(Id),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Limit {
    MissingMemory,
    Pressure,
    ResidentCap,
    InsufficientSpace,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Step {
    pub at_ms: u64,
    pub event: Event,
    pub actions: Vec<Action>,
    pub limit: Option<Limit>,
    pub reserved_mib: u64,
    pub resident: usize,
    pub queued: usize,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Report {
    pub version: &'static str,
    pub policy: Policy,
    pub steps: Vec<Step>,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Phase {
    Starting,
    Busy,
    Capturing,
    Idle(usize),
    Hibernating(usize),
}

#[derive(Default)]
struct State {
    jobs: BTreeMap<Id, (Job, Phase)>,
    seen: BTreeSet<Id>,
    interactive: VecDeque<Job>,
    grades: VecDeque<Job>,
    streak: usize,
    sample: Option<(u64, u64)>,
    reserved: u64,
}

impl State {
    fn queued(&self) -> usize {
        self.interactive.len() + self.grades.len()
    }

    fn apply(&mut self, policy: Policy, step: &mut Step, seq: usize) -> Result<(), &'static str> {
        use Event::*;
        use Phase::*;
        match step.event {
            Memory(mib) => self.sample = mib.map(|value| (step.at_ms, value)),
            Arrive(job) => {
                if job.mib == 0 || job.mib > policy.host_mib - policy.reserve_mib {
                    return Err("job cannot fit host capacity");
                }
                if !self.seen.insert(job.id) {
                    return Err("duplicate job ID");
                }
                if self.queued() >= policy.max_queued {
                    step.actions.push(Action::QueueFull(job.id));
                } else {
                    match job.class {
                        Class::Grade => self.grades.push_back(job),
                        Class::Interactive => self.interactive.push_back(job),
                    }
                    step.actions.push(Action::Queued(job.id));
                }
            }
            event => {
                let id = match event {
                    Started(id)
                    | StartFailed(id)
                    | Event::Idle(id)
                    | CaptureBegin(id)
                    | CaptureEnd(id)
                    | Completed(id)
                    | HibernateResult { id, .. } => id,
                    _ => unreachable!(),
                };
                let (job, phase) = self.jobs.get_mut(&id).ok_or("unknown resident job")?;
                match (*phase, event) {
                    (Starting, Started(_)) | (Capturing, CaptureEnd(_)) => *phase = Busy,
                    (Busy, CaptureBegin(_)) => *phase = Capturing,
                    (Busy, Event::Idle(_)) => *phase = Phase::Idle(seq),
                    (Hibernating(token), HibernateResult { request, .. }) if token != request => {
                        return Err("stale hibernation response");
                    }
                    (Hibernating(_), HibernateResult { success: false, .. }) => {
                        *phase = Phase::Idle(seq)
                    }
                    (Starting, StartFailed(_))
                    | (Busy | Phase::Idle(_), Completed(_))
                    | (Hibernating(_), HibernateResult { success: true, .. }) => {
                        self.reserved -= job.mib;
                        self.jobs.remove(&id);
                    }
                    _ => return Err("invalid lifecycle transition"),
                }
            }
        }
        Ok(())
    }

    fn schedule(&mut self, policy: Policy, step: &mut Step, seq: usize) -> Option<Limit> {
        let Some((_, ceiling)) = self
            .sample
            .filter(|(time, _)| step.at_ms - time <= policy.sample_ttl_ms)
        else {
            return Some(Limit::MissingMemory);
        };
        let budget = ceiling.min(policy.host_mib - policy.reserve_mib);
        if self.reserved > budget {
            // Only a fresh measurement can trigger a new eviction. An outstanding
            // request still owns its full reservation until confirmed successful.
            if matches!(step.event, Event::Memory(Some(_)))
                && !self
                    .jobs
                    .values()
                    .any(|(_, phase)| matches!(phase, Phase::Hibernating(_)))
            {
                let candidate = self
                    .jobs
                    .values()
                    .filter_map(|(job, phase)| match phase {
                        Phase::Idle(since) if job.class == Class::Interactive && !job.pinned => {
                            Some((*since, job.id))
                        }
                        _ => None,
                    })
                    .min();
                if let Some((_, id)) = candidate {
                    self.jobs.get_mut(&id).expect("selected resident").1 = Phase::Hibernating(seq);
                    step.actions.push(Action::Hibernate(id));
                }
            }
            return Some(Limit::Pressure);
        }
        while self.queued() != 0 {
            if self.jobs.len() >= policy.max_resident {
                return Some(Limit::ResidentCap);
            }
            let grade = self.interactive.is_empty()
                || (!self.grades.is_empty() && self.streak >= policy.burst);
            let queue = if grade {
                &mut self.grades
            } else {
                &mut self.interactive
            };
            let job = queue.front().expect("selected nonempty queue");
            // Protect the selected queue head from perpetual bypass by smaller jobs.
            if job.mib > budget - self.reserved {
                return Some(Limit::InsufficientSpace);
            }
            let job = queue.pop_front().expect("selected job");
            self.streak = if grade {
                0
            } else {
                self.streak.saturating_add(1)
            };
            self.reserved += job.mib;
            self.jobs.insert(job.id, (job, Phase::Starting));
            step.actions.push(Action::Start(job.id));
        }
        None
    }
}

/// Times are monotonic milliseconds. Equal timestamps use input order.
/// Hibernation request tokens are zero-based indices in the returned steps.
pub fn replay(policy: Policy, trace: &[(u64, Event)]) -> Result<Report, String> {
    if policy.reserve_mib == 0
        || policy.reserve_mib >= policy.host_mib
        || policy.max_resident == 0
        || policy.max_queued == 0
        || policy.burst == 0
        || policy.sample_ttl_ms == 0
    {
        return Err("invalid policy bounds".into());
    }
    let mut state = State::default();
    let mut steps = Vec::with_capacity(trace.len());
    for (seq, &(at_ms, event)) in trace.iter().enumerate() {
        if seq > 0 && at_ms < trace[seq - 1].0 {
            return Err(format!("step {seq}: time regressed"));
        }
        let mut step = Step {
            at_ms,
            event,
            actions: vec![],
            limit: None,
            reserved_mib: 0,
            resident: 0,
            queued: 0,
        };
        state
            .apply(policy, &mut step, seq)
            .map_err(|e| format!("step {seq}: {e}"))?;
        step.limit = state.schedule(policy, &mut step, seq);
        step.reserved_mib = state.reserved;
        step.resident = state.jobs.len();
        step.queued = state.queued();
        steps.push(step);
    }
    Ok(Report {
        version: VERSION,
        policy,
        steps,
    })
}
