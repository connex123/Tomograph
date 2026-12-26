//! Resume disposal only at explicitly sealed interruption boundaries.
use super::{
    Result,
    platform::{BUILD, IMAGE, Lab},
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs,
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    time::Duration,
};
use tomo_journal::Journal;

pub struct Checkpoint {
    pub boot: String,
    pub parent: Option<String>,
    pub point: Option<String>,
    pub frozen: Option<String>,
    pub copy: Option<String>,
    pub child: Option<String>,
    pub lost_restore: bool,
}

fn boundary(cut: &str) -> Result<usize> {
    match cut {
        "disk" => Ok(4),
        "capture" => Ok(10),
        "copy" => Ok(13),
        "lost_restore" => Ok(14),
        "running" => Ok(16),
        "removed" => Ok(20),
        "disk_removed" => Ok(22),
        _ => Err("unknown cut".into()),
    }
}

fn parse(raw: &str, cut: &str) -> Result<Checkpoint> {
    let count = boundary(cut)?;
    if !raw.ends_with('\n') || raw.len() > 32768 {
        return Err("invalid receipt length".into());
    }
    let rows = raw
        .lines()
        .map(serde_json::from_str::<Value>)
        .collect::<std::result::Result<Vec<_>, _>>()
        .map_err(|_| "invalid receipt")?;
    if rows.len() != count {
        return Err("unexpected receipt count".into());
    }
    let mut ids = std::collections::BTreeSet::new();
    let mut id = |i: usize, k: &str| {
        rows[i]["details"][k]
            .as_str()
            .filter(|s| !s.trim().is_empty() && ids.insert(*s))
            .map(String::from)
            .ok_or("missing or duplicated identity")
    };
    let check = |i: usize, stage: &str, action: &str, details: Value| -> Result<()> {
        let row = &rows[i];
        if row["stage"] != stage || row["action"] != action || row["details"] != details {
            return Err("fork history mismatch".into());
        }
        Ok(())
    };
    let inventory = &rows[0]["details"];
    if !tomo_inventory::matches_inventory(inventory) {
        return Err("fork runtime mismatch".into());
    }
    check(
        0,
        "observed",
        "inventory",
        json!({"build":BUILD,"rules":tomo_inventory::RULES,"empty_reads":2,"run_token":inventory["run_token"]}),
    )?;
    let boot = id(2, "disk")?;
    check(
        1,
        "intent",
        "import_image",
        json!({"role":"parent","source":IMAGE,"operation":2}),
    )?;
    check(
        2,
        "receipt",
        "import_image",
        json!({"role":"parent","disk":boot,"operation":2}),
    )?;
    check(
        3,
        "observed",
        "disk_ready",
        json!({"role":"parent","disk":boot}),
    )?;
    let mut state = Checkpoint {
        boot,
        parent: None,
        point: None,
        frozen: None,
        copy: None,
        child: None,
        lost_restore: cut == "lost_restore",
    };
    if count == 4 {
        return Ok(state);
    }
    let parent = id(5, "machine")?;
    let point = id(8, "point")?;
    let frozen = id(9, "frozen_boot")?;
    check(
        4,
        "intent",
        "boot",
        json!({"role":"parent","disk":state.boot,"restore":false,"point":null,"operation":5}),
    )?;
    check(
        5,
        "receipt",
        "boot",
        json!({"role":"parent","disk":state.boot,"machine":parent,"operation":5}),
    )?;
    check(
        6,
        "observed",
        "running",
        json!({"role":"parent","machine":parent,"disk":state.boot,"nics":0}),
    )?;
    check(
        7,
        "intent",
        "capture",
        json!({"parent":parent,"operation":8}),
    )?;
    check(
        8,
        "receipt",
        "capture",
        json!({"parent":parent,"point":point,"operation":8}),
    )?;
    check(
        9,
        "observed",
        "point_ready",
        json!({"point":point,"frozen_boot":frozen}),
    )?;
    state.parent = Some(parent);
    state.point = Some(point);
    state.frozen = Some(frozen);
    if count == 10 {
        return Ok(state);
    }
    let copy = id(11, "disk")?;
    check(
        10,
        "intent",
        "copy_disk",
        json!({"role":"a","source":state.frozen,"operation":11}),
    )?;
    check(
        11,
        "receipt",
        "copy_disk",
        json!({"role":"a","disk":copy,"operation":11}),
    )?;
    check(
        12,
        "observed",
        "disk_ready",
        json!({"role":"a","disk":copy}),
    )?;
    state.copy = Some(copy);
    if count == 13 {
        return Ok(state);
    }
    check(
        13,
        "intent",
        "restore",
        json!({"role":"a","disk":state.copy,"point":state.point,"restore":true,"operation":14}),
    )?;
    if count == 14 {
        return Ok(state);
    }
    let child = id(14, "machine")?;
    check(
        14,
        "receipt",
        "restore",
        json!({"role":"a","machine":child,"disk":state.copy,"operation":14}),
    )?;
    check(
        15,
        "observed",
        "running",
        json!({"role":"a","machine":child,"disk":state.copy,"nics":0}),
    )?;
    if count == 16 {
        state.child = Some(child);
        return Ok(state);
    }
    for (i, action) in [(16, "stop"), (18, "remove_machine")] {
        for (j, stage) in ["intent", "receipt"].iter().enumerate() {
            check(
                i + j,
                stage,
                action,
                json!({"machine":child,"operation":i+1}),
            )?;
        }
    }
    if count == 22 {
        for (j, stage) in ["intent", "receipt"].iter().enumerate() {
            check(
                20 + j,
                stage,
                "remove_disk",
                json!({"id":state.copy,"operation":21}),
            )?;
        }
        state.copy = None;
    }
    Ok(state)
}

