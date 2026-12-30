//! Each adapter binary accepts exactly one homogeneous Virtax runtime. The
//! runtime feature is independent of the version of the Rust transport SDK.
use serde_json::Value;
pub mod placement;
pub mod workers;

#[cfg(not(feature = "virtax-021"))]
const TARGET: (&str, u32) = ("d9ad17fef3331ffd", 9);
#[cfg(feature = "virtax-021")]
const TARGET: (&str, u32) = ("8c7846ee18fee6db", 10);

pub const BUILD: &str = TARGET.0;
pub const RULES: u32 = TARGET.1;
pub const SDK: &str = "0.1.21";

fn check(build: &str, rules: u32, mixed: bool, raising: bool) -> Result<(), &'static str> {
    if mixed || raising {
        return Err("mixed cluster builds or pending rules raise");
    }
    if (build, rules) != TARGET {
        return Err("cluster build or rules do not match the compiled Virtax target");
    }
    Ok(())
}

pub fn require_runtime(version: &virtax::Version) -> Result<(), &'static str> {
    check(
        &version.build,
        version.rules,
        !version.differing.is_empty(),
        version.raise.is_some(),
    )
}

/// Recovery must agree with the original signed-off inventory observation
/// as well as independently rechecking the current cluster.
pub fn matches_inventory(details: &Value) -> bool {
    details["build"] == BUILD && details["rules"] == RULES && details["empty_reads"] == 2
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn only_the_selected_pair_is_accepted() {
        for (build, rules, feature) in [
            ("d9ad17fef3331ffd", 9, false),
            ("8c7846ee18fee6db", 10, true),
        ] {
            let allowed = cfg!(feature = "virtax-021") == feature;
            assert_eq!(check(build, rules, false, false).is_ok(), allowed);
            assert_eq!(
                matches_inventory(&json!({"build":build,"rules":rules,"empty_reads":2})),
                allowed
            );
        }
        for rules in [0, 1, 9, 10, 11] {
            assert_eq!(check(BUILD, rules, false, false).is_ok(), rules == RULES);
        }
        assert!(check("", RULES, false, false).is_err());
    }

    #[test]
    fn mixed_or_pending_changes_always_fail() {
        for (mixed, raising) in [(true, false), (false, true), (true, true)] {
            assert!(check(BUILD, RULES, mixed, raising).is_err());
        }
    }

    #[test]
    fn recovery_needs_explicit_matching_rules_and_two_reads() {
        for bad in [
            json!({"build":BUILD,"empty_reads":2}),
            json!({"build":BUILD,"rules":RULES.to_string(),"empty_reads":2}),
            json!({"build":BUILD,"rules":RULES+1,"empty_reads":2}),
            json!({"build":BUILD,"rules":RULES,"empty_reads":1}),
        ] {
            assert!(!matches_inventory(&bad));
        }
    }
}
