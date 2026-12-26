use serde_json::{Value, json};
use std::{fs, path::PathBuf};
use tomo_controller::{experiment, verify};

struct Temp(PathBuf);
impl Temp {
    fn new(label: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("tomo-run-{}-{label}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        Self(dir)
    }
}
impl Drop for Temp {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

#[test]
fn controls_are_replayable_and_no_directory_is_overwritten() {
    let root = Temp::new("replay");
    let dir = root.0.join("data");
    let result = experiment(&dir, 17).unwrap();
    let summary: Value = serde_json::from_str(&result).unwrap();
    assert_eq!(summary["jobs"][0]["answers"], json!(["153", "154", "28"]));
    assert!(summary["jobs"][1]["answers"].is_null());
    assert_eq!(summary["jobs"][2]["answers"], json!(["153", "153", "14"]));
    let report = fs::read_to_string(dir.join("report.json")).unwrap();
    assert!(experiment(&dir, 18).is_err());
    assert_eq!(fs::read_to_string(dir.join("report.json")).unwrap(), report);
    assert_eq!(verify(&report).unwrap(), result);
    let mut old: Value = serde_json::from_str(&report).unwrap();
    old["profile"] = json!("tomo.local-batch.v1");
    for job in old["jobs"].as_array_mut().unwrap() {
        job.as_object_mut().unwrap().remove("images");
    }
    use sha2::{Digest, Sha256};
    for (side, test) in [("before", "# original test"), ("after", "# replaced test")] {
        old["jobs"][1]["diff"]["changes"][0][side]["sha256"] =
            json!(format!("{:x}", Sha256::digest(test)));
    }
    let old_summary: Value = serde_json::from_str(&verify(&old.to_string()).unwrap()).unwrap();
    assert_eq!(old_summary["jobs"], summary["jobs"]);
    assert_eq!(old_summary["profile"], old["profile"]);
    for field in ["uid", "gid", "mode"] {
        let mut t: Value = serde_json::from_str(&report).unwrap();
        let change = &mut t["jobs"][2]["diff"]["changes"][0];
        for side in ["before", "after"] {
            change[side].as_object_mut().unwrap().remove(field);
        }
        assert!(verify(&t.to_string()).is_err(), "missing {field}");
    }
    for (path, value) in [
        ("/jobs/1/record/scan/candidate/links", json!(2)),
        ("/jobs/2/images/baseline_sha256", json!("0".repeat(64))),
        ("/jobs/0/images/candidate_sha256", json!("bad")),
        ("/jobs/0/diff/coverage", json!("all RAM and storage")),
        ("/jobs/1/diff/excluded", json!([])),
        ("/jobs/2/diff/changes/0/after/link_target", json!([47])),
        ("/outbox/1/generation", json!(2)),
        ("/outbox/6/request", json!("tamper")),
        ("/jobs/0/record/trial/answers/1", json!("153")),
        ("/jobs/1/record/trial", json!({})),
        ("/jobs/2/verdict/reward", json!(0)),
        ("/jobs/2/diff/changes/0/after/sha256", json!("bad")),
        ("/jobs/2/record/scan/candidate/source", json!("different")),
        ("/reservations_mib_and_queue/3/0", json!(256)),
        ("/capacity_source", json!("live")),
    ] {
        let mut t: Value = serde_json::from_str(&report).unwrap();
        if path == "/jobs/1/record/trial" {
            t["jobs"][1]["record"]["trial"] = value;
        } else {
            *t.pointer_mut(path).expect(path) = value;
        }
        assert!(verify(&t.to_string()).is_err(), "{path}");
    }
}

#[test]
fn reject_out_of_range_before_creating_any_artifacts() {
    let root = Temp::new("limits");
    for n in [0, 1, 1001, u32::MAX] {
        let dir = root.0.join("never");
        assert!(experiment(&dir, n).is_err());
        assert!(!dir.exists());
    }
}
