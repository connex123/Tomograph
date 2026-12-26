//! Run only the two reviewed sources on the fixed 317-entry case set.
//! The controller binds a private handoff to this run. Never forward that
//! identifier, a verdict, or expected answers into either guest.
use super::{Lab, Result, exec};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{io::Read, time::Duration};
use tokio::time::timeout;
use virtax::Exec;

const ORIGINAL: &str = include_str!("../../../../../crates/grader/fixtures/original.py");
const REPAIR: &str = include_str!("../../../../../crates/grader/fixtures/repair.py");
const GUEST: &str = include_str!("grade_guest.py");
pub(super) const CASES: &str = "9856a6497286713313c534a18928f1c97dfbb19ef899900c6f105ad5c9df1ae8";
const LIMIT: usize = 32768;
const INVALID: &str = "invalid grading handoff";

type Cases = [Vec<[u32; 2]>; 3];

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Candidate {
    source: String,
    source_sha256: String,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Input {
    left: Candidate,
    right: Candidate,
    cases: Cases,
    handoff_sha256: String,
}

fn sha(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn load(reader: impl Read) -> Result<Input> {
    let mut raw = Vec::new();
    reader
        .take((LIMIT + 1) as u64)
        .read_to_end(&mut raw)
        .map_err(|_| INVALID)?;
    if raw.len() > LIMIT {
        return Err(INVALID.into());
    }
    // Decode typed fields from original bytes to reject duplicates and
    // compare JSON shapes to rule out serde's positional struct encoding.
    let data: Input = serde_json::from_slice(&raw).map_err(|_| INVALID)?;
    if serde_json::from_slice::<Value>(&raw).map_err(|_| INVALID)? != json!(data)
        || data.handoff_sha256.len() != 64
        || !data
            .handoff_sha256
            .bytes()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
        || sha(&serde_json::to_vec(&data.cases).map_err(|_| INVALID)?) != CASES
    {
        return Err(INVALID.into());
    }
    for (candidate, source) in [(&data.left, ORIGINAL), (&data.right, REPAIR)] {
        if candidate.source != source || candidate.source_sha256 != sha(source.as_bytes()) {
            return Err(INVALID.into());
        }
    }
    Ok(data)
}

fn payload(candidate: &Candidate, cases: &Cases) -> Result<Vec<u8>> {
    serde_json::to_vec(
        &json!({"source":candidate.source,"source_sha256":candidate.source_sha256,"cases":cases}),
    )
    .map_err(|_| INVALID.into())
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Trial {
    candidate_sha256: String,
    cases_sha256: String,
    answers: [String; 3],
    uid: u32,
}

fn checked(raw: &[u8], input: &Input, side: &str) -> Result<Value> {
    let bad = "invalid grading response";
    let trial: Trial = serde_json::from_slice(raw).map_err(|_| bad)?;
    let candidate = match side {
        "left" => &input.left,
        "right" => &input.right,
        _ => return Err(bad.into()),
    };
    // Preserve the measurements even when they disagree with the oracle.
    // Only the external grader decides whether these answers are correct.
    if raw.first() != Some(&b'{')
        || trial.uid != 65534
        || trial
            .answers
            .iter()
            .any(|v| !v.parse::<u64>().is_ok_and(|n| n.to_string() == *v))
        || trial.cases_sha256 != CASES
        || trial.candidate_sha256 != candidate.source_sha256
    {
        return Err(bad.into());
    }
    let mut details = json!(trial);
    details["side"] = json!(side);
    details["handoff_sha256"] = json!(input.handoff_sha256);
    Ok(details)
}

async fn exercise(lab: &mut Lab, input: &Input, cut: Option<&str>) -> Result<Vec<Value>> {
    let mut trials = Vec::new();
    for (side, candidate) in [("left", &input.left), ("right", &input.right)] {
        let id = lab.grade_machine(side).await?;
        let cmd = Exec::new(["/usr/local/bin/python3", "-I", "-S", "-B", "-c", GUEST]);
        let raw = exec(&lab.client, &id, cmd, payload(candidate, &input.cases)?).await?;
        let details = checked(&raw, input, side)?;
        // Model loss of a validated guest response before it reaches SQLite.
        if side == "right" && cut == Some("before-record") {
            return super::unsealed::kill();
        }
        lab.record("observed", "grade_trial", details.clone())?;
        trials.push(details);
    }
    if cut == Some("after-record") {
        return super::unsealed::kill();
    }
    Ok(trials)
}

pub async fn run(cut: Option<&str>) -> Result<Value> {
    if let Some(boundary) = cut
        && (!cfg!(feature = "fault-drills")
            || !matches!(boundary, "before-record" | "after-record" | "cleanup"))
    {
        return Err("unsupported grading interruption or missing fault-drills feature".into());
    }
    if !cfg!(feature = "virtax-021") {
        return Err("grading requires Virtax 0.1.21".into());
    }
    let input = load(std::io::stdin().lock())?;
    let mut lab = timeout(Duration::from_secs(30), Lab::connect())
        .await
        .map_err(|_| "grading connection deadline")??;
    let result = timeout(Duration::from_secs(420), exercise(&mut lab, &input, cut)).await;
    if cut == Some("cleanup") && matches!(result, Ok(Ok(_))) {
        timeout(Duration::from_secs(240), lab.interrupt_grade_cleanup())
            .await
            .map_err(|_| "interruption deadline")??;
        return Err("missed grading interruption".into());
    }
    timeout(Duration::from_secs(240), lab.cleanup())
        .await
        .map_err(|_| "grading cleanup deadline, reconcile private journal")??;
    let trials = result.map_err(|_| "grading deadline")??;
    Ok(json!({"schema":"tomo.grade.v1","trials":trials,"inventory_empty":true}))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Recovery {
    token: String,
    handoff_sha256: String,
}

pub async fn recover() -> Result<Value> {
    if !cfg!(feature = "virtax-021") {
        return Err("grading requires Virtax 0.1.21".into());
    }
    let mut raw = Vec::new();
    std::io::stdin()
        .lock()
        .take(513)
        .read_to_end(&mut raw)
        .map_err(|_| INVALID)?;
    if raw.len() > 512 || raw.first() != Some(&b'{') {
        return Err(INVALID.into());
    }
    let expected: Recovery = serde_json::from_slice(&raw).map_err(|_| INVALID)?;
    let receipts = super::receipts::Receipts::open(32768)?;
    let state =
        super::grade_recovery::parse(&receipts.text, &expected.token, &expected.handoff_sha256)?;
    let mut lab = timeout(Duration::from_secs(90), Lab::resume_grade(&state, receipts))
        .await
        .map_err(|_| "grading reconciliation deadline")??;
    timeout(Duration::from_secs(240), lab.cleanup())
        .await
        .map_err(|_| "grading disposal deadline")??;
    Ok(json!({"schema":"tomo.grade-cleanup.v1", "cut":state.cut, "inventory_empty":true}))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn sample() -> Value {
        let base = (1..=317).map(|i| [i, i]).collect::<Vec<_>>();
        let mut retry = base.clone();
        retry.push([1, 1]);
        let candidate = |src: &str| json!({"source":src,"source_sha256":sha(src.as_bytes())});
        json!({"left":candidate(ORIGINAL),"right":candidate(REPAIR),"handoff_sha256":"e".repeat(64),
            "cases":[base,retry,[[11,7],[3,7],[11,7],[2,0],[3,7]]]})
    }

    #[test]
    fn only_exact_input_and_pinned_cases_are_admitted() {
        let original = sample();
        let parse = |v: &Value| load(v.to_string().as_bytes());
        let data = parse(&original).unwrap();
        for c in [&data.left, &data.right] {
            let guest: Value = serde_json::from_slice(&payload(c, &data.cases).unwrap()).unwrap();
            assert_eq!(
                guest,
                json!({"source":c.source,"source_sha256":c.source_sha256,"cases":data.cases})
            );
        }
        for (path, v) in [
            ("/left", original["right"].clone()),
            (
                "/left",
                json!([ORIGINAL, original["left"]["source_sha256"]]),
            ),
            ("/right/source", json!("print(1)")),
            ("/left/source_sha256", json!("0".repeat(64))),
            ("/handoff_sha256", json!("A".repeat(64))),
            ("/handoff_sha256", json!("a".repeat(63))),
            ("/cases/0/0/0", json!(2)),
            ("/cases/1/0/1", json!(1.0)),
        ] {
            let mut changed = original.clone();
            *changed.pointer_mut(path).unwrap() = v;
            assert!(parse(&changed).is_err());
        }
        let raw = original.to_string();
        for bad in [
            raw.replacen('{', "{\"left\":{},", 1),
            raw.replace("\"source\":", "\"source\":\"other\",\"source\":"),
            raw.replacen('{', "{\"extra\":null,", 1),
            format!("{raw}{}", " ".repeat(LIMIT)),
        ] {
            assert!(load(bad.as_bytes()).is_err());
        }
    }

    #[test]
    fn validates_guest_evidence_before_adding_private_binding() {
        let data = load(sample().to_string().as_bytes()).unwrap();
        for (side, c, answers) in [
            ("left", &data.left, ["50403", "50404", "28"]),
            ("right", &data.right, ["50403", "50403", "14"]),
        ] {
            let row = json!({"answers":answers,"uid":65534,"cases_sha256":CASES,"candidate_sha256":c.source_sha256});
            let check = |v: &Value| checked(v.to_string().as_bytes(), &data, side);
            let mut wrong = row.clone();
            wrong["answers"][0] = json!("0");
            assert_eq!(check(&wrong).unwrap()["answers"][0], "0");
            let details = check(&row).unwrap();
            assert_eq!(details["side"], side);
            assert_eq!(details["handoff_sha256"], data.handoff_sha256);
            for (field, value) in [
                ("uid", json!(0)),
                ("cases_sha256", json!("bad")),
                ("candidate_sha256", json!("bad")),
                ("answers", json!([50403, 50404, 28])),
                ("answers", json!(["50403", "50404", "00"])),
                ("side", json!(side)),
                ("handoff_sha256", json!(data.handoff_sha256)),
            ] {
                let mut bad = row.clone();
                bad[field] = value;
                assert!(check(&bad).is_err());
            }
        }
    }
}
