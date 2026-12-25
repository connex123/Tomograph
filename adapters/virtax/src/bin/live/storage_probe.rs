//! Measure cluster-wide pool accounting across a bounded series of retained
//! Points. "quiet" means no driver write, not proof the guest wrote nothing.
use super::{Lab, Result, exec};
use serde_json::{Value, json};
use std::time::{Duration, Instant};
use tokio::time::{sleep, timeout};
use virtax::Exec;

async fn sample(lab: &Lab) -> Result<u64> {
    let t = lab
        .client
        .totals()
        .await
        .map_err(|_| "pool counters unavailable")?;
    let pool = t.pool.get();
    let used = t.pool_used.get();
    if t.workers != 1 || t.machines > 1 || pool.saturating_sub(used) < 8 * 1024 * 1024 * 1024 {
        return Err("insufficient headroom or unexpected lab inventory".into());
    }
    Ok(used)
}

async fn series(lab: &mut Lab) -> Result<Value> {
    let before = sample(lab).await?;
    let id = lab.parent("exec sleep 1200").await?;
    let mut rows = Vec::new();
    let mut previous = None;
    for index in 0..8 {
        let write = index == 0 || index == 4;
        if write {
            // Two distinct 16 MiB files. Verify content after the series.
            let script = format!(
                "dd if=/dev/urandom of=/block{index} bs=1048576 count=16 2>/dev/null && sha256sum /block{index} >/block{index}.sha && sync"
            );
            exec(&lab.client, &id, Exec::new(["sh", "-ec", &script]), vec![]).await?;
        }
        let start = Instant::now();
        if index == 0 {
            lab.capture(&id).await?;
        } else {
            lab.capture_next(&id).await?;
        }
        let ready_us = start.elapsed().as_micros();
        sleep(Duration::from_secs(2)).await;
        let used = sample(lab).await?;
        rows.push(json!({"capture":index+1,"write_mib":if write{16}else{0},"ready_us":ready_us,
            "pool_used_bytes":used,"delta_bytes":previous.map(|v:u64| i128::from(used)-i128::from(v))}));
        previous = Some(used);
    }
    let out = exec(
        &lab.client,
        &id,
        Exec::new([
            "sh",
            "-ec",
            "sha256sum -c /block0.sha && sha256sum -c /block4.sha",
        ]),
        vec![],
    )
    .await?;
    if out != b"/block0: OK\n/block4: OK\n" {
        return Err("parent file check failed".into());
    }
    Ok(
        json!({"schema":"tomo.pool.v1","build":tomo_inventory::BUILD,"rules":tomo_inventory::RULES,
        "sdk":tomo_inventory::SDK,"pool_used_before":before,"captures":rows,"parent_files_checked":true}),
    )
}

pub async fn run() -> Result<Value> {
    let mut lab = timeout(Duration::from_secs(30), Lab::connect())
        .await
        .map_err(|_| "connect deadline")??;
    let outcome = timeout(Duration::from_secs(420), series(&mut lab)).await;
    timeout(Duration::from_secs(240), lab.cleanup())
        .await
        .map_err(|_| "cleanup deadline, check private receipts")??;
    let mut data = outcome.map_err(|_| "capture deadline")??;
    data["inventory_empty"] = json!(true);
    Ok(data)
}
