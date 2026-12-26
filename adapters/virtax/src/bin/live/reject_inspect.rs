//! Read-only reconciliation after an explicit sibling rejection. The caller
//! holds the exclusive lock and verifies the rejection receipt. Missing rows
//! alone cannot prove that the failed submission was rejected.
use super::pair_recovery::State;
use std::{
    collections::{BTreeMap, BTreeSet},
    time::Duration,
};
use tokio::time::{sleep, timeout};
use virtax::{Bytes, Client, Disk, DiskState, Kind, Machine, Phase, Point, PointState, Shape};

const CONFLICT: &str = "unexpected rejected pair inventory";

#[derive(PartialEq, Eq)]
struct Snapshot {
    machines: Vec<Machine>,
    disks: Vec<Disk>,
    points: Vec<Point>,
}

fn validate(s: &State) -> Result<(), String> {
    let mut ids = BTreeSet::new();
    if !matches!(s.lost.as_str(), "a" | "b")
        || s.token.len() != 32
        || !s
            .token
            .bytes()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
        || [
            &s.parent, &s.known, &s.boot, &s.a, &s.b, &s.point, &s.frozen,
        ]
        .into_iter()
        .any(|id| {
            !(1..=128).contains(&id.len())
                || !id
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
                || !ids.insert(id)
        })
    {
        return Err("invalid rejected pair receipts".into());
    }
    Ok(())
}

// Missing expected rows are transient. Any unexpected or duplicate row is
// terminal even if it appears alongside a known visibility gap.
fn complete<'a>(
    expected: &[&str],
    seen: impl IntoIterator<Item = &'a str>,
) -> Result<bool, String> {
    let mut pending = expected.iter().copied().collect::<BTreeSet<_>>();
    for id in seen {
        if !pending.remove(id) {
            return Err(CONFLICT.into());
        }
    }
    Ok(pending.is_empty())
}

fn owns(s: &State, labels: &BTreeMap<String, String>, role: &str) -> bool {
    labels.get("tomo-run") == Some(&s.token) && labels.get("tomo").is_some_and(|v| v == role)
}

fn shape(s: &Shape) -> bool {
    s.kind == Kind::Oci
        && s.cpus == 1
        && s.memory == Bytes::mib(512)
        && s.devices.len() == 1
        && s.blocks().any(|b| b.is_boot())
}

fn binding<'a>(s: &'a State, id: &str) -> Result<(&'static str, &'a str), String> {
    if id == s.parent {
        return Ok(("parent", &s.boot));
    }
    if id != s.known {
        return Err(CONFLICT.into());
    }
    match s.lost.as_str() {
        "a" => Ok(("b", &s.b)),
        "b" => Ok(("a", &s.a)),
        _ => Err(CONFLICT.into()),
    }
}

fn running(s: &State, m: &Machine) -> Result<bool, String> {
    let (role, boot) = binding(s, m.id.as_str())?;
    if !owns(s, &m.labels, role)
        || m.name != format!("tomo-{role}")
        || !shape(&m.shape)
        || !m.shape.blocks().any(|b| b.disk.as_str() == boot)
        || m.wanted != Phase::Running
        || m.moving.is_some()
        || m.arriving.is_some()
        || m.called_off.is_some()
    {
        return Err("rejected pair machine conflict".into());
    }
    let source = (role != "parent").then_some(s.point.as_str());
    let from = m.from.as_ref().map(|id| id.as_str());
    lifecycle(m.phase, m.on.is_some(), source, from)
}

fn lifecycle(
    phase: Phase,
    placed: bool,
    source: Option<&str>,
    from: Option<&str>,
) -> Result<bool, String> {
    // The SDK may clear the next-start Point when the restore completes.
    match phase {
        Phase::Running if placed && (from.is_none() || from == source) => Ok(true),
        Phase::Stopped if source.is_some() && from == source => Ok(false),
        _ => Err("rejected pair lifecycle conflict".into()),
    }
}

