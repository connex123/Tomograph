//! Conservative local admission heuristic for the dedicated single-worker lab.
//! /proc describes the driver host. These checks cannot reserve resources,
//! discover remote capacity or predict memory use by submitted workloads.
use serde_json::{Value, json};
use std::{env, fs, thread};

// Budget the whole configured guest (no CoW discount), plus a VMM allowance.
const GUEST_MIB: u64 = 512;
const VMM_MIB: u64 = 128;
const HEADROOM_MIB: u64 = 1024;

#[derive(Debug, Copy, Clone)]
struct Host {
    available_mib: u64,
    affinity: usize,
    parallelism: usize,
}

fn field<'a>(raw: &'a str, key: &str) -> Result<&'a str, String> {
    let mut values = raw.lines().filter_map(|line| line.strip_prefix(key));
    let value = values.next().ok_or("missing host capacity field")?;
    if values.next().is_some() {
        return Err("ambiguous host capacity field".into());
    }
    Ok(value.trim())
}

fn memory_mib(raw: &str) -> Result<u64, String> {
    let mut fields = field(raw, "MemAvailable:")?.split_ascii_whitespace();
    let kib = fields
        .next()
        .and_then(|s| s.parse::<u64>().ok())
        .ok_or("invalid MemAvailable")?;
    if fields.next() != Some("kB") || fields.next().is_some() {
        return Err("unexpected MemAvailable units".into());
    }
    Ok(kib / 1024)
}

fn affinity(raw: &str) -> Result<usize, String> {
    let mut count = 0usize;
    let mut last = None;
    for range in field(raw, "Cpus_allowed_list:")?.split(',') {
        let (lo, hi) = range.split_once('-').unwrap_or((range, range));
        let lo = lo.parse::<u32>().map_err(|_| "invalid CPU affinity")?;
        let hi = hi.parse::<u32>().map_err(|_| "invalid CPU affinity")?;
        if lo > hi || last.is_some_and(|end| lo <= end) {
            return Err("invalid CPU affinity range".into());
        }
        count = count
            .checked_add((hi - lo) as usize)
            .and_then(|v| v.checked_add(1))
            .ok_or("CPU count overflow")?;
        last = Some(hi);
    }
    Ok(count)
}

fn cap(value: Option<&str>) -> Result<usize, String> {
    match value {
        None | Some("2") => Ok(2),
        Some("1") => Ok(1),
        _ => Err("TOMO_MAX_PARALLEL must be 1 or 2".into()),
    }
}

impl Host {
    fn read() -> Result<Self, String> {
        Ok(Self {
            available_mib: memory_mib(
                &fs::read_to_string("/proc/meminfo").map_err(|_| "cannot inspect host memory")?,
            )?,
            affinity: affinity(
                &fs::read_to_string("/proc/self/status")
                    .map_err(|_| "cannot inspect CPU affinity")?,
            )?,
            parallelism: thread::available_parallelism()
                .map_err(|_| "cannot determine host parallelism")?
                .get(),
        })
    }

    fn evidence(self) -> Value {
        json!({"available_mib": self.available_mib, "affinity_cpus":self.affinity, "available_parallelism":self.parallelism})
    }

    fn capacity(self, include_parent: bool) -> Result<usize, String> {
        let required = HEADROOM_MIB + (1 + u64::from(include_parent)) * (GUEST_MIB + VMM_MIB);
        if self.available_mib < required {
            return Err(format!(
                "admission refused: need {required} MiB available on driver host, observed {} MiB",
                self.available_mib
            ));
        }
        // The parent is idle. Allow time sharing for a single child, but
        // require two child CPUs plus one host CPU for a paired run.
        Ok(
            if self.available_mib >= required + GUEST_MIB + VMM_MIB
                && self.affinity.min(self.parallelism) >= 3
            {
                2
            } else {
                1
            },
        )
    }
}

pub struct Admission {
    start: Host,
    cap: usize,
}

impl Admission {
    pub fn before_parent() -> Result<Self, String> {
        let requested = env::var_os("TOMO_MAX_PARALLEL");
        let cap = cap(requested
            .as_ref()
            .map(|s| s.to_str().ok_or("invalid TOMO_MAX_PARALLEL encoding"))
            .transpose()?)?;
        let start = Host::read()?;
        start.capacity(true)?;
        Ok(Self { start, cap })
    }

    pub fn before_children(&self) -> Result<(usize, Value), String> {
        self.decide(Host::read()?)
    }

    fn decide(&self, current: Host) -> Result<(usize, Value), String> {
        let count = self
            .cap
            .min(self.start.capacity(true)?)
            .min(current.capacity(false)?);
        Ok((
            count,
            json!({
                "scope":"local_driver_host","policy":"submission.v1",
                "guest_mib":GUEST_MIB,"vmm_allowance_mib":VMM_MIB,"headroom_mib":HEADROOM_MIB,
                "max_parallel":self.cap,"admitted_children":count,
                "before_parent":self.start.evidence(),"before_children":current.evidence()
            }),
        ))
    }

    pub fn before_replacement() -> Result<Value, String> {
        let current = Host::read()?;
        current.capacity(false)?;
        Ok(current.evidence())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_host_counters_and_rejects_ambiguous_data() {
        assert_eq!(memory_mib("MemAvailable: 2049 kB\n").unwrap(), 2);
        for bad in [
            "MemFree: 42 kB",
            "MemAvailable: 9 MB",
            "MemAvailable: 9 kB\nMemAvailable: 9 kB",
        ] {
            assert!(memory_mib(bad).is_err());
        }
        assert_eq!(affinity("Cpus_allowed_list:\t0-2,7,10-12\n").unwrap(), 7);
        for bad in ["", "0-2,2", "1-0", "0,,1", "3-4-5"] {
            assert!(affinity(&format!("Cpus_allowed_list: {bad}")).is_err());
        }
        assert_eq!(cap(None).unwrap(), 2);
        assert_eq!(cap(Some("1")).unwrap(), 1);
        assert_eq!(cap(Some("2")).unwrap(), 2);
        for value in ["0", "3", "", " 1"] {
            assert!(cap(Some(value)).is_err());
        }
    }

    #[test]
    fn parent_is_budgeted_and_rechecks_only_reduce_admission() {
        let host = Host {
            available_mib: 2944,
            affinity: 3,
            parallelism: 3,
        };
        let plan = Admission {
            start: host,
            cap: 2,
        };
        assert_eq!(plan.decide(host).unwrap().0, 2);
        assert_eq!(Admission { cap: 1, ..plan }.decide(host).unwrap().0, 1);
        for start in [
            Host {
                available_mib: 2943,
                ..host
            },
            Host {
                affinity: 2,
                ..host
            },
            Host {
                parallelism: 1,
                ..host
            },
        ] {
            assert_eq!(Admission { start, cap: 2 }.decide(host).unwrap().0, 1);
        }
        let low = Host {
            available_mib: 2303,
            ..host
        };
        assert!(low.capacity(true).is_err());
        assert_eq!(plan.decide(low).unwrap().0, 1);
        assert!(
            plan.decide(Host {
                available_mib: 1663,
                ..host
            })
            .is_err()
        );
    }
}
