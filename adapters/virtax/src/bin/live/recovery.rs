//! Bounded fault campaign for a single, exclusive disposable parent.
//! A partial receipt or an uncertain removal requires manual reconciliation.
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
use tomo_journal::{
    Journal,
    recovery::{Candidate, Evidence, Plan, Status},
};

const DB: &str = "crash.sqlite";
const WORKER: &str = "exec sleep 1800";
fn storage(_: impl std::fmt::Debug) -> String {
    "private recovery state unavailable or conflicting".into()
}

fn receipts(log: &str) -> Result<(String, String)> {
    if log.len() > 16384 || !log.ends_with('\n') {
        return Err("incomplete receipt".into());
    }
    let rows = log
        .lines()
        .map(serde_json::from_str::<Value>)
        .collect::<std::result::Result<Vec<_>, _>>()
        .map_err(storage)?;
    let expected = [
        ("observed", "inventory"),
        ("intent", "import_image"),
        ("receipt", "import_image"),
        ("observed", "disk_ready"),
        ("intent", "boot"),
        ("receipt", "boot"),
        ("observed", "running"),
    ];
    if rows.len() != expected.len()
        || rows
            .iter()
            .zip(expected)
            .any(|(r, (stage, action))| r["stage"] != stage || r["action"] != action)
    {
        return Err("ambiguous receipt history".into());
    }
    let d = |i: usize| &rows[i]["details"];
    let machine = d(5)["machine"].as_str().ok_or("missing machine")?;
    let disk = d(2)["disk"].as_str().ok_or("missing disk")?;
    if machine.is_empty()
        || disk.is_empty()
        || !tomo_inventory::matches_inventory(d(0))
        || d(1)["source"] != IMAGE
        || (1..7).any(|i| d(i)["role"] != "parent")
        || (2..7).any(|i| d(i)["disk"] != disk)
        || d(4)["restore"] != false
        || d(4)["point"] != Value::Null
        || d(6)["machine"] != machine
        || d(6)["nics"] != 0
    {
        return Err("inconsistent parent receipts".into());
    }
    Ok((machine.into(), disk.into()))
}

fn pending_disk(raw: &str) -> Result<String> {
    if raw.len() > 16384 || !raw.ends_with('\n') {
        return Err("incomplete boot log".into());
    }
    let rows = raw
        .lines()
        .map(serde_json::from_str::<Value>)
        .collect::<std::result::Result<Vec<_>, _>>()
        .map_err(storage)?;
    let stages = [
        ("observed", "inventory"),
        ("intent", "import_image"),
        ("receipt", "import_image"),
        ("observed", "disk_ready"),
        ("intent", "boot"),
    ];
    if rows.len() != 5
        || rows
            .iter()
            .zip(stages)
            .any(|(row, (stage, action))| row["stage"] != stage || row["action"] != action)
    {
        return Err("ambiguous receipt history".into());
    }
    let d = |n: usize| &rows[n]["details"];
    let disk = d(2)["disk"]
        .as_str()
        .filter(|x| !x.is_empty())
        .ok_or("missing disk receipt")?;
    if !tomo_inventory::matches_inventory(d(0))
        || d(1)["source"] != IMAGE
        || (1..5).any(|n| d(n)["role"] != "parent")
        || d(3)["disk"] != disk
        || d(4)["disk"] != disk
        || d(4)["restore"] != false
        || d(4).get("point") != Some(&Value::Null)
        || d(4).get("machine").is_some()
    {
        return Err("conflicting pending launch".into());
    }
    Ok(disk.to_string())
}

