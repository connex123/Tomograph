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
