//! Read-only recovery fence. Hold the external exclusive lab lock across both
//! observations and the subsequent mutation. This API has no atomic read lease.
use super::fork::{Checkpoint, LostRemoval};
use std::{
    collections::{BTreeMap, BTreeSet},
    time::Duration,
};
use virtax::{Bytes, Client, Disk, DiskState, Kind, Machine, Phase, Point, PointState};

struct Expected<'a> {
    token: &'a str,
    state: &'a Checkpoint,
}

#[derive(PartialEq, Eq)]
struct Snapshot {
    rules: u32,
    machines: Vec<Machine>,
    disks: Vec<Disk>,
    point: Option<Point>,
    child: Option<String>,
}

impl Expected<'_> {
    fn valid(&self) -> bool {
        let s = self.state;
        let captured = s.point.is_some();
        // Only survivors may be present. A lost Point removal also consumes
        // its frozen disk, leaving the running parent and its writable boot.
        let removed = match &s.lost_removal {
            None => [None, None],
            Some(_) if s.lost_restore || s.child.is_some() => return false,
            Some(LostRemoval::Machine(id)) if s.copy.is_some() => [Some(id.as_str()), None],
            Some(LostRemoval::Disk(id)) if captured && s.copy.is_none() => {
                [Some(id.as_str()), None]
            }
            Some(LostRemoval::Point { id, frozen }) if !captured && s.parent.is_some() => {
                [Some(id.as_str()), Some(frozen.as_str())]
            }
            Some(_) => return false,
        };
        if self.token.len() != 32
            || !self
                .token
                .bytes()
                .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
            || s.parent.is_some()
                != (captured || matches!(s.lost_removal, Some(LostRemoval::Point { .. })))
            || s.frozen.is_some() != captured
            || (s.copy.is_some() && !captured)
            || ((s.lost_restore || s.child.is_some()) && s.copy.is_none())
            || (s.lost_restore && s.child.is_some())
        {
            return false;
        }
        let mut ids = BTreeSet::new();
        [
            Some(s.boot.as_str()),
            s.parent.as_deref(),
            s.point.as_deref(),
            s.frozen.as_deref(),
            s.copy.as_deref(),
            s.child.as_deref(),
        ]
        .into_iter()
        .chain(removed)
        .flatten()
        .all(|id| valid_id(id) && ids.insert(id))
    }

    fn counts(&self) -> (usize, usize, usize) {
        let s = self.state;
        let captured = usize::from(s.point.is_some());
        (
            usize::from(s.parent.is_some()) + usize::from(s.lost_restore || s.child.is_some()),
            1 + captured + usize::from(s.copy.is_some()),
            captured,
        )
    }

    // Check the exact storage set on each read. A stale entry that replaces
    // a survivor must fail even when inventory cardinality has not changed.
    fn storage_matches(&self, disks: &[&str], point: Option<&str>) -> bool {
        let s = self.state;
        let expected = [
            Some(s.boot.as_str()),
            s.copy.as_deref(),
            s.frozen.as_deref(),
        ]
        .into_iter()
        .flatten()
        .collect::<BTreeSet<_>>();
        point == s.point.as_deref()
            && disks.len() == expected.len()
            && disks.iter().copied().collect::<BTreeSet<_>>() == expected
    }

    fn resolve<'a>(&self, ids: &[&'a str]) -> Result<Option<&'a str>, String> {
        let s = self.state;
        if s.lost_restore && ids.len() == 1 && Some(ids[0]) == s.parent.as_deref() {
            return Err("restore child not visible, outcome unresolved".into());
        }
        let mut rest = ids
            .iter()
            .copied()
            .filter(|id| Some(*id) != s.parent.as_deref());
        let candidate = rest.next();
        if ids.len() != self.counts().0
            || rest.next().is_some()
            || (!s.lost_restore && candidate != s.child.as_deref())
            || (s.lost_restore && candidate.is_none())
            || candidate.is_some_and(|id| {
                !valid_id(id)
                    || [
                        Some(s.boot.as_str()),
                        s.point.as_deref(),
                        s.frozen.as_deref(),
                        s.copy.as_deref(),
                    ]
                    .contains(&Some(id))
            })
        {
            return Err("missing, ambiguous or conflicting fork machine".into());
        }
        Ok(candidate)
    }

    fn owns(&self, labels: &BTreeMap<String, String>, role: &str) -> bool {
        labels.get("tomo-run").is_some_and(|v| v == self.token)
            && labels.get("tomo").is_some_and(|v| v == role)
    }

    fn machine(&self, m: &Machine, child: Option<&str>, allow_start: bool) -> bool {
        let (role, boot, source) = if Some(m.id.as_str()) == self.state.parent.as_deref() {
            ("parent", Some(self.state.boot.as_str()), None)
        } else if Some(m.id.as_str()) == child {
            ("a", self.state.copy.as_deref(), self.state.point.as_deref())
        } else {
            return false;
        };
        // The SDK's 'from' is next-start state. It may be cleared after restore.
        self.owns(&m.labels, role)
            && m.from.as_ref().is_none_or(|id| Some(id.as_str()) == source)
            && m.name == format!("tomo-{role}")
            && m.shape.cpus == 1
            && m.shape.memory == Bytes::mib(512)
            && ((m.phase == Phase::Running && m.on.is_some())
                || (allow_start
                    && role == "a"
                    && self.state.lost_restore
                    && m.phase == Phase::Stopped
                    && m.from.is_some()))
            && m.wanted == Phase::Running
            && m.moving.is_none()
            && m.arriving.is_none()
            && m.called_off.is_none()
            && m.shape.kind == Kind::Oci
            && m.shape.devices.len() == 1
            && m.shape
                .blocks()
                .any(|b| b.is_boot() && Some(b.disk.as_str()) == boot)
    }

    fn disk(&self, d: &Disk) -> bool {
        if !matches!(d.state, DiskState::Ready) || d.doubtful.is_some() {
            return false;
        }
        match d.id.as_str() {
            id if id == self.state.boot => !d.frozen && self.owns(&d.labels, "parent"),
            id if Some(id) == self.state.copy.as_deref() => !d.frozen && self.owns(&d.labels, "a"),
            id if Some(id) == self.state.frozen.as_deref() => d.frozen,
            _ => false,
        }
    }

    fn point(&self, p: &Point) -> bool {
        Some(p.id.as_str()) == self.state.point.as_deref()
            && Some(p.of.as_str()) == self.state.parent.as_deref()
            && self.owns(&p.labels, "origin")
            && matches!(p.state, PointState::Ready)
            && p.doubtful.is_none()
            && p.disks.len() == 1
            && p.disk("boot")
                .is_some_and(|id| Some(id.as_str()) == self.state.frozen.as_deref())
            && p.shape.kind == Kind::Oci
            && p.shape.devices.len() == 1
            && p.shape.blocks().any(|b| b.is_boot())
    }

    async fn snapshot(
        &self,
        c: &Client,
        allow_start: bool,
        hide_child: bool,
    ) -> Result<Snapshot, String> {
        let version = c.version().await.map_err(|_| "fork version unavailable")?;
        tomo_inventory::require_runtime(&version)?;
        let mut machines = c
            .machines()
            .list()
            .await
            .map_err(|_| "fork machines unavailable")?;
        let mut disks = c
            .disks()
            .list()
            .await
            .map_err(|_| "fork disks unavailable")?;
        let mut points = c
            .points()
            .list()
            .await
            .map_err(|_| "fork points unavailable")?;
        let networks = c
            .networks()
            .list()
            .await
            .map_err(|_| "fork networks unavailable")?;
        if hide_child {
            // Inject only one omission into a real list. Never filter an
            // unknown machine, or authorize cleanup on a filtered snapshot.
            if !cfg!(feature = "fault-drills") || !self.state.lost_restore || machines.len() != 2 {
                return Err("missing visibility drill prerequisites".into());
            }
            let ids = machines.iter().map(|m| m.id.as_str()).collect::<Vec<_>>();
            let child = self.resolve(&ids)?.ok_or("missing drill child")?;
            let index = machines
                .iter()
                .position(|m| m.id.as_str() == child && self.machine(m, Some(child), false))
                .ok_or("unknown drill child")?;
            machines.remove(index);
        }
        if !networks.is_empty() || (disks.len(), points.len()) != (self.counts().1, self.counts().2)
        {
            return Err("unexpected fork recovery inventory".into());
        }
        let point = points.pop();
        let disk_ids = disks.iter().map(|d| d.id.as_str()).collect::<Vec<_>>();
        if !self.storage_matches(&disk_ids, point.as_ref().map(|p| p.id.as_str())) {
            return Err("unexpected fork recovery inventory".into());
        }
        if point.as_ref().is_some_and(|p| !self.point(p)) {
            return Err("fork Point provenance mismatch".into());
        }
        machines.sort_by(|a, b| a.id.cmp(&b.id));
        disks.sort_by(|a, b| a.id.cmp(&b.id));
        let ids = machines.iter().map(|m| m.id.as_str()).collect::<Vec<_>>();
        let child = self.resolve(&ids)?;
        if hide_child {
            return Err("visibility fault did not block recovery".into());
        }
        if !machines.iter().all(|m| self.machine(m, child, allow_start)) {
            return Err("fork machine ownership, boot, or running state mismatch".into());
        }
        if !disks.iter().all(|d| self.disk(d)) {
            return Err("fork disk ownership or readiness mismatch".into());
        }
        Ok(Snapshot {
            rules: version.rules,
            child: child.map(str::to_owned),
            machines,
            disks,
            point,
        })
    }
}

