use tomo_collector::shadow::{Binding, Guard, Invalid, Sample, evaluate};

const ORIGINAL: Binding = Binding {
    worker: 1,
    boot: 2,
    machine: 3,
    generation: 4,
    cgroup: 5,
    pid: 6,
    pid_start_ticks: 7,
    membership_epoch: 8,
};

fn sample(binding: Binding, seq: u64) -> Sample {
    Sample {
        binding,
        exclusive: true,
        seq,
        monotonic_us: 100 * seq,
        usage_us: 80 * seq,
        dropped: 0,
    }
}

fn prime(guard: &mut Guard, epoch: u64, binding: Binding) {
    guard.bind(epoch, binding).unwrap();
    guard.observe(epoch, sample(binding, 1), 50, 100).unwrap();
    assert!(guard.take(epoch, binding, 1, 100).is_none());
    guard.observe(epoch, sample(binding, 2), 50, 100).unwrap();
}

#[test]
fn stale_pair_after_restart_replacement_migration_or_revalidation() {
    // Pairwise arithmetic alone would approve this stale overrun.
    assert!(
        evaluate(sample(ORIGINAL, 1), sample(ORIGINAL, 2), 50, 100)
            .unwrap()
            .would_pause
    );
    for replacement in [
        Binding {
            generation: 5,
            pid_start_ticks: 42,
            ..ORIGINAL
        },
        Binding {
            machine: 10,
            ..ORIGINAL
        },
        Binding {
            worker: 9,
            boot: 21,
            ..ORIGINAL
        },
        Binding {
            membership_epoch: 10,
            ..ORIGINAL
        },
        ORIGINAL,
    ] {
        let mut guard = Guard::new(0);
        prime(&mut guard, 1, ORIGINAL);
        assert_eq!(guard.bind(2, replacement), Err(Invalid::AlreadyBound));
        guard.invalidate(1).unwrap();
        assert_eq!(guard.bind(1, ORIGINAL), Err(Invalid::StaleEpoch));
        prime(&mut guard, 2, replacement);
        assert_eq!(guard.invalidate(1), Err(Invalid::StaleEpoch));
        for seq in [1, 2] {
            assert_eq!(
                guard.observe(1, sample(ORIGINAL, seq), 50, 100),
                Err(Invalid::StaleEpoch)
            );
        }
        assert!(guard.take(1, ORIGINAL, 2, 200).is_none());
        assert!(guard.take(2, replacement, 2, 201).unwrap().would_pause);
        assert!(guard.take(2, replacement, 2, 201).is_none());
    }
}

#[test]
fn faults_retire_the_binding_and_discard_pending_advice() {
    let next = sample(ORIGINAL, 3);
    for (fault, expected) in [
        (sample(ORIGINAL, 2), Invalid::Gap),
        (sample(ORIGINAL, 4), Invalid::Gap),
        (Sample { dropped: 1, ..next }, Invalid::Gap),
        (
            Sample {
                exclusive: false,
                ..next
            },
            Invalid::Unattributed,
        ),
        (
            Sample {
                usage_us: 1,
                ..next
            },
            Invalid::CounterReset,
        ),
        (
            Sample {
                binding: Binding {
                    pid_start_ticks: 99,
                    ..ORIGINAL
                },
                ..next
            },
            Invalid::BindingChanged,
        ),
    ] {
        let mut guard = Guard::new(0);
        prime(&mut guard, 1, ORIGINAL);
        assert_eq!(guard.observe(1, fault, 50, 100), Err(expected));
        assert!(guard.take(1, ORIGINAL, 2, 200).is_none());
        assert_eq!(guard.observe(1, next, 50, 100), Err(Invalid::StaleEpoch));
        prime(&mut guard, 2, ORIGINAL);
    }
}

#[test]
fn only_latest_advice_is_valid_with_current_binding_and_fresh_time() {
    for (current, now) in [
        (
            Binding {
                worker: 9,
                ..ORIGINAL
            },
            300,
        ),
        (ORIGINAL, 299),
        (ORIGINAL, 401),
    ] {
        let mut guard = Guard::new(10);
        prime(&mut guard, 11, ORIGINAL);
        guard.observe(11, sample(ORIGINAL, 3), 50, 100).unwrap();
        assert!(guard.take(11, ORIGINAL, 2, 300).is_none());
        assert!(guard.take(11, current, 3, now).is_none());
        assert!(guard.take(11, ORIGINAL, 3, 300).is_none());
    }
}

#[test]
fn recovery_and_epoch_exhaustion_fail_closed() {
    let mut guard = Guard::new(u64::MAX - 1);
    assert_eq!(guard.bind(u64::MAX - 1, ORIGINAL), Err(Invalid::StaleEpoch));
    prime(&mut guard, u64::MAX, ORIGINAL);
    guard.invalidate(u64::MAX).unwrap();
    assert!(guard.take(u64::MAX, ORIGINAL, 2, 200).is_none());
    assert_eq!(guard.bind(0, ORIGINAL), Err(Invalid::StaleEpoch));
}

#[test]
fn recorded_wake_rejects_pre_hibernation_samples_even_when_guest_identity_survives() {
    let recording: serde_json::Value = serde_json::from_str(include_str!(
        "../../../docs/runs/siblings/identity/wake.json"
    ))
    .unwrap();
    let steps = &recording["steps"];
    assert_eq!(steps["resumed"]["b"], steps["awake"]["b"]);
    let absent = steps["hibernated"]["host"]["holders"].as_array().unwrap();
    // The operator removes exactly one holder during hibernation. Map the
    // anonymized holder into a synthetic binding. Never treat the alias as a PID.
    let read = |stage: &str, epoch: u64| {
        let step = &steps[stage];
        let rows = step["host"]["holders"].as_array().unwrap();
        let mut unique = rows
            .iter()
            .filter(|row| !absent.iter().any(|other| other["holder"] == row["holder"]));
        let row = unique.next().unwrap();
        assert!(unique.next().is_none());
        let binding = Binding {
            generation: epoch,
            worker: step["b"]["worker"].as_u64().unwrap(),
            machine: step["b"]["machine"].as_u64().unwrap(),
            pid: row["holder"].as_u64().unwrap().try_into().unwrap(),
            membership_epoch: row["task_set"].as_u64().unwrap(),
            ..ORIGINAL
        };
        Sample {
            binding,
            seq: epoch,
            monotonic_us: step["host"]["end_ns"].as_u64().unwrap() / 1000,
            usage_us: row["group_us"].as_u64().unwrap(),
            exclusive: row["members"] == 1,
            dropped: 0,
        }
    };
    let old = read("resumed", 1);
    let current = read("awake", 2);
    assert_ne!(old.binding.pid, current.binding.pid);
    let mut guard = Guard::new(0);
    guard.bind(1, old.binding).unwrap();
    guard.invalidate(1).unwrap();
    guard.bind(2, current.binding).unwrap();
    assert_eq!(guard.observe(1, old, 1, 100), Err(Invalid::StaleEpoch));
    assert_eq!(
        guard.observe(2, current, 1, 100),
        Err(Invalid::Unattributed)
    );
    assert!(
        guard
            .take(2, current.binding, 2, current.monotonic_us)
            .is_none()
    );
}
