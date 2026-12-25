//! Resume disposal at one of three explicitly sealed interruption boundaries.
use super::{
    Result,
    platform::{BUILD, IMAGE, Lab},
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::Read,
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    time::Duration,
};
use tomo_journal::Journal;

pub struct Checkpoint {
    pub parent: String,
    pub boot: String,
    pub point: String,
    pub frozen: String,
    pub copy: String,
    pub child: Option<String>,
}

fn parse(raw: &str, cut: &str) -> Result<Checkpoint> {
    let count = match cut {
        "copy" => 13,
        "running" => 16,
        "removed" => 20,
        _ => return Err("unknown cut".into()),
    };
    if !raw.ends_with('\n') || raw.len() > 32768 {
        return Err("invalid receipt length".into());
    }
    let rows = raw
        .lines()
        .map(serde_json::from_str::<Value>)
        .collect::<std::result::Result<Vec<_>, _>>()
        .map_err(|_| "invalid receipt")?;
    let phases = [
        "inventory",
        "import_image",
        "import_image",
        "disk_ready",
        "boot",
        "boot",
        "running",
        "capture",
        "capture",
        "point_ready",
        "copy_disk",
        "copy_disk",
        "disk_ready",
        "restore",
        "restore",
        "running",
        "stop",
        "stop",
        "remove_machine",
        "remove_machine",
    ];
    if rows.len() != count {
        return Err("unexpected receipt count".into());
    }
    for (i, row) in rows.iter().enumerate() {
        let stage = match i {
            0 | 3 | 6 | 9 | 12 | 15 => "observed",
            1 | 4 | 7 | 10 | 13 | 16 | 18 => "intent",
            _ => "receipt",
        };
        if row["stage"] != stage || row["action"] != phases[i] {
            return Err("unexpected receipt sequence".into());
        }
    }
    let d = |i: usize| &rows[i]["details"];
    let id = |i: usize, k: &str| {
        d(i)[k]
            .as_str()
            .filter(|s| !s.is_empty())
            .map(String::from)
            .ok_or("missing ID")
    };
    let parent = id(5, "machine")?;
    let boot = id(2, "disk")?;
    let point = id(8, "point")?;
    let frozen = id(9, "frozen_boot")?;
    let copy = id(11, "disk")?;
    if d(0)["build"] != BUILD
        || d(1)["source"] != IMAGE
        || d(6)["machine"] != parent
        || (2..=6).any(|i| d(i)["disk"] != boot)
        || d(7)["parent"] != parent
        || d(8)["parent"] != parent
        || d(9)["point"] != point
        || d(10)["source"] != frozen
        || (11..count.min(16)).any(|i| d(i)["disk"] != copy)
    {
        return Err("fork lineage mismatch".into());
    }
    let mut child = None;
    if count >= 16 {
        let m = id(14, "machine")?;
        if d(13)["point"] != point
            || d(13)["restore"] != true
            || (15..count).any(|i| d(i)["machine"] != m)
        {
            return Err("unexpected child history".into());
        }
        if cut == "running" {
            child = Some(m);
        }
    }
    Ok(Checkpoint {
        parent,
        boot,
        point,
        frozen,
        copy,
        child,
    })
}

fn state_error(_: impl std::fmt::Debug) -> String {
    "fork journal unavailable or conflicting".into()
}
fn log() -> Result<String> {
    let mut raw = String::new();
    fs::File::open("lab.jsonl")
        .map_err(state_error)?
        .take(32769)
        .read_to_string(&mut raw)
        .map_err(state_error)?;
    Ok(raw)
}

pub async fn drive(arm: bool, cut: &str) -> Result<Value> {
    if !matches!(cut, "copy" | "running" | "removed")
        || fs::metadata(".").map_err(state_error)?.permissions().mode() & 0o077 != 0
    {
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
    let setup = db.submit(&run, "setup", &policy).map_err(state_error)?;
    if arm {
        let mut lab = Lab::connect().await?;
        let mut bytes = [0u8; 16];
        fs::File::open("/dev/urandom")
            .map_err(state_error)?
            .read_exact(&mut bytes)
            .map_err(state_error)?;
        lab.token = format!("{:032x}", u128::from_be_bytes(bytes));
        db.dispatch(&run, setup.id, || lab.interrupt_at(cut))
            .map_err(state_error)?
            .await?;
        let raw = log()?;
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
    let raw = log()?;
    if sealed["log"] != raw {
        return Err("receipt log changed since checkpoint".into());
    }
    let checkpoint = parse(&raw, cut)?;
    let token = sealed["token"].as_str().ok_or("missing token")?;
    let mut lab = Lab::resume_fork(&checkpoint, token).await?;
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
