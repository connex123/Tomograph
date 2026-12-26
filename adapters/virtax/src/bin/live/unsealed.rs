//! Recover an interrupted setup without a sealed aggregate receipt.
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
pub async fn drive(arm: bool, restore: bool, role: &str) -> Result<Value> {
    let (kind, scope, path, count) = match (restore, role) {
        (true, "restore" | "timeout" | "full" | "sqlite" | "transport" | "hidden" | "twice") => {
            ("unsealed", "unsealed-v1", "unsealed.sqlite", 1)
        }
        (false, "a" | "b") => ("rejection", "rejection-v1", "rejection.sqlite", 2),
        _ => return Err("unsupported interruption boundary".into()),
    };
    if !cfg!(feature = "fault-drills")
        && ((arm && matches!(role, "sqlite" | "transport")) || matches!(role, "hidden" | "twice"))
    {
        return Err("explicit fault-drills build required".into());
    }
    let failed = || format!("{kind} journal unavailable or inconsistent");
    if fs::metadata(".").map_err(|_| failed())?.mode() & 0o077 != 0 {
        return Err("private directory required".into());
    }
    let endpoint = std::env::var("VIRTAX_API").map_err(|_| "missing endpoint")?;
    let spec = if restore {
        json!([
            scope,
            endpoint,
            BUILD,
            tomo_inventory::RULES,
            IMAGE,
            role,
            "exec sleep 1800",
            512,
            1
        ])
    } else {
        json!([
            scope,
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
    };
    let policy: [u8; 32] = Sha256::digest(spec.to_string()).into();
    let path = Path::new(path);
    if arm {
        File::options()
            .create_new(true)
            .write(true)
            .mode(0o600)
            .open(path)
            .map_err(|_| failed())?;
    }
    let meta = path.symlink_metadata().map_err(|_| failed())?;
    if !meta.is_file() || meta.nlink() != 1 || meta.mode() & 0o077 != 0 || (!arm && meta.len() == 0)
    {
        return Err(failed());
    }
    let mut db = Journal::open(path).map_err(|_| failed())?;
    let run = db
        .begin_run("tomograph-lab", scope, &policy)
        .map_err(|_| failed())?;
    let digest = |token: &str| -> [u8; 32] {
        Sha256::digest([policy.as_slice(), token.as_bytes()].concat()).into()
    };
    if arm {
        let token = native::token()?;
        let setup = db
            .submit(&run, "setup", &digest(&token))
            .map_err(|_| failed())?;
        let mut lab = Lab::connect_with(token).await?;
        if matches!(role, "timeout" | "full" | "sqlite" | "transport") {
            db.dispatch(&run, setup.id, || lab.interrupt_restore(role))
                .map_err(|_| failed())?
                .await?;
            return Err("restore fault did not fire".into());
        }
        if restore {
            db.dispatch(&run, setup.id, || lab.interrupt_at("lost_restore"))
                .map_err(|_| failed())?
                .await?;
            // The SDK returned success. No receipt, marker, or aggregate seal
            // may be written between that response and process termination.
            // SAFETY: raise takes a valid signal and targets this process only.
            unsafe {
                libc::raise(libc::SIGKILL);
            }
            return Err("missed restore interruption".into());
        }
        db.dispatch(&run, setup.id, || lab.reject_one(role))
            .map_err(|_| failed())?
            .await?;
        // No setup completion or separately sealed evidence before this kill.
        File::create_new("ready-for-kill")
            .and_then(|f| f.sync_all())
            .map_err(|_| failed())?;
        tokio::time::sleep(Duration::from_secs(90)).await;
        return Err("missed rejection interruption".into());
    }
    let evidence = Receipts::open(32768)?;
    let first: Value =
        serde_json::from_str(evidence.text.lines().next().ok_or("missing inventory")?)
            .map_err(|_| failed())?;
    let token = first["details"]["run_token"]
        .as_str()
        .ok_or("missing run token")?;
    let setup = db
        .lookup(&run, "setup", &digest(token))
        .map_err(|_| failed())?;
    let events = db.events_after(&run, 0).map_err(|_| failed())?;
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
        return Err(format!("{kind} setup already resolved or changed"));
    }

    // Bind setup to the original 14 events even if a previous recovery
    // appended its receipt and observation before dying.
    let resumed = restore && role != "full" && evidence.text.lines().count() == 16;
    let prefix: [u8; 32] = if resumed {
        if run.generation() < 3 {
            return Err("unexpected recovered prefix".into());
        }
        let original = evidence
            .text
            .split_inclusive('\n')
            .take(14)
            .collect::<String>();
        Sha256::digest(original.as_bytes()).into()
    } else {
        Sha256::digest(evidence.text.as_bytes()).into()
    };
    let mut lab = if role == "full" {
        Lab::resume_full(token, evidence).await?
    } else if resumed {
        Lab::resume_resolved(token, evidence).await?
    } else if restore {
        let checkpoint = super::fork::parse(&evidence.text, "lost_restore")?;
        if role == "hidden" && run.generation() == 2 {
            Lab::refuse_hidden(&checkpoint, token, evidence).await?
        } else {
            Lab::resume_fork(&checkpoint, token, evidence).await?
        }
    } else {
        let state = pair_recovery::parse_rejection(&evidence.text, role, token)?;
        Lab::resume_rejection(&state, evidence).await?
    };
    let restores = lab.restore_dispatches()?;
    if restores != count {
        return Err("unexpected restore count".into());
    }
    if role == "twice" && run.generation() == 2 {
        // The original restore is now settled. No aggregate setup completion
        // or disposal has been written. SAFETY: SIGKILL targets this process.
        unsafe {
            libc::raise(libc::SIGKILL);
        }
        return Err("missed recovery interruption".into());
    }
    db.complete(&run, setup.id, &prefix).map_err(|_| failed())?;
    let dispose = db.submit(&run, "dispose", &prefix).map_err(|_| failed())?;
    db.dispatch(&run, dispose.id, || lab.cleanup())
        .map_err(|_| failed())?
        .await?;
    db.complete(&run, dispose.id, b"empty")
        .map_err(|_| failed())?;
    if restore {
        return Ok(
            json!({"schema":"tomo.unsealed.v1","cut":role,"generation":run.generation(),"restore_dispatches":restores,"inventory_empty":true}),
        );
    }
    Ok(
        json!({"schema":"tomo.rejection.v1","rejected":role,"generation":run.generation(),"restore_dispatches":restores,"inventory_empty":true}),
    )
}
