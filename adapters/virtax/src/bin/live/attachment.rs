//! G4 attachment qualification on disposable, trusted, whole-filesystem copies.
//! Only enumerate and read the ext4 signature. No mounting or guest writes to copies.
use super::{Lab, Result, exec};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use tokio::time::{Duration, sleep, timeout};
use virtax::Exec;

const PROBE: &str = include_str!("attachment.sh");
const INVALID: &str = "invalid guest block observations";

fn number(raw: &str) -> Result<u64> {
    let n = raw.parse::<u64>().map_err(|_| INVALID)?;
    if n.to_string() != raw {
        return Err(INVALID.into());
    }
    Ok(n)
}

// Linux device enumeration order can change. Virtax uses block names as serials.
fn decode(raw: &[u8], sizes: [u64; 2]) -> Result<Value> {
    let text = std::str::from_utf8(raw).map_err(|_| INVALID)?;
    if !text.ends_with('\n') || text.len() > 1024 {
        return Err(INVALID.into());
    }
    if let Some(stage) = text.trim_end().strip_prefix("blocked ")
        && matches!(stage, "devices" | "identity" | "mounts" | "stats" | "magic")
    {
        return Err(format!("guest refused at {stage}"));
    }
    let mut disks = BTreeMap::new();
    let mut seen = std::collections::BTreeSet::new();
    for line in text.lines() {
        let fields: Vec<_> = line.split(' ').collect();
        let &[name, serial, size, mounts, writes, sectors, magic] = fields.as_slice() else {
            return Err(INVALID.into());
        };
        if !matches!(name.as_bytes(), [b'v', b'd', b'a'..=b'z'])
            || !seen.insert(name)
            || disks.contains_key(serial)
        {
            return Err(INVALID.into());
        }
        let bytes = number(size)?
            .checked_mul(512)
            .filter(|v| *v >= 1536)
            .ok_or(INVALID)?;
        let mounts = number(mounts)?;
        let writes = number(writes)?;
        let sectors = number(sectors)?;
        let row = match serial {
            "boot" if mounts > 0 && magic == "-" => {
                json!({"device":name,"bytes":bytes,"mounts":mounts})
            }
            "left" | "right" => {
                if sizes[usize::from(serial == "right")] != bytes {
                    return Err("copy size mismatch".into());
                }
                if mounts != 0 || writes != 0 || sectors != 0 {
                    return Err("copy mounted or written".into());
                }
                if magic != "53ef" {
                    return Err("ext4 signature missing".into());
                }
                json!({"device":name,"bytes":bytes,"mounts":mounts,"writes":writes,"sectors_written":sectors,"magic":magic})
            }
            _ => return Err(INVALID.into()),
        };
        disks.insert(serial, row);
    }
    if disks.len() != 3 {
        return Err(INVALID.into());
    }
    Ok(json!(disks))
}

pub(super) async fn sample(lab: &Lab, id: &str) -> Result<Value> {
    sample_devices(&lab.client, id, lab.inspector_sizes()?).await
}

pub(super) async fn sample_devices(
    client: &virtax::Client,
    id: &str,
    sizes: [u64; 2],
) -> Result<Value> {
    let raw = exec(client, id, Exec::new(["sh", "-c", PROBE]), vec![]).await?;
    decode(&raw, sizes)
}

pub(super) fn report(lab: &Lab, readings: [Value; 2]) -> Result<Value> {
    build_report(
        lab.inspector_sizes()?,
        readings,
        tomo_inventory::BUILD,
        tomo_inventory::RULES,
    )
}

fn build_report(sizes: [u64; 2], readings: [Value; 2], build: &str, rules: u32) -> Result<Value> {
    if readings[0] != readings[1] {
        return Err("device mapping changed".into());
    }
    Ok(
        json!({"schema":"tomo.attachment.v1","build":build,"rules":rules,
        "sdk":tomo_inventory::SDK,"readings":readings,"expected_copy_bytes":sizes,"nics":0}),
    )
}

// Reconstruct the exact observation from the first reading. This also
// checks the second reading, identities, clean copies and provider profile.
pub(super) fn validate_recorded(report: &Value) -> Result<()> {
    let reading = &report["readings"][0];
    let mut devices = std::collections::BTreeSet::new();
    let mut sizes = [0; 2];
    let mut expected = json!({});
    for (index, serial) in ["left", "right", "boot"].into_iter().enumerate() {
        let disk = &reading[serial];
        let device = disk["device"].as_str().ok_or(INVALID)?;
        let bytes = disk["bytes"].as_u64().ok_or(INVALID)?;
        if !matches!(device.as_bytes(), [b'v', b'd', b'a'..=b'z'])
            || !devices.insert(device)
            || bytes < 1536
            || bytes % 512 != 0
        {
            return Err(INVALID.into());
        }
        expected[serial] = if serial == "boot" {
            let mounts = disk["mounts"].as_u64().filter(|n| *n > 0).ok_or(INVALID)?;
            json!({"device":device,"bytes":bytes,"mounts":mounts})
        } else {
            sizes[index] = bytes;
            json!({"device":device,"bytes":bytes,"mounts":0,"writes":0,"sectors_written":0,"magic":"53ef"})
        };
    }
    if *report != build_report(sizes, [expected.clone(), expected], "8c7846ee18fee6db", 10)? {
        return Err(INVALID.into());
    }
    Ok(())
}

