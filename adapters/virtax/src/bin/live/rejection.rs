//! Kill after both individual outcomes, before the aggregate setup receipt.
//! The setup digest binds the original token before the first provider call.
use super::{
    Lab, Result, native, pair_recovery,
    platform::{BUILD, IMAGE},
    receipts::Receipts,
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::Path,
    time::Duration,
};
use tomo_journal::Journal;

pub const NAME_BYTES: usize = 4096;
fn failed<T>(_: T) -> String {
    "rejection journal unavailable or inconsistent".into()
}

pub async fn drive(arm: bool, role: &str) -> Result<Value> {
    if !matches!(role, "a" | "b") || fs::metadata(".").map_err(failed)?.mode() & 0o077 != 0 {
        return Err("private directory and explicit sibling required".into());
    }
    let endpoint = std::env::var("VIRTAX_API").map_err(failed)?;
    let policy: [u8; 32] = Sha256::digest(
        json!([
            "rejection-v1",
            endpoint,
            BUILD,
            tomo_inventory::RULES,
            IMAGE,
            role,
            NAME_BYTES,
            "exec sleep 1800",
            512,
            1
        ])
        .to_string(),
    )
    .into();
    let path = Path::new("rejection.sqlite");
    if arm {
        File::options()
            .create_new(true)
            .write(true)
            .mode(0o600)
            .open(path)
            .map_err(failed)?;
    }
    let meta = path.symlink_metadata().map_err(failed)?;
    if !meta.is_file() || meta.nlink() != 1 || meta.mode() & 0o077 != 0 || (!arm && meta.len() == 0)
    {
        return Err(failed(()));
    }
    let mut db = Journal::open(path).map_err(failed)?;
    let run = db
        .begin_run("tomograph-lab", "rejection-v1", &policy)
        .map_err(failed)?;
    let digest = |token: &str| -> [u8; 32] {
        Sha256::digest([policy.as_slice(), token.as_bytes()].concat()).into()
    };
    if arm {
        let token = native::token()?;
        let setup = db.submit(&run, "setup", &digest(&token)).map_err(failed)?;
        let mut lab = Lab::connect_with(token).await?;
        db.dispatch(&run, setup.id, || lab.reject_one(role))
            .map_err(failed)?
            .await?;
        // No setup completion or separately sealed evidence before this kill.
        File::create_new("ready-for-kill")
            .and_then(|f| f.sync_all())
            .map_err(failed)?;
        tokio::time::sleep(Duration::from_secs(90)).await;
        return Err("missed rejection interruption".into());
    }
    let evidence = Receipts::open(32768)?;
    let first: Value =
        serde_json::from_str(evidence.text.lines().next().ok_or("missing inventory")?)
            .map_err(failed)?;
    let token = first["details"]["run_token"]
        .as_str()
        .ok_or("missing run token")?;
    let setup = db.lookup(&run, "setup", &digest(token)).map_err(failed)?;
    let events = db.events_after(&run, 0).map_err(failed)?;
    if setup.state != "dispatching"
        || setup.reply.is_some()
        || events.len() != 2
        || events
            .iter()
            .zip(["intent", "dispatch"])
            .enumerate()
            .any(|(i, (e, kind))| {
                e.seq != i as i64 + 1
                    || e.kind != kind
                    || e.generation != 1
                    || e.operation != setup.id
            })
    {
        return Err("rejection setup already resolved or changed".into());
    }
    let state = pair_recovery::parse_rejection(&evidence.text, role, token)?;
    let prefix: [u8; 32] = Sha256::digest(evidence.text.as_bytes()).into();
    let mut lab = Lab::resume_rejection(&state, evidence).await?;
    db.complete(&run, setup.id, &prefix).map_err(failed)?;
    let dispose = db.submit(&run, "dispose", &prefix).map_err(failed)?;
    db.dispatch(&run, dispose.id, || lab.cleanup())
        .map_err(failed)?
        .await?;
    db.complete(&run, dispose.id, b"empty").map_err(failed)?;
    let restores = lab.restore_dispatches()?;
    if restores != 2 {
        return Err("unexpected restore count".into());
    }
    Ok(
        json!({"schema":"tomo.rejection.v1","rejected":role,"generation":run.generation(),"restore_dispatches":restores,"inventory_empty":true}),
    )
}
