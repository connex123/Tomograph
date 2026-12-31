//! Run only the two reviewed sources on pinned controls or their seeded extension.
//! The controller binds a private handoff to this run. Never forward that
//! identifier, a verdict, or expected answers into either guest.
use super::{Lab, Result, exec};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{io::Read, time::Duration};
use tokio::{
    io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt},
    net::UnixStream,
    time::timeout,
};
use virtax::Exec;

pub(super) const ORIGINAL: &str = include_str!("../../../../../crates/grader/fixtures/original.py");
pub(super) const REPAIR: &str = include_str!("../../../../../crates/grader/fixtures/repair.py");
const GUEST: &str = include_str!("grade_guest.py");
pub(super) const CASES: &str = "9856a6497286713313c534a18928f1c97dfbb19ef899900c6f105ad5c9df1ae8";
const LIMIT: usize = 32768;
const INVALID: &str = "invalid grading handoff";

#[derive(Clone, Copy, PartialEq)]
pub(super) enum Profile {
    Fixed,
    Seeded,
    Template,
    PreparedTemplate,
}

type Cases = Vec<Vec<(u32, u32)>>;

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
    #[serde(skip_serializing_if = "Option::is_none")]
    seed: Option<std::num::NonZeroU32>,
    handoff_sha256: String,
}

