//! Read-only check under the caller's exclusive lab lock. The unrelated
//! machine and Point are required witnesses, never cleanup targets.
use super::pair_recovery::{Guard, State};
use std::{
    collections::{BTreeMap, BTreeSet},
    time::Duration,
};
use virtax::{Bytes, Client, Disk, DiskState, Kind, Machine, Phase, Point, PointState, Shape};

struct Expected<'a> {
    guard: &'a Guard,
    state: Option<&'a State>,
    reserved: BTreeSet<&'a str>,
}

#[derive(PartialEq, Eq)]
struct Snapshot {
    machines: Vec<Machine>,
    disks: Vec<Disk>,
    points: Vec<Point>,
    missing: Option<String>,
}

fn valid_id(id: &str) -> bool {
    (1..=128).contains(&id.len())
        && id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

fn shape(s: &Shape) -> bool {
    s.kind == Kind::Oci
        && s.cpus == 1
        && s.memory == Bytes::mib(512)
        && s.devices.len() == 1
        && s.blocks().any(|b| b.is_boot())
}

fn owns(s: &State, labels: &BTreeMap<String, String>, role: &str) -> bool {
    labels.get("tomo-run") == Some(&s.token) && labels.get("tomo").is_some_and(|v| v == role)
}

fn binding<'a>(
    s: &'a State,
    id: &str,
    missing: Option<&str>,
) -> Option<(&'static str, &'a str, Option<&'a str>)> {
    if id == s.parent {
        return Some(("parent", &s.boot, None));
    }
    let missing_a = s.lost == "a";
    let a = if Some(id) == missing {
        missing_a
    } else if id == s.known {
        !missing_a
    } else {
        return None;
    };
    Some(if a {
        ("a", &s.a, Some(&s.point))
    } else {
        ("b", &s.b, Some(&s.point))
    })
}

impl<'a> Expected<'a> {
    fn new(state: Option<&'a State>, guard: &'a Guard) -> Result<Self, String> {
        let mut ids = vec![&guard.machine, &guard.boot, &guard.point, &guard.frozen];
        if let Some(s) = state {
            if !matches!(s.lost.as_str(), "a" | "b")
                || s.token.len() != 32
                || !s
                    .token
                    .bytes()
                    .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
            {
                return Err("invalid pair recovery context".into());
            }
            ids.extend([
                &s.parent, &s.boot, &s.point, &s.frozen, &s.a, &s.b, &s.known,
            ]);
        }
        let mut reserved = BTreeSet::new();
        for id in ids {
            if !valid_id(id) || !reserved.insert(id.as_str()) {
                return Err("invalid or aliased pair receipt".into());
            }
        }
        Ok(Self {
            guard,
            state,
            reserved,
        })
    }

