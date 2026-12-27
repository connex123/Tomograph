//! Validate only interrupted two-pair template runs. The caller must also
//! reconcile SQLite and inspect the exact remaining machines and disks.
use super::{
    Result,
    grade::{ORIGINAL, REPAIR},
    platform::GRADE_IMAGE,
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};

const INVALID: &str = "invalid interrupted template evidence";

pub(super) struct State {
    pub token: String,
    pub machines: [String; 2],
    // Template first, followed by the active boots in launch order.
    pub disks: [String; 3],
    pub cut: usize,
}

struct Prefix {
    rows: Vec<Value>,
    next: usize,
    // Retired IDs remain reserved through the second pair.
    ids: BTreeSet<String>,
}

impl Prefix {
    fn read(raw: &str) -> Result<Self> {
        if raw.len() > 32768 || !raw.ends_with('\n') {
            return Err(INVALID.into());
        }
        let mut rows = Vec::new();
        let mut elapsed = 0;
        for line in raw.split_terminator('\n') {
            let row: Value = serde_json::from_str(line).map_err(|_| INVALID)?;
            let time = row["elapsed_us"].as_u64().ok_or(INVALID)?;
            // Canonical bytes exclude duplicate keys even within trial details.
            if serde_json::to_vec(&row).map_err(|_| INVALID)? != line.as_bytes()
                || row.as_object().is_none_or(|obj| obj.len() != 4)
                || time < elapsed
                || time >= 1 << 53
            {
                return Err(INVALID.into());
            }
            elapsed = time;
            rows.push(row);
        }
        Ok(Self {
            rows,
            next: 0,
            ids: BTreeSet::new(),
        })
    }

    fn receipt_id(&mut self, field: &str) -> Result<String> {
        let id = self.rows.get(self.next + 1).ok_or(INVALID)?["details"][field]
            .as_str()
            .ok_or(INVALID)?;
        if id.is_empty()
            || id.len() > 256
            || !id.bytes().all(|b| b.is_ascii_graphic())
            || !self.ids.insert(id.to_owned())
        {
            return Err(INVALID.into());
        }
        Ok(id.to_owned())
    }

    fn take(&mut self, stage: &str, action: &str, details: Value) -> Result<()> {
        let row = self.rows.get(self.next).ok_or(INVALID)?;
        if row["stage"] != stage || row["action"] != action || row["details"] != details {
            return Err(INVALID.into());
        }
        self.next += 1;
        Ok(())
    }

    fn operation(&mut self, action: &str, mut intent: Value, mut receipt: Value) -> Result<()> {
        intent["operation"] = json!(self.next + 1);
        receipt["operation"] = intent["operation"].clone();
        self.take("intent", action, intent)?;
        self.take("receipt", action, receipt)
    }

    fn disk(&mut self, role: &str, source: Option<&str>) -> Result<String> {
        let id = self.receipt_id("disk")?;
        let disk = json!({"role":role,"disk":id});
        self.operation(
            if source.is_some() {
                "copy_disk"
            } else {
                "import_image"
            },
            json!({"role":role,"source":source.unwrap_or(GRADE_IMAGE)}),
            disk.clone(),
        )?;
        self.take("observed", "disk_ready", disk)?;
        Ok(id)
    }

    fn boot(&mut self, role: &str, disk: &str) -> Result<String> {
        let id = self.receipt_id("machine")?;
        let mut machine = json!({"role":role,"disk":disk,"machine":id});
        self.operation(
            "boot",
            json!({"role":role,"disk":disk,"point":null,"restore":false}),
            machine.clone(),
        )?;
        machine["nics"] = json!(0);
        self.take("observed", "running", machine)?;
        Ok(id)
    }

    fn retire(&mut self, machines: &[String; 2], boots: &[String; 2]) -> Result<()> {
        for machine in machines.iter().rev() {
            for action in ["stop", "remove_machine"] {
                let details = json!({"machine":machine});
                self.operation(action, details.clone(), details)?;
            }
        }
        for disk in boots.iter().rev() {
            let details = json!({"id":disk});
            self.operation("remove_disk", details.clone(), details)?;
        }
        Ok(())
    }
}

