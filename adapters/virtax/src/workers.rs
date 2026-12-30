//! Check sampled placement against worker health. Node names are private and
//! neither node health nor a matching build establishes a process lifetime.
use std::collections::BTreeSet;
use virtax::{Applies, Health, Member, Membership, Nodes};

fn ready(
    membership: Membership,
    health: Health,
    held: Option<&str>,
    build: Option<&str>,
    applies: Option<Applies>,
) -> bool {
    membership == Membership::Serving
        && health == Health::Alive
        && held.is_none()
        && build == Some(crate::BUILD)
        && applies.is_some_and(|range| (range.from..=range.to).contains(&crate::RULES))
}

fn check<'a>(
    assigned: &BTreeSet<String>,
    nodes: impl Iterator<Item = (&'a str, bool)>,
) -> Result<(), &'static str> {
    let mut seen = BTreeSet::new();
    for (name, usable) in nodes {
        if !assigned.contains(name) {
            continue;
        }
        if !usable || name.trim().is_empty() || !seen.insert(name) {
            return Err("assigned worker unavailable, incompatible or ambiguous");
        }
    }
    if seen.len() != assigned.len() {
        return Err("assigned worker missing from node inventory");
    }
    Ok(())
}

/// Every assigned name must resolve to exactly one eligible worker. Controls
/// and ingress nodes participate in name resolution. Placement exclusion
/// affects admission of new machines only.
pub fn verify(nodes: &Nodes, assigned: &BTreeSet<String>) -> Result<(), &'static str> {
    let controls = nodes
        .controls
        .iter()
        .map(|node| (node.name.as_str(), false));
    let members = nodes.members.iter().map(|node| {
        let usable = match node {
            Member::Worker(worker) => ready(
                worker.membership,
                worker.health,
                worker.held.as_deref(),
                worker.build.as_deref(),
                worker.applies,
            ),
            _ => false,
        };
        (node.name().as_str(), usable)
    });
    check(assigned, controls.chain(members))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{BUILD, RULES};

    #[test]
    fn requires_unique_eligible_coverage_only_for_assigned_names() {
        let assigned = BTreeSet::from(["a".to_owned(), "b".to_owned()]);
        let valid = [("b", true), ("unrelated", false), ("a", true)];
        check(&assigned, valid.into_iter()).unwrap();
        for bad in [
            vec![("a", true)],
            vec![("a", true), ("a", true)],
            vec![("a", true), ("b", false)],
            vec![("a", true), ("b", true), ("a", true)],
            vec![("a", true), ("b", true), ("a", false)],
            vec![("a", false), ("b", true), ("a", true)],
        ] {
            assert!(check(&assigned, bad.into_iter()).is_err());
        }
        for name in ["", " "] {
            assert!(
                check(
                    &BTreeSet::from([name.to_owned()]),
                    [(name, true)].into_iter()
                )
                .is_err()
            );
        }
    }

    #[test]
    fn requires_positive_health_and_inclusive_build_compatibility() {
        use Health::{Alive, Dead};
        use Membership::{Drained, Draining, Serving};
        let build = Some(BUILD);
        let rules = Some(Applies::new(RULES, RULES));
        assert!(ready(Serving, Alive, None, build, rules));
        assert!(ready(
            Serving,
            Alive,
            None,
            build,
            Some(Applies::new(1, RULES))
        ));
        for status in [Draining, Drained] {
            assert!(!ready(status, Alive, None, build, rules));
        }
        assert!(!ready(Serving, Dead, None, build, rules));
        assert!(!ready(Serving, Alive, Some(""), build, rules));
        assert!(!ready(Serving, Alive, None, None, rules));
        assert!(!ready(Serving, Alive, None, Some("other"), rules));
        for range in [
            None,
            Some(Applies::new(1, RULES - 1)),
            Some(Applies::new(RULES + 1, RULES + 2)),
            Some(Applies::new(RULES + 1, RULES - 1)),
        ] {
            assert!(!ready(Serving, Alive, None, build, range));
        }
    }
}
