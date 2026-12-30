use tomo_collector::shadow::{Binding, Invalid, Sample, evaluate};

fn pair() -> (Sample, Sample) {
    let first = Sample {
        binding: Binding {
            worker: 1,
            boot: 2,
            machine: 3,
            generation: 4,
            cgroup: 5,
            pid: 6,
            pid_start_ticks: 7,
            membership_epoch: 8,
        },
        exclusive: true,
        seq: 10,
        monotonic_us: 100,
        usage_us: 500,
        dropped: 0,
    };
    (
        first,
        Sample {
            seq: 11,
            monotonic_us: 200,
            usage_us: 650,
            ..first
        },
    )
}

#[test]
fn exact_budget_and_overshoot() {
    let (a, b) = pair();
    let result = evaluate(a, b, 101, 100).unwrap();
    assert_eq!(result.interval_us, 100);
    assert_eq!(result.cpu_us, 150);
    assert!(result.would_pause);
    assert_eq!(result.overshoot_us, 49);
    assert!(evaluate(a, b, 150, 100).unwrap().would_pause);
    assert!(!evaluate(a, b, 151, 100).unwrap().would_pause);
    assert_eq!(evaluate(a, b, 0, 100), Err(Invalid::InvalidBudget));
}

#[test]
fn reject_stale_binding_and_unattributed_counters() {
    let (a, b) = pair();
    for binding in [
        Binding {
            pid_start_ticks: 10,
            ..b.binding
        },
        Binding {
            membership_epoch: 9,
            ..b.binding
        },
        Binding {
            boot: 3,
            ..b.binding
        },
        Binding {
            cgroup: 1,
            ..b.binding
        },
        Binding {
            machine: 2,
            ..b.binding
        },
        Binding {
            generation: 5,
            ..b.binding
        },
    ] {
        assert_eq!(
            evaluate(a, Sample { binding, ..b }, 1, 100),
            Err(Invalid::BindingChanged)
        );
    }
    assert_eq!(
        evaluate(
            a,
            Sample {
                exclusive: false,
                ..b
            },
            1,
            100
        ),
        Err(Invalid::Unattributed)
    );
}

#[test]
fn reject_missing_intervals_and_resets() {
    let (a, b) = pair();
    for invalid in [
        Sample { seq: 10, ..b },
        Sample { seq: 12, ..b },
        Sample {
            monotonic_us: 100,
            ..b
        },
        Sample {
            monotonic_us: 99,
            ..b
        },
        Sample {
            monotonic_us: 201,
            ..b
        },
        Sample { dropped: 1, ..b },
    ] {
        assert_eq!(evaluate(a, invalid, 1, 100), Err(Invalid::Gap));
    }
    assert_eq!(
        evaluate(a, Sample { usage_us: 499, ..b }, 1, 100),
        Err(Invalid::CounterReset)
    );
}

#[test]
fn shared_virtax_cpu_cannot_trigger_a_sibling_pause() {
    let recording: serde_json::Value = serde_json::from_str(include_str!(
        "../../../docs/runs/siblings/confirmation.json"
    ))
    .unwrap();
    let phases = recording["steps"]["phases"].as_array().unwrap();
    assert_eq!(phases.len(), 5);
    for phase in phases {
        for index in [1, 2] {
            // Only the scope alias and counters are public. Keep all other
            // binding fields synthetic so the test isolates the shared scope.
            let sample = |key: &str, seq| {
                let snapshot = &phase[key];
                let rows = snapshot["holders"].as_array().unwrap();
                let row = &rows[index];
                let same_scope = rows.iter().filter(|r| r["scope"] == row["scope"]).count();
                assert_eq!(same_scope, 4);
                Sample {
                    seq,
                    monotonic_us: snapshot["end_ns"].as_u64().unwrap() / 1000,
                    usage_us: row["group_us"].as_u64().unwrap(),
                    exclusive: same_scope == 1 && row["members"] == 1,
                    ..pair().0
                }
            };
            let a = sample("before", 1);
            let b = sample("after", 2);
            assert!(b.usage_us - a.usage_us > 60_000);
            assert_eq!(
                evaluate(a, b, 60_000, 30_000_000),
                Err(Invalid::Unattributed)
            );
        }
    }
}
