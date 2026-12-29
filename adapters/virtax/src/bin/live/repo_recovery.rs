//! Recover only the original/complete grade after either grader's removal
//! was dispatched. No guest executable or new VM is needed for this path.
use super::{
    Lab, Result,
    grade_recovery::State,
    platform::GRADE_IMAGE,
    receipts::Receipts,
    repo_fork::{self, Pair},
    repo_ledger::Revision,
};
use serde_json::{Value, json};
use std::{collections::BTreeSet, time::Duration};
use tokio::time::timeout;

const INVALID: &str = "invalid ledger cleanup evidence";

fn request(raw: &[u8]) -> Result<(String, String)> {
    let mut data: Value = serde_json::from_slice(raw).map_err(|_| INVALID)?;
    if data.to_string().as_bytes() != raw {
        return Err(INVALID.into());
    }
    let token = data
        .as_object_mut()
        .and_then(|o| o.remove("token"))
        .ok_or(INVALID)?;
    let token = token
        .as_str()
        .filter(|s| s.len() == 32 && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')))
        .ok_or(INVALID)?;
    let handoff = repo_fork::handoff(data.to_string().as_bytes(), Pair::LedgerComplete)?;
    Ok((token.to_owned(), handoff))
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Mode {
    First,
    Interrupt,
    Second,
}

fn parse(raw: &str, token: String, handoff: &str, mode: Mode) -> Result<(State, Vec<Value>)> {
    let count = if mode == Mode::Second { 22 } else { 18 };
    if raw.len() > 32768 || !raw.ends_with('\n') || raw.lines().count() != count {
        return Err(INVALID.into());
    }
    let mut rows = Vec::with_capacity(count);
    let mut elapsed = 0;
    for (index, line) in raw.split_terminator('\n').enumerate() {
        if index == 18 {
            // The first recovery measures elapsed time from its own start.
            elapsed = 0;
        }
        let row: Value = serde_json::from_str(line).map_err(|_| INVALID)?;
        let time = row["elapsed_us"].as_u64().ok_or(INVALID)?;
        if time < elapsed
            || time >= 1 << 53
            || serde_json::to_vec(&row).map_err(|_| INVALID)? != line.as_bytes()
        {
            return Err(INVALID.into());
        }
        elapsed = time;
        rows.push(row);
    }
    let mut used = BTreeSet::new();
    let mut id = |i: usize, key: &str| {
        rows[i]["details"][key]
            .as_str()
            .filter(|s| {
                !s.is_empty()
                    && s.len() <= 256
                    && s.bytes().all(|b| b.is_ascii_graphic())
                    && used.insert(*s)
            })
            .map(String::from)
            .ok_or(INVALID)
    };
    let disks = [id(2, "disk")?, id(9, "disk")?];
    let machines = [id(5, "machine")?, id(12, "machine")?];
    let mut sequence = rows.iter();
    let mut expect = |stage: &str, action: &str, details: Value| -> Result<()> {
        let actual = sequence.next().ok_or(INVALID)?;
        if *actual
            != json!({"stage":stage,"action":action,"details":details,"elapsed_us":actual["elapsed_us"]})
        {
            return Err(INVALID.into());
        }
        Ok(())
    };
    expect(
        "observed",
        "inventory",
        json!({"build":"8c7846ee18fee6db","rules":10,"empty_reads":2,"run_token":token}),
    )?;
    let mut trials = Vec::with_capacity(2);
    for (index, (role, version)) in [
        ("repoleft", Revision::Before),
        ("reporight", Revision::After),
    ]
    .into_iter()
    .enumerate()
    {
        let disk = &disks[index];
        let machine = &machines[index];
        let import = 2 + 7 * index;
        let boot = import + 3;
        expect(
            "intent",
            "import_image",
            json!({"operation":import,"role":role,"source":GRADE_IMAGE}),
        )?;
        expect(
            "receipt",
            "import_image",
            json!({"operation":import,"role":role,"disk":disk}),
        )?;
        expect("observed", "disk_ready", json!({"role":role,"disk":disk}))?;
        expect(
            "intent",
            "boot",
            json!({"operation":boot,"role":role,"disk":disk,"point":null,"restore":false}),
        )?;
        expect(
            "receipt",
            "boot",
            json!({"operation":boot,"role":role,"disk":disk,"machine":machine}),
        )?;
        expect(
            "observed",
            "running",
            json!({"role":role,"disk":disk,"machine":machine,"nics":0}),
        )?;
        let failed = version.failures();
        let passed = 8 - failed.as_object().ok_or(INVALID)?.len();
        let mut trial = json!({"role":role,"source_sha256":version.pin(),"handoff_sha256":handoff,"passed":passed,"failed":failed});
        trials.push(trial.clone());
        trial["machine"] = json!(machine);
        expect("observed", "repo_grade", trial)?;
    }
    let right = &machines[1];
    for stage in ["intent", "receipt"] {
        expect(stage, "stop", json!({"machine":right,"operation":16}))?;
    }
    expect(
        "intent",
        "remove_machine",
        json!({"machine":right,"operation":18}),
    )?;
    if mode == Mode::Second {
        expect(
            "receipt",
            "remove_machine",
            json!({"machine":right,"operation":18,"recovered":true,"absent_reads":2}),
        )?;
        let left = &machines[0];
        for stage in ["intent", "receipt"] {
            expect(stage, "stop", json!({"machine":left,"operation":20}))?;
        }
        expect(
            "intent",
            "remove_machine",
            json!({"machine":left,"operation":22}),
        )?;
    }
    Ok((
        State {
            token,
            disks,
            machines,
            cut: rows.len(),
        },
        trials,
    ))
}

pub(super) async fn recover(mode: Mode) -> Result<Value> {
    if mode == Mode::Interrupt && !cfg!(feature = "fault-drills") {
        return Err("ledger interruption requires fault-drills".into());
    }
    if !cfg!(feature = "virtax-021") {
        return Err("ledger recovery requires Virtax 0.1.21".into());
    }
    let (token, handoff) = request(&repo_fork::request()?)?;
    let receipts = Receipts::open(32768)?;
    let (state, trials) = parse(&receipts.text, token, &handoff, mode)?;
    let mut lab = timeout(
        Duration::from_secs(60),
        Lab::resume_ledger_cleanup(&state, receipts),
    )
    .await
    .map_err(|_| "ledger recovery deadline")??;
    if mode == Mode::Interrupt {
        timeout(Duration::from_secs(240), lab.interrupt_ledger_recovery())
            .await
            .map_err(|_| "ledger interruption deadline")??;
        return Err("missed second ledger interruption".into());
    }
    timeout(Duration::from_secs(240), lab.cleanup())
        .await
        .map_err(|_| "ledger cleanup deadline")??;
    Ok(json!({"schema":"tomo.repo-grade.v1","trials":trials,"inventory_empty":true}))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn recorded() -> (Vec<Value>, Value) {
        let evidence: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/multifile/complete.json"
        ))
        .unwrap();
        let rows = evidence["grade"].as_array().unwrap()[..18].to_vec();
        let input = json!({
            "token":rows[0]["details"]["run_token"],
            "left":Revision::Before.pin(),
            "right":Revision::After.pin(),
            "handoff_sha256":rows[7]["details"]["handoff_sha256"],
        });
        (rows, input)
    }

    fn projection(rows: &[Value]) -> String {
        rows.iter().map(|row| format!("{row}\n")).collect()
    }

    #[test]
    fn original_dispatch_reconstructs_both_grades_without_machine_ids() {
        let (mut rows, input) = recorded();
        let (token, handoff) = request(input.to_string().as_bytes()).unwrap();
        let (state, trials) = parse(&projection(&rows), token, &handoff, Mode::First).unwrap();
        assert_eq!(state.cut, 18);
        assert_eq!(state.disks, ["r01", "r03"]);
        assert_eq!(state.machines, ["r02", "r04"]);
        for (index, row) in [7, 14].into_iter().enumerate() {
            rows[row]["details"]
                .as_object_mut()
                .unwrap()
                .remove("machine");
            assert_eq!(trials[index], rows[row]["details"]);
        }
    }

    #[test]
    fn second_recovery_requires_previous_receipt_and_left_removal() {
        let (mut rows, input) = recorded();
        let (token, handoff) = request(input.to_string().as_bytes()).unwrap();
        let decode = |rows: &[Value], mode| parse(&projection(rows), token.clone(), &handoff, mode);
        assert!(decode(&rows, Mode::Second).is_err());
        let (_, first) = decode(&rows, Mode::Interrupt).unwrap();
        let evidence: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/multifile/driver/driver.json"
        ))
        .unwrap();
        rows.extend_from_slice(&evidence["grade"].as_array().unwrap()[18..22]);
        let (state, second) = decode(&rows, Mode::Second).unwrap();
        assert_eq!(state.cut, 22);
        assert_eq!(first, second);
        assert!(decode(&rows, Mode::First).is_err());
        assert!(decode(&rows, Mode::Interrupt).is_err());
        assert!(decode(&rows[..21], Mode::Second).is_err());
        for (index, key, value) in [
            (18, "machine", json!("r02")),
            (18, "recovered", json!(false)),
            (18, "absent_reads", json!(1)),
            (18, "operation", json!(22)),
            (19, "machine", json!("r04")),
            (20, "operation", json!(18)),
            (21, "operation", json!(20)),
            (21, "machine", json!("r04")),
        ] {
            let mut altered = rows.clone();
            altered[index]["details"][key] = value;
            assert!(decode(&altered, Mode::Second).is_err(), "{index} {key}");
        }
        rows[21]["elapsed_us"] = json!(0);
        assert!(decode(&rows, Mode::Second).is_err());
    }

    #[test]
    fn wrong_handoff_source_or_token_cannot_authorize_cleanup() {
        let (rows, input) = recorded();
        for (key, value) in [
            ("left", json!(Revision::Reader.pin())),
            ("right", json!(Revision::Writer.pin())),
            ("token", json!("A".repeat(32))),
            ("token", json!("0".repeat(32))),
            ("handoff_sha256", json!("a".repeat(64))),
            ("extra", json!(true)),
        ] {
            let mut changed = input.clone();
            changed[key] = value;
            assert!(
                request(changed.to_string().as_bytes())
                    .and_then(|(token, handoff)| parse(
                        &projection(&rows),
                        token,
                        &handoff,
                        Mode::First
                    ))
                    .is_err(),
                "{key}"
            );
        }
    }

    #[test]
    fn reject_changed_grade_create_stop_or_removal() {
        let (rows, input) = recorded();
        let (token, handoff) = request(input.to_string().as_bytes()).unwrap();
        let reject = |raw: &str| assert!(parse(raw, token.clone(), &handoff, Mode::First).is_err());
        for (index, key, value) in [
            (1, "source", json!("other")),
            (5, "machine", json!("r04")),
            (7, "failed", json!({})),
            (7, "passed", json!(8)),
            (12, "disk", json!("r01")),
            (14, "source_sha256", json!(Revision::Writer.pin())),
            (16, "machine", json!("r02")),
            (17, "machine", json!("r02")),
            (17, "operation", json!(17)),
            (17, "extra", json!(false)),
        ] {
            let mut altered = rows.clone();
            altered[index]["details"][key] = value;
            reject(&projection(&altered));
        }
        let raw = projection(&rows);
        reject(&projection(&rows[..17]));
        reject(&raw.replacen("{", "{\"action\":\"inventory\",", 1));
        reject(raw.trim_end());
        reject(&format!("{raw}{}\n", rows[17]));
        let mut earlier = rows;
        earlier[17]["elapsed_us"] = json!(0);
        reject(&projection(&earlier));
    }
}