    // Remove each required identity exactly once. A missing receipt may
    // account for precisely one extra machine and no extra storage.
    fn resolve<'b>(
        &self,
        machines: &[&'b str],
        disks: &[&str],
        points: &[&str],
    ) -> Result<Option<&'b str>, String> {
        let g = self.guard;
        let mut m = BTreeSet::from([g.machine.as_str()]);
        let mut d = BTreeSet::from([g.boot.as_str(), g.frozen.as_str()]);
        let mut p = BTreeSet::from([g.point.as_str()]);
        if let Some(s) = self.state {
            m.extend([s.parent.as_str(), s.known.as_str()]);
            d.extend([
                s.boot.as_str(),
                s.frozen.as_str(),
                s.a.as_str(),
                s.b.as_str(),
            ]);
            p.insert(&s.point);
        }
        let mut extra = machines.iter().copied().filter(|id| !m.remove(id));
        let missing = extra.next();
        if extra.next().is_some()
            || !m.is_empty()
            || missing.is_some() != self.state.is_some()
            || missing.is_some_and(|id| !valid_id(id) || self.reserved.contains(id))
            || !disks.iter().all(|id| d.remove(id))
            || !d.is_empty()
            || !points.iter().all(|id| p.remove(id))
            || !p.is_empty()
        {
            return Err("unexpected pair recovery inventory".into());
        }
        Ok(missing)
    }

    fn machine(&self, m: &Machine, missing: Option<&str>, allow_start: bool) -> bool {
        let id = m.id.as_str();
        let (boot, source) = if id == self.guard.machine {
            (self.guard.boot.as_str(), None)
        } else {
            let Some(s) = self.state else { return false };
            let Some((role, boot, source)) = binding(s, id, missing) else {
                return false;
            };
            if !owns(s, &m.labels, role) || m.name != format!("tomo-{role}") {
                return false;
            }
            (boot, source)
        };
        // 'from' describes the next start and can clear on a running restore.
        let from = m.from.as_ref().map(|p| p.as_str());
        let running =
            m.phase == Phase::Running && m.on.is_some() && (from.is_none() || from == source);
        let starting =
            allow_start && source.is_some() && from == source && m.phase == Phase::Stopped;
        (running || starting)
            && m.wanted == Phase::Running
            && m.moving.is_none()
            && m.arriving.is_none()
            && m.called_off.is_none()
            && shape(&m.shape)
            && m.shape.blocks().any(|b| b.disk.as_str() == boot)
    }

    fn disk(&self, d: &Disk) -> bool {
        if !matches!(d.state, DiskState::Ready) || d.doubtful.is_some() {
            return false;
        }
        let id = d.id.as_str();
        if id == self.guard.boot {
            return !d.frozen;
        }
        if id == self.guard.frozen {
            return d.frozen;
        }
        let Some(s) = self.state else { return false };
        if id == s.frozen {
            return d.frozen;
        }
        let role = if id == s.boot {
            "parent"
        } else if id == s.a {
            "a"
        } else if id == s.b {
            "b"
        } else {
            return false;
        };
        !d.frozen && owns(s, &d.labels, role)
    }

    fn point(&self, p: &Point) -> bool {
        let (parent, frozen) = if p.id.as_str() == self.guard.point {
            (&self.guard.machine, &self.guard.frozen)
        } else {
            let Some(s) = self.state else { return false };
            if p.id.as_str() != s.point || !owns(s, &p.labels, "origin") {
                return false;
            }
            (&s.parent, &s.frozen)
        };
        p.of.as_str() == parent
            && matches!(p.state, PointState::Ready)
            && p.doubtful.is_none()
            && p.disks.len() == 1
            && p.disk("boot").is_some_and(|id| id.as_str() == frozen)
            && shape(&p.shape)
    }

    async fn snapshot(&self, c: &Client, allow_start: bool) -> Result<Snapshot, String> {
        tomo_inventory::require_runtime(
            &c.version().await.map_err(|_| "pair version unavailable")?,
        )?;
        let mut machines = c
            .machines()
            .list()
            .await
            .map_err(|_| "pair machines unavailable")?;
        let mut disks = c
            .disks()
            .list()
            .await
            .map_err(|_| "pair disks unavailable")?;
        let mut points = c
            .points()
            .list()
            .await
            .map_err(|_| "pair points unavailable")?;
        if !c
            .networks()
            .list()
            .await
            .map_err(|_| "pair networks unavailable")?
            .is_empty()
        {
            return Err("unexpected pair recovery inventory".into());
        }
        machines.sort_by(|a, b| a.id.cmp(&b.id));
        disks.sort_by(|a, b| a.id.cmp(&b.id));
        points.sort_by(|a, b| a.id.cmp(&b.id));
        let missing = self
            .resolve(
                &machines.iter().map(|v| v.id.as_str()).collect::<Vec<_>>(),
                &disks.iter().map(|v| v.id.as_str()).collect::<Vec<_>>(),
                &points.iter().map(|v| v.id.as_str()).collect::<Vec<_>>(),
            )?
            .map(str::to_owned);
        if !machines
            .iter()
            .all(|m| self.machine(m, missing.as_deref(), allow_start))
            || !disks.iter().all(|d| self.disk(d))
            || !points.iter().all(|p| self.point(p))
        {
            return Err("pair or protected resource ownership, shape or state mismatch".into());
        }
        Ok(Snapshot {
            machines,
            disks,
            points,
            missing,
        })
    }
}

pub fn preflight(state: &State, guard: &Guard) -> Result<(), String> {
    Expected::new(Some(state), guard).map(|_| ())
}

pub async fn inspect(
    client: &Client,
    state: Option<&State>,
    guard: &Guard,
) -> Result<Option<String>, String> {
    let expected = Expected::new(state, guard)?;
    tokio::time::timeout(Duration::from_secs(60), async {
        let mut first = expected.snapshot(client, true).await?;
        if first.machines.iter().any(|m| m.phase != Phase::Running) {
            // Observe only the existing starts. Never resubmit a lost restore.
            for m in first.machines.iter().filter(|m| m.phase != Phase::Running) {
                let live = client
                    .machine(&m.id)
                    .until(Phase::Running)
                    .await
                    .map_err(|_| "pending pair restore unresolved")?;
                if live.id != m.id || !expected.machine(&live, first.missing.as_deref(), false) {
                    return Err("pair restore identity mismatch".into());
                }
            }
            let ready = expected.snapshot(client, false).await?;
            if first.missing != ready.missing {
                return Err("pair restore identity changed".into());
            }
            first = ready;
        }
        if first != expected.snapshot(client, false).await? {
            return Err("pair recovery inventory changed".into());
        }
        Ok(first.missing)
    })
    .await
    .map_err(|_| "pair inspection deadline exceeded")?
}

