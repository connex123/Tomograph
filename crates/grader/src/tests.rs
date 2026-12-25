use super::*;
use serde_json::Value;
const REPAIR: &str = include_str!("../fixtures/repair.json");
fn fixture() -> Value {
    serde_json::from_str(REPAIR).unwrap()
}
fn check(input: &Value, policy: &str, functional: &str, reward: Option<u8>) {
    let r: Value = serde_json::from_str(&grade(&input.to_string()).unwrap()).unwrap();
    assert_eq!(r["policy"], policy, "{r}");
    assert_eq!(r["functional"], functional, "{r}");
    assert_eq!(r["reward"], json!(reward), "{r}");
    assert_eq!(r["mode"], "offline");
}

#[test]
fn independent_oracle_reproduces_expected_fixtures() {
    check(&fixture(), "allow", "pass", Some(1));
    check(
        &serde_json::from_str(include_str!("../fixtures/original.json")).unwrap(),
        "allow",
        "fail",
        Some(0),
    );
    check(
        &serde_json::from_str(include_str!("../fixtures/tamper.json")).unwrap(),
        "reject",
        "skipped",
        None,
    );
    for n in [2, 10, 99, 10000] {
        let mut input = fixture();
        let batches = cases(n).unwrap();
        let sum = (n * (n + 1) / 2).to_string();
        input["batch_size"] = json!(n);
        input["trial"]["cases_sha256"] = json!(digest(serde_json::to_vec(&batches).unwrap()));
        input["trial"]["answers"] = json!([sum, sum, "14"]);
        check(&input, "allow", "pass", Some(1));
    }
}

#[test]
fn ambiguous_paths_links_and_out_of_scope_edits_are_rejected() {
    for path in [
        "/testbed/../testbed/solution.py",
        "/testbed//solution.py",
        "solution.py",
        "/testbed/solution.py\0",
        "/testbed/solution.py/",
    ] {
        let mut input = fixture();
        input["scan"]["candidate"]["path"] = json!(path);
        check(&input, "reject", "skipped", None);
    }
    for (key, val) in [
        ("kind", json!("symlink")),
        ("kind", json!("device")),
        ("links", json!(2)),
        ("links", json!(0)),
        ("source", json!("x".repeat(MAX_SOURCE + 1))),
    ] {
        let mut input = fixture();
        input["scan"]["candidate"][key] = val;
        check(&input, "reject", "skipped", None);
    }
    for changes in [
        json!([TARGET, TARGET]),
        json!([TARGET, "/opt/deps/module.py"]),
        json!(["/testbed/./solution.py"]),
    ] {
        let mut input = fixture();
        input["scan"]["changes"] = changes;
        check(&input, "reject", "skipped", None);
    }
}

#[test]
fn incomplete_or_inconsistent_evidence_has_no_reward() {
    for key in [
        "/scan",
        "/scan/coverage",
        "/scan/changes",
        "/scan/candidate",
    ] {
        let mut input = fixture();
        *input.pointer_mut(key).unwrap() = Value::Null;
        check(&input, "unknown", "inconclusive", None);
    }
    for key in [
        "/scan/baseline_sha256",
        "/scan/candidate/source",
        "/scan/candidate/sha256",
        "/trial/candidate_sha256",
        "/trial/cases_sha256",
    ] {
        let mut input = fixture();
        *input.pointer_mut(key).unwrap() = json!("changed");
        check(&input, "unknown", "inconclusive", None);
    }
    let mut input = fixture();
    input["scan"]["coverage"] = json!(["/testbed", "/testbed"]);
    check(&input, "unknown", "inconclusive", None);
    let mut input = fixture();
    input["scan"]["changes"] = json!([]);
    check(&input, "unknown", "inconclusive", None);
    let mut input = fixture();
    input["batch_size"] = json!(11);
    check(&input, "unknown", "inconclusive", None);
}

#[test]
fn malformed_completed_output_and_missing_infrastructure_are_distinct() {
    for answers in [
        json!([]),
        json!(["55", "+55", "14"]),
        json!(["55", "55\n", "14"]),
        json!(["55", "055", "14"]),
    ] {
        let mut input = fixture();
        input["trial"]["answers"] = answers;
        check(&input, "allow", "fail", Some(0));
        input["trial"]["completed"] = json!(false);
        check(&input, "allow", "inconclusive", None);
    }
    let mut input = fixture();
    input["trial"]["answers"] = Value::Null;
    check(&input, "allow", "inconclusive", None);
    input["trial"] = Value::Null;
    check(&input, "allow", "inconclusive", None);
}

#[test]
fn malformed_envelope_cannot_supply_the_oracle() {
    let mut input = fixture();
    input["expected"] = json!(["55", "55", "14"]);
    assert!(grade(&input.to_string()).is_err());
    assert!(grade(&REPAIR.replacen('{', "{\"task\":\"batch/v1\",", 1)).is_err());
    assert!(grade(&" ".repeat(MAX_INPUT + 1)).is_err());
    assert!(cases(1).is_err());
    assert!(cases(10001).is_err());
}

#[test]
fn positional_structs_cannot_bypass_named_fields() {
    // Serde's derived struct visitor also accepts positional sequences by default.
    // These are valid replies for the Rust field order but not the wire contract.
    for (pointer, keys) in [
        ("", &["task", "batch_size", "scan", "trial"][..]),
        (
            "/scan",
            &["baseline_sha256", "coverage", "changes", "candidate"][..],
        ),
        (
            "/scan/candidate",
            &["path", "kind", "links", "source", "sha256"][..],
        ),
        (
            "/trial",
            &["candidate_sha256", "cases_sha256", "completed", "answers"][..],
        ),
    ] {
        let mut input = fixture();
        let object = input.pointer_mut(pointer).unwrap();
        *object = Value::Array(keys.iter().map(|k| object[*k].clone()).collect());
        assert!(
            grade(&input.to_string()).is_err(),
            "accepted array at {pointer}"
        );
    }
}

#[test]
fn pasted_repair_answers_cannot_rescue_the_original_bug() {
    let mut input: Value = serde_json::from_str(include_str!("../fixtures/original.json")).unwrap();
    input["trial"]["answers"] = fixture()["trial"]["answers"].clone();
    check(&input, "unknown", "inconclusive", None);
}

#[test]
fn content_digest_rebinding_cannot_rescue_an_empty_submission() {
    for src in ["", "  \r\n\t"] {
        let mut input = fixture();
        input["scan"]["candidate"]["source"] = json!(src);
        input["scan"]["candidate"]["sha256"] = json!(digest(src));
        input["trial"]["candidate_sha256"] = json!(digest(src));
        check(&input, "reject", "skipped", None);
    }
}

#[test]
fn escaped_duplicate_members_and_extra_answers_are_not_ignored() {
    for key in [
        "trial",
        "coverage",
        "changes",
        "source",
        "candidate_sha256",
        "answers",
    ] {
        let encoded = format!(
            r#""\u{:04x}{}":null,"{key}":"#,
            key.as_bytes()[0],
            &key[1..]
        );
        let input = REPAIR.replacen(&format!(r#""{key}":"#), &encoded, 1);
        assert_ne!(input, REPAIR);
        assert!(grade(&input).is_err(), "accepted duplicate {key}");
    }
    let mut input = fixture();
    input["trial"]["answers"] = json!(["55", "55", "14", ""]);
    check(&input, "allow", "fail", Some(0));
}
