//! Local Linux capability observations and a pure shadow accounting policy.
//! There is no VM adapter, privileged loader or enforcement path in this crate.

pub mod budget;
mod capability;
pub mod shadow;

use serde_json::{Value, json};
use std::{
    fs,
    io::ErrorKind,
    os::unix::fs::{FileTypeExt, MetadataExt},
    path::{Component, Path, PathBuf},
};

fn read(path: impl AsRef<Path>) -> Option<String> {
    fs::read_to_string(path).ok()
}

fn presence(path: &str) -> &'static str {
    match fs::metadata(path) {
        Ok(m) if path == "/dev/kvm" && (!m.file_type().is_char_device() || m.rdev() != 0x0ae8) => {
            "unexpected_device"
        }
        Ok(_) => "present",
        Err(e) if e.kind() == ErrorKind::NotFound => "not_visible",
        Err(e) if e.kind() == ErrorKind::PermissionDenied => "denied",
        Err(_) => "unknown",
    }
}

fn kernel_version(release: &str) -> Option<Value> {
    let mut parts = release.trim().split(['.', '-']);
    let major = parts.next()?.parse::<u32>().ok()?;
    let minor = parts.next()?.parse::<u32>().ok()?;
    Some(json!({"major":major,"minor":minor,"at_least_6_17":(major,minor)>=(6,17)}))
}

fn pressure(input: &str) -> Option<Value> {
    let mut report = serde_json::Map::new();
    for line in input.lines() {
        let mut words = line.split_whitespace();
        let level = words.next()?;
        if !matches!(level, "some" | "full") || report.contains_key(level) {
            return None;
        }
        let mut values = serde_json::Map::new();
        for word in words {
            let (k, v) = word.split_once('=')?;
            if values.contains_key(k) {
                return None;
            }
            let number = match k {
                "avg10" | "avg60" | "avg300" => {
                    let n = v.parse::<f64>().ok()?;
                    if !(0.0..=100.0).contains(&n) {
                        return None;
                    }
                    json!(n)
                }
                "total" => json!(v.parse::<u64>().ok()?),
                _ => return None,
            };
            values.insert(k.into(), number);
        }
        if values.len() != 4 {
            return None;
        }
        report.insert(level.into(), Value::Object(values));
    }
    report.contains_key("some").then_some(Value::Object(report))
}

fn psi(dir: &Path, suffix: &str) -> Value {
    let mut map = serde_json::Map::new();
    for name in ["cpu", "memory", "io"] {
        let result = read(dir.join(format!("{name}{suffix}"))).and_then(|s| pressure(&s));
        map.insert(name.into(), json!(result));
    }
    Value::Object(map)
}

fn limit(raw: &str) -> Option<Value> {
    match raw.trim() {
        "max" => Some(json!("max")),
        n => Some(json!(n.parse::<u64>().ok()?)),
    }
}

fn quota(raw: &str) -> Option<Value> {
    let mut parts = raw.split_whitespace();
    let quota = limit(parts.next()?)?;
    let period = parts.next()?.parse::<u64>().ok()?;
    if period == 0 || parts.next().is_some() {
        return None;
    }
    Some(json!({"quota_us":quota,"period_us":period}))
}

fn cpu_stats(raw: &str) -> Option<Value> {
    let mut fields = serde_json::Map::new();
    for line in raw.lines() {
        let mut words = line.split_whitespace();
        let field = words.next()?;
        if matches!(
            field,
            "usage_usec"
                | "user_usec"
                | "system_usec"
                | "nr_periods"
                | "nr_throttled"
                | "throttled_usec"
        ) {
            let n = words.next()?.parse::<u64>().ok()?;
            if words.next().is_some() || fields.insert(field.into(), json!(n)).is_some() {
                return None;
            }
        }
    }
    fields
        .contains_key("usage_usec")
        .then_some(Value::Object(fields))
}

// Resolve only the standard cgroup2 mount. Never guess the caller's accounting
// boundary by silently substituting the hierarchy root.
fn resolve(mounts: &str, membership: &str) -> Option<(PathBuf, bool)> {
    let mut groups = membership.lines().filter_map(|l| l.strip_prefix("0::"));
    let member = Path::new(groups.next()?);
    if groups.next().is_some()
        || !member.is_absolute()
        || member.components().any(|c| c == Component::ParentDir)
    {
        return None;
    }
    let mut matches = mounts.lines().filter_map(|line| {
        let (left, right) = line.split_once(" - ")?;
        let mut fields = left.split_whitespace().skip(3);
        let root = fields.next()?;
        let mount = fields.next()?;
        let flags = fields.next()?;
        if mount != "/sys/fs/cgroup"
            || !right.starts_with("cgroup2 ")
            || !root.starts_with('/')
            || root.contains('\\')
        {
            return None;
        }
        let rel = member.strip_prefix(root).ok()?;
        Some((
            Path::new(mount).join(rel),
            flags.split(',').any(|s| s == "ro"),
        ))
    });
    let group = matches.next()?;
    matches.next().is_none().then_some(group)
}