fn disk(s: &State, d: &Disk) -> bool {
    if !matches!(d.state, DiskState::Ready) || d.doubtful.is_some() {
        return false;
    }
    let id = d.id.as_str();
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

fn point(s: &State, p: &Point) -> bool {
    p.id.as_str() == s.point
        && p.of.as_str() == s.parent
        && owns(s, &p.labels, "origin")
        && matches!(p.state, PointState::Ready)
        && p.doubtful.is_none()
        && p.disks.len() == 1
        && p.disk("boot").is_some_and(|id| id.as_str() == s.frozen)
        && shape(&p.shape)
}

async fn read(client: &Client, s: &State) -> Result<Option<Snapshot>, String> {
    tomo_inventory::require_runtime(
        &client
            .version()
            .await
            .map_err(|_| "rejection version unavailable")?,
    )?;
    let mut machines = client
        .machines()
        .list()
        .await
        .map_err(|_| "rejection machines unavailable")?;
    let mut ready = complete(
        &[&s.parent, &s.known],
        machines.iter().map(|m| m.id.as_str()),
    )?;
    for m in &machines {
        ready &= running(s, m)?;
    }

    // Both copies were provisioned before either submission. The rejected
    // role's disk must still be present and neither machine may use it.
    let mut disks = client
        .disks()
        .list()
        .await
        .map_err(|_| "rejection disks unavailable")?;
    ready &= complete(
        &[&s.boot, &s.frozen, &s.a, &s.b],
        disks.iter().map(|d| d.id.as_str()),
    )?;
    if !disks.iter().all(|d| disk(s, d)) {
        return Err("rejected pair disk conflict".into());
    }
    let points = client
        .points()
        .list()
        .await
        .map_err(|_| "rejection points unavailable")?;
    ready &= complete(&[&s.point], points.iter().map(|p| p.id.as_str()))?;
    if !points.iter().all(|p| point(s, p)) {
        return Err("rejected pair Point conflict".into());
    }
    if !client
        .networks()
        .list()
        .await
        .map_err(|_| "rejection networks unavailable")?
        .is_empty()
    {
        return Err(CONFLICT.into());
    }
    if !ready {
        return Ok(None);
    }
    machines.sort_by(|a, b| a.id.cmp(&b.id));
    disks.sort_by(|a, b| a.id.cmp(&b.id));
    Ok(Some(Snapshot {
        machines,
        disks,
        points,
    }))
}

// Reset on every partial read. Equality includes the full SDK records, not
// just their IDs, so a different worker placement starts a fresh streak.
fn consecutive<T: Eq>(previous: &mut Option<T>, next: Option<T>) -> bool {
    let stable = next.is_some() && *previous == next;
    *previous = next;
    stable
}

pub async fn inspect(client: &Client, state: &State) -> Result<(), String> {
    validate(state)?;
    timeout(Duration::from_secs(45), async {
        let mut previous = None;
        loop {
            if consecutive(&mut previous, read(client, state).await?) {
                return Ok(());
            }
            sleep(Duration::from_millis(250)).await;
        }
    })
    .await
    .map_err(|_| "rejected pair inspection deadline exceeded")?
}

#[cfg(test)]
mod tests {
    use super::*;
    fn state() -> State {
        State {
            token: "a".repeat(32),
            parent: "parent".into(),
            known: "child".into(),
            boot: "boot".into(),
            frozen: "frozen".into(),
            point: "point".into(),
            a: "da".into(),
            b: "db".into(),
            lost: "a".into(),
        }
    }

    #[test]
    fn absent_delayed_and_interrupted_reads_never_combine() {
        let mut previous = None;
        for next in [None, None, Some(1), None, Some(1), Some(2)] {
            assert!(!consecutive(&mut previous, next));
        }
        assert!(consecutive(&mut previous, Some(2)));
    }

    #[test]
    fn delayed_visibility_requires_both_machines_and_all_storage() {
        let mut previous = None;
        let machines = ["parent", "child"];
        let disks = ["boot", "da", "db", "frozen"];
        for (m, d, expected) in [
            (0, 0, false),
            (1, 4, false),
            (2, 4, false),
            (2, 2, false),
            (2, 4, false),
            (2, 4, true),
        ] {
            let ready = complete(&machines, machines[..m].iter().copied()).unwrap()
                && complete(&disks, disks[..d].iter().copied()).unwrap();
            assert_eq!(consecutive(&mut previous, ready.then_some(())), expected);
        }
    }

    #[test]
    fn stale_or_extra_rows_fail_even_during_visibility_gaps() {
        for seen in [
            &["foreign"][..],
            &["parent", "parent"],
            &["parent", "other"],
            &["parent", "child", "extra"],
        ] {
            assert!(complete(&["parent", "child"], seen.iter().copied()).is_err());
        }
        assert!(complete(&["boot", "da", "db", "frozen"], ["boot", "da", "da"]).is_err());
        assert!(complete(&["point"], ["point", "other"]).is_err());
    }

    #[test]
    fn only_the_receipted_restore_can_still_be_starting() {
        let point = Some("point");
        assert_eq!(lifecycle(Phase::Stopped, false, point, point), Ok(false));
        assert_eq!(lifecycle(Phase::Running, true, point, None), Ok(true));
        assert_eq!(lifecycle(Phase::Running, true, point, point), Ok(true));
        assert!(lifecycle(Phase::Stopped, false, None, None).is_err());
        assert!(lifecycle(Phase::Stopped, false, point, Some("other")).is_err());
        assert!(lifecycle(Phase::Running, true, point, Some("other")).is_err());
        assert!(lifecycle(Phase::Running, false, point, None).is_err());
    }

    #[test]
    fn only_successful_role_can_consume_its_copy() {
        let mut s = state();
        assert!(validate(&s).is_ok());
        assert_eq!(binding(&s, "parent").unwrap(), ("parent", "boot"));
        assert_eq!(binding(&s, "child").unwrap(), ("b", "db"));
        assert!(binding(&s, "other").is_err());
        s.lost = "b".into();
        assert_eq!(binding(&s, "child").unwrap(), ("a", "da"));
        let labels = BTreeMap::from([
            ("tomo-run".into(), s.token.clone()),
            ("tomo".into(), "a".into()),
        ]);
        assert!(owns(&s, &labels, "a"));
        assert!(!owns(&s, &labels, "b"));
        s.token = "b".repeat(32);
        assert!(!owns(&s, &labels, "a"));
        s.a = s.b.clone();
        assert!(validate(&s).is_err());
    }
}
