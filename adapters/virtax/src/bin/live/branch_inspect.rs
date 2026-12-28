//! Fence the three-Point proof and any retained first Inspector before resuming.
//! The operator holds the exclusive lab lock across both reads and all effects.
use super::{
    Result,
    platform::{OwnedMachine, PROOF_ROLES},
};
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    time::Duration,
};
use virtax::{Bytes, Client, Disk, DiskState, Kind, Machine, Phase, Point, PointState, Shape};

const INVALID: &str = "unexpected retained branch evidence";
const CONFLICT: &str = "retained branch graph changed";

pub(super) struct Expected<'a> {
    pub token: &'a str,
    // Parent, A, B, cold, late restore. The first three own the Points in order.
    pub machines: [(&'a str, &'a str); 5],
    pub points: [(&'a str, &'a str); 3],
    pub inspector: Option<FirstInspector<'a>>,
}

pub(super) struct FirstInspector<'a> {
    pub id: &'a str,
    // Provider disk order for cleanup must be boot, left, right, irrespective
    // of the device names assigned inside the guest or the API list order.
    pub disks: [&'a str; 3],
    // None requires absence after the removal dispatch.
    phase: Option<Phase>,
    // Disks retire from the end. The suffix includes any pending removal
    // and must be absent from both inventories.
    pub retained_disks: usize,
    // Sizes from the guest exist only for a completed file check.
    sampled: Option<[u64; 3]>,
}