#[cfg(test)]
mod tests {
    use super::*;
    fn guard() -> Guard {
        Guard {
            machine: "guard".into(),
            boot: "gb".into(),
            point: "gp".into(),
            frozen: "gf".into(),
        }
    }
    fn state() -> State {
        State {
            token: "a".repeat(32),
            parent: "parent".into(),
            boot: "boot".into(),
            point: "point".into(),
            frozen: "frozen".into(),
            a: "da".into(),
            b: "db".into(),
            known: "known".into(),
            lost: "a".into(),
        }
    }
    const MACHINES: [&str; 4] = ["new", "guard", "known", "parent"];
    const DISKS: [&str; 6] = ["gb", "boot", "db", "da", "gf", "frozen"];
    const POINTS: [&str; 2] = ["gp", "point"];
    #[test]
    fn either_missing_receipt_binds_to_its_own_disk() {
        for role in ["a", "b"] {
            let s = State {
                lost: role.into(),
                ..state()
            };
            let g = guard();
            let e = Expected::new(Some(&s), &g).unwrap();
            let found = e.resolve(&MACHINES, &DISKS, &POINTS).unwrap();
            assert_eq!(found, Some("new"));
            let (a, b) = if role == "a" {
                ("new", "known")
            } else {
                ("known", "new")
            };
            assert_eq!(binding(&s, a, found), Some(("a", "da", Some("point"))));
            assert_eq!(binding(&s, b, found), Some(("b", "db", Some("point"))));
            assert_eq!(binding(&s, "parent", found), Some(("parent", "boot", None)));
            assert!(binding(&s, "guard", found).is_none());
            let labels = BTreeMap::from([
                ("tomo-run".into(), s.token.clone()),
                ("tomo".into(), "a".into()),
            ]);
            assert!(owns(&s, &labels, "a"));
            assert!(!owns(&s, &labels, "b"));
            assert!(!owns(&s, &BTreeMap::new(), "a"));
        }
    }
    #[test]
    fn ambiguous_or_aliased_machine_is_never_resolved() {
        let s = state();
        let g = guard();
        let e = Expected::new(Some(&s), &g).unwrap();
        for extra in [
            "", "guard", "gb", "gp", "gf", "parent", "known", "da", "db", "frozen", "/other",
        ] {
            let mut machines = MACHINES;
            machines[0] = extra;
            assert!(e.resolve(&machines, &DISKS, &POINTS).is_err());
        }
        assert!(e.resolve(&MACHINES[1..], &DISKS, &POINTS).is_err());
        assert!(
            e.resolve(&["guard", "parent", "known", "one", "two"], &DISKS, &POINTS)
                .is_err()
        );
        assert!(e.resolve(&MACHINES, &DISKS[1..], &POINTS).is_err());
        assert!(e.resolve(&MACHINES, &DISKS, &["point", "point"]).is_err());
        assert!(e.resolve(&MACHINES, &DISKS, &["gp", "other"]).is_err());
    }
    #[test]
    fn protected_survivors_must_be_exact() {
        let g = guard();
        let e = Expected::new(None, &g).unwrap();
        assert_eq!(e.resolve(&["guard"], &["gf", "gb"], &["gp"]).unwrap(), None);
        assert!(
            e.resolve(&["guard"], &["gf", "gb", "extra"], &["gp"])
                .is_err()
        );
        assert!(e.resolve(&["guard"], &["gb"], &["gp"]).is_err());
        assert!(e.resolve(&["guard"], &["gf", "gb"], &[]).is_err());
        assert!(
            e.resolve(&["guard", "other"], &["gf", "gb"], &["gp"])
                .is_err()
        );
        assert!(e.resolve(&["other"], &["gf", "gb"], &["gp"]).is_err());
    }
    #[test]
    fn malformed_or_overlapping_receipts_fail_before_access() {
        let g = guard();
        for bad in [
            State {
                known: "guard".into(),
                ..state()
            },
            State {
                a: "db".into(),
                ..state()
            },
            State {
                token: "A".repeat(32),
                ..state()
            },
            State {
                lost: "c".into(),
                ..state()
            },
        ] {
            assert!(Expected::new(Some(&bad), &g).is_err());
        }
        assert!(
            Expected::new(
                None,
                &Guard {
                    frozen: "gb".into(),
                    ..guard()
                }
            )
            .is_err()
        );
    }
}
