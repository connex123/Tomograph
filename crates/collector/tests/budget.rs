use tomo_collector::{
    budget::{Breach, BudgetWindow, Limits},
    shadow::{Binding, Invalid, Sample},
};

const EPOCH: u64 = 9;
const A: Binding = Binding {
    worker: 1,
    boot: 2,
    machine: 3,
    generation: 4,
    cgroup: 5,
    pid: 6,
    pid_start_ticks: 7,
    membership_epoch: 8,
};
const B: Binding = Binding {
    machine: 11,
    cgroup: 12,
    pid: 13,
    ..A
};
const LIMITS: Limits = Limits {
    cpu_us: 100,
    started_us: 1000,
    deadline_us: 2000,
    max_interval_us: 100,
};

fn window(binding: Binding) -> BudgetWindow {
    BudgetWindow::new(EPOCH, binding, LIMITS).unwrap()
}

fn sample(binding: Binding, seq: u64, usage_us: u64) -> Sample {
    Sample {
        binding,
        seq,
        monotonic_us: LIMITS.started_us + 100 * (seq - 1),
        usage_us,
        exclusive: true,
        dropped: 0,
    }
}

fn record(w: &mut BudgetWindow, s: Sample) {
    w.observe(EPOCH, s, s.monotonic_us).unwrap();
}

#[test]
fn impossible_limits_and_reserved_epoch_are_rejected() {
    for limits in [
        Limits {
            cpu_us: 0,
            ..LIMITS
        },
        Limits {
            max_interval_us: 0,
            ..LIMITS
        },
        Limits {
            deadline_us: LIMITS.started_us,
            ..LIMITS
        },
        Limits {
            deadline_us: LIMITS.started_us - 1,
            ..LIMITS
        },
    ] {
        assert!(BudgetWindow::new(EPOCH, A, limits).is_err());
    }
    assert!(BudgetWindow::new(0, A, LIMITS).is_err());
}

#[test]
fn only_the_sibling_with_enough_cumulative_usage_crosses() {
    let mut a = window(A);
    let mut b = window(B);
    // Each lifetime has its own baseline. A crosses after three intervals,
    // none of which individually exceeds its budget.
    for (seq, usage_a, usage_b) in [(1, 700, 9900), (2, 740, 9910), (3, 799, 9911)] {
        record(&mut a, sample(A, seq, usage_a));
        record(&mut b, sample(B, seq, usage_b));
        let now = sample(A, seq, usage_a).monotonic_us;
        assert_eq!(a.poll(EPOCH, A, now), Ok(None));
        assert_eq!(b.poll(EPOCH, B, now), Ok(None));
    }
    assert_eq!(a.charged_us(), 99);
    record(&mut a, sample(A, 4, 817));
    assert_eq!(a.charged_us(), 117);
    assert_eq!(
        a.poll(EPOCH, A, 1300),
        Ok(Some(Breach::Cpu { overshoot_us: 17 }))
    );
    assert_eq!(a.poll(EPOCH, A, 1301), Ok(None));
    assert_eq!(a.poll(EPOCH, A, LIMITS.deadline_us), Ok(None));

    record(&mut b, sample(B, 4, 9912));
    assert_eq!(b.charged_us(), 12);
    assert_eq!(b.poll(EPOCH, B, 1300), Ok(None));
}

#[test]
fn exact_charge_at_counter_ceiling_survives_until_last_fresh_microsecond() {
    let mut w = window(A);
    record(&mut w, sample(A, 1, u64::MAX - 100));
    record(&mut w, sample(A, 2, u64::MAX));
    assert_eq!(
        w.poll(EPOCH, A, 1200),
        Ok(Some(Breach::Cpu { overshoot_us: 0 }))
    );
}

#[test]
fn expired_cpu_advice_never_replaces_the_wall_deadline() {
    let mut w = window(A);
    record(&mut w, sample(A, 1, 50));
    record(&mut w, sample(A, 2, 300));
    assert_eq!(w.poll(EPOCH, A, 1201), Ok(None));
    assert_eq!(w.poll(EPOCH, A, 2000), Ok(Some(Breach::Deadline)));
}

#[test]
fn deadline_is_independent_of_sampling_and_wins_a_tie() {
    for with_cpu in [false, true] {
        let mut w = BudgetWindow::new(
            EPOCH,
            A,
            Limits {
                deadline_us: 1100,
                ..LIMITS
            },
        )
        .unwrap();
        if with_cpu {
            record(&mut w, sample(A, 1, 0));
            record(&mut w, sample(A, 2, 100));
        }
        assert_eq!(w.poll(EPOCH, A, 1100), Ok(Some(Breach::Deadline)));
        assert_eq!(w.poll(EPOCH, A, 1101), Ok(None));
    }
}

