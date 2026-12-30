//! Read-only observations. No dynamic paths or kernel declarations enter the public report.
use super::read;
use serde_json::{Value, json};
use std::{collections::BTreeSet, fs::File, io::Read, path::Path};

pub(super) fn controllers(input: &str) -> Option<Vec<&'static str>> {
    let mut seen = BTreeSet::new();
    for name in input.split_whitespace() {
        if !name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_') || !seen.insert(name) {
            return None;
        }
    }
    Some(
        ["cpu", "memory", "io", "cpuset", "pids"]
            .into_iter()
            .filter(|name| seen.contains(name))
            .collect(),
    )
}

// Kernel cpulists are sorted, inclusive and disjoint. Bound expansion before
// using any index to read a topology file.
fn cpus(input: &str) -> Option<Vec<u32>> {
    let mut out = Vec::new();
    for part in input.trim().split(',') {
        let (a, b) = part.split_once('-').unwrap_or((part, part));
        let (first, last) = (a.parse::<u32>().ok()?, b.parse::<u32>().ok()?);
        if first > last || last >= 65536 || out.last().is_some_and(|n| *n >= first) {
            return None;
        }
        out.extend(first..=last);
    }
    Some(out)
}

pub(super) fn cpu_count(input: &str) -> Option<usize> {
    Some(cpus(input)?.len())
}

pub(super) fn topology() -> Option<Value> {
    let root = Path::new("/sys/devices/system/cpu");
    let online = read(root.join("online"))?;
    let ids = cpus(&online)?;
    let mut packages = BTreeSet::new();
    let mut cores = BTreeSet::new();
    for cpu in &ids {
        let dir = root.join(format!("cpu{cpu}/topology"));
        let number = |file: &str| read(dir.join(file))?.trim().parse::<u32>().ok();
        let package = number("physical_package_id")?;
        packages.insert(package);
        cores.insert((package, number("core_id")?));
    }
    (read(root.join("online"))? == online).then(|| {
        json!({
            "online_logical_cpus": ids.len(),
            "package_ids": packages.len(),
            "package_core_pairs": cores.len()
        })
    })
}

fn btf_header(bytes: [u8; 24]) -> Option<Value> {
    if u16::from_ne_bytes([bytes[0], bytes[1]]) != 0xeb9f || bytes[2] != 1 || bytes[3] != 0 {
        return None;
    }
    let word = |i: usize| u32::from_ne_bytes(bytes[i..i + 4].try_into().unwrap());
    let (header, types, strings) = (word(4), word(12), word(20));
    if header < 24 || types == 0 || strings == 0 || word(8).checked_add(types)? > word(16) {
        return None;
    }
    Some(json!({"version":1, "header_bytes":header, "type_bytes":types, "string_bytes":strings}))
}

pub(super) fn btf() -> Option<Value> {
    let mut bytes = [0; 24];
    File::open("/sys/kernel/btf/vmlinux")
        .ok()?
        .read_exact(&mut bytes)
        .ok()?;
    btf_header(bytes)
}

// Emit only the selected scalar fields, never the raw tracepoint print format.
fn layout(input: &str, event: &str, required: &[&str]) -> Option<Value> {
    if input.lines().next()?.strip_prefix("name:")?.trim() != event {
        return None;
    }
    let mut fields = serde_json::Map::new();
    for declaration in input
        .lines()
        .filter_map(|line| line.trim().strip_prefix("field:"))
    {
        let mut parts = declaration.split(';');
        let field = parts.next()?.split_whitespace().last()?;
        if !required.contains(&field) {
            continue;
        }
        let mut next = |key: &str| {
            parts
                .next()?
                .trim()
                .strip_prefix(key)?
                .trim()
                .parse::<u32>()
                .ok()
        };
        let offset = next("offset:")?;
        let size = next("size:")?;
        let signed = next("signed:")?;
        offset.checked_add(size)?;
        if !matches!(size, 1 | 2 | 4 | 8) || signed > 1 || fields.contains_key(field) {
            return None;
        }
        fields.insert(
            field.into(),
            json!({"offset":offset, "size":size, "signed":signed == 1}),
        );
    }
    (fields.len() == required.len()).then_some(Value::Object(fields))
}

pub(super) fn formats() -> Value {
    let probe = |group: &str, event: &str, fields: &[&str]| {
        let input = read(format!("/sys/kernel/tracing/events/{group}/{event}/format"))?;
        layout(&input, event, fields)
    };
    json!({
        "kvm_exit":probe("kvm","kvm_exit",&["common_pid","exit_reason"]),
        "sched_switch":probe("sched","sched_switch",&["prev_pid","next_pid","prev_state"]),
        "sched_wakeup":probe("sched","sched_wakeup",&["pid","target_cpu"]),
        "block_rq_issue":probe("block","block_rq_issue",&["dev","sector","nr_sector"])
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_subtree_differs_from_invalid_or_unknown() {
        assert_eq!(controllers(""), Some(vec![]));
        assert_eq!(
            controllers("cpuset cpu pids hugetlb"),
            Some(vec!["cpu", "cpuset", "pids"])
        );
        assert!(controllers("cpu cpu").is_none());
        assert!(controllers("cpu +memory").is_none());
    }

    #[test]
    fn sparse_online_sets_require_disjoint_ordered_ranges() {
        assert_eq!(cpu_count("0,2-4,8\n"), Some(5));
        for input in ["", "1,1", "1-2,2-5", "9-2", "3,0", "0-4294967295", "0-"] {
            assert!(cpu_count(input).is_none());
        }
    }

    #[test]
    fn header_requires_native_magic_and_non_overlapping_sections() {
        let mut bytes = [0; 24];
        bytes[..2].copy_from_slice(&0xeb9fu16.to_ne_bytes());
        bytes[2] = 1;
        bytes[4..8].copy_from_slice(&24u32.to_ne_bytes());
        bytes[12..16].copy_from_slice(&12u32.to_ne_bytes());
        bytes[16..20].copy_from_slice(&12u32.to_ne_bytes());
        bytes[20..24].copy_from_slice(&2u32.to_ne_bytes());
        assert_eq!(btf_header(bytes).unwrap()["type_bytes"], 12);
        for index in [0, 2, 3, 12] {
            let mut bad = bytes;
            bad[index] ^= 1;
            assert!(btf_header(bad).is_none());
        }
    }

    #[test]
    fn layout_requires_all_requested_fields_once() {
        let sample = "name: sched_wakeup\nID: 12\nformat:\n\tfield:pid_t pid;\toffset:24;\tsize:4;\tsigned:1;\n";
        let parse = |s: &str| layout(s, "sched_wakeup", &["pid"]);
        assert_eq!(parse(sample).unwrap()["pid"]["offset"], 24);
        assert!(layout(sample, "sched_wakeup", &["pid", "target_cpu"]).is_none());
        assert!(parse(&sample.repeat(2)).is_none());
        assert!(parse(&sample.replace("size:4", "size:0")).is_none());
        assert!(parse(&sample.replace("sched_wakeup", "sched_switch")).is_none());
    }
}
