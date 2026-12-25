//! Guest-reported accounting for one machine, including its kernel, background
//! jobs and both probes. This neither measures host cost nor isolates a command.
//! CPU counters are raw Linux USER_HZ ticks. No clock frequency is assumed.

use serde_json::{Value, json};
use virtax::{Client, Exec};

// Keep the guest command constant and the response below the shared exec cap.
// Recheck boot identity after both reads. Never export that identity.
const READ: &str = r#"
cat /proc/sys/kernel/random/boot_id
head -n 1 /proc/stat
grep '^MemAvailable:' /proc/meminfo
cat /proc/sys/kernel/random/boot_id
"#;

pub struct Sample {
    machine: String,
    boot: String,
    ticks: [u64; 8],
    available_bytes: u64,
}

fn number(raw: &str) -> Result<u64, String> {
    if !raw.bytes().all(|c| c.is_ascii_digit()) {
        return Err("non-decimal guest counter".into());
    }
    raw.parse().map_err(|_| "invalid guest counter".into())
}

fn parse(machine: &str, bytes: &[u8]) -> Result<Sample, String> {
    let text = std::str::from_utf8(bytes).map_err(|_| "invalid guest meter encoding")?;
    let mut lines = text.lines();
    let boot = lines.next().ok_or("missing guest boot ID")?;
    if machine.trim().is_empty()
        || boot.len() != 36
        || !boot.bytes().enumerate().all(|(i, c)| match i {
            8 | 13 | 18 | 23 => c == b'-',
            _ => c.is_ascii_hexdigit(),
        })
    {
        return Err("invalid meter identity".into());
    }
    let mut cpu = lines
        .next()
        .ok_or("missing /proc/stat")?
        .split_ascii_whitespace();
    if cpu.next() != Some("cpu") {
        return Err("expected aggregate guest CPU counters".into());
    }
    let values = cpu.map(number).collect::<Result<Vec<_>, _>>()?;
    // guest and guest_nice are already included in user and nice.
    if !(8..=10).contains(&values.len()) {
        return Err("unexpected guest CPU field count".into());
    }
    let mut ticks = [0; 8];
    ticks.copy_from_slice(&values[..8]);
    let mut mem = lines
        .next()
        .ok_or("missing /proc/meminfo")?
        .split_ascii_whitespace();
    if mem.next() != Some("MemAvailable:") {
        return Err("missing guest MemAvailable".into());
    }
    let available_bytes = number(mem.next().ok_or("missing available memory value")?)?
        .checked_mul(1024)
        .ok_or("guest memory overflow")?;
    if mem.next() != Some("kB") || mem.next().is_some() {
        return Err("unexpected guest memory units".into());
    }
    if lines.next() != Some(boot) || lines.next().is_some() {
        return Err("inconsistent guest meter response".into());
    }
    Ok(Sample {
        machine: machine.to_owned(),
        boot: boot.to_owned(),
        ticks,
        available_bytes,
    })
}

pub async fn sample(client: &Client, id: &str) -> Result<Sample, String> {
    if id.trim().is_empty() {
        return Err("missing guest machine ID".into());
    }
    let bytes = super::exec(client, id, Exec::new(["sh", "-ec", READ]), vec![]).await?;
    parse(id, &bytes)
}

pub fn delta(a: &Sample, b: &Sample) -> Result<Value, String> {
    if a.machine != b.machine || a.boot != b.boot {
        return Err("guest meter identity changed".into());
    }
    // Linux can revise iowait downwards. Preserve its signed difference and
    // exclude it from busy ticks. Reject decreases of the other counters.
    let mut diff = [0_u64; 8];
    for (i, value) in diff.iter_mut().enumerate() {
        if i != 4 {
            *value = b.ticks[i]
                .checked_sub(a.ticks[i])
                .ok_or("guest CPU counter reset")?;
        }
    }
    let iowait = i64::try_from(i128::from(b.ticks[4]) - i128::from(a.ticks[4]))
        .map_err(|_| "guest iowait difference overflow")?;
    let busy = [0, 1, 2, 5, 6]
        .into_iter()
        .try_fold(0_u64, |sum, i| sum.checked_add(diff[i]))
        .ok_or("guest CPU tick sum overflow")?;
    Ok(json!({
        "scope": "guest_wide",
        "source": "guest_procfs",
        "cpu_unit": "USER_HZ ticks",
        "cpu_busy_ticks": busy,
        "cpu_ticks_by_mode": {
            "user": diff[0], "nice": diff[1], "system": diff[2],
            "idle": diff[3], "iowait": iowait, "irq": diff[5],
            "softirq": diff[6], "steal": diff[7],
        },
        "mem_available_before_bytes": a.available_bytes,
        "mem_available_after_bytes": b.available_bytes,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    const BOOT: &str = "78123147-86b0-43a0-a975-9bc8c7638421";

    fn data(cpu: &str, mem: &str) -> String {
        format!("{BOOT}\n{cpu}\nMemAvailable:   {mem}\n{BOOT}\n")
    }

    #[test]
    fn counts_only_executing_modes_and_redacts_identity() {
        let a = parse(
            "secret",
            data("cpu  1 2 3 4 5 6 7 8 0 0", "10 kB").as_bytes(),
        )
        .unwrap();
        let b = parse(
            "secret",
            data("cpu  4 4 4 6 4 8 8 9 2 2", "9 kB").as_bytes(),
        )
        .unwrap();
        let v = delta(&a, &b).unwrap();
        assert_eq!(v["scope"], "guest_wide");
        assert_eq!(v["cpu_busy_ticks"], 9);
        assert_eq!(v["cpu_ticks_by_mode"]["iowait"], -1);
        assert_eq!(v["mem_available_before_bytes"], 10_240);
        assert_eq!(v["mem_available_after_bytes"], 9_216);
        assert!(!v.to_string().contains(BOOT));
        assert!(!v.to_string().contains("secret"));
        assert_eq!(delta(&a, &a).unwrap()["cpu_busy_ticks"], 0);
    }

    #[test]
    fn rejects_bad_samples() {
        let cpu = "cpu 0 1 2 3 4 5 6 7";
        for text in [
            data("cpu0 0 1 2 3 4 5 6 7", "1 kB"),
            data("cpu 0 1 2", "1 kB"),
            data("cpu -1 1 2 3 4 5 6 7", "1 kB"),
            data(cpu, "10 MB"),
            data(cpu, "18446744073709551615 kB"),
            data(cpu, "1 kB") + "extra",
            data(cpu, "1 kB").replacen(BOOT, "00000000-aaaa-bbbb-cccc-0123456789ab", 1),
        ] {
            assert!(parse("m", text.as_bytes()).is_err());
        }
        assert!(parse("m", &[0xff]).is_err());
    }

    #[test]
    fn rejects_cross_guest_reboot_reset_and_overflow() {
        let raw = data("cpu 1 2 3 4 5 6 7 8", "1 kB");
        let a = parse("a", raw.as_bytes()).unwrap();
        let mut b = parse("b", raw.as_bytes()).unwrap();
        assert!(delta(&a, &b).is_err());
        b.machine.clone_from(&a.machine);
        b.boot.clear();
        assert!(delta(&a, &b).is_err());
        b.boot.clone_from(&a.boot);
        b.ticks[2] = 0;
        assert!(delta(&a, &b).is_err());
        b.ticks.fill(u64::MAX);
        b.ticks[4] = 5;
        assert!(delta(&a, &b).is_err());
    }
}
