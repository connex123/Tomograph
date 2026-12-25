use serde_json::{Value, json};
use tomo_verify::check;

const GOLDEN: &str = include_str!("../fixtures/synthetic.json");

#[test]
fn fixture_matches_independent_sum_and_recorded_answers() {
    check(GOLDEN).unwrap();
}

#[test]
fn reject_single_corruptions() {
    for (pointer, replacement) in [
        ("/source", json!("qualified")),
        ("/n", json!(0)),
        ("/n", json!(10001)),
        ("/point_ready", json!(5)),
        ("/expired_waits", json!(1)),
        ("/machines/1/boot", json!("disk-B")),
        ("/machines/1/ready", json!(null)),
        ("/machines/2/copied_from", json!("disk-parent")),
        ("/machines/3/point", json!("point")),
        ("/machines/4/created", json!(14)),
        ("/observations/0/response/sum", json!(54)),
        ("/observations/1/machine", json!("vm-B")),
        ("/observations/3/response/n", json!(9)),
        ("/observations/3/response/sum", json!(0)),
        ("/observations/4/response/marker", json!("run1-A")),
        ("/observations/5/response/marker", json!("run1-B")),
        ("/observations/6/response/sum", json!(55)),
        ("/observations/7/nonce", json!("01".repeat(32))),
        ("/observations/8/response/digest", json!("00".repeat(32))),
        ("/inventory/source", json!("ledger")),
        ("/inventory/after", json!(["sentinel", "disk-B"])),
        ("/inventory/after", json!([])),
        ("/inventory/cleanup_complete", json!(false)),
    ] {
        let mut t: Value = serde_json::from_str(GOLDEN).unwrap();
        *t.pointer_mut(pointer).unwrap() = replacement;
        assert!(
            check(&t.to_string()).is_err(),
            "accepted change at {pointer}"
        );
    }
}

#[test]
fn rejects_missing_cold_boot_or_missing_nullable_fields() {
    for field in ["sum", "digest"] {
        let mut t: Value = serde_json::from_str(GOLDEN).unwrap();
        t["observations"][3]["response"]
            .as_object_mut()
            .unwrap()
            .remove(field);
        assert!(check(&t.to_string()).is_err());
    }
    let mut t: Value = serde_json::from_str(GOLDEN).unwrap();
    t["observations"].as_array_mut().unwrap().remove(3);
    assert!(check(&t.to_string()).is_err());
}

#[test]
fn reset_child_is_reported_as_volatile_failure() {
    let mut t: Value = serde_json::from_str(GOLDEN).unwrap();
    t["observations"][2]["response"] = t["observations"][3]["response"].clone();
    let error = check(&t.to_string()).unwrap_err();
    assert!(
        error.contains("B observation 12: lost volatile continuity"),
        "{error}"
    );
}

fn recorded_reset() -> Value {
    // This generated test input exercises the recorded wire shape only.
    let mut t: Value = serde_json::from_str(GOLDEN).unwrap();
    t["source"] = json!("recorded");
    t["observations"][6]["response"] = json!({
        "status":"empty", "n":10, "marker":"run1-A", "sum":null, "digest":null
    });
    t
}

#[test]
fn reset_is_exactly_one_empty_final_a_in_a_recorded_transcript() {
    use tomo_verify::check_reset;
    let reset = recorded_reset();
    check_reset(&reset.to_string()).unwrap();
    assert!(check(&reset.to_string()).is_err());
    let mut normal: Value = serde_json::from_str(GOLDEN).unwrap();
    normal["source"] = json!("recorded");
    check(&normal.to_string()).unwrap();
    assert!(check_reset(&normal.to_string()).is_err());
    for (path, replacement) in [
        ("/source", json!("synthetic")),
        ("/source", json!({"recorded":null})),
        ("/expired_waits", json!(1)),
        ("/observations/6/response/status", json!("ready")),
        ("/observations/6/response/n", json!(11)),
        ("/observations/6/response/marker", json!("run1")),
        ("/observations/6/response/sum", json!(0)),
        (
            "/observations/6/response/digest",
            reset["expected"][2].clone(),
        ),
        ("/observations/6/nonce", reset["nonces"][0].clone()),
        ("/observations/6/machine", json!("vm-B")),
        (
            "/observations/6/response",
            json!(["empty", 10, "run1-A", null, null]),
        ),
        (
            "/observations/1/response",
            reset["observations"][3]["response"].clone(),
        ),
        (
            "/observations/3/response",
            reset["observations"][1]["response"].clone(),
        ),
        ("/observations/7/response/sum", json!(56)),
        ("/observations/8/response/digest", Value::Null),
        ("/inventory/cleanup_complete", json!(false)),
        ("/machines/3/point", json!("point")),
    ] {
        let mut mutated = reset.clone();
        *mutated.pointer_mut(path).unwrap() = replacement;
        assert!(check_reset(&mutated.to_string()).is_err(), "{path}");
    }
    for field in ["sum", "digest"] {
        let mut t = reset.clone();
        t["observations"][6]["response"]
            .as_object_mut()
            .unwrap()
            .remove(field);
        assert!(check_reset(&t.to_string()).is_err());
    }
}

#[test]
fn every_completion_boundary_is_strict_but_sequence_gaps_are_allowed() {
    let paths = [
        "/machines/0/created",
        "/machines/0/ready",
        "/point_ready",
        "/machines/1/created",
        "/machines/1/ready",
        "/machines/2/created",
        "/machines/2/ready",
        "/machines/3/created",
        "/machines/3/ready",
        "/observations/0/seq",
        "/observations/1/seq",
        "/observations/2/seq",
        "/observations/3/seq",
        "/write_a",
        "/observations/4/seq",
        "/write_b",
        "/machines/4/created",
        "/machines/4/ready",
        "/observations/5/seq",
        "/observations/6/seq",
        "/observations/7/seq",
        "/observations/8/seq",
    ];
    for reset in [true, false] {
        let mut t = if reset {
            recorded_reset()
        } else {
            serde_json::from_str(GOLDEN).unwrap()
        };
        let verify = if reset {
            tomo_verify::check_reset
        } else {
            check
        };
        for (i, path) in paths.iter().enumerate() {
            *t.pointer_mut(path).unwrap() = json!(2 * i + 2);
        }
        verify(&t.to_string()).unwrap();
        for (i, path) in paths.iter().enumerate() {
            for n in [2 * i, (2 * i).saturating_sub(1)] {
                let mut bad = t.clone();
                *bad.pointer_mut(path).unwrap() = json!(n);
                assert!(verify(&bad.to_string()).is_err(), "{path}={n}");
            }
        }
    }
}
