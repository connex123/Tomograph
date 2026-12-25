//! Read-only recovery check. Caller holds the exclusive lab lock across inspection
//! and disposal. Two matching reads alone cannot prevent concurrent mutations.
use std::{collections::BTreeMap, time::Duration};
use virtax::{Client, Disk, DiskState, Kind, Machine, Phase};

fn owned(labels: &BTreeMap<String, String>, token: &str) -> bool {
    !token.trim().is_empty()
        && labels.get("tomo").is_some_and(|s| s == "parent")
        && labels.get("tomo-run").is_some_and(|s| s == token)
}

async fn snapshot(
    client: &Client,
    machine: &str,
    disk: &str,
    token: &str,
) -> Result<(Machine, Disk, u32), String> {
    let version = client
        .version()
        .await
        .map_err(|_| "recovery version unavailable")?;
    if version.build != "d9ad17fef3331ffd"
        || !version.differing.is_empty()
        || version.raise.is_some()
    {
        return Err("unexpected cluster version during recovery".into());
    }
    let machines = client
        .machines()
        .list()
        .await
        .map_err(|_| "machine inventory unavailable")?;
    let disks = client
        .disks()
        .list()
        .await
        .map_err(|_| "disk inventory unavailable")?;
    let points = client
        .points()
        .list()
        .await
        .map_err(|_| "point inventory unavailable")?;
    let networks = client
        .networks()
        .list()
        .await
        .map_err(|_| "network inventory unavailable")?;
    if !points.is_empty() || !networks.is_empty() || disks.len() != 1 || machines.len() != 1 {
        return Err("unexpected resources in recovery inventory".into());
    }
    let m = machines.into_iter().next().ok_or("missing parent")?;
    let d = disks.into_iter().next().ok_or("missing boot disk")?;
    if m.id.as_str() != machine
        || d.id.as_str() != disk
        || !owned(&m.labels, token)
        || !owned(&d.labels, token)
    {
        return Err("recovery identity or ownership mismatch".into());
    }
    if m.phase != Phase::Running
        || m.wanted != Phase::Running
        || m.on.is_none()
        || m.moving.is_some()
        || m.arriving.is_some()
        || m.called_off.is_some()
        || m.from.is_some()
        || m.shape.kind != Kind::Oci
    {
        return Err("parent is not a stable running OCI machine".into());
    }
    if m.shape.devices.len() != 1
        || m.shape.nets().next().is_some()
        || !m.shape.blocks().any(|b| b.is_boot() && b.disk == d.id)
        || !matches!(d.state, DiskState::Ready)
        || d.frozen
        || d.doubtful.is_some()
    {
        return Err("recovery boot disk or network mismatch".into());
    }
    Ok((m, d, version.rules))
}

pub async fn inspect(
    client: &Client,
    machine: &str,
    disk: &str,
    token: &str,
) -> Result<(), String> {
    if machine.trim().is_empty()
        || disk.trim().is_empty()
        || machine == disk
        || token.trim().is_empty()
    {
        return Err("incomplete recovery receipt".into());
    }
    tokio::time::timeout(Duration::from_secs(30), async {
        let first = snapshot(client, machine, disk, token).await?;
        if snapshot(client, machine, disk, token).await? != first {
            return Err("recovery inventory changed during inspection".into());
        }
        Ok(())
    })
    .await
    .map_err(|_| "recovery inspection deadline exceeded")?
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn role_and_run_must_both_match() {
        let mut labels = BTreeMap::from([("tomo".into(), "parent".into())]);
        assert!(!owned(&labels, "run"));
        labels.insert("tomo-run".into(), "run".into());
        assert!(owned(&labels, "run"));
        assert!(!owned(&labels, "other"));
        labels.insert("tomo".into(), "child".into());
        assert!(!owned(&labels, "run"));
    }
}
