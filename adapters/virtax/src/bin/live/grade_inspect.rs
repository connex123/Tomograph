//! Read-only ownership check for the two fresh grading boots. The caller
//! holds the exclusive lab lock and has verified the interrupted journal.
use super::{Result, grade_recovery::State};
use std::{collections::BTreeMap, time::Duration};
use tokio::time::{sleep, timeout};
use virtax::{Bytes, Client, Disk, DiskState, Kind, Machine, Phase};

const CONFLICT: &str = "grading inventory conflict";
const ROLES: [&str; 2] = ["gradeleft", "graderight"];

pub(super) fn retained(cut: usize) -> Result<usize> {
    match cut {
        14 | 15 => Ok(2),
        // The right machine's removal receipt is durable. Both imported
        // disks still belong to this run and are removed after the left VM.
        19 => Ok(1),
        _ => Err("unsupported grading interruption".into()),
    }
}

fn owns(token: &str, role: &str, name: &str, labels: &BTreeMap<String, String>) -> bool {
    name == format!("tomo-{role}")
        && labels.len() == 2
        && labels.get("tomo-run").is_some_and(|v| v == token)
        && labels.get("tomo").is_some_and(|v| v == role)
}

// Match by identity, never by list order. Reject duplicate rows even if the
// total count matches, and reject a reappearing retired machine.
fn slots<'a>(expected: &[String], seen: impl Iterator<Item = &'a str>) -> Result<Vec<usize>> {
    let mut slots = Vec::new();
    for id in seen {
        let i = expected.iter().position(|v| v == id).ok_or(CONFLICT)?;
        if slots.contains(&i) {
            return Err(CONFLICT.into());
        }
        slots.push(i);
    }
    if slots.len() != expected.len() {
        return Err(CONFLICT.into());
    }
    Ok(slots)
}

async fn read(client: &Client, state: &State) -> Result<(Vec<Machine>, Vec<Disk>)> {
    tomo_inventory::require_runtime(
        &client
            .version()
            .await
            .map_err(|_| "grading version unavailable")?,
    )?;
    let mut machines = client
        .machines()
        .list()
        .await
        .map_err(|_| "grading machines unavailable")?;
    let mut disks = client
        .disks()
        .list()
        .await
        .map_err(|_| "grading disks unavailable")?;
    if !client
        .points()
        .list()
        .await
        .map_err(|_| "grading Points unavailable")?
        .is_empty()
        || !client
            .networks()
            .list()
            .await
            .map_err(|_| "grading networks unavailable")?
            .is_empty()
    {
        return Err(CONFLICT.into());
    }
    let remaining = &state.machines[..retained(state.cut)?];
    let indices = slots(remaining, machines.iter().map(|m| m.id.as_str()))?;
    for (m, i) in machines.iter().zip(indices) {
        if !owns(&state.token, ROLES[i], &m.name, &m.labels)
            || m.shape.kind != Kind::Oci
            || m.shape.cpus != 1
            || m.shape.memory != Bytes::mib(512)
            || m.shape.devices.len() != 1
            || !m
                .shape
                .blocks()
                .any(|b| b.is_boot() && b.disk.as_str() == state.disks[i])
            || m.phase != Phase::Running
            || m.wanted != Phase::Running
            || m.on.is_none()
            || m.from.is_some()
            || m.moving.is_some()
            || m.arriving.is_some()
            || m.called_off.is_some()
        {
            return Err(CONFLICT.into());
        }
    }
    let indices = slots(&state.disks, disks.iter().map(|d| d.id.as_str()))?;
    for (d, i) in disks.iter().zip(indices) {
        if !owns(&state.token, ROLES[i], &d.name, &d.labels)
            || !matches!(d.state, DiskState::Ready)
            || d.frozen
            || d.doubtful.is_some()
        {
            return Err(CONFLICT.into());
        }
    }
    machines.sort_by(|a, b| a.id.cmp(&b.id));
    disks.sort_by(|a, b| a.id.cmp(&b.id));
    Ok((machines, disks))
}

pub(super) async fn inspect(client: &Client, state: &State) -> Result<()> {
    timeout(Duration::from_secs(45), async {
        let first = read(client, state).await?;
        sleep(Duration::from_millis(250)).await;
        if first != read(client, state).await? {
            return Err(CONFLICT.into());
        }
        Ok(())
    })
    .await
    .map_err(|_| "grading inspection deadline")?
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_receipted_removal_shrinks_the_machine_set() {
        let ids = ["left".to_string(), "right".to_string()];
        for cut in [14, 15] {
            let live = &ids[..retained(cut).unwrap()];
            assert_eq!(slots(live, ["right", "left"].into_iter()).unwrap(), [1, 0]);
            for seen in [
                &["left"][..],
                &["left", "left"],
                &["left", "right", "other"],
                &["other", "right"],
            ] {
                assert!(slots(live, seen.iter().copied()).is_err());
            }
        }
        let live = &ids[..retained(19).unwrap()];
        assert_eq!(slots(live, ["left"].into_iter()).unwrap(), [0]);
        assert!(slots(live, ["right"].into_iter()).is_err());
        assert!(slots(live, ["left", "right"].into_iter()).is_err());
        for cut in [0, 13, 16, 17, 18, 20] {
            assert!(retained(cut).is_err());
        }
    }

    #[test]
    fn exact_run_and_role_required() {
        let mut labels = BTreeMap::from([
            ("tomo-run".into(), "run".into()),
            ("tomo".into(), "gradeleft".into()),
        ]);
        assert!(owns("run", "gradeleft", "tomo-gradeleft", &labels));
        assert!(!owns("foreign", "gradeleft", "tomo-gradeleft", &labels));
        assert!(!owns("run", "graderight", "tomo-graderight", &labels));
        assert!(!owns("run", "gradeleft", "tomo-graderight", &labels));
        labels.insert("other".into(), "unexpected".into());
        assert!(!owns("run", "gradeleft", "tomo-gradeleft", &labels));
    }
}