fn hex(value: &str, len: usize) -> bool {
    value.len() == len && value.bytes().all(|b| matches!(b,b'0'..=b'9' | b'a'..=b'f'))
}

pub(super) fn parse(raw: &str, token: &str, handoff: &str, seed: u32) -> Result<State> {
    if !hex(token, 32)
        || !hex(handoff, 64)
        || raw.len() > 32768
        || !matches!(raw.lines().count(), 17 | 18 | 43 | 44)
    {
        return Err(INVALID.into());
    }
    let mut prefix = Prefix::read(raw)?;
    let cut = prefix.rows.len();
    let cases = tomo_grader::seeded_cases(seed)?;
    let digest = Sha256::digest(serde_json::to_vec(&cases).map_err(|_| INVALID)?);
    prefix.take(
        "observed",
        "inventory",
        json!({"build":"8c7846ee18fee6db","rules":10,
        "empty_reads":2,"run_token":token}),
    )?;
    let template = prefix.disk("gradetemplate", None)?;
    for (round, order) in [(1, ["left", "right"]), (2, ["right", "left"])] {
        let mut boots = [String::new(), String::new()];
        let mut machines = [String::new(), String::new()];
        for (i, side) in order.into_iter().enumerate() {
            let role = format!("grade{side}{round}");
            boots[i] = prefix.disk(&role, Some(&template))?;
            machines[i] = prefix.boot(&role, &boots[i])?;
            if i == 1 && prefix.next == cut {
                // The second VM booted, but no answer reached the journal.
                break;
            }
            // Reproduce both frozen fixtures, including the original's retry
            // double-counting. This is evidence validation, never a verdict.
            let source = if side == "left" { ORIGINAL } else { REPAIR };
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
            prefix.take("observed", "grade_trial", json!({
                "side":side,"round":round,"isolation":true,"uid":65534,"seed":seed,"answers":answers,
                "cases_sha256":format!("{digest:x}"),"candidate_sha256":format!("{:x}",Sha256::digest(source)),
                "handoff_sha256":handoff
            }))?;
        }
        if prefix.next == cut {
            let [first, second] = boots;
            return Ok(State {
                token: token.to_owned(),
                machines,
                disks: [template, first, second],
                cut,
            });
        }
        prefix.retire(&machines, &boots)?;
    }
    Err(INVALID.into())
}

/// Return the original active pair. A missing receipt authorizes inspection
/// only. The caller must independently verify the stopped VM or absent target.
pub(super) fn parse_cleanup(
    raw: &str,
    token: &str,
    handoff: &str,
    seed: u32,
    cut: usize,
) -> Result<State> {
    if raw.len() > 32768 || !matches!(cut, 17 | 18 | 43 | 44) {
        return Err(INVALID.into());
    }
    let end = raw.match_indices('\n').nth(cut - 1).ok_or(INVALID)?.0 + 1;
    let state = parse(&raw[..end], token, handoff, seed)?;
    // Elapsed time restarts in the new process. Operation numbers continue
    // from the original journal and always point to the intent, not receipt.
    let mut suffix = Prefix::read(&raw[end..])?;
    if !matches!(suffix.rows.len(), 2..=7 | 10 | 11 | 14 | 15) {
        return Err(INVALID.into());
    }
    suffix.take("observed", "grade_aborted", json!({"cut":cut}))?;
    let [first, second] = &state.machines;
    let [base, first_boot, second_boot] = &state.disks;
    'cleanup: for (action, field, id) in [
        ("stop", "machine", second),
        ("remove_machine", "machine", second),
        ("stop", "machine", first),
        ("remove_machine", "machine", first),
        ("remove_disk", "id", second_boot),
        ("remove_disk", "id", first_boot),
        ("remove_disk", "id", base),
    ] {
        let details = json!({(field):id, "operation":cut + suffix.next + 1});
        for stage in ["intent", "receipt"] {
            suffix.take(stage, action, details.clone())?;
            if suffix.next == suffix.rows.len() {
                break 'cleanup;
            }
        }
    }
    Ok(state)
}

