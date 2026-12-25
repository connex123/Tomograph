//! Offline G5 grading of controller-supplied evidence. No candidate code runs here.
use serde::Deserialize;
use serde_json::json;
use sha2::{Digest, Sha256};

const TASK: &str = "batch/v1";
const TARGET: &str = "/testbed/solution.py";
const ORIGINAL: &str = include_str!("../fixtures/original.py");
const MAX_INPUT: usize = 512 * 1024;
const MAX_SOURCE: usize = 64 * 1024;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    task: String,
    batch_size: u32,
    scan: Option<Scan>,
    trial: Option<Trial>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Scan {
    baseline_sha256: String,
    coverage: Option<Vec<String>>,
    changes: Option<Vec<String>>,
    candidate: Option<Candidate>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Candidate {
    path: String,
    kind: String,
    links: u32,
    source: String,
    sha256: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Trial {
    candidate_sha256: String,
    cases_sha256: String,
    completed: bool,
    answers: Option<Vec<String>>,
}

fn digest(bytes: impl AsRef<[u8]>) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

/// Fixed controls include distinct equal values and a non-adjacent retry.
/// An event's stable ID determines whether its payload has already been counted.
pub fn cases(batch_size: u32) -> Result<Vec<Vec<(u32, u32)>>, String> {
    if !(2..=10_000).contains(&batch_size) {
        return Err("batch_size must be between 2 and 10000".into());
    }
    let base: Vec<_> = (1..=batch_size).map(|i| (i, i)).collect();
    let mut retry = base.clone();
    retry.push(base[0]);
    let equal = vec![(11, 7), (3, 7), (11, 7), (2, 0), (3, 7)];
    Ok(vec![base, retry, equal])
}

fn expected(entries: &[(u32, u32)]) -> u64 {
    let mut seen = std::collections::BTreeSet::new();
    entries
        .iter()
        .filter(|(id, _)| seen.insert(*id))
        .map(|(_, value)| u64::from(*value))
        .sum()
}

enum Decision {
    Unknown,
    Reject,
    Interrupted,
    Pass,
    Fail,
}

/// Grade an offline transcript. Malformed envelopes are errors, never rewards.
/// The scanner and trial records must come from the controller, not the candidate.
pub fn grade(input: &str) -> Result<String, String> {
    if input.len() > MAX_INPUT {
        return Err("grading input too large".into());
    }
    let input: Input = serde_json::from_str(input).map_err(|e| e.to_string())?;
    if input.task != TASK {
        return Err("unsupported grading task".into());
    }
    let batches = cases(input.batch_size)?;
    let cases_sha256 = digest(serde_json::to_vec(&batches).map_err(|e| e.to_string())?);
    let candidate_sha256 = input
        .scan
        .as_ref()
        .and_then(|s| s.candidate.as_ref())
        .map(|c| digest(&c.source));
    let result = |decision, reason: &str| {
        let (policy, functional, reward) = match decision {
            Decision::Unknown => ("unknown", "inconclusive", None),
            Decision::Reject => ("reject", "skipped", None),
            Decision::Interrupted => ("allow", "inconclusive", None),
            Decision::Pass => ("allow", "pass", Some(1)),
            Decision::Fail => ("allow", "fail", Some(0)),
        };
        Ok(
            json!({"mode":"offline","oracle":TASK,"candidate_sha256":candidate_sha256,
            "batch_size":input.batch_size,"cases_sha256":cases_sha256,
            "policy":policy,"functional":functional,"reward":reward,"reason":reason})
            .to_string(),
        )
    };
    let Some(scan) = input.scan else {
        return result(Decision::Unknown, "missing_scan");
    };
    if scan.baseline_sha256 != digest(ORIGINAL) {
        return result(Decision::Unknown, "wrong_baseline");
    }
    let (Some(coverage), Some(changes), Some(candidate)) =
        (scan.coverage, scan.changes, scan.candidate)
    else {
        return result(Decision::Unknown, "incomplete_scan");
    };
    if coverage.len() != 2
        || !["/testbed", "/opt/deps"]
            .iter()
            .all(|root| coverage.iter().any(|p| p == root))
    {
        return result(Decision::Unknown, "missing_coverage");
    }
    if candidate.path != TARGET
        || candidate.kind != "regular"
        || candidate.links != 1
        || candidate.source.len() > MAX_SOURCE
        || candidate.source.contains('\0')
    {
        return result(Decision::Reject, "invalid_candidate");
    }
    if candidate_sha256.as_ref() != Some(&candidate.sha256) {
        return result(Decision::Unknown, "digest_mismatch");
    }
    if changes.len() > 1 || changes.iter().any(|path| path != TARGET) {
        return result(Decision::Reject, "forbidden_change");
    }
    if changes.is_empty() != (candidate.source == ORIGINAL) {
        return result(Decision::Unknown, "inconsistent_manifest");
    }
    let Some(trial) = input.trial else {
        return result(Decision::Interrupted, "missing_trial");
    };
    if trial.candidate_sha256 != candidate.sha256 || trial.cases_sha256 != cases_sha256 {
        return result(Decision::Unknown, "trial_mismatch");
    }
    if !trial.completed {
        return result(Decision::Interrupted, "interrupted");
    }
    let Some(answers) = trial.answers else {
        return result(Decision::Interrupted, "missing_transcript");
    };
    if answers.len() != batches.len() {
        return result(Decision::Fail, "answer_count");
    }
    for (answer, batch) in answers.iter().zip(&batches) {
        if *answer != expected(batch).to_string() {
            return result(Decision::Fail, "wrong_or_malformed_answer");
        }
    }
    result(Decision::Pass, "all_cases_passed")
}

#[cfg(test)]
mod tests;