fn cgroup() -> Option<Value> {
    let membership = read("/proc/self/cgroup")?;
    let (dir, ro) = resolve(&read("/proc/self/mountinfo")?, &membership)?;
    let field = |name: &str| read(dir.join(name));
    let controllers = field("cgroup.controllers")?;
    let visible = capability::controllers(&controllers)?;
    let report = json!({
        "scope":"collector_membership",
        "mount_read_only":ro,
        "controllers":visible,
        "subtree_control":field("cgroup.subtree_control").and_then(|s|capability::controllers(&s)),
        "cpuset_effective_cpu_count":field("cpuset.cpus.effective").and_then(|s|capability::cpu_count(&s)),
        "delegation_tested":false,
        "cpu_stat":field("cpu.stat").and_then(|s|cpu_stats(&s)),
        "cpu_max":field("cpu.max").and_then(|s|quota(&s)),
        "memory_current_bytes":field("memory.current").and_then(|s|s.trim().parse::<u64>().ok()),
        "memory_high_bytes":field("memory.high").and_then(|s|limit(&s)),
        "memory_max_bytes":field("memory.max").and_then(|s|limit(&s)),
        "pressure":psi(&dir,".pressure")
    });
    (read("/proc/self/cgroup")? == membership).then_some(report)
}

fn available(input: &str) -> Option<u64> {
    let mut fields = input
        .lines()
        .find_map(|l| l.strip_prefix("MemAvailable:"))?
        .split_whitespace();
    let kb = fields.next()?.parse::<u64>().ok()?;
    if fields.next()? != "kB" || fields.next().is_some() {
        return None;
    }
    kb.checked_mul(1024)
}

/// Reads fixed Linux interfaces. A missing or malformed measurement is null.
/// Metadata visibility does not establish permission to use KVM or attach probes.
pub fn doctor() -> Result<String, String> {
    serde_json::to_string_pretty(&json!({
        "schema":"tomo.doctor.v1",
        "scope":"local_namespace",
        "per_vm_attribution":false,
        "live_qualified":false,
        "kernel":read("/proc/sys/kernel/osrelease").and_then(|s|kernel_version(&s)),
        "kvm":{"device":presence("/dev/kvm"),"api_tested":false},
        "pressure":psi(Path::new("/proc/pressure"),""),
        "mem_available_bytes":read("/proc/meminfo").and_then(|s|available(&s)),
        "cgroup_v2":cgroup(),
        "cpu_topology":capability::topology(),
        "btf_header":capability::btf(),
        "tracepoint_fields":capability::formats(),
        "probes":{
            "btf":presence("/sys/kernel/btf/vmlinux"),
            "kvm_exit":presence("/sys/kernel/tracing/events/kvm/kvm_exit/format"),
            "sched_switch":presence("/sys/kernel/tracing/events/sched/sched_switch/format"),
            "block_rq_issue":presence("/sys/kernel/tracing/events/block/block_rq_issue/format")
        }
    }))
    .map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_limits_and_signals_without_substituting_zero() {
        assert_eq!(quota("max 100000\n").unwrap()["quota_us"], "max");
        assert_eq!(quota("400000 100000").unwrap()["quota_us"], 400000);
        assert!(quota("max 0").is_none());
        assert_eq!(available("MemAvailable: 15 kB"), Some(15360));
        assert!(available("MemAvailable: 18446744073709551615 kB").is_none());
        assert!(cpu_stats("nr_periods 4\n").is_none());
        assert!(cpu_stats("usage_usec 0\nusage_usec 1").is_none());
        assert_eq!(
            cpu_stats("usage_usec 42\nunknown 7").unwrap(),
            json!({"usage_usec":42})
        );
        assert_eq!(
            kernel_version("6.17.0-custom").unwrap()["at_least_6_17"],
            true
        );
    }

    #[test]
    fn pressure_requires_valid_complete_rows() {
        let line = "some avg10=0.00 avg60=1.00 avg300=2.00 total=3";
        assert_eq!(pressure(line).unwrap()["some"]["total"], 3);
        assert!(pressure("some total=9").is_none());
        assert!(pressure(&line.replace("0.00", "NaN")).is_none());
        assert!(pressure(&line.replace("0.00", "120")).is_none());
        assert!(pressure(&format!("{line}\n{line}")).is_none());
    }

    #[test]
    fn resolves_visible_group_or_reports_unknown() {
        let mount = "11 1 0:23 /slice /sys/fs/cgroup ro,nodev - cgroup2 cgroup2 rw";
        assert_eq!(
            resolve(mount, "0::/slice/job").unwrap(),
            (PathBuf::from("/sys/fs/cgroup/job"), true)
        );
        assert!(resolve(mount, "0::/slice/../../etc").is_none());
        assert!(resolve(mount, "0::/other").is_none());
        assert!(resolve(mount, "0::/slice/a\n0::/slice/b").is_none());
    }

    #[test]
    fn local_snapshot_does_not_assert_attribution() {
        let output = doctor().unwrap();
        let v: Value = serde_json::from_str(&output).unwrap();
        assert_eq!(v["schema"], "tomo.doctor.v1");
        assert_eq!(v["live_qualified"], false);
        assert_eq!(v["per_vm_attribution"], false);
        assert_eq!(v["kvm"]["api_tested"], false);
        assert!(!output.contains('/'));
    }
}