#[cfg(test)]
mod tests {
    use super::*;
    const TOKEN: &str = "0123456789abcdef0123456789abcdef";
    const HANDOFF: &str = "abababababababababababababababababababababababababababababababab";
    // Independent seed-42 measurements from the Python workload generator.
    const CASES: &str = "6caaac9293c1b421b8203579d343b8906f3a5c2e62c9b2a69c72963db0ec3639";

    fn sample() -> Vec<Value> {
        let mut rows = Vec::new();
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
        log(
            "intent",
            "import_image",
            json!({"role":"gradetemplate","operation":2,"source":GRADE_IMAGE}),
        );
        log(
            "receipt",
            "import_image",
            json!({"role":"gradetemplate","operation":2,"disk":"base"}),
        );
        log(
            "observed",
            "disk_ready",
            json!({"role":"gradetemplate","disk":"base"}),
        );
        for (copy, round, side) in [
            (5, 1, "left"),
            (12, 1, "right"),
            (31, 2, "right"),
            (38, 2, "left"),
        ] {
            let role = format!("grade{side}{round}");
            let disk = format!("d{copy}");
            let vm = format!("m{copy}");
            let boot = copy + 3;
            log(
                "intent",
                "copy_disk",
                json!({"role":role,"operation":copy,"source":"base"}),
            );
            log(
                "receipt",
                "copy_disk",
                json!({"role":role,"operation":copy,"disk":disk}),
            );
            log("observed", "disk_ready", json!({"role":role,"disk":disk}));
            log(
                "intent",
                "boot",
                json!({"role":role,"operation":boot,"disk":disk,"point":null,"restore":false}),
            );
            log(
                "receipt",
                "boot",
                json!({"role":role,"operation":boot,"disk":disk,"machine":vm}),
            );
            log(
                "observed",
                "running",
                json!({"role":role,"disk":disk,"machine":vm,"nics":0}),
            );
            let (hash, answers) = if side == "left" {
                (
                    "bb8be60913a7775de75450d93e8790421559885aefaae0f602a56315ef50f39b",
                    [
                        "50403", "50404", "28", "866", "1840", "8360", "13701", "19175", "42597",
                    ],
                )
            } else {
                (
                    "3f3a3ebb11f0e4aedffc18e811e52d59ea852195035eb40cf9a18172050f7170",
                    [
                        "50403", "50403", "14", "433", "709", "3851", "6888", "10581", "20566",
                    ],
                )
            };
            log(
                "observed",
                "grade_trial",
                json!({"side":side,"round":round,"isolation":true,
                "seed":42,"uid":65534,"answers":answers,"candidate_sha256":hash,
                "cases_sha256":CASES,"handoff_sha256":HANDOFF}),
            );
            if copy == 12 {
                for (op, action, details) in [
                    (19, "stop", json!({"machine":"m12"})),
                    (21, "remove_machine", json!({"machine":"m12"})),
                    (23, "stop", json!({"machine":"m5"})),
                    (25, "remove_machine", json!({"machine":"m5"})),
                    (27, "remove_disk", json!({"id":"d12"})),
                    (29, "remove_disk", json!({"id":"d5"})),
                ] {
                    let mut details = details;
                    details["operation"] = json!(op);
                    for stage in ["intent", "receipt"] {
                        log(stage, action, details.clone());
                    }
                }
            }
        }
        rows
    }

    fn encode(rows: &[Value]) -> String {
        rows.iter().map(|r| format!("{r}\n")).collect()
    }