#[test]
fn stale_inputs_do_not_retire_or_consume_a_live_crossing() {
    let mut w = window(A);
    record(&mut w, sample(A, 1, 0));
    record(&mut w, sample(A, 2, 130));
    // The stale epoch has the wrong identity and a later time as well.
    assert_eq!(
        w.observe(EPOCH - 1, sample(B, 3, 999), 2200),
        Err(Invalid::StaleEpoch)
    );
    assert_eq!(w.poll(EPOCH - 1, B, 2200), Err(Invalid::StaleEpoch));
    assert_eq!(
        w.poll(EPOCH, A, 1101),
        Ok(Some(Breach::Cpu { overshoot_us: 30 }))
    );
}

#[test]
fn replacement_invalidates_cpu_and_deadline_even_if_the_old_binding_returns() {
    for replacement in [
        Binding {
            pid_start_ticks: A.pid_start_ticks + 1,
            ..A
        },
        Binding {
            generation: A.generation + 1,
            ..A
        },
        Binding {
            membership_epoch: A.membership_epoch + 1,
            ..A
        },
        B,
    ] {
        for detect_at_poll in [false, true] {
            let mut w = window(A);
            record(&mut w, sample(A, 1, 100));
            if detect_at_poll {
                record(&mut w, sample(A, 2, 300));
                assert!(w.poll(EPOCH, replacement, 1100).is_err());
            } else {
                assert!(w.observe(EPOCH, sample(replacement, 2, 300), 1100).is_err());
            }
            assert!(w.poll(EPOCH, A, 1101).is_err());
            assert!(w.poll(EPOCH, A, 2000).is_err());
        }
    }
}

#[test]
fn telemetry_faults_cannot_restart_accounting_or_extend_the_deadline() {
    let good = sample(A, 3, 1000);
    for bad in [
        Sample { dropped: 1, ..good },
        Sample {
            exclusive: false,
            ..good
        },
        Sample {
            usage_us: 99,
            ..good
        },
        Sample { seq: 2, ..good },
        Sample { seq: 4, ..good },
        Sample {
            monotonic_us: 1201,
            ..good
        },
    ] {
        let mut w = window(A);
        record(&mut w, sample(A, 1, 100));
        record(&mut w, sample(A, 2, 130));
        assert!(w.observe(EPOCH, bad, bad.monotonic_us).is_err());
        for seq in [4, 5] {
            let retry = sample(A, seq, seq * 1000);
            assert!(w.observe(EPOCH, retry, retry.monotonic_us).is_err());
        }
        assert_eq!(w.charged_us(), 30);
        assert_eq!(w.poll(EPOCH, A, 1999), Ok(None));
        assert_eq!(w.poll(EPOCH, A, 2000), Ok(Some(Breach::Deadline)));
    }
}

#[test]
fn later_readings_cannot_refresh_the_first_crossing() {
    for (now, expected) in [(1200, Some(Breach::Cpu { overshoot_us: 7 })), (1201, None)] {
        let mut w = window(A);
        record(&mut w, sample(A, 1, 200));
        record(&mut w, sample(A, 2, 307));
        record(&mut w, sample(A, 3, 600));
        assert_eq!(w.charged_us(), 107);
        assert_eq!(w.poll(EPOCH, A, now), Ok(expected));
    }
}

#[test]
fn untrustworthy_baseline_never_primes_a_new_interval() {
    for (at, now) in [(999, 1000), (1001, 1000), (1000, 1101)] {
        let mut w = window(A);
        let baseline = Sample {
            monotonic_us: at,
            ..sample(A, 1, 0)
        };
        assert_eq!(w.observe(EPOCH, baseline, now), Err(Invalid::Gap));
        assert_eq!(w.observe(EPOCH, sample(A, 2, 200), 1101), Err(Invalid::Gap));
        assert_eq!(w.charged_us(), 0);
        assert_eq!(w.poll(EPOCH, A, 2000), Ok(Some(Breach::Deadline)));
    }
}

#[test]
fn controller_clock_reversal_permanently_disarms_the_slot() {
    let mut w = window(A);
    record(&mut w, sample(A, 1, 100));
    record(&mut w, sample(A, 2, 240));
    assert_eq!(w.poll(EPOCH, A, 1099), Err(Invalid::Gap));
    assert_eq!(w.poll(EPOCH, A, 1100), Err(Invalid::StaleEpoch));
    assert_eq!(w.poll(EPOCH, A, 2000), Err(Invalid::StaleEpoch));
}

#[test]
fn reset_or_gap_after_crossing_revokes_a_still_fresh_breach() {
    for (bad, fault) in [
        (sample(A, 3, 10), Invalid::CounterReset),
        (sample(A, 2, 310), Invalid::Gap),
        (sample(A, 4, 310), Invalid::Gap),
    ] {
        let mut w = window(A);
        record(&mut w, sample(A, 1, 200));
        record(&mut w, sample(A, 2, 307));
        let bad = Sample {
            monotonic_us: 1150,
            ..bad
        };
        assert_eq!(w.observe(EPOCH, bad, 1150), Err(fault));
        assert_eq!(w.charged_us(), 107);
        assert_eq!(w.poll(EPOCH, A, 1150), Ok(None));
        assert_eq!(w.poll(EPOCH, A, 2000), Ok(Some(Breach::Deadline)));
    }
}