fn sha(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn cases_digest(input: &Input) -> Result<String> {
    Ok(sha(&serde_json::to_vec(&input.cases).map_err(|_| INVALID)?))
}

fn load(reader: impl Read, profile: Profile) -> Result<Input> {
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
    {
        return Err(INVALID.into());
    }
    match (profile, data.seed) {
        (Profile::Fixed, None) if cases_digest(&data)? == CASES => {}
        (Profile::Seeded | Profile::Template | Profile::PreparedTemplate, Some(seed))
            if data.cases == tomo_grader::seeded_cases(seed.get())? => {}
        _ => return Err(INVALID.into()),
    }
    for (candidate, source) in [(&data.left, ORIGINAL), (&data.right, REPAIR)] {
        if candidate.source != source || candidate.source_sha256 != sha(source.as_bytes()) {
            return Err(INVALID.into());
        }
    }
    Ok(data)
}

fn payload(candidate: &Candidate, input: &Input, isolation: bool) -> Result<Vec<u8>> {
    let mut request = json!({"source":candidate.source,"source_sha256":candidate.source_sha256,"cases":input.cases});
    if let Some(seed) = input.seed {
        request["seed"] = json!(seed);
        request["cases_sha256"] = json!(cases_digest(input)?);
    }
    if isolation {
        request["isolation"] = json!(true);
    }
    serde_json::to_vec(&request).map_err(|_| INVALID.into())
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Trial {
    candidate_sha256: String,
    cases_sha256: String,
    answers: Vec<String>,
    uid: u32,
    #[serde(skip_serializing_if = "Option::is_none")]
    isolation: Option<bool>,
}

fn checked(raw: &[u8], input: &Input, side: &str, isolation: bool) -> Result<Value> {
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
        || trial.isolation != isolation.then_some(true)
        || serde_json::from_slice::<Value>(raw).map_err(|_| bad)? != json!(trial)
        || trial.uid != 65534
        || trial
            .answers
            .iter()
            .any(|v| !v.parse::<u64>().is_ok_and(|n| n.to_string() == *v))
        || trial.answers.len() != input.cases.len()
        || trial.cases_sha256 != cases_digest(input)?
        || trial.candidate_sha256 != candidate.source_sha256
    {
        return Err(bad.into());
    }
    let mut details = json!(trial);
    if let Some(seed) = input.seed {
        details["seed"] = json!(seed);
    }
    details["side"] = json!(side);
    details["handoff_sha256"] = json!(input.handoff_sha256);
    Ok(details)
}

// The operator owns the socket in the private job directory. Its reply
// releases the first disk copy only after the external policy is installed.
async fn isolation_gate(mut socket: impl AsyncRead + AsyncWrite + Unpin) -> Result<()> {
    socket
        .write_all(b"ready\n")
        .await
        .map_err(|_| "gate write failed")?;
    socket
        .shutdown()
        .await
        .map_err(|_| "gate shutdown failed")?;
    let mut reply = Vec::new();
    // One extra byte rejects trailing data. A precise reply still needs EOF.
    socket
        .take(10)
        .read_to_end(&mut reply)
        .await
        .map_err(|_| "gate read failed")?;
    if reply != b"isolated\n" {
        return Err("grading isolation refused".into());
    }
    Ok(())
}

async fn exercise(
    lab: &mut Lab,
    input: &Input,
    cut: Option<&str>,
    profile: Profile,
) -> Result<Vec<Value>> {
    let template = matches!(profile, Profile::Template | Profile::PreparedTemplate);
    let mut trials = Vec::new();
    if template {
        lab.grade_template().await?;
        if profile == Profile::PreparedTemplate {
            timeout(Duration::from_secs(45), async {
                let gate = UnixStream::connect("gate.sock")
                    .await
                    .map_err(|_| "grading gate unavailable")?;
                isolation_gate(gate).await
            })
            .await
            .map_err(|_| "grading isolation deadline")??;
        }
    }
    // Reverse the second pair to separate candidate identity from position.
    let order = [
        ("left", &input.left),
        ("right", &input.right),
        ("right", &input.right),
        ("left", &input.left),
    ];
    for (index, (side, candidate)) in order
        .into_iter()
        .take(if template { 4 } else { 2 })
        .enumerate()
    {
        if index == 2 {
            lab.retire_grade_pair().await?;
            if cut == Some("between-pairs") {
                lab.record("observed", "grade_cancelled", json!({"completed_pairs":1}))?;
                return Ok(trials);
            }
        }
        let round = 1 + index / 2;
        let id = if template {
            lab.grade_copy(&format!("grade{side}{round}")).await?
        } else {
            lab.grade_machine(side).await?
        };
        let cmd = Exec::new(["/usr/local/bin/python3", "-I", "-S", "-B", "-c", GUEST]);
        let raw = exec(&lab.client, &id, cmd, payload(candidate, input, template)?).await?;
        let mut details = checked(&raw, input, side, template)?;
        if template {
            details["round"] = json!(round);
        }
        // Model loss of a validated guest response before it reaches SQLite.
        if (side == "right" && cut == Some("before-record"))
            || matches!(
                (index, cut),
                (1, Some("first-before")) | (3, Some("second-before"))
            )
        {
            return super::unsealed::kill();
        }
        lab.record("observed", "grade_trial", details.clone())?;
        if matches!(
            (index, cut),
            (1, Some("first-after")) | (3, Some("second-after"))
        ) {
            return super::unsealed::kill();
        }
        trials.push(details);
    }
    if cut == Some("after-record") {
        return super::unsealed::kill();
    }
    Ok(trials)
}

pub async fn run(profile: Profile, cut: Option<&str>) -> Result<Value> {
    let cancelling = profile == Profile::Template && cut == Some("between-pairs");
    let drill = matches!(
        (profile, cut),
        (
            Profile::Fixed,
            Some("before-record" | "after-record" | "cleanup")
        ) | (Profile::Seeded, Some("after-record"))
            | (
                Profile::Template,
                Some("first-before" | "first-after" | "second-before" | "second-after")
            )
    );
    if cut.is_some() && !cancelling && !(cfg!(feature = "fault-drills") && drill) {
        return Err("unsupported grading interruption or missing fault-drills feature".into());
    }
    if !cfg!(feature = "virtax-021") {
        return Err("grading requires Virtax 0.1.21".into());
    }
    let input = load(std::io::stdin().lock(), profile)?;
    let schema = match profile {
        Profile::Fixed => "tomo.grade.v1",
        Profile::Seeded => "tomo.grade.v2",
        Profile::Template | Profile::PreparedTemplate => "tomo.grade-template.v2",
    };
    let mut lab = timeout(Duration::from_secs(30), Lab::connect())
        .await
        .map_err(|_| "grading connection deadline")??;
    let result = timeout(
        Duration::from_secs(420),
        exercise(&mut lab, &input, cut, profile),
    )
    .await;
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
    if cancelling {
        if trials.len() != 2 {
            return Err("missed template cancellation".into());
        }
        return Ok(
            json!({"schema":"tomo.grade-cancelled.v1","completed_pairs":1,"inventory_empty":true}),
        );
    }
    Ok(json!({"schema":schema,"trials":trials,"inventory_empty":true}))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Recovery {
    token: String,
    handoff_sha256: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SeededRecovery {
    token: String,
    handoff_sha256: String,
    seed: std::num::NonZeroU32,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct TemplateRecovery {
    token: String,
    handoff_sha256: String,
    seed: std::num::NonZeroU32,
    cut: usize,
}

pub(super) enum CleanupDrill {
    Kill(usize),
    Disconnect,
}

pub async fn recover_template(resume: bool, drill: Option<CleanupDrill>) -> Result<Value> {
    if drill.is_some() && (resume || !cfg!(feature = "fault-drills")) {
        return Err(INVALID.into());
    }
    let expected: TemplateRecovery = recovery_request()?;
    let receipts = super::receipts::Receipts::open(32768)?;
    let cut = expected.cut;
    let (raw, token, handoff, seed) = (
        &receipts.text,
        &expected.token,
        &expected.handoff_sha256,
        expected.seed.get(),
    );
    let state = if resume {
        super::template_recovery::parse_cleanup(raw, token, handoff, seed, cut)?
    } else {
        super::template_recovery::parse(raw, token, handoff, seed)?
    };
    if state.cut != cut {
        return Err(INVALID.into());
    }
    let delta = receipts.text.lines().count() - cut;
    let mut lab = timeout(Duration::from_secs(90), async {
        if resume {
            Lab::resume_template_cleanup(&state, receipts, delta).await
        } else {
            Lab::resume_template(&state, receipts).await
        }
    })
    .await
    .map_err(|_| "template inspection deadline")??;
    if !resume {
        lab.record("observed", "grade_aborted", json!({"cut":cut}))?;
    }
    if let Some(CleanupDrill::Disconnect) = drill {
        timeout(Duration::from_secs(240), lab.disconnect_template_removal())
            .await
            .map_err(|_| "template disconnect deadline")??;
        return Ok(
            json!({"schema":"tomo.removal-unresolved.v1","cut":cut,"response_data_dropped":true}),
        );
    }
    if let Some(CleanupDrill::Kill(at)) = drill {
        timeout(Duration::from_secs(240), lab.interrupt_template_cleanup(at))
            .await
            .map_err(|_| "template interruption deadline")??;
        return Err("missed template interruption".into());
    }
    timeout(Duration::from_secs(240), async {
        if matches!(delta, 2 | 3 | 6 | 7) {
            lab.finish_stopped_cleanup().await
        } else {
            lab.cleanup().await
        }
    })
    .await
    .map_err(|_| "template disposal deadline")??;
    Ok(json!({"schema":"tomo.template-cleanup.v1","cut":state.cut,"inventory_empty":true}))
}

fn recovery_request<T: serde::de::DeserializeOwned>() -> Result<T> {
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
    serde_json::from_slice(&raw).map_err(|_| INVALID.into())
}

#[derive(PartialEq)]
pub enum RecoveryMode {
    Fixed,
    Seeded,
    DisconnectSeeded,
    ResumeSeeded,
}

pub async fn recover(mode: RecoveryMode) -> Result<Value> {
    if mode == RecoveryMode::DisconnectSeeded && !cfg!(feature = "fault-drills") {
        return Err("seeded disconnect requires fault-drills".into());
    }
    let (token, handoff, seed) = if mode != RecoveryMode::Fixed {
        let expected: SeededRecovery = recovery_request()?;
        (
            expected.token,
            expected.handoff_sha256,
            Some(expected.seed.get()),
        )
    } else {
        let expected: Recovery = recovery_request()?;
        (expected.token, expected.handoff_sha256, None)
    };
    let mut receipts = super::receipts::Receipts::open(32768)?;
    let resume = mode == RecoveryMode::ResumeSeeded;
    let state = if resume {
        super::grade_recovery::parse_seeded_cleanup(
            &receipts.text,
            &token,
            &handoff,
            seed.ok_or(INVALID)?,
        )?
    } else {
        super::grade_recovery::parse(&receipts.text, &token, &handoff, seed)?
    };
    // A killed writer may have appended its last whole line without syncing.
    // Both seeded paths must sync the original descriptor before taking a fence.
    if seed.is_some() {
        receipts.sync_verified_prefix()?;
    }
    let mut lab = timeout(Duration::from_secs(90), async {
        if resume {
            Lab::resume_seeded_cleanup(&state, receipts).await
        } else {
            Lab::resume_grade(&state, receipts).await
        }
    })
    .await
    .map_err(|_| "grading reconciliation deadline")??;
    if seed.is_some() {
        lab.bind_seeded_graders(&state)?;
    }
    if mode == RecoveryMode::DisconnectSeeded {
        timeout(Duration::from_secs(240), lab.disconnect_seeded_removal())
            .await
            .map_err(|_| "seeded disconnect deadline")??;
        return super::unsealed::kill();
    }
    timeout(Duration::from_secs(240), lab.cleanup())
        .await
        .map_err(|_| "grading disposal deadline")??;
    Ok(json!({"schema":"tomo.grade-cleanup.v1", "cut":state.cut, "inventory_empty":true}))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn isolation_gate_requires_exact_reply_and_eof() {
        for response in [
            b"isolated\n".as_slice(),
            b"",
            b"isolated",
            b"wrong\n",
            b"isolated\nx",
        ] {
            let (client, mut server) = tokio::io::duplex(128);
            let gate = tokio::spawn(isolation_gate(client));
            let mut request = Vec::new();
            server.read_to_end(&mut request).await.unwrap();
            assert_eq!(request, b"ready\n");
            server.write_all(response).await.unwrap();
            server.shutdown().await.unwrap();
            assert_eq!(gate.await.unwrap().is_ok(), response == b"isolated\n");
        }
        let (client, mut server) = tokio::io::duplex(128);
        server.write_all(b"isolated\n").await.unwrap();
        assert!(
            timeout(Duration::from_millis(50), isolation_gate(client))
                .await
                .is_err()
        );
    }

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
        let parse = |v: &Value| load(v.to_string().as_bytes(), Profile::Fixed);
        let data = parse(&original).unwrap();
        for c in [&data.left, &data.right] {
            let guest: Value = serde_json::from_slice(&payload(c, &data, false).unwrap()).unwrap();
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
            assert!(load(bad.as_bytes(), Profile::Fixed).is_err());
        }
    }

    #[test]
    fn seeded_input_and_response_are_bound_to_profile() {
        let mut doc = sample();
        let parse = |v: &Value| load(v.to_string().as_bytes(), Profile::Seeded);
        assert!(parse(&doc).is_err());
        doc["seed"] = json!(null);
        assert!(load(doc.to_string().as_bytes(), Profile::Fixed).is_err());
        doc["seed"] = json!(42);
        assert!(parse(&doc).is_err());
        doc["cases"] = json!(tomo_grader::seeded_cases(42).unwrap());
        assert!(load(doc.to_string().as_bytes(), Profile::Fixed).is_err());
        let input = parse(&doc).unwrap();
        for seed in [
            json!(0),
            json!(true),
            json!(42.0),
            json!(43),
            json!(4294967296u64),
        ] {
            let mut bad = doc.clone();
            bad["seed"] = seed;
            assert!(parse(&bad).is_err());
        }
        for path in ["/cases/0/0/1", "/cases/8/0/1", "/left/source"] {
            let mut bad = doc.clone();
            *bad.pointer_mut(path).unwrap() = json!(0);
            assert!(parse(&bad).is_err());
        }
        let request = payload(&input.right, &input, false).unwrap();
        assert!(request.len() <= 16384);
        let guest: Value = serde_json::from_slice(&request).unwrap();
        let digest = cases_digest(&input).unwrap();
        assert_eq!(
            digest,
            "6caaac9293c1b421b8203579d343b8906f3a5c2e62c9b2a69c72963db0ec3639"
        );
        assert_eq!(
            guest,
            json!({"source":REPAIR,"source_sha256":input.right.source_sha256,
                                  "seed":42,"cases":input.cases,"cases_sha256":digest})
        );
        let mut row = json!({"candidate_sha256":input.right.source_sha256,"uid":65534,
                             "cases_sha256":digest,"answers":vec!["123";9]});
        let check = |row: &Value| checked(row.to_string().as_bytes(), &input, "right", false);
        assert_eq!(check(&row).unwrap()["seed"], 42);
        let template = |v: &Value| checked(v.to_string().as_bytes(), &input, "right", true);
        assert!(template(&row).is_err());
        let mut isolated = row.clone();
        isolated["isolation"] = json!(true);
        assert!(template(&isolated).is_ok());
        assert!(check(&isolated).is_err());
        for invalid in [json!(false), json!(null), json!(1)] {
            isolated["isolation"] = invalid;
            assert!(template(&isolated).is_err());
            assert!(check(&isolated).is_err());
        }
        row["cases_sha256"] = json!(CASES);
        assert!(check(&row).is_err());
        row["cases_sha256"] = guest["cases_sha256"].clone();
        row["answers"] = json!(["123", "123", "123"]);
        assert!(check(&row).is_err());
    }

    #[test]
    fn validates_guest_evidence_before_adding_private_binding() {
        let data = load(sample().to_string().as_bytes(), Profile::Fixed).unwrap();
        for (side, c, answers) in [
            ("left", &data.left, ["50403", "50404", "28"]),
            ("right", &data.right, ["50403", "50403", "14"]),
        ] {
            let row = json!({"answers":answers,"uid":65534,"cases_sha256":CASES,"candidate_sha256":c.source_sha256});
            let check = |v: &Value| checked(v.to_string().as_bytes(), &data, side, false);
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