    fn interrupted_cleanup(cut: usize) -> Vec<Value> {
        let mut rows = sample();
        rows.truncate(cut);
        rows.push(json!({"stage":"observed","action":"grade_aborted","details":{"cut":cut},"elapsed_us":0}));
        let (a, b) = if cut <= 18 { (5, 12) } else { (31, 38) };
        for (offset, action, mut details) in [
            (2, "stop", json!({"machine":format!("m{b}")})),
            (4, "remove_machine", json!({"machine":format!("m{b}")})),
            (6, "stop", json!({"machine":format!("m{a}")})),
            (8, "remove_machine", json!({"machine":format!("m{a}")})),
            (10, "remove_disk", json!({"id":format!("d{b}")})),
            (12, "remove_disk", json!({"id":format!("d{a}")})),
            (14, "remove_disk", json!({"id":"base"})),
        ] {
            details["operation"] = json!(cut + offset);
            for stage in ["intent", "receipt"] {
                rows.push(json!({"stage":stage,"action":action,"details":details,"elapsed_us":rows.len()-cut}));
            }
        }
        rows
    }

    #[test]
    fn only_supported_cleanup_boundaries_preserve_original_pair() {
        for cut in [17, 18, 43, 44] {
            let rows = interrupted_cleanup(cut);
            let original = parse(&encode(&rows[..cut]), TOKEN, HANDOFF, 42).unwrap();
            for delta in 0..=15 {
                let raw = encode(&rows[..cut + delta]);
                let parsed = parse_cleanup(&raw, TOKEN, HANDOFF, 42, cut);
                if matches!(delta, 2..=7 | 10 | 11 | 14 | 15) {
                    let state = parsed.unwrap();
                    assert_eq!(state.cut, cut);
                    assert_eq!(state.machines, original.machines);
                    assert_eq!(state.disks, original.disks);
                    assert_eq!(state.token, original.token);
                } else {
                    assert!(parsed.is_err(), "{cut} + {delta}");
                }
            }
        }
    }

    #[test]
    fn stop_must_match_the_active_machine_and_original_operation() {
        for cut in [17, 18, 43, 44] {
            let rows = interrupted_cleanup(cut);
            for delta in [2, 3, 6, 7] {
                let mut altered = rows[..cut + delta].to_vec();
                let tail = cut + delta - 1;
                for (field, value) in [
                    ("machine", json!("foreign")),
                    ("operation", json!(1)),
                    ("stopped_reads", json!(2)),
                ] {
                    altered[tail] = rows[tail].clone();
                    altered[tail]["details"][field] = value;
                    assert!(parse_cleanup(&encode(&altered), TOKEN, HANDOFF, 42, cut).is_err());
                }
            }
        }
    }

    #[test]
    fn cleanup_rejects_mismatched_prefix_and_corrupt_suffix() {
        let cut = 44;
        let rows = interrupted_cleanup(cut);
        let raw = encode(&rows);
        let valid = |journal: &str| parse_cleanup(journal, TOKEN, HANDOFF, 42, cut).is_ok();
        assert!(!valid(raw.trim_end()));
        assert!(!valid(&raw.replace("\"cut\":44", "\"cut\":44,\"cut\":44")));
        assert!(!valid(&raw.replace("\"50404\"", "\"50403\"")));
        assert!(parse_cleanup(&raw, TOKEN, HANDOFF, 42, usize::MAX).is_err());
        assert!(parse_cleanup(&raw, TOKEN, HANDOFF, 42, 43).is_err());
        for i in cut..rows.len() {
            let mut altered = rows.clone();
            altered[i]["details"]["operation"] = json!(1);
            assert!(!valid(&encode(&altered)));
            altered[i] = rows[i].clone();
            altered[i]["details"]["recovered"] = json!(true);
            assert!(!valid(&encode(&altered)));
            altered[i] = rows[i].clone();
            altered[i]["stage"] = json!("observed");
            altered[i]["action"] = json!("grade_trial");
            assert!(!valid(&encode(&altered)));
        }
        for (offset, field, value) in [
            (0, "cut", json!(43)),
            (3, "machine", json!("m31")),
            (9, "id", json!("d12")),
            (14, "id", json!("d38")),
        ] {
            let mut altered = rows.clone();
            altered[cut + offset]["details"][field] = value;
            assert!(!valid(&encode(&altered)));
        }
        let mut altered = rows;
        altered[cut + 3]["elapsed_us"] = json!(0);
        assert!(!valid(&encode(&altered)));
    }

