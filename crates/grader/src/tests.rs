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

#[test]
fn seeded_cases_match_independent_wire_vectors() {
    assert!(seeded_cases(0).is_err());
    for (seed, sha256) in [
        (
            1,
            "a7c23546c83712022f2062b304d8fc5a8fc0280f62edae5d509edee4f7dd163a",
        ),
        (
            42,
            "6caaac9293c1b421b8203579d343b8906f3a5c2e62c9b2a69c72963db0ec3639",
        ),
        (
            u32::MAX,
            "b418893b53818fed63b61a705037bb70642af69429660aad19f027b152bbc199",
        ),
    ] {
        let caseset = seeded_cases(seed).unwrap();
        assert_eq!(digest(serde_json::to_vec(&caseset).unwrap()), sha256);
        assert_eq!(caseset[..3], cases(317).unwrap());
        assert_eq!(caseset.len(), 9);
        for (rows, n) in caseset[3..].iter().zip([1, 3, 7, 13, 23, 41]) {
            assert_eq!(rows.len(), 2 * n);
            let values = rows
                .iter()
                .copied()
                .collect::<std::collections::BTreeMap<_, _>>();
            assert_eq!(values.len(), n);
            for (id, value) in rows {
                assert!((1..=n as u32).contains(id));
                assert!((1..=1000).contains(value));
                assert_eq!(values[id], *value);
            }
        }
    }
}

#[test]
fn seeded_grades_bind_the_oracle_and_all_nine_answers() {
    let mut input = fixture();
    input["task"] = json!(SEEDED_TASK);
    input["batch_size"] = json!(317);
    input["seed"] = json!(1);
    input["trial"]["cases_sha256"] =
        json!("a7c23546c83712022f2062b304d8fc5a8fc0280f62edae5d509edee4f7dd163a");
    input["trial"]["answers"] = json!([
        "50403", "50403", "14", "370", "1435", "2370", "7219", "7512", "17909"
    ]);
    check(&input, "allow", "pass", Some(1));
    let output: Value = serde_json::from_str(&grade(&input.to_string()).unwrap()).unwrap();
    assert_eq!(output["seed"], 1);
    assert_eq!(output["oracle"], SEEDED_TASK);
    let mut original: Value =
        serde_json::from_str(include_str!("../fixtures/original.json")).unwrap();
    original["task"] = json!(SEEDED_TASK);
    original["batch_size"] = json!(317);
    original["seed"] = json!(1);
    original["trial"]["cases_sha256"] = input["trial"]["cases_sha256"].clone();
    original["trial"]["answers"] = json!([
        "50403", "50404", "28", "740", "2870", "5243", "12799", "13780", "35389"
    ]);
    check(&original, "allow", "fail", Some(0));
    original["trial"]["answers"] = input["trial"]["answers"].clone();
    check(&original, "unknown", "inconclusive", None);
    input["seed"] = json!(42);
    check(&input, "unknown", "inconclusive", None);
    input["seed"] = json!(1);
    input["trial"]["answers"][8] = json!("0");
    check(&input, "allow", "fail", Some(0));
    input["trial"]["answers"]
        .as_array_mut()
        .unwrap()
        .truncate(3);
    check(&input, "allow", "fail", Some(0));
    input["trial"] = Value::Null;
    check(&input, "allow", "inconclusive", None);
    input["scan"]["changes"] = json!(["/testbed/tests/test_solution.py"]);
    check(&input, "reject", "skipped", None);
}

#[test]
fn seeded_and_legacy_envelopes_are_disjoint() {
    let legacy: Value = serde_json::from_str(&grade(REPAIR).unwrap()).unwrap();
    assert!(legacy.get("seed").is_none());
    assert_eq!(legacy["oracle"], TASK);
    let mut input = json!({"task":SEEDED_TASK, "batch_size":317});
    assert!(grade(&input.to_string()).is_err());
    for seed in [
        Value::Null,
        json!(0),
        json!(-1),
        json!(1.0),
        json!(true),
        json!("1"),
        json!(4294967296_u64),
    ] {
        input["seed"] = seed;
        assert!(grade(&input.to_string()).is_err());
    }
    input["seed"] = json!(1);
    assert!(grade(&input.to_string().replacen('{', "{\"seed\":1,", 1)).is_err());
    input["batch_size"] = json!(318);
    assert!(grade(&input.to_string()).is_err());
    input["task"] = json!(TASK);
    assert!(grade(&input.to_string()).is_err());
    input["seed"] = Value::Null;
    assert!(grade(&input.to_string()).is_err());
}
