//! Selected-file continuity on two pairs of disposable disk copies.
//! Only the reviewed scanner runs in the inspector. Fixture files are data.
use super::{Lab, Result, attachment, exec, worker};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio::time::{Duration, timeout};
use virtax::Exec;

const BUG: &str = include_str!("../../../../../crates/grader/fixtures/original.py");
const REPAIR: &str = include_str!("../../../../../crates/grader/fixtures/repair.py");
const TEST: &str = "assert retry_total == 50403\n";

fn source(side: &str) -> Result<&'static str> {
    match side {
        "left" => Ok(BUG),
        "right" => Ok(REPAIR),
        _ => Err("unknown side".into()),
    }
}

pub(super) async fn remount(lab: &Lab, parent: &str, mode: &str) -> Result<()> {
    let cmd = Exec::new([
        "sh",
        "-ec",
        r#"mount -o "remount,$1" /dev/vda /
awk -v mode="$1" '$2 == "/" && $3 == "ext4" && index($4, mode ",") == 1 { print mode }' /proc/mounts"#,
        "fixture",
        mode,
    ]);
    if exec(&lab.client, parent, cmd, vec![]).await? != format!("{mode}\n").as_bytes() {
        return Err("parent remount verification failed".into());
    }
    Ok(())
}

pub(super) async fn write(lab: &Lab, parent: &str, side: &str) -> Result<()> {
    // Fixed arguments, never shell interpolation of source code.
    let cmd = Exec::new([
        "sh",
        "-ec",
        r#"umask 022
printf '%s' "$1" > /solution.py
printf '%s' "$2" > /test_solution.py
chmod 0644 /solution.py /test_solution.py
"#,
        "fixture",
        source(side)?,
        TEST,
    ]);
    if !exec(&lab.client, parent, cmd, vec![]).await?.is_empty() {
        return Err("unexpected fixture output".into());
    }
    Ok(())
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Files {
    marker: String,
    source: String,
    test: String,
    bytes_read: u64,
    needs_recovery: bool,
}

fn checked(raw: &[u8], side: &str) -> Result<Value> {
    let data: Files = serde_json::from_slice(raw).map_err(|_| "scanner output malformed")?;
    if raw.first() != Some(&b'{')
        || data.needs_recovery
        || data.marker != side
        || data.source != source(side)?
        || data.test != TEST
        || !(1..=16 * 1024 * 1024).contains(&data.bytes_read)
    {
        return Err("selected files or read budget mismatch".into());
    }
    Ok(json!(data))
}

async fn inspect(
    lab: &mut Lab,
    id: &str,
    scanner: &[u8],
    digest: &str,
    round: u8,
) -> Result<Value> {
    worker::install(lab, id, scanner.to_vec()).await?;
    let before = attachment::sample(lab, id).await?;
    let mut files = json!({});
    for side in ["left", "right"] {
        let disk = &before[side];
        let path = format!("/dev/{}", disk["device"].as_str().ok_or("missing slot")?);
        let size = disk["bytes"]
            .as_u64()
            .ok_or("missing disk size")?
            .to_string();
        let raw = exec(
            &lab.client,
            id,
            Exec::new([
                "sh",
                "-c",
                r#"ulimit -c 0
result=$(/tomo-worker "$@" 2>&1) || {
    case "$result" in
        "blocked "*) printf '%s' "$result"; exit 0 ;;
        *) exit 1 ;;
    esac
}
printf '%s' "$result""#,
                "scan",
                &path,
                side,
                &size,
            ]),
            vec![],
        )
        .await
        .map_err(|e| format!("scanner round {round} {side}: {e}"))?;
        if let Some(code) = raw.strip_prefix(b"blocked ")
            && code.len() <= 16
            && code.iter().all(u8::is_ascii_lowercase)
        {
            return Err(format!(
                "scanner round {round} {side} refused: {}",
                String::from_utf8_lossy(code)
            ));
        }
        files[side] = checked(&raw, side)?;
    }
    let after = attachment::sample(lab, id).await?;
    let attachment = attachment::report(lab, [before, after])?;
    let details =
        json!({"round":round,"attachment":attachment,"files":files,"scanner_sha256":digest});
    lab.record("observed", "file_check", details.clone())?;
    Ok(details)
}

async fn trial(lab: &mut Lab, scanner: Vec<u8>) -> Result<Value> {
    let digest = format!("{:x}", Sha256::digest(&scanner));
    let first = attachment::prepare(lab, true).await?;
    let original = inspect(lab, &first, &scanner, &digest, 1).await?;
    let second = lab.reinspect().await?;
    let repeated = inspect(lab, &second, &scanner, &digest, 2).await?;
    if original["files"] != repeated["files"] {
        return Err("fresh copy observations differ".into());
    }
    Ok(json!({"schema":"tomo.files.v1","rounds":[original,repeated]}))
}

pub async fn run(path: &str, digest: &str) -> Result<Value> {
    if !cfg!(feature = "virtax-021") {
        return Err("file probe requires Virtax 0.1.21".into());
    }
    let bytes = worker::load(path, digest)?;
    let mut lab = timeout(Duration::from_secs(30), Lab::connect())
        .await
        .map_err(|_| "connection deadline")??;
    let outcome = timeout(Duration::from_secs(540), trial(&mut lab, bytes)).await;
    timeout(Duration::from_secs(300), lab.cleanup())
        .await
        .map_err(|_| "cleanup deadline, reconcile private journal")??;
    let mut data = outcome.map_err(|_| "file inspection deadline")??;
    data["inventory_empty"] = json!(true);
    Ok(data)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn require_exact_files_and_bounded_reads() {
        let sample = json!({"marker":"left","source":BUG,"test":TEST,"bytes_read":4096,"needs_recovery":false});
        let raw = sample.to_string();
        assert_eq!(checked(raw.as_bytes(), "left").unwrap(), sample);
        assert!(checked(raw.as_bytes(), "right").is_err());
        for (field, value) in [
            ("source", json!(REPAIR)),
            ("marker", json!("right")),
            ("test", json!("assert retry_total == 50404\n")),
            ("bytes_read", json!(0)),
            ("bytes_read", json!(16777217)),
            ("needs_recovery", json!(0)),
            ("needs_recovery", json!(true)),
            ("extra", json!(false)),
        ] {
            let mut bad = sample.clone();
            bad[field] = value;
            assert!(checked(bad.to_string().as_bytes(), "left").is_err());
        }
        assert!(
            checked(
                raw.replacen('{', "{\"marker\":\"left\",", 1).as_bytes(),
                "left"
            )
            .is_err()
        );
    }
}