// The SDK treats identifiers as opaque strings. Restrict the alphabet and
// validate each against the corresponding typed inventory before disposal.
fn valid_id(id: &str) -> bool {
    (1..=128).contains(&id.len())
        && id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

pub async fn inspect(
    client: &Client,
    token: &str,
    state: &Checkpoint,
) -> Result<Option<String>, String> {
    inspect_view(client, token, state, false).await
}

pub(super) async fn inspect_view(
    client: &Client,
    token: &str,
    state: &Checkpoint,
    hide_child: bool,
) -> Result<Option<String>, String> {
    let expected = Expected { token, state };
    if !expected.valid() {
        return Err("invalid or duplicate fork receipt".into());
    }
    tokio::time::timeout(Duration::from_secs(60), async {
        let mut first = expected
            .snapshot(client, state.lost_restore, hide_child)
            .await?;
        if state.lost_restore && first.machines.iter().any(|m| m.phase != Phase::Running) {
            let id = first.child.as_deref().ok_or("missing pending restore")?;
            // Watch the original request only. Do not start or restore again.
            let started = client
                .machine(id)
                .until(Phase::Running)
                .await
                .map_err(|_| "pending restore unresolved")?;
            if started.id.as_str() != id || !expected.machine(&started, Some(id), false) {
                return Err("unexpected restored machine".into());
            }
            let ready = expected.snapshot(client, false, false).await?;
            if ready.child != first.child {
                return Err("restored machine changed during recovery".into());
            }
            first = ready;
        }
        if first != expected.snapshot(client, false, false).await? {
            return Err("fork inventory changed during recovery".into());
        }
        Ok(first.child)
    })
    .await
    .map_err(|_| "fork inspection deadline exceeded")?
}

#[cfg(test)]
mod tests {
    use super::*;
    const TOKEN: &str = "0123456789abcdef0123456789abcdef";

    fn state(mask: u8) -> Checkpoint {
        let field = |bit: u8, id: &str| (mask & bit != 0).then(|| id.to_owned());
        Checkpoint {
            boot: "boot".into(),
            parent: field(1, "parent"),
            point: field(2, "point"),
            frozen: field(4, "frozen"),
            copy: field(8, "copy"),
            child: field(16, "child"),
            lost_restore: mask & 32 != 0,
            lost_removal: None,
        }
    }
    fn expect(state: &Checkpoint) -> Expected<'_> {
        Expected {
            state,
            token: TOKEN,
        }
    }

    #[test]
    fn only_known_closed_shapes_are_allowed() {
        for i in 0..64 {
            let s = state(i);
            let e = expect(&s);
            let shape = match i {
                0 => (0, 1, 0),
                7 => (1, 2, 1),
                15 => (1, 3, 1),
                31 | 47 => (2, 3, 1),
                _ => {
                    assert!(!e.valid());
                    continue;
                }
            };
            assert!(e.valid());
            assert_eq!(e.counts(), shape)
        }
    }

    #[test]
    fn lost_removals_require_exact_survivor_shapes() {
        for mask in 0..64 {
            for (wanted, removal, counts) in [
                (15, LostRemoval::Machine("gone".into()), (1, 3, 1)),
                (7, LostRemoval::Disk("gone".into()), (1, 2, 1)),
                (
                    1,
                    LostRemoval::Point {
                        id: "gone".into(),
                        frozen: "old".into(),
                    },
                    (1, 1, 0),
                ),
            ] {
                let mut s = state(mask);
                s.lost_removal = Some(removal);
                let e = expect(&s);
                assert_eq!(e.valid(), mask == wanted);
                if mask == wanted {
                    assert_eq!(e.counts(), counts);
                    assert_eq!(e.resolve(&["parent"]).unwrap(), None);
                    assert!(e.resolve(&["gone"]).is_err());
                    assert!(e.resolve(&["parent", "gone"]).is_err());
                }
            }
        }
    }

    #[test]
    fn rejects_invalid_and_aliased_pending_removals() {
        for (mask, removal) in [
            (15, LostRemoval::Machine("copy".into())),
            (7, LostRemoval::Disk("frozen".into())),
            (7, LostRemoval::Disk("".into())),
            (
                1,
                LostRemoval::Point {
                    id: "parent".into(),
                    frozen: "old".into(),
                },
            ),
            (
                1,
                LostRemoval::Point {
                    id: "gone".into(),
                    frozen: "boot".into(),
                },
            ),
            (
                1,
                LostRemoval::Point {
                    id: "gone".into(),
                    frozen: "gone".into(),
                },
            ),
            (
                1,
                LostRemoval::Point {
                    id: "gone".into(),
                    frozen: "/".into(),
                },
            ),
        ] {
            let mut s = state(mask);
            s.lost_removal = Some(removal);
            assert!(!expect(&s).valid());
        }
    }

    #[test]
    fn stale_or_unrelated_storage_cannot_replace_survivors() {
        let mut s = state(7);
        s.lost_removal = Some(LostRemoval::Disk("copy".into()));
        let e = expect(&s);
        assert!(e.storage_matches(&["frozen", "boot"], Some("point")));
        assert!(!e.storage_matches(&["boot", "copy"], Some("point")));
        assert!(!e.storage_matches(&["boot", "boot"], Some("point")));
        assert!(!e.storage_matches(&["boot", "frozen"], Some("other")));
        let mut s = state(1);
        s.lost_removal = Some(LostRemoval::Point {
            id: "point".into(),
            frozen: "frozen".into(),
        });
        let e = expect(&s);
        assert!(e.storage_matches(&["boot"], None));
        assert!(!e.storage_matches(&["boot"], Some("point")));
        assert!(!e.storage_matches(&["boot", "frozen"], None));
        assert!(!e.storage_matches(&["frozen"], None));
        assert!(!e.storage_matches(&["boot", "other"], None));
    }

    #[test]
    fn lost_receipt_requires_one_other_machine() {
        let s = state(47);
        let e = expect(&s);
        assert_eq!(
            e.resolve(&["parent"]).unwrap_err(),
            "restore child not visible, outcome unresolved"
        );
        assert_eq!(e.resolve(&["a", "parent"]).unwrap(), Some("a"));
        for ids in [
            &["parent"][..],
            &["parent", "parent"],
            &["a", "b"],
            &["parent", "a", "b"],
            &["parent", "copy"],
            &["parent", ""],
        ] {
            assert!(e.resolve(ids).is_err());
        }
        assert!(expect(&state(31)).resolve(&["parent", "other"]).is_err());
        assert!(expect(&state(15)).resolve(&["parent", "child"]).is_err());
        assert_eq!(expect(&state(0)).resolve(&[]).unwrap(), None);
    }

    #[test]
    fn identity_and_labels_are_required() {
        let mut s = state(31);
        for token in ["", "run", "0123456789abcdef0123456789abcdeF"] {
            assert!(!Expected { token, state: &s }.valid());
        }
        for bad in ["", "copy", " ", "child/other"] {
            s.child = Some(bad.into());
            assert!(!expect(&s).valid());
        }
        let e = expect(&s);
        let mut labels = BTreeMap::from([
            ("tomo-run".into(), TOKEN.into()),
            ("tomo".into(), "a".into()),
        ]);
        assert!(e.owns(&labels, "a"));
        assert!(!e.owns(&labels, "parent"));
        labels.remove("tomo-run");
        assert!(!e.owns(&labels, "a"));
    }
}