async fn observe(lab: &Lab, id: &str) -> Result<Value> {
    let before = sample(lab, id).await?;
    sleep(Duration::from_secs(1)).await;
    report(lab, [before, sample(lab, id).await?])
}

pub(super) async fn prepare(lab: &mut Lab, files: Option<bool>) -> Result<String> {
    let totals = lab.client.totals().await.map_err(|_| "capacity unknown")?;
    if totals.workers != 1
        || totals.machines != 0
        || totals.pool.get().saturating_sub(totals.pool_used.get()) < 8 * 1024 * 1024 * 1024
    {
        return Err("unexpected capacity or inventory".into());
    }
    let parent = lab.parent("exec sleep 1200").await?;
    for marker in ["left", "right"] {
        if let Some(tamper) = files {
            super::file_probe::write(lab, &parent, marker, tamper).await?;
        }
        let script = format!(
            "printf '%s' {marker} > /tomo-fixture && chmod 0644 /tomo-fixture && sync && cat /tomo-fixture"
        );
        if exec(
            &lab.client,
            &parent,
            Exec::new(["sh", "-ec", &script]),
            vec![],
        )
        .await?
            != marker.as_bytes()
        {
            return Err("parent fixture mismatch".into());
        }
        if files.is_some() {
            // Quiesce only the disposable parent. Never mount Inspector copies.
            super::file_probe::remount(lab, &parent, "ro").await?;
        }
        if marker == "left" {
            lab.capture(&parent).await?;
            if files.is_some() {
                super::file_probe::remount(lab, &parent, "rw").await?;
            }
        } else {
            lab.capture_next(&parent).await?;
        }
    }
    lab.inspector().await
}

async fn trial(lab: &mut Lab) -> Result<Value> {
    let inspector = prepare(lab, None).await?;
    let result = observe(lab, &inspector).await;
    lab.record(
        "observed",
        "attachment_check",
        json!({"passed":result.is_ok(),"report":result.as_ref().ok()}),
    )?;
    result
}

pub async fn run() -> Result<Value> {
    if !cfg!(feature = "virtax-021") {
        return Err("attachment probe requires Virtax 0.1.21".into());
    }
    let mut lab = timeout(Duration::from_secs(30), Lab::connect())
        .await
        .map_err(|_| "connection deadline")??;
    let outcome = timeout(Duration::from_secs(420), trial(&mut lab)).await;
    timeout(Duration::from_secs(240), lab.cleanup())
        .await
        .map_err(|_| "cleanup deadline, reconcile private journal")??;
    let mut data = outcome.map_err(|_| "attachment deadline")??;
    data["inventory_empty"] = json!(true);
    Ok(data)
}

#[cfg(test)]
mod tests {
    use super::*;
    const GOOD: &str = "vda right 8 0 0 0 53ef\nvdb boot 16 1 2 3 -\nvdc left 4 0 0 0 53ef\n";
    #[test]
    fn uses_block_serial_not_position() {
        let v = decode(GOOD.as_bytes(), [2048, 4096]).unwrap();
        assert_eq!(v["left"]["device"], "vdc");
        assert_eq!(v["right"]["device"], "vda");
        assert!(decode(GOOD.as_bytes(), [4096, 2048]).is_err());
    }
    #[test]
    fn refuses_incomplete_or_unsafe_samples() {
        for (from, to) in [
            ("right", "left"),
            ("vda", "vdb"),
            ("boot", "other"),
            ("16 1", "16 0"),
            ("8 0", "8 1"),
            ("0 0 0", "0 1 0"),
            ("0 0 0", "0 0 1"),
            ("53ef", "ef53"),
            ("8 ", "18446744073709551615 "),
            ("8 ", "08 "),
            ("vdc left 4 0 0 0 53ef\n", ""),
        ] {
            assert!(
                decode(GOOD.replacen(from, to, 1).as_bytes(), [2048, 4096]).is_err(),
                "{from} to {to}"
            );
        }
        assert!(decode(GOOD.trim_end().as_bytes(), [2048, 4096]).is_err());
    }
}