impl FirstInspector<'_> {
    pub fn copy_sizes(&self) -> Option<[u64; 2]> {
        self.sampled.map(|[_, left, right]| [left, right])
    }

    fn sample(check: &Value) -> Result<[u64; 3]> {
        if check["stage"] != "observed"
            || check["action"] != "file_check"
            || check["details"]["round"] != 1
        {
            return Err(INVALID.into());
        }
        let attachment = &check["details"]["attachment"];
        let [before, after] = attachment["readings"]
            .as_array()
            .map(Vec::as_slice)
            .ok_or(INVALID)?
        else {
            return Err(INVALID.into());
        };
        let [left, right]: [u64; 2] =
            serde_json::from_value(attachment["expected_copy_bytes"].clone())
                .map_err(|_| INVALID)?;
        let sizes = [
            before["boot"]["bytes"].as_u64().ok_or(INVALID)?,
            left,
            right,
        ];
        if before != after
            || sizes.contains(&0)
            || before["left"]["bytes"] != left
            || before["right"]["bytes"] != right
        {
            return Err(INVALID.into());
        }
        Ok(sizes)
    }

    fn sizes_match(&self, sources: [&str; 2], actual: &BTreeMap<&str, u64>) -> bool {
        if self.retained_disks < self.disks.len() {
            let (retained, removed) = self.disks.split_at(self.retained_disks);
            return self.sampled.is_none()
                && removed.iter().all(|id| !actual.contains_key(id))
                && retained
                    .iter()
                    .chain(&sources)
                    .all(|id| actual.get(id).is_some_and(|size| *size > 0))
                && retained
                    .iter()
                    .skip(1)
                    .zip(sources)
                    .all(|(copy, source)| actual.get(copy) == actual.get(source));
        }
        let [Some(boot), Some(left), Some(right)] = self.disks.map(|id| actual.get(id).copied())
        else {
            return false;
        };
        let sizes = [boot, left, right];
        !sizes.contains(&0)
            && sources.map(|id| actual.get(id).copied()) == [Some(left), Some(right)]
            && self.sampled.is_none_or(|saved| saved == sizes)
    }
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
        if !matches!(trace.len(), 56 | 68..=70 | 72..=74 | 76 | 78) {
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
        let inspector = if trace.len() >= 68 {
            let running = &trace[67];
            if running["stage"] != "observed"
                || running["action"] != "running"
                || running["details"]["role"] != "inspector"
                || running["details"]["nics"] != 0
            {
                return Err(INVALID.into());
            }
            match trace.len() {
                70 => super::branch_recovery::validate_pending_stop_tail(trace)?,
                72 => super::branch_recovery::validate_pending_retirement_tail(trace)?,
                73 => super::branch_recovery::validate_retirement_tail(trace)?,
                74 | 76 | 78 => super::branch_recovery::validate_pending_disk_tail(trace)?,
                _ => {}
            }
            let first = FirstInspector {
                id: id(67, "machine")?,
                disks: [id(67, "disk")?, id(67, "left")?, id(67, "right")?],
                phase: match trace.len() {
                    68 | 69 => Some(Phase::Running),
                    70 => Some(Phase::Stopped),
                    _ => None,
                },
                retained_disks: match trace.len() {
                    74 => 2,
                    76 => 1,
                    78 => 0,
                    _ => 3,
                },
                sampled: if trace.len() == 69 {
                    Some(FirstInspector::sample(&trace[68])?)
                } else {
                    None
                },
            };
            if trace[59]["details"]["source"] != points[1].1
                || trace[62]["details"]["source"] != points[2].1
                || [58, 61, 64]
                    .into_iter()
                    .zip(first.disks)
                    .any(|(i, disk)| trace[i]["details"]["disk"] != disk)
            {
                return Err(INVALID.into());
            }
            Some(first)
        } else {
            None
        };
        Ok(Self {
            token,
            machines,
            points,
            inspector,
        })
    }

    fn matches_phase(&self, slot: usize, phase: Phase, wanted: Phase, assigned: bool) -> bool {
        let expected = if slot == PROOF_ROLES.len() {
            self.inspector.as_ref().and_then(|first| first.phase)
        } else {
            Some(Phase::Running)
        };
        expected == Some(phase) && phase == wanted && assigned == (phase == Phase::Running)
    }

    fn machine(&self, m: &Machine, slot: usize) -> bool {
        if !self.matches_phase(slot, m.phase, m.wanted, m.on.is_some())
            || m.moving.is_some()
            || m.arriving.is_some()
            || m.called_off.is_some()
        {
            return false;
        }
        if slot == PROOF_ROLES.len() {
            return self.inspector.as_ref().is_some_and(|first| {
                m.labels.len() == 2
                    && OwnedMachine::first_inspector(first.id, first.disks).confirms(m, self.token)
            });
        }
        let role = PROOF_ROLES[slot];
        // 'from' describes the next start. A running restore may have cleared it.
        let source = matches!(role, "a" | "b" | "d").then_some(self.points[0].0);
        owns(&m.labels, self.token, role)
            && m.name == format!("tomo-{role}")
            && m.from.as_ref().is_none_or(|id| Some(id.as_str()) == source)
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

    fn disks_match(&self, disks: &[Disk]) -> bool {
        let mut expected = BTreeMap::new();
        for ((_, boot), role) in self.machines.into_iter().zip(PROOF_ROLES) {
            expected.insert(boot, Some(role));
        }
        // Frozen disks are identified by the boot entry of an owned Point.
        for (_, frozen) in self.points {
            expected.insert(frozen, None);
        }
        if let Some(first) = &self.inspector {
            for (id, role) in first.disks.into_iter().take(first.retained_disks).zip([
                "inspector",
                "left",
                "right",
            ]) {
                expected.insert(id, Some(role));
            }
        }
        let mut sizes = BTreeMap::new();
        for disk in disks {
            let Some(role) = expected.remove(disk.id.as_str()) else {
                return false;
            };
            let Ok(size) = u64::try_from(disk.size.whole()) else {
                return false;
            };
            if disk.doubtful.is_some()
                || !matches!(disk.state, DiskState::Ready)
                || size == 0
                || disk.frozen != role.is_none()
                || role.is_some_and(|r| {
                    disk.name != format!("tomo-{r}") || !owns(&disk.labels, self.token, r)
                })
            {
                return false;
            }
            sizes.insert(disk.id.as_str(), size);
        }
        expected.is_empty()
            && self
                .inspector
                .as_ref()
                .is_none_or(|first| first.sizes_match([self.points[1].1, self.points[2].1], &sizes))
    }

    fn machine_ids(&self) -> Vec<&str> {
        let mut ids = self.machines.map(|x| x.0).to_vec();
        if let Some(first) = &self.inspector
            && first.phase.is_some()
        {
            ids.push(first.id);
        }
        ids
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
        let m = slots(&self.machine_ids(), machines.iter().map(|x| x.id.as_str()))?;
        let p = slots(
            &self.points.map(|x| x.0),
            points.iter().map(|x| x.id.as_str()),
        )?;
        if !machines.iter().zip(m).all(|(vm, i)| self.machine(vm, i))
            || !points.iter().zip(p).all(|(point, i)| self.point(point, i))
            || !self.disks_match(&disks)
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
    fn first_scan_retains_three_distinct_disks_in_serial_order() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/removal.json"
        ))
        .unwrap();
        for arm in ["positive", "negative"] {
            let rows = bundle[arm].as_array().unwrap();
            let prefix = &rows[..69];
            let graph = Expected::from_trace(prefix).unwrap();
            let first = graph.inspector.unwrap();
            assert_eq!(first.id, "r20");
            assert_eq!(first.disks, ["r17", "r18", "r19"]);
            assert_eq!(first.sampled, Some([10 * 1024 * 1024 * 1024; 3]));
            let running = Expected::from_trace(&rows[..68])
                .unwrap()
                .inspector
                .unwrap();
            assert_eq!(running.id, first.id);
            assert_eq!(running.disks, first.disks);
            assert_eq!(running.copy_sizes(), None);
            assert!(Expected::from_trace(&rows[..67]).is_err());
            assert!(Expected::from_trace(&rows[..70]).is_err());
            for (index, key, value) in [
                (59, "source", json!("r04")),
                (62, "source", json!("r14")),
                (61, "disk", json!("r19")),
                (67, "disk", json!("r01")),
                (67, "left", json!("r18-fake")),
                (67, "right", json!("r18")),
                (67, "machine", json!("r12")),
                (67, "nics", json!(1)),
                (68, "round", json!(2)),
            ] {
                let mut bad = prefix.to_vec();
                bad[index]["details"][key] = value;
                assert!(Expected::from_trace(&bad).is_err());
                if index < 68 {
                    assert!(Expected::from_trace(&bad[..68]).is_err());
                }
            }
            let mut bad = prefix.to_vec();
            bad[68]["details"]["attachment"]["expected_copy_bytes"][1] = json!(4096);
            assert!(Expected::from_trace(&bad).is_err());
        }
    }

    #[test]
    fn stop_requires_one_unassigned_stopped_inspector_and_five_running_workers() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/unfinished.json"
        ))
        .unwrap();
        for arm in ["positive", "negative"] {
            let rows = bundle[arm].as_array().unwrap();
            let running = Expected::from_trace(&rows[..68]).unwrap();
            let pending = Expected::from_trace(&rows[..70]).unwrap();
            let removed = Expected::from_trace(&rows[..72]).unwrap();
            assert_eq!(pending.machine_ids(), running.machine_ids());
            assert_eq!(pending.inspector.as_ref().unwrap().retained_disks, 3);
            assert_eq!(
                pending.inspector.as_ref().unwrap().disks,
                ["r17", "r18", "r19"]
            );
            let slot = PROOF_ROLES.len();
            for phase in [Phase::Stopped, Phase::Running] {
                for wanted in [Phase::Stopped, Phase::Running] {
                    for assigned in [false, true] {
                        let stopped = phase == Phase::Stopped && wanted == phase && !assigned;
                        let active = phase == Phase::Running && wanted == phase && assigned;
                        assert_eq!(
                            pending.matches_phase(slot, phase, wanted, assigned),
                            stopped
                        );
                        assert_eq!(running.matches_phase(slot, phase, wanted, assigned), active);
                        assert!(!removed.matches_phase(slot, phase, wanted, assigned));
                        for worker in 0..slot {
                            assert_eq!(
                                pending.matches_phase(worker, phase, wanted, assigned),
                                active
                            );
                        }
                    }
                }
            }
            for index in [67, 68, 69] {
                let mut wrong = rows[..70].to_vec();
                wrong[index]["details"]["machine"] = json!("r06");
                assert!(Expected::from_trace(&wrong).is_err());
            }
        }
    }

    #[test]
    fn removal_requires_five_survivors_and_preserves_inspector_disk_identity() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/unfinished.json"
        ))
        .unwrap();
        for arm in ["positive", "negative"] {
            let rows = bundle[arm].as_array().unwrap();
            let running = Expected::from_trace(&rows[..68]).unwrap();
            for (cut, retained) in [(72, 3), (73, 3), (74, 2), (76, 1), (78, 0)] {
                let removed = Expected::from_trace(&rows[..cut]).unwrap();
                assert_eq!(removed.machine_ids(), ["r02", "r06", "r08", "r10", "r12"]);
                assert!(slots(&removed.machine_ids(), running.machine_ids().into_iter()).is_err());
                assert!(slots(&running.machine_ids(), removed.machine_ids().into_iter()).is_err());
                assert_eq!(removed.points, running.points);
                let prior = removed.inspector.as_ref().unwrap();
                assert_eq!(prior.id, "r20");
                assert_eq!(prior.disks, ["r17", "r18", "r19"]);
                assert_eq!(prior.copy_sizes(), None);
                assert!(prior.phase.is_none());
                assert_eq!(prior.retained_disks, retained);
                assert!(!removed.disks_match(&[]));
                for n in 68..cut {
                    let mut wrong = rows[..cut].to_vec();
                    wrong[n]["details"]["machine"] = json!("r06");
                    assert!(Expected::from_trace(&wrong).is_err());
                }
                for n in [58, 61, 64] {
                    let mut wrong = rows[..cut].to_vec();
                    wrong[n]["details"]["disk"] = json!("other");
                    assert!(Expected::from_trace(&wrong).is_err());
                }
            }
            for n in [71, 75, 77, 79] {
                assert!(Expected::from_trace(&rows[..n]).is_err());
            }
        }
    }

    #[test]
    fn retained_copies_match_their_own_frozen_sources_even_without_a_scan() {
        let first = FirstInspector {
            id: "inspector",
            disks: ["boot", "left", "right"],
            phase: Some(Phase::Running),
            retained_disks: 3,
            sampled: None,
        };
        let sources = ["a", "b"];
        let sizes = BTreeMap::from([
            ("boot", 4096),
            ("left", 8192),
            ("right", 16384),
            ("a", 8192),
            ("b", 16384),
        ]);
        assert!(first.sizes_match(sources, &sizes));
        assert!(!first.sizes_match(["b", "a"], &sizes));
        for disk in sizes.keys() {
            let mut changed = sizes.clone();
            changed.remove(disk);
            assert!(!first.sizes_match(sources, &changed));
            changed.insert(*disk, 0);
            assert!(!first.sizes_match(sources, &changed));
        }
        let mut remaining = sizes.clone();
        for retained_disks in (0..3).rev() {
            let pending = FirstInspector {
                phase: None,
                retained_disks,
                ..first
            };
            remaining.remove(first.disks[retained_disks]);
            assert!(pending.sizes_match(sources, &remaining));
            if retained_disks == 2 {
                assert!(!pending.sizes_match(["b", "a"], &remaining));
            }
            for id in &first.disks[retained_disks..] {
                let mut reappeared = remaining.clone();
                reappeared.insert(*id, sizes[id]);
                assert!(!pending.sizes_match(sources, &reappeared));
            }
            for disk in remaining.keys() {
                let mut changed = remaining.clone();
                changed.remove(disk);
                assert!(!pending.sizes_match(sources, &changed));
                changed.insert(*disk, 0);
                assert!(!pending.sizes_match(sources, &changed));
            }
        }
        let scanned = FirstInspector {
            sampled: Some([4096, 8192, 16384]),
            ..first
        };
        assert!(scanned.sizes_match(sources, &sizes));
        for disk in ["boot", "left", "right"] {
            let mut changed = sizes.clone();
            changed.insert(disk, 32768);
            if disk == "left" {
                changed.insert("a", 32768);
            } else if disk == "right" {
                changed.insert("b", 32768);
            }
            assert!(!scanned.sizes_match(sources, &changed));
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
