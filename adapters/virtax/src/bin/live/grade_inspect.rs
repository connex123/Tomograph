//! Read-only ownership check for fixed and template grading boots. The caller
//! holds the exclusive lab lock and has verified the interrupted journal.
use super::{
    Result,
    grade_recovery::State,
    platform::{COPY_ORDER, TEMPLATE},
    template_recovery,
};
use std::{collections::BTreeMap, time::Duration};
use tokio::time::{sleep, timeout};
use virtax::{Bytes, Client, Disk, DiskState, Kind, Machine, Phase};

const CONFLICT: &str = "grading inventory conflict";
pub(super) const LEDGER_ROLES: [&str; 2] = ["repoleft", "reporight"];
pub(super) const ROLES: [&str; 2] = ["gradeleft", "graderight"];

// Disk and role slots are aligned. A template, when present, is always
// disk zero and must never be used as a guest's boot disk.
pub(super) struct Expected<'a> {
    pub token: &'a str,
    pub machines: &'a [String],
    pub disks: &'a [String],
    roles: &'static [&'static str],
    boot_offset: usize,
    // Slot in launch order, independent of inventory listing order.
    stopped_slot: Option<usize>,
}

impl<'a> Expected<'a> {
    pub fn fixed(state: &'a State) -> Result<Self> {
        Ok(Self {
            token: &state.token,
            machines: &state.machines[..retained(state.cut)?],
            disks: &state.disks,
            roles: &ROLES,
            boot_offset: 0,
            stopped_slot: None,
        })
    }

    // Only confirmed absence of the right VM permits completing the
    // unresolved removal. Both disks and the running left VM must remain.
    pub fn seeded_after_removal(state: &'a State) -> Result<Self> {
        if state.cut != 15 {
            return Err(CONFLICT.into());
        }
        let mut expected = Self::fixed(state)?;
        expected.machines = &state.machines[..1];
        Ok(expected)
    }

    pub fn ledger(state: &'a State) -> Result<Self> {
        let count = match state.cut {
            15 => 2, // before the drill
            18 => 1, // after the right removal, awaiting its receipt
            22 => 0, // after the left removal, awaiting its receipt
            _ => return Err(CONFLICT.into()),
        };
        Ok(Self {
            token: &state.token,
            machines: &state.machines[..count],
            disks: &state.disks,
            roles: &LEDGER_ROLES,
            boot_offset: 0,
            stopped_slot: None,
        })
    }

    pub fn template(state: &'a template_recovery::State) -> Result<Self> {
        const FIRST: [&str; 3] = [TEMPLATE, COPY_ORDER[0].0, COPY_ORDER[1].0];
        const SECOND: [&str; 3] = [TEMPLATE, COPY_ORDER[2].0, COPY_ORDER[3].0];
        let roles = match state.cut {
            17 | 18 => &FIRST,
            43 | 44 => &SECOND,
            _ => return Err("unsupported template interruption".into()),
        };
        Ok(Self {
            token: &state.token,
            machines: &state.machines,
            disks: &state.disks,
            roles,
            boot_offset: 1,
            stopped_slot: None,
        })
    }

    pub fn after_removal(state: &'a template_recovery::State, delta: usize) -> Result<Self> {
        let mut expected = Self::template(state)?;
        let (machines, disks, stopped_slot) = match delta {
            2 | 3 => (2, 3, Some(1)),
            4 | 5 => (1, 3, None),
            6 | 7 => (1, 3, Some(0)),
            10 | 11 => (0, 2, None),
            14 | 15 => (0, 0, None),
            _ => return Err(CONFLICT.into()),
        };
        expected.stopped_slot = stopped_slot;
        expected.machines = &state.machines[..machines];
        expected.disks = &state.disks[..disks];
        if disks == 0 {
            expected.boot_offset = 0;
        }
        Ok(expected)
    }

    fn matches_phase(&self, slot: usize, phase: Phase, wanted: Phase, assigned: bool) -> bool {
        // Virtax releases the worker on stop. Reject a still assigned machine
        // even if both phase fields already report the requested stop.
        if self.stopped_slot == Some(slot) {
            phase == Phase::Stopped && wanted == Phase::Stopped && !assigned
        } else {
            phase == Phase::Running && wanted == Phase::Running && assigned
        }
    }

    pub fn boots(&self) -> &[String] {
        &self.disks[self.boot_offset..][..self.machines.len()]
    }
}

