//! Fence the completed three-Point proof before resuming with Inspector copies.
//! The operator holds the exclusive lab lock across both reads and all effects.
use super::{Result, platform::PROOF_ROLES};
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    time::Duration,
};
use virtax::{Bytes, Client, Disk, DiskState, Kind, Machine, Phase, Point, PointState, Shape};

const INVALID: &str = "unexpected pre-inspection branch evidence";
const CONFLICT: &str = "retained branch graph changed";

pub(super) struct Expected<'a> {
    pub token: &'a str,
    // Parent, A, B, cold, late restore. The first three own the Points in order.
    pub machines: [(&'a str, &'a str); 5],
    pub points: [(&'a str, &'a str); 3],
}

#[derive(PartialEq, Eq)]
struct Snapshot {
    machines: Vec<Machine>,
    disks: Vec<Disk>,
    points: Vec<Point>,
}

fn owns(labels: &BTreeMap<String, String>, token: &str, role: &str) -> bool {
    labels.len() == 2
        && labels.get("tomo-run").map(String::as_str) == Some(token)
        && labels.get("tomo").map(String::as_str) == Some(role)
}

fn single_boot(shape: &Shape) -> bool {
    shape.kind == Kind::Oci
        && shape.cpus == 1
        && shape.memory == Bytes::mib(512)
        && shape.devices.len() == 1
        && shape.blocks().any(|b| b.is_boot())
}

// Match the exact ID set, including multiplicity. Return the role for each
// resource independently of the order in which the provider listed it.
fn slots<'a>(expected: &[&str], actual: impl Iterator<Item = &'a str>) -> Result<Vec<usize>> {
    let mut result = Vec::with_capacity(expected.len());
    for id in actual {
        let i = expected.iter().position(|s| *s == id).ok_or(CONFLICT)?;
        if result.contains(&i) {
            return Err(CONFLICT.into());
        }
        result.push(i);
    }
    if result.len() != expected.len() {
        return Err(CONFLICT.into());
    }
    Ok(result)
}

