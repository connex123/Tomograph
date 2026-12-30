//! Check one SDK placement observation. Even two settled reads cannot prove
//! that the same host process held the machine throughout the interval.
use std::time::Duration;
use virtax::{Machine, NodeName, Phase};

#[derive(Default)]
struct Transitions<'a> {
    waiting: Option<&'a str>,
    moving: Option<&'a NodeName>,
    arriving: Option<&'a NodeName>,
    held_still_at_most: Option<Duration>,
    gently: Option<Duration>,
}

fn coherent(phase: Phase, wanted: Phase, worker: Option<&str>, t: Transitions<'_>) -> bool {
    phase == wanted
        && t.waiting.is_none()
        && t.moving.is_none()
        && t.arriving.is_none()
        && t.held_still_at_most.is_none()
        && t.gently.is_none()
        && match phase {
            Phase::Running | Phase::Paused => worker.is_some_and(|name| !name.trim().is_empty()),
            Phase::Stopped | Phase::Hibernated => worker.is_none(),
            _ => false,
        }
}

/// Check actual and desired phase, worker assignment and active transitions.
/// `called_off` describes a past cancellation. The caller separately validates
/// ownership, source Point and any workflow-specific cancellation policy.
pub fn settled(m: &Machine) -> bool {
    coherent(
        m.phase,
        m.wanted,
        m.on.as_ref().map(NodeName::as_str),
        Transitions {
            waiting: m.waiting.as_deref(),
            moving: m.moving.as_ref(),
            arriving: m.arriving.as_ref(),
            held_still_at_most: m.held_still_at_most,
            gently: m.gently,
        },
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    const PHASES: [Phase; 4] = [
        Phase::Running,
        Phase::Paused,
        Phase::Stopped,
        Phase::Hibernated,
    ];

    #[test]
    fn only_matching_phase_and_correct_assignment_can_settle() {
        for phase in PHASES {
            for wanted in PHASES {
                for worker in [None, Some(""), Some(" \t"), Some("worker-1")] {
                    let expected = matches!(
                        (phase, wanted, worker),
                        (Phase::Running, Phase::Running, Some("worker-1"))
                            | (Phase::Paused, Phase::Paused, Some("worker-1"))
                            | (Phase::Stopped, Phase::Stopped, None)
                            | (Phase::Hibernated, Phase::Hibernated, None)
                    );
                    assert_eq!(
                        coherent(phase, wanted, worker, Transitions::default()),
                        expected,
                        "{phase:?} wanted {wanted:?} on {worker:?}"
                    );
                }
            }
        }
    }

    #[test]
    fn every_transition_blocks_even_with_matching_phase_and_placement() {
        let destination = NodeName::from("worker-2");
        for phase in PHASES {
            let worker = matches!(phase, Phase::Running | Phase::Paused).then_some("worker-1");
            for transition in [
                Transitions {
                    waiting: Some(""),
                    ..Default::default()
                },
                Transitions {
                    moving: Some(&destination),
                    ..Default::default()
                },
                Transitions {
                    arriving: Some(&destination),
                    ..Default::default()
                },
                Transitions {
                    held_still_at_most: Some(Duration::ZERO),
                    ..Default::default()
                },
                Transitions {
                    gently: Some(Duration::ZERO),
                    ..Default::default()
                },
            ] {
                assert!(!coherent(phase, phase, worker, transition));
            }
        }
    }
}
