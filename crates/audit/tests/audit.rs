use serde_json::{Value, json};
use tomo_audit::audit;

const EXAMPLE: &str = include_str!("../fixtures/example.json");
fn input() -> Value {
    serde_json::from_str(EXAMPLE).unwrap()
}
fn report(v: &Value) -> Value {
    serde_json::from_str(&audit(&v.to_string()).unwrap()).unwrap()
}

#[test]
fn machine_before_providers_with_sentinel_and_retained_point() {
    let r = report(&input());
    assert_eq!(r["complete"], true);
    assert_eq!(r["dry_run"], true);
    assert_eq!(r["protected"]["sentinel"], "baseline");
    assert_eq!(r["protected"]["f1"], "Point managed");
    assert_eq!(
        r["plan"],
        json!([
            {"phase":1,"id":"m1","kind":"machine","cascade":[]},
            {"phase":3,"id":"d1","kind":"disk","cascade":[]},
            {"phase":3,"id":"n1","kind":"network","cascade":[]}
        ])
    );
}

#[test]
fn point_cascades_and_frozen_hold_protects_point() {
    let mut v = input();
    v["holds"] = json!([]);
    let r = report(&v);
    assert_eq!(r["plan"][1]["cascade"], json!(["f1"]));
    assert_eq!(r["plan"].as_array().unwrap().len(), 4);
    v["holds"] = json!(["f1"]);
    assert_eq!(report(&v)["protected"]["p1"], "protected frozen disk");
}

#[test]
fn holds_and_running_machines_protect_providers() {
    for (p, x) in [
        ("/holds", json!(["p1", "m1"])),
        ("/current/resources/m1/phase", json!("running")),
    ] {
        let mut v = input();
        *v.pointer_mut(p).unwrap() = x;
        let r = report(&v);
        assert_eq!(r["complete"], true);
        assert_eq!(r["plan"], json!([]));
        assert_eq!(r["protected"]["n1"], "protected consumer");
    }
}

#[test]
fn uncertainty_suppresses_every_action() {
    for (p, x) in [
        ("/complete", json!(false)),
        ("/observed_generation", json!(8)),
        ("/current", Value::Null),
        ("/owners", json!([])),
        ("/intents", json!([])),
        ("/owners/0/run", json!("foreign")),
        ("/owners/0/generation", json!(6)),
        ("/owners/1/token", json!("op-m1")),
        ("/owners/1/spec", json!("f".repeat(64))),
        ("/intents/0/id", json!("sentinel")),
        ("/current/resources/p1/frozen_disks", json!(["old"])),
        ("/current/resources/m1/disks", json!(["f1"])),
        ("/current/resources/m1/networks", json!(["missing"])),
        ("/current/resources/sentinel/phase", json!("stopped")),
        ("/current/resources/d1/state", json!("making")),
        ("/holds", json!(["missing"])),
    ] {
        let mut v = input();
        *v.pointer_mut(p).unwrap() = x;
        let r = report(&v);
        assert_eq!(r["complete"], false, "{p}");
        assert_eq!(r["plan"], json!([]), "{p}");
        assert!(!r["issues"].as_array().unwrap().is_empty());
    }
}

#[test]
fn duplicate_resource_key_is_ambiguous() {
    let bad = EXAMPLE.replace("\"m1\": {", "\"m1\": {\"kind\":\"network\"}, \"m1\": {");
    assert!(audit(&bad).is_err());
}

#[test]
fn reject_unavailable_rules_and_unrecognized_network_fields() {
    for rules in [
        Value::Null,
        json!(false),
        json!("1"),
        json!(-1),
        json!(4294967296_u64),
    ] {
        let mut v = input();
        v["baseline"]["rules"] = rules.clone();
        v["current"]["rules"] = rules;
        assert!(audit(&v.to_string()).is_err());
    }
    let mut v = input();
    v["current"]["resources"]["n1"]["unexpected"] = json!(true);
    assert!(audit(&v.to_string()).is_err());
}

#[test]
fn baseline_dependency_cannot_be_supplied_by_a_later_resource() {
    for (field, id) in [("disks", "d1"), ("networks", "n1")] {
        let mut v = input();
        for snapshot in ["baseline", "current"] {
            v[snapshot]["resources"]["sentinel"][field]
                .as_array_mut()
                .unwrap()
                .push(json!(id));
        }
        let r = report(&v);
        assert_eq!(r["complete"], false);
        assert_eq!(r["plan"], json!([]));
    }
}
