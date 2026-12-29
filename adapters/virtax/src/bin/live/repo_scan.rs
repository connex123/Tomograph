//! Compare independent, unmounted copies of the two final repository disks.
use super::repo_fork::{Pair, Source};
use super::{Lab, Result, attachment, exec, file_probe, worker};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use virtax::Exec;

const QUIESCE: &str = r#"
import ctypes, os
os.sync()
# MS_REMOUNT | MS_RDONLY on the disposable guest root only.
if ctypes.CDLL(None).mount(b"/dev/vda", b"/", None, ctypes.c_ulong(33), None):
    raise SystemExit(1)
if not os.statvfs("/").f_flag & os.ST_RDONLY:
    raise SystemExit(1)
print("ro")
"#;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Scan {
    scope: String,
    source_sha256: String,
    source_bytes: u64,
    bytes_read: u64,
    needs_recovery: bool,
}

fn verify(raw: &[u8], source: Source) -> Result<Value> {
    let size = match source {
        Source::Ledger(version) => return super::repo_ledger::verify(raw, version),
        Source::Original => 5234,
        Source::Mask => 5407,
        Source::Repair => 5052,
    };
    let file: Scan =
        serde_json::from_slice(raw).map_err(|_| "invalid repository scanner report")?;
    if file.scope != "repo-v1"
        || file.source_sha256 != source.pin()
        || file.source_bytes != size
        || !(size..=16 * 1024 * 1024).contains(&file.bytes_read)
        || file.needs_recovery
    {
        return Err("repository disk does not match the pinned revision".into());
    }
    serde_json::from_slice(raw).map_err(|_| "invalid repository report".into())
}

async fn scan(lab: &mut Lab, id: &str, scanner: &[u8], round: u8, pair: Pair) -> Result<Value> {
    file_probe::check_lineage(&lab.trace, id, round, true)?;
    worker::install(lab, id, scanner.to_vec()).await?;
    let before = attachment::sample(lab, id).await?;
    let mut files = json!({});
    for (side, source) in ["left", "right"].into_iter().zip(pair.sources()) {
        let device = before[side]["device"].as_str().ok_or("missing disk")?;
        let size = before[side]["bytes"]
            .as_u64()
            .ok_or("missing disk size")?
            .to_string();
        let path = format!("/dev/{device}");
        let scope = match source {
            Source::Ledger(_) => "--repo-pair",
            _ => "--repo",
        };
        let raw = exec(
            &lab.client,
            id,
            Exec::new(["/tomo-worker", &path, side, &size, scope]),
            vec![],
        )
        .await
        .map_err(|e| format!("repository scanner {round} {side}: {e}"))?;
        files[side] = verify(&raw, source)?;
    }
    let after = attachment::sample(lab, id).await?;
    let report = attachment::report(lab, [before, after])?;
    let details = json!({"round":round,"files":files,"attachment":report,
        "scanner_sha256":format!("{:x}",Sha256::digest(scanner))});
    lab.record("observed", "file_check", details.clone())?;
    Ok(details)
}

pub(super) async fn inspect(
    lab: &mut Lab,
    a: &str,
    b: &str,
    scanner: &[u8],
    pair: Pair,
) -> Result<Value> {
    for (role, id) in [("a", a), ("b", b)] {
        let cmd = Exec::new(["/usr/local/bin/python3", "-I", "-S", "-B", "-c", QUIESCE]);
        if exec(&lab.client, id, cmd, vec![])
            .await
            .map_err(|e| format!("quiesce {role}: {e}"))?
            != b"ro\n"
        {
            return Err("repository root still writable".into());
        }
        lab.capture_repo_child(id, role).await?;
    }
    let first = lab.inspector().await?;
    let left = scan(lab, &first, scanner, 1, pair).await?;
    let second = lab.reinspect().await?;
    let right = scan(lab, &second, scanner, 2, pair).await?;
    if left["files"] != right["files"] {
        return Err("repository scans disagree".into());
    }
    Ok(json!([left, right]))
}

#[test]
fn bind_digest_to_slot_and_require_clean_disk() {
    let mut file = json!({"scope":"repo-v1","source_sha256":super::repo_fork::ORIGINAL,"source_bytes":5234,"bytes_read":8000,"needs_recovery":false});
    let check = |f: &Value, s| verify(f.to_string().as_bytes(), s);
    assert!(check(&file, Source::Original).is_ok());
    assert!(check(&file, Source::Repair).is_err());
    assert!(check(&file, Source::Mask).is_err());
    let mut mask = file.clone();
    mask["source_sha256"] = json!(Source::Mask.pin());
    assert!(check(&mask, Source::Mask).is_err());
    mask["source_bytes"] = json!(5407);
    assert!(check(&mask, Source::Mask).is_ok());
    assert!(check(&mask, Source::Original).is_err());
    assert!(check(&mask, Source::Repair).is_err());
    file["needs_recovery"] = json!(true);
    assert!(check(&file, Source::Original).is_err());
    file["needs_recovery"] = json!(false);
    file["bytes_read"] = json!(0);
    assert!(check(&file, Source::Original).is_err());
}