fn retained(cut: usize) -> Result<usize> {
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

// Reuse the inventory criteria on the live responses immediately before
// dispatch. Resource IDs alone do not establish continued ownership.
pub(super) fn matches_grader(m: &Machine, token: &str, role: &str, boot: &str) -> bool {
    owns(token, role, &m.name, &m.labels)
        && m.shape.kind == Kind::Oci
        && m.shape.cpus == 1
        && m.shape.memory == Bytes::mib(512)
        && m.shape.devices.len() == 1
        && m.shape
            .blocks()
            .any(|b| b.is_boot() && b.disk.as_str() == boot)
        && m.from.is_none()
        && m.moving.is_none()
        && m.arriving.is_none()
        && m.called_off.is_none()
}

async fn read(client: &Client, state: &Expected<'_>) -> Result<(Vec<Machine>, Vec<Disk>)> {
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
    let indices = slots(state.machines, machines.iter().map(|m| m.id.as_str()))?;
    for (m, i) in machines.iter().zip(indices) {
        if !matches_grader(
            m,
            state.token,
            state.roles[state.boot_offset + i],
            state.boots()[i].as_str(),
        ) || !state.matches_phase(i, m.phase, m.wanted, m.on.is_some())
        {
            return Err(CONFLICT.into());
        }
    }
    let indices = slots(state.disks, disks.iter().map(|d| d.id.as_str()))?;
    for (d, i) in disks.iter().zip(indices) {
        if !owns(state.token, state.roles[i], &d.name, &d.labels)
            || !matches!(d.state, DiskState::Ready)
            || d.frozen
            || d.doubtful.is_some()
            || d.size.whole() == 0
            || (state.boot_offset == 1
                && (d.architecture != disks[0].architecture || d.size != disks[0].size))
        {
            return Err(CONFLICT.into());
        }
    }
    machines.sort_by(|a, b| a.id.cmp(&b.id));
    disks.sort_by(|a, b| a.id.cmp(&b.id));
    Ok((machines, disks))
}

pub(super) async fn inspect(client: &Client, state: &Expected<'_>) -> Result<()> {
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
    fn ledger_pending_removal_keeps_both_disks_and_only_the_left_machine() {
        let mut state = State {
            token: "test".into(),
            machines: ["left".into(), "right".into()],
            disks: ["d1".into(), "d2".into()],
            cut: 15,
        };
        assert_eq!(Expected::ledger(&state).unwrap().boots(), ["d1", "d2"]);
        state.cut = 18;
        let expected = Expected::ledger(&state).unwrap();
        assert_eq!(expected.boots(), ["d1"]);
        assert_eq!(expected.roles, ["repoleft", "reporight"]);
        assert!(slots(expected.machines, ["left", "right"].into_iter()).is_err());
        assert!(slots(expected.machines, ["right"].into_iter()).is_err());
        assert!(slots(expected.disks, ["d1"].into_iter()).is_err());
        assert!(slots(expected.disks, ["d1", "foreign"].into_iter()).is_err());
        state.cut = 22;
        let expected = Expected::ledger(&state).unwrap();
        assert!(expected.boots().is_empty());
        assert!(slots(expected.machines, ["left"].into_iter()).is_err());
        assert!(slots(expected.machines, ["right"].into_iter()).is_err());
        assert!(slots(expected.disks, ["d1"].into_iter()).is_err());
        assert!(slots(expected.disks, ["d1", "foreign"].into_iter()).is_err());
        assert_eq!(
            slots(expected.disks, ["d2", "d1"].into_iter()).unwrap(),
            [1, 0]
        );
        for cut in [14, 16, 17, 19, 20, 21, 23] {
            state.cut = cut;
            assert!(Expected::ledger(&state).is_err());
        }
    }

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
    fn template_is_never_the_boot_and_only_active_roles_are_admitted() {
        let mut state = template_recovery::State {
            token: "test".to_owned(),
            machines: ["first".to_owned(), "second".to_owned()],
            disks: ["base".to_owned(), "boot1".to_owned(), "boot2".to_owned()],
            cut: 0,
        };
        for cut in 0..=59 {
            state.cut = cut;
            let roles = match cut {
                17 | 18 => ["gradetemplate", "gradeleft1", "graderight1"],
                43 | 44 => ["gradetemplate", "graderight2", "gradeleft2"],
                _ => {
                    assert!(Expected::template(&state).is_err());
                    continue;
                }
            };
            for (delta, machines, disks) in [
                (4, 1, 3),
                (5, 1, 3),
                (10, 0, 2),
                (11, 0, 2),
                (14, 0, 0),
                (15, 0, 0),
            ] {
                let reduced = Expected::after_removal(&state, delta).unwrap();
                assert_eq!(reduced.machines, &state.machines[..machines]);
                assert_eq!(reduced.disks, &state.disks[..disks]);
                assert_eq!(reduced.boots(), &state.disks[1..1 + machines]);
            }
            let live = Expected::template(&state).unwrap();
            assert_eq!(live.roles, roles);
            assert_eq!(live.boots(), ["boot1", "boot2"]);
            assert_eq!(
                slots(live.disks, ["boot2", "base", "boot1"].into_iter()).unwrap(),
                [2, 0, 1]
            );
            for seen in [
                &["boot1", "boot2"][..],
                &["base", "boot1", "boot1"],
                &["base", "boot1", "retired"],
                &["base", "boot1", "boot2", "retired"],
            ] {
                assert!(slots(live.disks, seen.iter().copied()).is_err());
            }
        }
    }

    #[test]
    fn stop_requires_the_exact_vm_to_be_stopped_and_unassigned() {
        use Phase::{Running, Stopped};
        for cut in [17, 18, 43, 44] {
            let state = template_recovery::State {
                token: "test".to_owned(),
                machines: ["first".to_owned(), "second".to_owned()],
                disks: ["base".to_owned(), "boot1".to_owned(), "boot2".to_owned()],
                cut,
            };
            for (delta, stopped) in [(2, 1), (3, 1), (6, 0), (7, 0)] {
                let live = Expected::after_removal(&state, delta).unwrap();
                assert_eq!(live.machines, &state.machines[..=stopped]);
                assert_eq!(live.disks, state.disks);
                assert_eq!(live.boots(), &state.disks[1..=1 + stopped]);
                assert!(live.matches_phase(stopped, Stopped, Stopped, false));
                assert!(!live.matches_phase(stopped, Stopped, Stopped, true));
                assert!(!live.matches_phase(stopped, Running, Stopped, true));
                assert!(!live.matches_phase(stopped, Stopped, Running, false));
                assert!(!live.matches_phase(stopped, Running, Running, true));
                if stopped == 1 {
                    let order = slots(live.machines, ["second", "first"].into_iter()).unwrap();
                    assert_eq!(order, [1, 0]);
                    assert!(live.matches_phase(order[1], Running, Running, true));
                    assert!(!live.matches_phase(order[1], Stopped, Stopped, false));
                    assert!(!live.matches_phase(order[1], Running, Running, false));
                } else {
                    assert!(slots(live.machines, ["second"].into_iter()).is_err());
                }
            }
            for delta in [0, 1, 8, 9, 12, 13, 16] {
                assert!(Expected::after_removal(&state, delta).is_err());
            }
        }
    }

    #[test]
    fn fixed_cleanup_keeps_both_disks_after_one_machine_is_gone() {
        let state = State {
            token: "test".to_owned(),
            machines: ["first".to_owned(), "second".to_owned()],
            disks: ["boot1".to_owned(), "boot2".to_owned()],
            cut: 19,
        };
        let live = Expected::fixed(&state).unwrap();
        assert_eq!(live.machines, ["first"]);
        assert_eq!(live.boots(), ["boot1"]);
        assert_eq!(live.disks, ["boot1", "boot2"]);
    }

    #[test]
    fn pending_seeded_removal_requires_only_left_vm_and_both_disks() {
        let mut state = State {
            token: "test".to_owned(),
            machines: ["left".to_owned(), "right".to_owned()],
            disks: ["left-boot".to_owned(), "right-boot".to_owned()],
            cut: 15,
        };
        let expected = Expected::seeded_after_removal(&state).unwrap();
        assert_eq!(expected.machines, ["left"]);
        assert_eq!(expected.boots(), ["left-boot"]);
        assert_eq!(expected.disks, ["left-boot", "right-boot"]);
        assert!(slots(expected.machines, ["left", "right"].into_iter()).is_err());
        assert!(slots(expected.machines, ["right"].into_iter()).is_err());
        assert!(slots(expected.disks, ["left-boot"].into_iter()).is_err());
        assert!(!expected.matches_phase(0, Phase::Stopped, Phase::Stopped, false));
        for cut in [14, 18, 19] {
            state.cut = cut;
            assert!(Expected::seeded_after_removal(&state).is_err());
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
