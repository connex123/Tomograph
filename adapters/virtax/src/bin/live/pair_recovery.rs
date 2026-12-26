//! The interrupted pair owns only its three machines, three writable disks
//! and Point. The protected inventory is supplied separately after the kill.
use super::{Result, fork, receipts::Receipts};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{collections::BTreeSet, os::unix::fs::MetadataExt, path::Path};

pub struct State {
    pub token: String,
    pub parent: String,
    pub boot: String,
    pub point: String,
    pub frozen: String,
    pub a: String,
    pub b: String,
    pub known: String,
    pub lost: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Guard {
    pub machine: String,
    pub boot: String,
    pub point: String,
    pub frozen: String,
}

impl Guard {
    pub fn read() -> Result<(Self, Receipts)> {
        let path = Path::new("guard.json");
        let meta = path
            .symlink_metadata()
            .map_err(|_| "missing protected inventory")?;
        if meta.mode() & 0o077 != 0 {
            return Err("private guard file required".into());
        }
        let evidence = Receipts::at(path, 2048)?;
        let guard =
            serde_json::from_str(&evidence.text).map_err(|_| "invalid protected inventory")?;
        Ok((guard, evidence))
    }

    pub fn details(&self) -> Value {
        json!({"machine":self.machine,"boot":self.boot,"point":self.point,"frozen":self.frozen,"reads":2})
    }
}

pub fn parse(raw: &str, lost: &str, token: &str) -> Result<State> {
    parse_prefix(raw, lost, token, false)
}

pub fn parse_rejection(raw: &str, role: &str, token: &str) -> Result<State> {
    parse_prefix(raw, role, token, true)
}

fn parse_prefix(raw: &str, lost: &str, token: &str, rejected: bool) -> Result<State> {
    let lines = raw.split_inclusive('\n').collect::<Vec<_>>();
    if !matches!(lost, "a" | "b")
        || lines.len() != 19 + usize::from(rejected)
        || !raw.ends_with('\n')
        || raw.len() > 32768
    {
        return Err("invalid interrupted pair boundary".into());
    }
    let base = fork::parse(&lines[..13].concat(), "copy")?;
    let rows = lines
        .iter()
        .map(|line| serde_json::from_str::<Value>(line))
        .collect::<std::result::Result<Vec<_>, _>>()
        .map_err(|_| "invalid pair row")?;
    let missing = "incomplete pair identity";
    let state = State {
        token: token.into(),
        parent: base.parent.ok_or(missing)?,
        boot: base.boot,
        point: base.point.ok_or(missing)?,
        frozen: base.frozen.ok_or(missing)?,
        a: base.copy.ok_or(missing)?,
        b: rows[14]["details"]["disk"].as_str().ok_or(missing)?.into(),
        known: rows[18]["details"]["machine"]
            .as_str()
            .ok_or(missing)?
            .into(),
        lost: lost.into(),
    };
    let mut ids = BTreeSet::new();
    if rows[0]["details"]["run_token"] != token
        || [
            &state.parent,
            &state.boot,
            &state.point,
            &state.frozen,
            &state.a,
            &state.b,
            &state.known,
        ]
        .iter()
        .any(|id| id.trim().is_empty() || !ids.insert(*id))
    {
        return Err("conflicting pair identities".into());
    }
    let (role, disk, op) = if lost == "a" {
        ("b", &state.b, 18)
    } else {
        ("a", &state.a, 17)
    };
    let mut expected = [
        (
            "intent",
            "copy_disk",
            json!({"role":"b","source":state.frozen,"operation":14}),
        ),
        (
            "receipt",
            "copy_disk",
            json!({"role":"b","disk":state.b,"operation":14}),
        ),
        ("observed", "disk_ready", json!({"role":"b","disk":state.b})),
        (
            "intent",
            "restore",
            json!({"role":"a","disk":state.a,"point":state.point,"restore":true,"operation":17}),
        ),
        (
            "intent",
            "restore",
            json!({"role":"b","disk":state.b,"point":state.point,"restore":true,"operation":18}),
        ),
        (
            "receipt",
            "restore",
            json!({"role":role,"disk":disk,"machine":state.known,"operation":op}),
        ),
    ];
    if rejected {
        let (index, disk) = if lost == "a" {
            (3, &state.a)
        } else {
            (4, &state.b)
        };
        expected[index].2["name_bytes"] = json!(super::rejection::NAME_BYTES);
        let receipt = &rows[19];
        if receipt["stage"] != "receipt"
            || receipt["action"] != "restore"
            || receipt["details"]
                != json!({"role":lost,"disk":disk,"operation":14+index,"rejected":"name_over_limit"})
        {
            return Err("invalid rejection evidence".into());
        }
    }
    for (row, (stage, action, details)) in rows[13..19].iter().zip(expected) {
        if row["stage"] != stage || row["action"] != action || row["details"] != details {
            return Err("pair lineage mismatch".into());
        }
    }
    Ok(state)
}