fn state_error(_: impl std::fmt::Debug) -> String {
    "fork journal unavailable or conflicting".into()
}
pub async fn drive(arm: bool, cut: &str) -> Result<Value> {
    boundary(cut)?;
    if fs::metadata(".").map_err(state_error)?.permissions().mode() & 0o077 != 0 {
        return Err("private directory and supported boundary required".into());
    }
    let endpoint = std::env::var("VIRTAX_API").map_err(state_error)?;
    let policy: [u8; 32] = Sha256::digest(
        json!([
            "fork-v1",
            endpoint,
            BUILD,
            IMAGE,
            cut,
            "exec sleep 1800",
            512,
            1
        ])
        .to_string(),
    )
    .into();
    let path = "fork.sqlite";
    if arm {
        fs::OpenOptions::new()
            .create_new(true)
            .write(true)
            .mode(0o600)
            .open(path)
            .map_err(state_error)?;
    } else if !fs::symlink_metadata(path).map_err(state_error)?.is_file() {
        return Err("missing journal".into());
    }
    let mut db = Journal::open(path).map_err(state_error)?;
    let run = db
        .begin_run("tomograph-lab", "fork-v1", &policy)
        .map_err(state_error)?;
    let setup = if arm {
        db.submit(&run, "setup", &policy)
    } else {
        db.lookup(&run, "setup", &policy)
    }
    .map_err(state_error)?;
    if arm {
        let mut lab = Lab::connect().await?;
        db.dispatch(&run, setup.id, || lab.interrupt_at(cut))
            .map_err(state_error)?
            .await?;
        let raw = super::receipts::Receipts::open(32768)?.text;
        parse(&raw, cut)?;
        let sealed = json!({"token":lab.token,"log":raw}).to_string();
        db.complete(&run, setup.id, sealed.as_bytes())
            .map_err(state_error)?;
        fs::File::create_new("ready-for-kill")
            .map_err(state_error)?
            .sync_all()
            .map_err(state_error)?;
        tokio::time::sleep(Duration::from_secs(90)).await;
        return Err("crash boundary missed".into());
    }
    let reply = setup
        .reply
        .ok_or("setup incomplete, manual reconciliation required")?;
    let sealed: Value = serde_json::from_slice(&reply).map_err(state_error)?;
    let evidence = super::receipts::Receipts::open(32768)?;
    let raw = evidence.text.as_str();
    if sealed["log"] != raw {
        return Err("receipt log changed since checkpoint".into());
    }
    // No disposal may already have been dispatched, even if only the
    // setup prefix survives in the two native records.
    let events = db.events_after(&run, 0).map_err(state_error)?;
    let expected = ["intent", "dispatch", "completed"];
    if setup.state != "completed"
        || events.len() != expected.len()
        || events
            .iter()
            .zip(expected)
            .enumerate()
            .any(|(i, (event, kind))| {
                event.operation != setup.id
                    || event.generation != 1
                    || event.seq != i as i64 + 1
                    || event.kind != kind
            })
    {
        return Err("unconfirmed fork setup history".into());
    }
    let checkpoint = parse(raw, cut)?;
    let token = sealed["token"].as_str().ok_or("missing token")?;
    let mut lab = Lab::resume_fork(&checkpoint, token, evidence).await?;
    let cleanup = db
        .submit(&run, "dispose", &Sha256::digest(&reply).into())
        .map_err(state_error)?;
    db.dispatch(&run, cleanup.id, || lab.cleanup())
        .map_err(state_error)?
        .await?;
    db.complete(&run, cleanup.id, b"empty")
        .map_err(state_error)?;
    let events = db.events_after(&run, 0).map_err(state_error)?;
    let dispatches = |id| {
        events
            .iter()
            .filter(|e| e.operation == id && e.kind == "dispatch")
            .count()
    };
    if dispatches(setup.id) != 1 || dispatches(cleanup.id) != 1 {
        return Err("duplicate dispatch".into());
    }
    Ok(
        json!({"schema":"tomo.fork-recovery.v1","cut":cut,"generation":run.generation(),"setup_dispatches":1,"cleanup_dispatches":1,"inventory_empty":true}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reject_partial_and_ambiguous_logs() {
        for cut in ["copy", "running", "removed", "unknown"] {
            for len in 0..=22 {
                assert!(parse(&"{}\n".repeat(len), cut).is_err());
            }
            assert!(parse("{}", cut).is_err());
        }
    }
}
