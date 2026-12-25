//! Read-only recovery fence. Hold the external exclusive lab lock across both
//! observations and the subsequent mutation. This API has no atomic read lease.
use std::{
    collections::{BTreeMap, BTreeSet},
    time::Duration,
};
use virtax::{Client, Disk, DiskState, Kind, Machine, Phase, Point, PointState};

struct Expected<'a> {
    token: &'a str,
    parent: &'a str,
    boot: &'a str,
    point: &'a str,
    frozen: &'a str,
    copy: &'a str,
    child: Option<&'a str>,
}

impl Expected<'_> {
    fn valid(&self) -> bool {
        let mut ids = BTreeSet::new();
        !self.token.trim().is_empty()
            && [self.parent, self.boot, self.point, self.frozen, self.copy]
                .into_iter()
                .chain(self.child)
                .all(|id| !id.trim().is_empty() && ids.insert(id))
    }

    fn owns(&self, labels: &BTreeMap<String, String>, role: &str) -> bool {
        labels.get("tomo-run").is_some_and(|v| v == self.token)
            && labels.get("tomo").is_some_and(|v| v == role)
    }

    fn machine(&self, m: &Machine) -> bool {
        let (role, boot, source) = if m.id.as_str() == self.parent {
            ("parent", self.boot, None)
        } else if Some(m.id.as_str()) == self.child {
            ("a", self.copy, Some(self.point))
        } else {
            return false;
        };
        // The SDK's 'from' is next-start state. It may be cleared after restore.
        self.owns(&m.labels, role)
            && m.from.as_ref().is_none_or(|id| Some(id.as_str()) == source)
            && m.phase == Phase::Running
            && m.wanted == Phase::Running
            && m.on.is_some()
            && m.moving.is_none()
            && m.arriving.is_none()
            && m.called_off.is_none()
            && m.shape.kind == Kind::Oci
            && m.shape.devices.len() == 1
            && m.shape
                .blocks()
                .any(|b| b.is_boot() && b.disk.as_str() == boot)
    }

    fn disk(&self, d: &Disk) -> bool {
        if !matches!(d.state, DiskState::Ready) || d.doubtful.is_some() {
            return false;
        }
        match d.id.as_str() {
            id if id == self.boot => !d.frozen && self.owns(&d.labels, "parent"),
            id if id == self.copy => !d.frozen && self.owns(&d.labels, "a"),
            id if id == self.frozen => d.frozen,
            _ => false,
        }
    }

    fn point(&self, p: &Point) -> bool {
        p.id.as_str() == self.point
            && p.of.as_str() == self.parent
            && self.owns(&p.labels, "origin")
            && matches!(p.state, PointState::Ready)
            && p.doubtful.is_none()
            && p.disks.len() == 1
            && p.disk("boot").is_some_and(|id| id.as_str() == self.frozen)
            && p.shape.kind == Kind::Oci
            && p.shape.devices.len() == 1
            && p.shape.blocks().any(|b| b.is_boot())
    }

    async fn snapshot(&self, c: &Client) -> Result<(u32, Vec<Machine>, Vec<Disk>, Point), String> {
        let version = c.version().await.map_err(|_| "fork version unavailable")?;
        if version.build != "d9ad17fef3331ffd"
            || !version.differing.is_empty()
            || version.raise.is_some()
        {
            return Err("unexpected fork recovery build".into());
        }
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
        if !networks.is_empty()
            || points.len() != 1
            || machines.len() != 1 + usize::from(self.child.is_some())
            || disks.len() != 3
        {
            return Err("unexpected fork recovery inventory".into());
        }
        let point = points.pop().ok_or("missing Point")?;
        if !self.point(&point) {
            return Err("fork Point provenance mismatch".into());
        }
        machines.sort_by(|a, b| a.id.cmp(&b.id));
        disks.sort_by(|a, b| a.id.cmp(&b.id));
        if machines.windows(2).any(|w| w[0].id == w[1].id)
            || !machines.iter().all(|m| self.machine(m))
        {
            return Err("fork machine ownership, boot, or running state mismatch".into());
        }
        if disks.windows(2).any(|w| w[0].id == w[1].id) || !disks.iter().all(|d| self.disk(d)) {
            return Err("fork disk ownership or readiness mismatch".into());
        }
        Ok((version.rules, machines, disks, point))
    }
}

#[allow(clippy::too_many_arguments)]
pub async fn inspect(
    client: &Client,
    token: &str,
    parent: &str,
    boot: &str,
    point: &str,
    frozen: &str,
    copy: &str,
    child: Option<&str>,
) -> Result<(), String> {
    let expected = Expected {
        token,
        parent,
        boot,
        point,
        frozen,
        copy,
        child,
    };
    if !expected.valid() {
        return Err("invalid or duplicate fork receipt".into());
    }
    tokio::time::timeout(Duration::from_secs(30), async {
        let first = expected.snapshot(client).await?;
        if first != expected.snapshot(client).await? {
            return Err("fork inventory changed during recovery".into());
        }
        Ok(())
    })
    .await
    .map_err(|_| "fork inspection deadline exceeded")?
}

#[cfg(test)]
mod tests {
    use super::*;
    fn sample() -> Expected<'static> {
        Expected {
            token: "run",
            parent: "parent",
            boot: "boot",
            point: "point",
            frozen: "frozen",
            copy: "copy",
            child: None,
        }
    }

    #[test]
    fn rejects_aliased_and_empty_receipts() {
        let mut e = sample();
        assert!(e.valid());
        e.child = Some("child");
        assert!(e.valid());
        e.child = Some("parent");
        assert!(!e.valid());
        e.child = Some("");
        assert!(!e.valid());
        e.child = None;
        e.copy = e.frozen;
        assert!(!e.valid());
    }

    #[test]
    fn run_and_role_are_independently_required() {
        let e = sample();
        let mut labels = BTreeMap::from([
            ("tomo-run".into(), "run".into()),
            ("tomo".into(), "a".into()),
        ]);
        assert!(e.owns(&labels, "a"));
        assert!(!e.owns(&labels, "parent"));
        labels.insert("tomo-run".into(), "other".into());
        assert!(!e.owns(&labels, "a"));
        labels.remove("tomo-run");
        assert!(!e.owns(&labels, "a"));
    }
}