impl<'a> Expected<'a> {
    pub fn from_trace(trace: &'a [Value]) -> Result<Self> {
        if trace.len() != 56 {
            return Err(INVALID.into());
        }
        let token = trace[0]["details"]["run_token"].as_str().ok_or(INVALID)?;
        if token.len() != 32
            || !token
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
        {
            return Err(INVALID.into());
        }
        let mut seen = BTreeSet::new();
        let mut id = |index: usize, key: &str| -> Result<&'a str> {
            let s = trace[index]["details"][key].as_str().ok_or(INVALID)?;
            if !(1..=128).contains(&s.len())
                || !s
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
                || !seen.insert(s)
            {
                return Err(INVALID.into());
            }
            Ok(s)
        };
        let mut machines = [("", ""); 5];
        let mut points = [("", ""); 3];
        for (slot, index) in [6, 16, 22, 28, 41].into_iter().enumerate() {
            let row = &trace[index];
            if row["stage"] != "observed"
                || row["action"] != "running"
                || row["details"]["role"] != PROOF_ROLES[slot]
                || row["details"]["nics"] != 0
            {
                return Err(INVALID.into());
            }
            machines[slot] = (id(index, "machine")?, id(index, "disk")?);
        }
        for (slot, index) in [10, 51, 55].into_iter().enumerate() {
            if trace[index]["stage"] != "observed" || trace[index]["action"] != "point_ready" {
                return Err(INVALID.into());
            }
            points[slot] = (id(index, "point")?, id(index, "frozen_boot")?);
        }
        Ok(Self {
            token,
            machines,
            points,
        })
    }

    fn machine(&self, m: &Machine, slot: usize) -> bool {
        let role = PROOF_ROLES[slot];
        // 'from' describes the next start. A running restore may have cleared it.
        let source = matches!(role, "a" | "b" | "d").then_some(self.points[0].0);
        owns(&m.labels, self.token, role)
            && m.name == format!("tomo-{role}")
            && m.from.as_ref().is_none_or(|id| Some(id.as_str()) == source)
            && m.phase == Phase::Running
            && m.wanted == Phase::Running
            && m.on.is_some()
            && m.moving.is_none()
            && m.arriving.is_none()
            && m.called_off.is_none()
            && single_boot(&m.shape)
            && m.shape
                .blocks()
                .any(|b| b.disk.as_str() == self.machines[slot].1)
    }

    fn point(&self, p: &Point, slot: usize) -> bool {
        owns(&p.labels, self.token, "origin")
            && p.name == format!("tomo-origin-{slot}")
            && p.of.as_str() == self.machines[slot].0
            && p.disk("boot").map(|id| id.as_str()) == Some(self.points[slot].1)
            && p.disks.len() == 1
            && single_boot(&p.shape)
            && matches!(p.state, PointState::Ready)
            && p.doubtful.is_none()
    }

    fn disk(&self, d: &Disk, slot: usize) -> bool {
        if d.doubtful.is_some() || !matches!(d.state, DiskState::Ready) || d.size.whole() == 0 {
            return false;
        }
        // The provider creates frozen disks. Their authority is the unique
        // boot entry in the corresponding owned Point, not a writable label.
        match PROOF_ROLES.get(slot) {
            Some(role) => {
                !d.frozen && d.name == format!("tomo-{role}") && owns(&d.labels, self.token, role)
            }
            None => d.frozen,
        }
    }

    async fn read(&self, client: &Client) -> Result<Snapshot> {
        tomo_inventory::require_runtime(&client.version().await.map_err(|_| CONFLICT)?)?;
        let mut machines = client.machines().list().await.map_err(|_| CONFLICT)?;
        let mut disks = client.disks().list().await.map_err(|_| CONFLICT)?;
        let mut points = client.points().list().await.map_err(|_| CONFLICT)?;
        if !client
            .networks()
            .list()
            .await
            .map_err(|_| CONFLICT)?
            .is_empty()
        {
            return Err(CONFLICT.into());
        }
        let mut boots = self.machines.map(|(_, boot)| boot).to_vec();
        boots.extend(self.points.map(|(_, frozen)| frozen));
        let m = slots(
            &self.machines.map(|x| x.0),
            machines.iter().map(|x| x.id.as_str()),
        )?;
        let p = slots(
            &self.points.map(|x| x.0),
            points.iter().map(|x| x.id.as_str()),
        )?;
        let d = slots(&boots, disks.iter().map(|x| x.id.as_str()))?;
        if !machines.iter().zip(m).all(|(vm, i)| self.machine(vm, i))
            || !points.iter().zip(p).all(|(point, i)| self.point(point, i))
            || !disks.iter().zip(d).all(|(disk, i)| self.disk(disk, i))
        {
            return Err(CONFLICT.into());
        }
        machines.sort_by(|a, b| a.id.cmp(&b.id));
        disks.sort_by(|a, b| a.id.cmp(&b.id));
        points.sort_by(|a, b| a.id.cmp(&b.id));
        Ok(Snapshot {
            machines,
            disks,
            points,
        })
    }

    pub async fn inspect(&self, client: &Client) -> Result<()> {
        tokio::time::timeout(Duration::from_secs(60), async {
            let first = self.read(client).await?;
            tokio::time::sleep(Duration::from_millis(250)).await;
            if self.read(client).await? != first {
                return Err(CONFLICT.into());
            }
            Ok(())
        })
        .await
        .map_err(|_| "branch inventory deadline")?
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn capture_graph_keeps_all_three_points_and_five_boot_pairs_separate() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/removal.json"
        ))
        .unwrap();
        for arm in ["positive", "negative"] {
            let rows = bundle[arm].as_array().unwrap();
            let prefix = &rows[..56];
            let graph = Expected::from_trace(prefix).unwrap();
            assert_eq!(
                graph.machines,
                [
                    ("r02", "r01"),
                    ("r06", "r05"),
                    ("r08", "r07"),
                    ("r10", "r09"),
                    ("r12", "r11")
                ]
            );
            assert_eq!(
                graph.points,
                [("r03", "r04"), ("r13", "r14"), ("r15", "r16")]
            );
            assert!(Expected::from_trace(&prefix[..55]).is_err());
            assert!(Expected::from_trace(&rows[..57]).is_err());
            for (n, key, wrong) in [
                (6, "machine", json!("r08")),
                (16, "role", json!("b")),
                (22, "disk", json!("r04")),
                (28, "nics", json!(1)),
                (41, "machine", json!("")),
                (51, "point", json!("r03")),
                (55, "frozen_boot", json!("r14")),
            ] {
                let mut changed = prefix.to_vec();
                changed[n]["details"][key] = wrong;
                assert!(Expected::from_trace(&changed).is_err());
            }
        }
    }

    #[test]
    fn exact_identity_sets_allow_reordering_only() {
        let ids = ["parent", "a", "b"];
        assert_eq!(
            slots(&ids, ["b", "parent", "a"].into_iter()).unwrap(),
            [2, 0, 1]
        );
        for actual in [
            vec!["parent", "b"],
            vec!["parent", "a", "a"],
            vec!["parent", "foreign", "b"],
            vec!["parent", "a", "b", "other"],
        ] {
            assert!(slots(&ids, actual.into_iter()).is_err());
        }
    }

    #[test]
    fn ownership_needs_exact_run_and_role() {
        let mut labels = BTreeMap::from([
            ("tomo-run".into(), "token".into()),
            ("tomo".into(), "a".into()),
        ]);
        assert!(owns(&labels, "token", "a"));
        assert!(!owns(&labels, "other", "a"));
        assert!(!owns(&labels, "token", "b"));
        labels.insert("unexpected".into(), "x".into());
        assert!(!owns(&labels, "token", "a"));
    }
}