    #[test]
    fn only_settled_prefixes_with_active_pair() {
        let rows = sample();
        for cut in 0..=rows.len() {
            let result = parse(&encode(&rows[..cut]), TOKEN, HANDOFF, 42);
            let (machines, disks) = match cut {
                17 | 18 => (["m5", "m12"], ["base", "d5", "d12"]),
                43 | 44 => (["m31", "m38"], ["base", "d31", "d38"]),
                _ => {
                    assert!(result.is_err());
                    continue;
                }
            };
            let state = result.unwrap();
            assert_eq!(state.machines, machines);
            assert_eq!(state.disks, disks);
            assert_eq!(state.cut, cut);
            assert_eq!(state.token, TOKEN);
        }
    }

    #[test]
    fn reject_foreign_and_ambiguous_prefixes() {
        let raw = encode(&sample());
        assert!(parse(&raw, TOKEN, HANDOFF, 0).is_err());
        assert!(parse(&raw, TOKEN, HANDOFF, 43).is_err());
        assert!(parse(&raw, &"f".repeat(32), HANDOFF, 42).is_err());
        assert!(parse(&raw, TOKEN, &"a".repeat(64), 42).is_err());
        assert!(parse(raw.trim_end(), TOKEN, HANDOFF, 42).is_err());
        for (old, new) in [
            ("\"m31\"", "\"m12\""),
            ("\"d38\"", "\"m5\""),
            ("\"d5\"", "\"base\""),
            ("\"d31\"", "\"bad id\""),
            ("\"uid\":", "\"uid\":65534,\"uid\":"),
            ("\"50404\"", "\"50403\""),
            ("\"433\"", "\"0433\""),
            (CASES, HANDOFF),
        ] {
            let altered = raw.replace(old, new);
            assert_ne!(altered, raw);
            assert!(parse(&altered, TOKEN, HANDOFF, 42).is_err(), "{old}");
        }
    }

    #[test]
    fn reject_changed_fields_and_retirement_order() {
        let rows = sample();
        for (i, k, v) in [
            (1, "source", json!("other")),
            (7, "restore", json!(true)),
            (9, "nics", json!(1)),
            (10, "isolation", json!(1)),
            (17, "uid", json!(0)),
            (18, "machine", json!("m5")),
            (21, "operation", json!(19)),
            (25, "machine", json!("m12")),
            (27, "id", json!("base")),
            (29, "id", json!("d12")),
            (30, "source", json!("d5")),
            (34, "role", json!("gradeleft2")),
            (36, "seed", json!(43)),
            (36, "candidate_sha256", json!(HANDOFF)),
            (36, "round", json!(1)),
            (42, "disk", json!("base")),
            (43, "side", json!("right")),
            (43, "handoff_sha256", json!(CASES)),
        ] {
            let mut changed = rows.clone();
            changed[i]["details"][k] = v;
            assert!(
                parse(&encode(&changed), TOKEN, HANDOFF, 42).is_err(),
                "{i} {k}"
            );
        }
        for i in 0..rows.len() {
            let mut changed = rows.clone();
            changed[i]["details"]["extra"] = json!(false);
            assert!(parse(&encode(&changed), TOKEN, HANDOFF, 42).is_err());
            changed[i] = rows[i].clone();
            changed[i]["elapsed_us"] = json!(1u64 << 53);
            assert!(parse(&encode(&changed), TOKEN, HANDOFF, 42).is_err());
        }
    }
}
