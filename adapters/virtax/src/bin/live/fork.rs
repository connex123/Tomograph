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

// Removed resources never enter the survivor cleanup plan. Their original
// IDs are retained only to verify absence and complete the pending command.
pub enum LostRemoval {
    Machine(String),
    Disk(String),
    Point { id: String, frozen: String },
}

impl LostRemoval {
    pub fn target(&self) -> (&'static str, &str) {
        match self {
            Self::Machine(id) => ("remove_machine", id),
            Self::Disk(id) => ("remove_disk", id),
            Self::Point { id, .. } => ("remove_point", id),
        }
    }
}

pub struct Checkpoint {
    pub lost_removal: Option<LostRemoval>,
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
        "lost_point_remove" => Ok(11),
        "copy" => Ok(13),
        "lost_restore" => Ok(14),
        "running" => Ok(16),
        "lost_machine_remove" => Ok(19),
        "removed" => Ok(20),
        "lost_disk_remove" => Ok(21),
        "disk_removed" => Ok(22),
        _ => Err("unknown cut".into()),
    }
}

pub(super) fn parse(raw: &str, cut: &str) -> Result<Checkpoint> {
    parse_history(raw, boundary(cut)?, cut, false)
}

/// Revalidate a recovered receipt, optionally followed by a running
/// observation and a completed child removal.
pub(super) fn parse_resolved(raw: &str) -> Result<Checkpoint> {
    match raw.lines().count() {
        n @ (15 | 16 | 20) => parse_history(raw, n, "running", true),
        _ => Err("unexpected receipt count".into()),
    }
}

fn parse_history(raw: &str, count: usize, cut: &str, resolved: bool) -> Result<Checkpoint> {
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
        lost_removal: None,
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
    if count == 11 {
        check(
            10,
            "intent",
            "remove_point",
            json!({"id":point,"operation":11}),
        )?;
        state.lost_removal = Some(LostRemoval::Point { id: point, frozen });
        return Ok(state);
    }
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
    let mut receipt = json!({"role":"a","machine":child,"disk":state.copy,"operation":14});
    if resolved {
        receipt["recovered"] = json!(true);
    }
    check(14, "receipt", "restore", receipt)?;
    if count == 15 {
        state.child = Some(child);
        return Ok(state);
    }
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
        let details = json!({"machine":child,"operation":i+1});
        check(i, "intent", action, details.clone())?;
        if count == i + 1 {
            state.lost_removal = Some(LostRemoval::Machine(child));
            return Ok(state);
        }
        check(i + 1, "receipt", action, details)?;
    }
    if count >= 21 {
        let disk = state.copy.take().ok_or("missing child copy")?;
        let details = json!({"id":disk,"operation":21});
        check(20, "intent", "remove_disk", details.clone())?;
        if count == 21 {
            state.lost_removal = Some(LostRemoval::Disk(disk));
        } else {
            check(21, "receipt", "remove_disk", details)?;
        }
    }
    Ok(state)
}

fn state_error(_: impl std::fmt::Debug) -> String {
    "fork journal unavailable or conflicting".into()
}
pub async fn drive(arm: bool, cut: &str, pair: bool) -> Result<Value> {
    let scope = if pair {
        if !matches!(cut, "a" | "b") {
            return Err("unknown lost sibling".into());
        }
        "pair-v1"
    } else {
        boundary(cut)?;
        "fork-v1"
    };
    if fs::metadata(".").map_err(state_error)?.permissions().mode() & 0o077 != 0 {
        return Err("private directory and supported boundary required".into());
    }
    let endpoint = std::env::var("VIRTAX_API").map_err(state_error)?;
    let policy: [u8; 32] = Sha256::digest(
        json!([
            scope,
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
        .begin_run("tomograph-lab", scope, &policy)
        .map_err(state_error)?;
    let setup = if arm {
        db.submit(&run, "setup", &policy)
    } else {
        db.lookup(&run, "setup", &policy)
    }
    .map_err(state_error)?;
    if arm {
        let mut lab = Lab::connect().await?;
        db.dispatch(&run, setup.id, || async {
            if pair {
                lab.interrupt_pair(cut).await
            } else {
                lab.interrupt_at(cut).await
            }
        })
        .map_err(state_error)?
        .await?;
        let raw = super::receipts::Receipts::open(32768)?.text;
        if pair {
            super::pair_recovery::parse(&raw, cut, &lab.token)?;
        } else {
            parse(&raw, cut)?;
        }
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
    let token = sealed["token"].as_str().ok_or("missing token")?;
    let (mut lab, guard) = if pair {
        let state = super::pair_recovery::parse(raw, cut, token)?;
        let (guard, file) = super::pair_recovery::Guard::read()?;
        (
            Lab::resume_pair(&state, &guard, evidence, file).await?,
            Some(guard),
        )
    } else {
        let checkpoint = parse(raw, cut)?;
        (Lab::resume_fork(&checkpoint, token, evidence).await?, None)
    };
    let mut digest = Sha256::new();
    digest.update(&reply);
    if let Some(g) = &guard {
        digest.update(g.details().to_string());
    }
    let cleanup = db
        .submit(&run, "dispose", &digest.finalize().into())
        .map_err(state_error)?;
    db.dispatch(&run, cleanup.id, || async {
        match &guard {
            Some(g) => lab.cleanup_protected(g).await,
            None => lab.cleanup().await,
        }
    })
    .map_err(state_error)?
    .await?;
    let outcome: &[u8] = if pair { b"protected" } else { b"empty" };
    db.complete(&run, cleanup.id, outcome)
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
    if pair {
        let restores = lab.restore_dispatches()?;
        if restores != 2 {
            return Err("unexpected pair restore dispatches".into());
        }
        return Ok(
            json!({"schema":"tomo.pair-recovery.v1","lost":cut,"generation":run.generation(),"protected":true,"restore_dispatches":restores}),
        );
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