pub async fn drive(arm: bool, lost: bool) -> Result<Value> {
    if fs::metadata(".").map_err(storage)?.permissions().mode() & 0o077 != 0 {
        return Err("recovery directory must be private".into());
    }
    let endpoint = std::env::var("VIRTAX_API").map_err(storage)?;
    let scope = if lost {
        "lost-receipt-v1"
    } else {
        "parent-crash-v1"
    };
    let spec: [u8; 32] = Sha256::digest(
        serde_json::to_vec(&json!([scope, endpoint, BUILD, IMAGE, WORKER, 1, 512]))
            .map_err(storage)?,
    )
    .into();
    if arm {
        fs::OpenOptions::new()
            .create_new(true)
            .write(true)
            .mode(0o600)
            .open(DB)
            .map_err(storage)?;
    } else if !fs::symlink_metadata(DB).map_err(storage)?.is_file() {
        return Err("missing private database".into());
    }
    let mut db = Journal::open(DB).map_err(storage)?;
    let run = db
        .begin_run("tomograph-lab", scope, &spec)
        .map_err(storage)?;
    let plan = Plan {
        batch: "parent".into(),
        child: 1,
        step: "launch".into(),
        kind: "machine".into(),
        spec,
        budget: 1,
    };
    if arm {
        let effect = db.plan_effect(&run, &plan, 1).map_err(storage)?;
        let mut lab = Lab::connect_with(effect.owner.token).await?;
        lab.drop_boot_receipt = lost;
        db.dispatch_effect(&run, effect.owner.operation, |_| lab.parent(WORKER))
            .map_err(storage)?
            .await?;
        fs::File::create_new("ready-for-kill")
            .map_err(storage)?
            .sync_all()
            .map_err(storage)?;
        // Only the external test harness terminates the child. If it fails to
        // do so, the unresolved operation is still recoverable by the operator.
        tokio::time::sleep(Duration::from_secs(90)).await;
        return Err("fault harness missed the cut".into());
    }
    let mut effects = db.effects(&run, "parent").map_err(storage)?;
    if effects.len() != 1 {
        return Err("expected a single parent intent".into());
    }
    let effect = effects.pop().ok_or("no effect")?;
    if effect.plan != plan
        || effect.attempt != 1
        || !matches!(effect.status, Status::Unknown | Status::Ready)
    {
        return Err("not an eligible parent launch".into());
    }
    let evidence = super::receipts::Receipts::open(16384)?;
    let log = &evidence.text;
    let (machine, disk) = if lost {
        let disk = pending_disk(log)?;
        (
            Lab::discover_parent(&disk, &effect.owner.token).await?,
            disk,
        )
    } else {
        receipts(log)?
    };
    let mut lab = Lab::resume(&machine, &disk, &effect.owner.token, evidence).await?;
    let candidate = Candidate {
        id: machine.clone(),
        owner: Some(effect.owner.clone()),
        kind: "machine".into(),
        spec,
        ready: true,
    };
    let verified = db
        .reconcile(
            &run,
            effect.owner.operation,
            Evidence::Inventory(vec![candidate]),
        )
        .map_err(storage)?;
    if verified.status != Status::Ready
        || verified.observed.len() != 1
        || !verified.observed.contains(&machine)
    {
        return Err("unconfirmed parent identity".into());
    }
    if lost {
        lab.record(
            "receipt",
            "boot",
            json!({"role":"parent","disk":disk,"machine":machine,"recovered":true}),
        )?;
        lab.record(
            "observed",
            "running",
            json!({"role":"parent","disk":disk,"machine":machine,"nics":0}),
        )?;
    }
    let digest = Sha256::digest(
        serde_json::to_vec(&json!(["cleanup", machine, disk, effect.owner.token]))
            .map_err(storage)?,
    )
    .into();
    let cleanup = db
        .submit(&run, "dispose-parent", &digest)
        .map_err(storage)?;
    db.dispatch(&run, cleanup.id, || lab.cleanup())
        .map_err(storage)?
        .await?;
    db.complete(&run, cleanup.id, b"empty").map_err(storage)?;
    let dispatches = db
        .events_after(&run, 0)
        .map_err(storage)?
        .iter()
        .filter(|e| e.operation == effect.owner.operation && e.kind == "dispatch")
        .count();
    if dispatches != 1 {
        return Err("launch dispatch count mismatch".into());
    }
    Ok(
        json!({"schema":if lost{"tomo.lost-receipt.v1"}else{"tomo.parent-recovery.v1"},"generation":run.generation(),"launch_dispatches":dispatches,"inventory_empty":true,"reconciled":true}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn pending_boot_requires_an_exact_disk_chain() {
        let mut rows = vec![
            json!({"stage":"observed","action":"inventory","details":{"build":BUILD,"rules":tomo_inventory::RULES,"empty_reads":2}}),
            json!({"stage":"intent","action":"import_image","details":{"role":"parent","source":IMAGE}}),
            json!({"stage":"receipt","action":"import_image","details":{"role":"parent","disk":"d1"}}),
            json!({"stage":"observed","action":"disk_ready","details":{"role":"parent","disk":"d1"}}),
            json!({"stage":"intent","action":"boot","details":{"role":"parent","disk":"d1","point":null,"restore":false}}),
        ];
        let encode = |rows: &[Value]| {
            rows.iter()
                .map(Value::to_string)
                .collect::<Vec<_>>()
                .join("\n")
                + "\n"
        };
        let text = encode(&rows);
        assert_eq!(pending_disk(&text).unwrap(), "d1");
        assert!(receipts(&text).is_err());
        for (i, _) in text.char_indices() {
            assert!(pending_disk(&text[..i]).is_err());
        }
        rows[4]["details"]["disk"] = json!("other");
        assert!(pending_disk(&encode(&rows)).is_err());
        rows[4]["details"]["disk"] = json!("d1");
        rows[4]["details"]["machine"] = json!("m1");
        assert!(pending_disk(&encode(&rows)).is_err());
    }
    #[test]
    fn partial_and_reordered_logs_fail_closed() {
        let mut rows = vec![];
        for (stage, action) in [
            ("observed", "inventory"),
            ("intent", "import_image"),
            ("receipt", "import_image"),
            ("observed", "disk_ready"),
            ("intent", "boot"),
            ("receipt", "boot"),
            ("observed", "running"),
        ] {
            rows.push(json!({"stage":stage,"action":action,"details":{"build":BUILD,"rules":tomo_inventory::RULES,"empty_reads":2,"role":"parent","source":IMAGE,"disk":"disk1","machine":"machine1","point":null,"restore":false,"nics":0}}).to_string());
        }
        let log = rows.join("\n") + "\n";
        assert!(receipts(&log).is_ok());
        for (offset, _) in log.char_indices() {
            assert!(receipts(&log[..offset]).is_err());
        }
        for idx in 0..6 {
            let mut reordered = rows.clone();
            reordered.swap(idx, idx + 1);
            assert!(receipts(&(reordered.join("\n") + "\n")).is_err());
        }
        assert!(receipts(&log.replace("parent", "alien")).is_err());
        assert!(receipts(&log.replace("disk1", "")).is_err());
    }
}
