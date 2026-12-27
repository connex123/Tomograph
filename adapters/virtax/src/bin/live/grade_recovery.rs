//! Recognize settled grading prefixes and one unresolved seeded cleanup boundary.
//! The SQLite journal and live resource identities must also agree with this state.
use super::{Result, grade::CASES, platform::GRADE_IMAGE};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};

const INVALID: &str = "invalid interrupted grading evidence";
const SOURCES: [&[u8]; 2] = [
    include_bytes!("../../../../../crates/grader/fixtures/original.py"),
    include_bytes!("../../../../../crates/grader/fixtures/repair.py"),
];

pub struct State {
    pub token: String,
    pub machines: [String; 2],
    pub disks: [String; 2],
    pub cut: usize,
}

fn hex(value: &str, len: usize) -> bool {
    value.len() == len
        && value
            .bytes()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

// Reproduce both reviewed fixtures, including the original's retry
// double-counting. This validates evidence and does not issue a verdict.
pub(super) fn seeded_trials(seed: u32, handoff: &str) -> Result<[Value; 2]> {
    let cases = tomo_grader::seeded_cases(seed)?;
    let digest = Sha256::digest(serde_json::to_vec(&cases).map_err(|_| INVALID)?);
    Ok([("left", SOURCES[0]), ("right", SOURCES[1])].map(|(side, source)| {
        let answers: Vec<String> = cases
            .iter()
            .map(|entries| {
                let sum: u64 = if side == "left" {
                    entries.iter().map(|&(_, v)| u64::from(v)).sum()
                } else {
                    entries
                        .iter()
                        .copied()
                        .collect::<BTreeMap<_, _>>()
                        .into_values()
                        .map(u64::from)
                        .sum()
                };
                sum.to_string()
            })
            .collect();
        json!({
            "side":side,"uid":65534,"seed":seed,"answers":answers,
            "cases_sha256":format!("{digest:x}"),"candidate_sha256":format!("{:x}",Sha256::digest(source)),
            "handoff_sha256":handoff
        })
    }))
}

pub fn parse(raw: &str, token: &str, handoff: &str, seed: Option<u32>) -> Result<State> {
    if !hex(token, 32) || !hex(handoff, 64) || raw.len() > 32768 || !raw.ends_with('\n') {
        return Err(INVALID.into());
    }
    let cut = raw.lines().count();
    if !matches!((seed, cut), (None, 14 | 15 | 19) | (Some(_), 15)) {
        return Err(INVALID.into());
    }
    let trials = seed.map(|s| seeded_trials(s, handoff)).transpose()?;
    let mut rows = Vec::with_capacity(cut);
    let mut elapsed = 0;
    for line in raw.split_terminator('\n') {
        let row: Value = serde_json::from_str(line).map_err(|_| INVALID)?;
        let time = row["elapsed_us"].as_u64().ok_or(INVALID)?;
        // The native writer emits compact serde_json records. Requiring those
        // same bytes rejects duplicate keys even inside nested trial details.
        if serde_json::to_vec(&row).map_err(|_| INVALID)? != line.as_bytes()
            || time < elapsed
            || time >= 1 << 53
        {
            return Err(INVALID.into());
        }
        elapsed = time;
        rows.push(row);
    }
    let mut ids = BTreeSet::new();
    let mut id = |i: usize, key: &str| {
        rows[i]["details"][key]
            .as_str()
            .filter(|s| {
                !s.is_empty()
                    && s.len() <= 256
                    && s.bytes().all(|b| b.is_ascii_graphic())
                    && ids.insert(*s)
            })
            .map(String::from)
            .ok_or(INVALID)
    };
    let disks = [id(2, "disk")?, id(9, "disk")?];
    let machines = [id(5, "machine")?, id(12, "machine")?];
    let check = |i: usize, stage: &str, action: &str, details: Value| -> Result<()> {
        let row = &rows[i];
        if row.as_object().is_none_or(|obj| obj.len() != 4)
            || row["stage"] != stage
            || row["action"] != action
            || row["details"] != details
        {
            return Err(INVALID.into());
        }
        Ok(())
    };
    check(
        0,
        "observed",
        "inventory",
        json!({
            "build":"8c7846ee18fee6db","rules":10,"empty_reads":2,"run_token":token
        }),
    )?;
    for (n, side) in ["left", "right"].into_iter().enumerate() {
        let role = format!("grade{side}");
        let (disk, machine) = (&disks[n], &machines[n]);
        let i = 1 + 7 * n;
        let import = i + 1;
        let boot = import + 3;
        check(
            i,
            "intent",
            "import_image",
            json!({"role":role,"source":GRADE_IMAGE,"operation":import}),
        )?;
        check(
            i + 1,
            "receipt",
            "import_image",
            json!({"role":role,"disk":disk,"operation":import}),
        )?;
        check(
            i + 2,
            "observed",
            "disk_ready",
            json!({"role":role,"disk":disk}),
        )?;
        check(
            i + 3,
            "intent",
            "boot",
            json!({"role":role,"disk":disk,"point":null,"restore":false,"operation":boot}),
        )?;
        check(
            i + 4,
            "receipt",
            "boot",
            json!({"role":role,"disk":disk,"machine":machine,"operation":boot}),
        )?;
        check(
            i + 5,
            "observed",
            "running",
            json!({"role":role,"disk":disk,"machine":machine,"nics":0}),
        )?;
        if let Some(trials) = &trials {
            check(i + 6, "observed", "grade_trial", trials[n].clone())?;
            continue;
        }
        if i + 6 == cut {
            // The second VM booted but no answer was committed. Cleanup only.
            break;
        }
        let answers = rows[i + 6]["details"]["answers"]
            .as_array()
            .ok_or(INVALID)?;
        if answers.len() != 3
            || !answers.iter().all(|v| {
                v.as_str()
                    .is_some_and(|s| s.parse::<u64>().is_ok_and(|n| n.to_string() == s))
            })
        {
            return Err(INVALID.into());
        }
        check(
            i + 6,
            "observed",
            "grade_trial",
            json!({
                "side":side,"uid":65534,"answers":answers,"cases_sha256":CASES,
                "candidate_sha256":format!("{:x}",Sha256::digest(SOURCES[n])),
                "handoff_sha256":handoff
            }),
        )?;
    }
    if cut == 19 {
        for (i, action) in [(15, "stop"), (17, "remove_machine")] {
            let details = json!({"machine":machines[1],"operation":i+1});
            check(i, "intent", action, details.clone())?;
            check(i + 1, "receipt", action, details)?;
        }
    }
    Ok(State {
        token: token.into(),
        machines,
        disks,
        cut,
    })
}

// Generation one must have recorded both trials. Generation two stops
// the right VM and dispatches removal, but has no receipt for it. The
// absence of a receipt says nothing about whether the VM still exists.
pub fn parse_seeded_cleanup(raw: &str, token: &str, handoff: &str, seed: u32) -> Result<State> {
    if raw.len() > 32768 || !raw.ends_with('\n') || raw.lines().count() != 18 {
        return Err(INVALID.into());
    }
    let end = raw.match_indices('\n').nth(14).ok_or(INVALID)?.0 + 1;
    let (prefix, suffix) = raw.split_at(end);
    let state = parse(prefix, token, handoff, Some(seed))?;
    seeded_removal_tail(
        &state.machines[1],
        suffix.split_terminator('\n').map(str::as_bytes),
    )?;
    Ok(state)
}

// Validate the same ordered operations in the JSONL and SQLite paths.
pub(super) fn seeded_removal_tail<'a>(
    machine: &str,
    mut lines: impl Iterator<Item = &'a [u8]>,
) -> Result<()> {
    let mut previous = 0;
    for (stage, action, operation) in [
        ("intent", "stop", 16),
        ("receipt", "stop", 16),
        ("intent", "remove_machine", 18),
    ] {
        let bytes = lines.next().ok_or(INVALID)?;
        let row: Value = serde_json::from_slice(bytes).map_err(|_| INVALID)?;
        let elapsed = row["elapsed_us"].as_u64().ok_or(INVALID)?;
        let exact = json!({"stage":stage,"action":action,"elapsed_us":elapsed,
                           "details":{"machine":machine,"operation":operation}});
        if elapsed < previous || elapsed >= 1 << 53 || exact.to_string().as_bytes() != bytes {
            return Err(INVALID.into());
        }
        previous = elapsed;
    }
    if lines.next().is_some() {
        return Err(INVALID.into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    const TOKEN: &str = "0123456789abcdef0123456789abcdef";
    const HANDOFF: &str = "abababababababababababababababababababababababababababababababab";

    fn parse(raw: &str, token: &str, handoff: &str) -> Result<State> {
        super::parse(raw, token, handoff, None)
    }

    fn sample() -> Vec<Value> {
        let mut rows = vec![];
        let mut log = |stage: &str, action: &str, details: Value| {
            rows.push(
                json!({"stage":stage,"action":action,"details":details,"elapsed_us":rows.len()}),
            );
        };
        log(
            "observed",
            "inventory",
            json!({"build":"8c7846ee18fee6db","rules":10,"run_token":TOKEN,"empty_reads":2}),
        );
        for (side, import, boot, hash) in [
            (
                "left",
                2,
                5,
                "bb8be60913a7775de75450d93e8790421559885aefaae0f602a56315ef50f39b",
            ),
            (
                "right",
                9,
                12,
                "3f3a3ebb11f0e4aedffc18e811e52d59ea852195035eb40cf9a18172050f7170",
            ),
        ] {
            let role = format!("grade{side}");
            let disk = format!("disk-{side}");
            let machine = format!("vm-{side}");
            log(
                "intent",
                "import_image",
                json!({"role":role,"operation":import,"source":GRADE_IMAGE}),
            );
            log(
                "receipt",
                "import_image",
                json!({"role":role,"operation":import,"disk":disk}),
            );
            log("observed", "disk_ready", json!({"role":role,"disk":disk}));
            log(
                "intent",
                "boot",
                json!({"role":role,"disk":disk,"point":null,"restore":false,"operation":boot}),
            );
            log(
                "receipt",
                "boot",
                json!({"role":role,"disk":disk,"machine":machine,"operation":boot}),
            );
            log(
                "observed",
                "running",
                json!({"role":role,"disk":disk,"machine":machine,"nics":0}),
            );
            // Incorrect but canonical answers must still allow cleanup.
            log(
                "observed",
                "grade_trial",
                json!({"side":side,"uid":65534,"answers":["0","1","2"],
                "candidate_sha256":hash,"cases_sha256":CASES,"handoff_sha256":HANDOFF}),
            );
        }
        for (action, operation) in [("stop", 16), ("remove_machine", 18)] {
            for stage in ["intent", "receipt"] {
                log(
                    stage,
                    action,
                    json!({"machine":"vm-right","operation":operation}),
                );
            }
        }
        rows
    }

    fn encode(rows: &[Value]) -> String {
        rows.iter().map(|r| format!("{r}\n")).collect()
    }

    #[test]
    fn seeded_cleanup_requires_the_exact_completed_pair() {
        let mut rows = sample();
        let seeded = |rows: &[Value]| super::parse(&encode(rows), TOKEN, HANDOFF, Some(42));
        assert!(seeded(&rows[..15]).is_err());
        for (i, answers) in [
            (
                7,
                [
                    "50403", "50404", "28", "866", "1840", "8360", "13701", "19175", "42597",
                ],
            ),
            (
                14,
                [
                    "50403", "50403", "14", "433", "709", "3851", "6888", "10581", "20566",
                ],
            ),
        ] {
            let details = &mut rows[i]["details"];
            details["answers"] = json!(answers);
            details["seed"] = json!(42);
            details["cases_sha256"] =
                json!("6caaac9293c1b421b8203579d343b8906f3a5c2e62c9b2a69c72963db0ec3639");
        }
        for cut in 0..=rows.len() {
            assert_eq!(seeded(&rows[..cut]).is_ok(), cut == 15);
        }
        let raw = encode(&rows[..15]);
        assert!(parse(&raw, TOKEN, HANDOFF).is_err());
        assert!(super::parse(&raw, TOKEN, HANDOFF, Some(43)).is_err());
        assert!(super::parse(&raw, TOKEN, CASES, Some(42)).is_err());
        for i in [7, 14] {
            for (key, value) in [
                ("seed", json!(43)),
                ("isolation", json!(true)),
                ("cases_sha256", json!(CASES)),
                ("candidate_sha256", json!(CASES)),
                ("handoff_sha256", json!(CASES)),
            ] {
                let mut changed = rows[..15].to_vec();
                changed[i]["details"][key] = value;
                assert!(seeded(&changed).is_err());
            }
            for n in 0..9 {
                let mut changed = rows[..15].to_vec();
                changed[i]["details"]["answers"][n] = json!("0");
                assert!(seeded(&changed).is_err());
            }
        }
    }

    #[test]
    fn seeded_cleanup_only_accepts_a_pending_right_removal() {
        let mut rows = sample();
        let [left, right] = seeded_trials(42, HANDOFF).unwrap();
        rows[7]["details"] = left;
        rows[14]["details"] = right;
        for (i, row) in rows[15..].iter_mut().enumerate() {
            row["elapsed_us"] = json!(i);
        }
        let resume = |rows: &[Value]| parse_seeded_cleanup(&encode(rows), TOKEN, HANDOFF, 42);
        for cut in 0..=rows.len() {
            assert_eq!(resume(&rows[..cut]).is_ok(), cut == 18);
        }
        let raw = encode(&rows[..18]);
        assert_eq!(resume(&rows[..18]).unwrap().cut, 15);
        assert!(parse_seeded_cleanup(raw.trim_end(), TOKEN, HANDOFF, 42).is_err());
        assert!(
            parse_seeded_cleanup(
                &raw.replace("\"operation\":18", "\"operation\":18,\"operation\":18"),
                TOKEN,
                HANDOFF,
                42
            )
            .is_err()
        );
        assert!(parse_seeded_cleanup(&raw, TOKEN, HANDOFF, 43).is_err());
        for index in 15..18 {
            for key in ["machine", "operation", "unexpected"] {
                let mut bad = rows[..18].to_vec();
                bad[index]["details"][key] = json!("vm-left");
                assert!(resume(&bad).is_err());
            }
        }
        for (index, key, bad) in [
            (15, "stage", json!("receipt")),
            (16, "action", json!("remove_machine")),
            (17, "stage", json!("receipt")),
            (17, "elapsed_us", json!(0)),
            (17, "elapsed_us", json!(1u64 << 53)),
        ] {
            let mut changed = rows[..18].to_vec();
            changed[index][key] = bad;
            assert!(resume(&changed).is_err());
        }
    }

    #[test]
    fn only_settled_cuts() {
        let rows = sample();
        for cut in 0..=rows.len() {
            let result = parse(&encode(&rows[..cut]), TOKEN, HANDOFF);
            if matches!(cut, 14 | 15 | 19) {
                let state = result.unwrap();
                assert_eq!(state.machines, ["vm-left", "vm-right"]);
                assert_eq!(state.disks, ["disk-left", "disk-right"]);
                assert_eq!(state.cut, cut);
                assert_eq!(state.token, TOKEN);
            } else {
                assert!(result.is_err());
            }
        }
    }

    #[test]
    fn reject_inconsistent_or_ambiguous_evidence() {
        let rows = sample();
        let raw = encode(&rows);
        assert!(parse(raw.trim_end(), TOKEN, HANDOFF).is_err());
        assert!(parse(&raw, &"a".repeat(32), HANDOFF).is_err());
        assert!(parse(&raw, TOKEN, &"a".repeat(64)).is_err());
        assert!(parse(&raw.replace("vm-right", "vm-left"), TOKEN, HANDOFF).is_err());
        assert!(parse(&raw.replace("disk-left", "vm-right"), TOKEN, HANDOFF).is_err());
        assert!(
            parse(
                &raw.replace("\"uid\":", "\"uid\":65534,\"uid\":"),
                TOKEN,
                HANDOFF
            )
            .is_err()
        );
        for (index, key, bad) in [
            (0, "empty_reads", json!(1)),
            (1, "source", json!("busybox")),
            (2, "role", json!("graderight")),
            (4, "restore", json!(true)),
            (6, "nics", json!(false)),
            (7, "uid", json!(0)),
            (7, "answers", json!(["00", "1", "2"])),
            (7, "answers", json!([0, 1, 2])),
            (9, "operation", json!(2)),
            (12, "machine", json!("bogus")),
            (
                14,
                "candidate_sha256",
                rows[7]["details"]["candidate_sha256"].clone(),
            ),
            (14, "cases_sha256", json!(HANDOFF)),
            (14, "handoff_sha256", json!(CASES)),
            (16, "machine", json!("vm-left")),
            (18, "operation", json!(16)),
        ] {
            let mut changed = rows.clone();
            changed[index]["details"][key] = bad;
            assert!(
                parse(&encode(&changed), TOKEN, HANDOFF).is_err(),
                "{index} {key}"
            );
        }
        for i in 0..rows.len() {
            let mut changed = rows.clone();
            changed[i]["unexpected"] = json!(true);
            assert!(parse(&encode(&changed), TOKEN, HANDOFF).is_err());
            changed[i] = rows[i].clone();
            changed[i]["details"]["unexpected"] = json!(false);
            assert!(parse(&encode(&changed), TOKEN, HANDOFF).is_err());
        }
    }
}
