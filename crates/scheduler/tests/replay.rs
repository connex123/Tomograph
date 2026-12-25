use tomo_scheduler::{Action::*, Class, Event::*, Job, Limit, Policy, VERSION, replay};

const POLICY: Policy = Policy {
    host_mib: 1024,
    reserve_mib: 224,
    max_resident: 8,
    max_queued: 10,
    burst: 2,
    sample_ttl_ms: 100,
};

fn job(id: u64) -> Job {
    Job {
        id,
        class: Class::Interactive,
        mib: 100,
        pinned: false,
    }
}

#[test]
fn simultaneous_requests_hold_capacity_until_confirmed_release() {
    let large = |id| {
        Arrive(Job {
            mib: 500,
            ..job(id)
        })
    };
    let trace = [
        (0, Memory(Some(1024))),
        (1, large(1)),
        (1, large(2)),
        (1, Arrive(job(3))),
        (2, StartFailed(1)),
        (3, Started(2)),
        (4, Completed(2)),
    ];
    let report = replay(POLICY, &trace).unwrap();
    assert_eq!(report.version, VERSION);
    assert_eq!(report, replay(POLICY, &trace).unwrap());
    let s = report.steps;
    assert_eq!(s[2].limit, Some(Limit::InsufficientSpace));
    assert_eq!(s[3].reserved_mib, 500);
    assert_eq!(s[4].actions, [Start(2), Start(3)]);
    assert_eq!(s[4].reserved_mib, 600);
    assert_eq!(s[6].reserved_mib, 100);
}

#[test]
fn pressure_protects_busy_capturing_pinned_and_grading_jobs() {
    let mut trace = vec![(0, Memory(Some(800)))];
    for id in 1..=6 {
        let mut j = job(id);
        if id == 3 {
            j.pinned = true;
        }
        if id == 4 {
            j.class = Class::Grade;
        }
        trace.extend([(0, Arrive(j)), (0, Started(id))]);
    }
    trace.extend([
        (1, CaptureBegin(2)),
        (1, Idle(3)),
        (1, Idle(4)),
        (1, Idle(6)),
        (1, Idle(5)),
    ]);
    let token = trace.len();
    trace.extend([
        (2, Memory(Some(400))),
        (3, Memory(Some(400))),
        (
            4,
            HibernateResult {
                id: 6,
                request: token,
                success: false,
            },
        ),
        (5, Memory(Some(400))),
        (
            6,
            HibernateResult {
                id: 5,
                request: token + 3,
                success: true,
            },
        ),
    ]);
    let s = replay(POLICY, &trace).unwrap().steps;
    assert_eq!(s[token].actions, [Hibernate(6)]);
    assert_eq!(s[token].limit, Some(Limit::Pressure));
    assert!(s[token + 1].actions.is_empty());
    assert_eq!(s[token + 2].reserved_mib, 600);
    assert_eq!(s[token + 3].actions, [Hibernate(5)]);
    assert_eq!(s[token + 4].reserved_mib, 500);
    trace.push((
        7,
        HibernateResult {
            id: 6,
            request: token,
            success: true,
        },
    ));
    assert!(replay(POLICY, &trace).is_err());
}

#[test]
fn grades_progress_fifo_under_sustained_interactive_arrivals() {
    let p = Policy {
        max_resident: 1,
        ..POLICY
    };
    let mut trace = vec![(0, Memory(Some(800))), (0, Arrive(job(1)))];
    for id in [11, 12] {
        trace.push((
            0,
            Arrive(Job {
                class: Class::Grade,
                ..job(id)
            }),
        ));
    }
    for (i, id) in [1, 2, 11, 3, 4, 12].into_iter().enumerate() {
        let t = i as u64 + 1;
        trace.extend([
            (t, Started(id)),
            (t, Arrive(job(t + 1))),
            (t, Completed(id)),
        ]);
    }
    let s = replay(p, &trace).unwrap().steps;
    let starts: Vec<_> = s
        .iter()
        .flat_map(|s| &s.actions)
        .filter_map(|a| match a {
            Start(id) => Some(*id),
            _ => None,
        })
        .collect();
    assert_eq!(starts, [1, 2, 11, 3, 4, 12, 5]);
    assert!(s.iter().all(|s| s.resident <= 1));
}

#[test]
fn stale_or_missing_data_blocks_admission_and_queue_is_bounded() {
    let p = Policy {
        max_queued: 2,
        ..POLICY
    };
    let s = replay(
        p,
        &[
            (0, Memory(Some(800))),
            (101, Arrive(job(1))),
            (102, Memory(None)),
            (103, Arrive(job(2))),
            (104, Arrive(job(3))),
            (105, Memory(Some(800))),
        ],
    )
    .unwrap()
    .steps;
    assert_eq!(s[1].limit, Some(Limit::MissingMemory));
    assert_eq!(s[3].queued, 2);
    assert_eq!(s[4].actions, [QueueFull(3)]);
    assert_eq!(s[5].actions, [Start(1), Start(2)]);
}

#[test]
fn invalid_trace_cannot_reuse_reservations() {
    assert!(replay(POLICY, &[(1, Arrive(job(1))), (2, Arrive(job(1)))]).is_err());
    assert!(replay(POLICY, &[(1, Memory(None)), (0, Memory(None))]).is_err());
    assert!(
        replay(
            POLICY,
            &[
                (0, Memory(Some(800))),
                (1, Arrive(job(1))),
                (2, Completed(1))
            ]
        )
        .is_err()
    );
    assert!(
        replay(
            Policy {
                reserve_mib: u64::MAX,
                ..POLICY
            },
            &[]
        )
        .is_err()
    );
}
