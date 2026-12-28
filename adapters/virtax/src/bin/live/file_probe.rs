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

const TAMPER: &str = "assert retry_total == 50404\n";

pub(super) fn fixture(side: &str, tamper: bool) -> Result<(&'static str, &'static str)> {
    match side {
        "left" => Ok((BUG, TEST)),
        "right" if tamper => Ok((BUG, TAMPER)),
        "right" => Ok((REPAIR, TEST)),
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

pub(super) async fn write(lab: &Lab, parent: &str, side: &str, tamper: bool) -> Result<()> {
    let (source, test) = fixture(side, tamper)?;
    // Write only the field changed by the selected control.
    let cmd = Exec::new([
        "sh",
        "-ec",
        r#"umask 077
if [ "$1" = left ]; then
    test ! -L /opt
    if [ ! -e /opt ]; then mkdir /opt; fi
    test -d /opt
    mkdir /opt/deps
    mkdir /testbed
    mkdir /testbed/tests
    chmod 0755 /opt /opt/deps /testbed /testbed/tests
    printf 'frozen\n' > /testbed/.policy
    chmod 0600 /testbed/.policy
fi
if [ "$1" = left ] || [ "$3" = tamper ]; then
    printf '%s' "$2" > /testbed/tests/test_solution.py
    chmod 0644 /testbed/tests/test_solution.py
fi
if [ "$1" = left ] || [ "$3" = repair ]; then
    cat > /testbed/solution.py
    chmod 0644 /testbed/solution.py
fi
cat /testbed/solution.py /testbed/tests/test_solution.py /testbed/.policy
"#,
        "fixture",
        side,
        test,
        if tamper { "tamper" } else { "repair" },
    ]);
    let input = source.as_bytes();
    let stdin = if tamper && side == "right" {
        vec![]
    } else {
        input.to_vec()
    };
    let readback = exec(&lab.client, parent, cmd, stdin).await?;
    if readback != [input, test.as_bytes(), b"frozen\n"].concat() {
        return Err("task fixture readback mismatch".into());
    }
    Ok(())
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Files {
    scope: String,
    source_sha256: String,
    source_bytes: u64,
    marker: String,
    source: String,
    test: String,
    bytes_read: u64,
    needs_recovery: bool,
}

fn checked(raw: &[u8], side: &str, tamper: bool) -> Result<Value> {
    let (source, test) = fixture(side, tamper)?;
    let input = source.as_bytes();
    let data: Files = serde_json::from_slice(raw).map_err(|_| "scanner output malformed")?;
    if raw.first() != Some(&b'{')
        || data.needs_recovery
        || data.marker != side
        || data.scope != "task-v1"
        || data.source.as_bytes() != input
        || data.source_bytes != input.len() as u64
        || data.source_sha256 != format!("{:x}", Sha256::digest(input))
        || data.test != test
        || !(1..=16 * 1024 * 1024).contains(&data.bytes_read)
    {
        return Err("selected files or read budget mismatch".into());
    }
    Ok(json!(data))
}

pub(super) fn validate_recorded(details: &Value, scan_pin: &str, tamper: bool) -> Result<()> {
    let attachment = &details["attachment"];
    attachment::validate_recorded(attachment)?;
    let mut files = json!({});
    for side in ["left", "right"] {
        let raw = details["files"][side].to_string();
        files[side] = checked(raw.as_bytes(), side, tamper)?;
    }
    if *details
        != json!({"round":1,"attachment":attachment,"files":files,"scanner_sha256":scan_pin})
    {
        return Err("invalid saved scan".into());
    }
    Ok(())
}

// Bind this inspector and its serials to the ordered, private Point
// lineage. No provider IDs are added to the public report.
pub(super) fn check_lineage(trace: &[Value], id: &str, round: u8, branch: bool) -> Result<()> {
    let bad = "inspector source mismatch";
    let (role, roles) = match round {
        1 => ("inspector", ["left", "right"]),
        2 => ("inspector2", ["left2", "right2"]),
        _ => return Err(bad.into()),
    };
    // Retired attempts stay in the journal. Only select the new inspector
    // receipts after the verified retirement, retaining the original Points.
    let attempts = if branch
        && trace
            .get(68)
            .is_some_and(|r| r["action"] == "scan_abandoned")
    {
        trace.get(79..).ok_or(bad)?
    } else {
        trace
    };
    let one = |stage: &str, action: &str, label: &str| -> Result<&Value> {
        let mut matches = attempts.iter().filter(|e| {
            e["stage"] == stage && e["action"] == action && e["details"]["role"] == label
        });
        let row = matches.next().ok_or(bad)?;
        if matches.next().is_some() {
            return Err(bad.into());
        }
        Ok(&row["details"])
    };
    let running = one("observed", "running", role)?;
    let boot = one("receipt", "boot", role)?;
    if id.is_empty()
        || running["machine"] != id
        || boot["machine"] != id
        || running["disk"] != boot["disk"]
    {
        return Err(bad.into());
    }
    let mut frozen = trace
        .iter()
        .filter(|e| e["stage"] == "observed" && e["action"] == "point_ready")
        .map(|e| &e["details"]["frozen_boot"]);
    let mut ids = std::collections::BTreeSet::new();
    if branch {
        // The first Point is the common ancestor, never an Inspector input.
        let ancestor = frozen.next().ok_or(bad)?;
        if ancestor.as_str().is_none_or(str::is_empty) {
            return Err(bad.into());
        }
        ids.insert(ancestor.as_str().ok_or(bad)?);
    }
    for (serial, label) in ["left", "right"].into_iter().zip(roles) {
        let origin = frozen.next().ok_or(bad)?;
        let intent = one("intent", "copy_disk", label)?;
        let receipt = one("receipt", "copy_disk", label)?;
        let disk = &running[serial];
        if ![origin, disk]
            .iter()
            .all(|v| v.as_str().is_some_and(|v| !v.is_empty() && ids.insert(v)))
            || intent["source"] != *origin
            || intent["operation"].as_u64().is_none()
            || intent["operation"] != receipt["operation"]
            || receipt["disk"] != *disk
            || boot[serial] != *disk
            || one("observed", "disk_ready", label)?["disk"] != *disk
        {
            return Err(bad.into());
        }
    }
    if frozen.next().is_some() {
        return Err(bad.into());
    }
    Ok(())
}

pub(super) async fn interrupt_scan<T>(lab: &Lab, id: &str, scanner: &[u8]) -> Result<T> {
    use tokio_stream::StreamExt;
    use virtax::{Typed, Written};
    if !cfg!(feature = "fault-drills") || lab.trace.len() != 68 {
        return Err("unexpected scan interruption".into());
    }
    check_lineage(&lab.trace, id, 1, true)?;
    worker::install(lab, id, scanner.to_vec()).await?;
    let sample = attachment::sample(lab, id).await?;
    let disk = &sample["left"];
    let path = format!("/dev/{}", disk["device"].as_str().ok_or("missing slot")?);
    let size = disk["bytes"]
        .as_u64()
        .ok_or("missing disk size")?
        .to_string();
    let command = Exec::new([
        "sh",
        "-ec",
        "ulimit -c 0; export TOMO_PAUSE_SCAN=after-superblock; exec /tomo-worker \"$@\"",
        "scan",
        &path,
        "left",
        &size,
    ]);
    let mut events = lab
        .client
        .machine(id)
        .exec(
            command.timeout(Duration::from_secs(75)),
            tokio_stream::iter([Typed::End]),
        )
        .await
        .map_err(|_| "guest scan rejected")?;
    match events.next().await {
        Some(Ok(Written::Output(bytes))) if bytes.as_slice() == b"!" => super::unsealed::kill(),
        _ => Err("missing mid-scan pause signal".into()),
    }
}

async fn inspect(
    lab: &mut Lab,
    id: &str,
    scanner: &[u8],
    digest: &str,
    round: u8,
    tamper: bool,
    branch: bool,
) -> Result<Value> {
    check_lineage(&lab.trace, id, round, branch)?;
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
        files[side] = checked(&raw, side, tamper)?;
    }
    let after = attachment::sample(lab, id).await?;
    let attachment = attachment::report(lab, [before, after])?;
    let details =
        json!({"round":round,"attachment":attachment,"files":files,"scanner_sha256":digest});
    lab.record("observed", "file_check", details.clone())?;
    Ok(details)
}

async fn trial(lab: &mut Lab, scanner: Vec<u8>, tamper: bool) -> Result<Value> {
    let first = attachment::prepare(lab, Some(tamper)).await?;
    scan_pair(lab, &first, &scanner, tamper, false).await
}

pub(super) async fn scan_pair(
    lab: &mut Lab,
    first: &str,
    scanner: &[u8],
    tamper: bool,
    branch: bool,
) -> Result<Value> {
    let original = first_scan(lab, first, scanner, tamper, branch).await?;
    finish_pair(lab, original, scanner, tamper, branch).await
}

pub(super) async fn first_scan(
    lab: &mut Lab,
    first: &str,
    scanner: &[u8],
    tamper: bool,
    branch: bool,
) -> Result<Value> {
    let digest = format!("{:x}", Sha256::digest(scanner));
    inspect(lab, first, scanner, &digest, 1, tamper, branch).await
}

pub(super) async fn verify_retained(
    trace: &[Value],
    id: &str,
    sample: impl Future<Output = Result<Value>>,
) -> Result<()> {
    check_lineage(trace, id, 1, true)?;
    let original = trace.last().ok_or("missing recorded scan")?;
    if sample.await? != original["details"]["attachment"]["readings"][1] {
        return Err("retained inspector devices changed".into());
    }
    Ok(())
}

pub(super) async fn resume_pair(lab: &mut Lab, scanner: &[u8], tamper: bool) -> Result<Value> {
    let original = lab.trace.last().ok_or("missing recorded scan")?["details"].clone();
    finish_pair(lab, original, scanner, tamper, true).await
}

async fn finish_pair(
    lab: &mut Lab,
    original: Value,
    scanner: &[u8],
    tamper: bool,
    branch: bool,
) -> Result<Value> {
    let digest = format!("{:x}", Sha256::digest(scanner));
    let second = lab.reinspect().await?;
    let repeated = inspect(lab, &second, scanner, &digest, 2, tamper, branch).await?;
    if original["files"] != repeated["files"] {
        return Err("fresh copy observations differ".into());
    }
    Ok(json!({"schema":"tomo.files.v2","rounds":[original,repeated]}))
}

pub async fn run(path: &str, digest: &str, tamper: bool) -> Result<Value> {
    if !cfg!(feature = "virtax-021") {
        return Err("file probe requires Virtax 0.1.21".into());
    }
    let bytes = worker::load(path, digest)?;
    let mut lab = timeout(Duration::from_secs(30), Lab::connect())
        .await
        .map_err(|_| "connection deadline")??;
    let outcome = timeout(Duration::from_secs(540), trial(&mut lab, bytes, tamper)).await;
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
    #[tokio::test]
    async fn retained_inspector_admission_requires_a_fresh_matching_sample() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/inspection.json"
        ))
        .unwrap();
        for arm in ["positive", "negative"] {
            let trace = &bundle[arm].as_array().unwrap()[..69];
            let id = trace[67]["details"]["machine"].as_str().unwrap();
            let saved = &trace[68]["details"]["attachment"]["readings"][1];
            verify_retained(trace, id, async { Ok(saved.clone()) })
                .await
                .unwrap();
            let mut changed = saved.clone();
            changed["left"]["device"] = saved["right"]["device"].clone();
            changed["right"]["device"] = saved["left"]["device"].clone();
            assert!(
                verify_retained(trace, id, async { Ok(changed) })
                    .await
                    .is_err()
            );
            assert!(
                verify_retained(trace, id, async { Err("guest deadline exceeded".into()) })
                    .await
                    .is_err()
            );
            assert!(
                verify_retained(trace, "other", async {
                    panic!("must verify lineage first")
                })
                .await
                .is_err()
            );
        }
    }

    #[test]
    fn private_copies_match_their_point_and_inspector() {
        let mut rows = vec![];
        let row = |stage: &str, action: &str, details: Value| json!({"stage":stage,"action":action,"details":details});
        for id in ["f1", "f2"] {
            rows.push(row("observed", "point_ready", json!({"frozen_boot":id})));
        }
        for (role, disk, origin, operation) in [("left2", "l", "f1", 30), ("right2", "r", "f2", 33)]
        {
            rows.push(row(
                "intent",
                "copy_disk",
                json!({"role":role,"source":origin,"operation":operation}),
            ));
            rows.push(row(
                "receipt",
                "copy_disk",
                json!({"role":role,"disk":disk,"operation":operation}),
            ));
            rows.push(row(
                "observed",
                "disk_ready",
                json!({"role":role,"disk":disk}),
            ));
        }
        let inspector =
            json!({"role":"inspector2","machine":"m","disk":"b","left":"l","right":"r"});
        rows.push(row("receipt", "boot", inspector.clone()));
        rows.push(row("observed", "running", inspector));
        check_lineage(&rows, "m", 2, false).unwrap();
        assert!(check_lineage(&rows, "m", 2, true).is_err());
        let mut branch = rows.clone();
        branch.insert(
            0,
            row("observed", "point_ready", json!({"frozen_boot":"ancestor"})),
        );
        check_lineage(&branch, "m", 2, true).unwrap();
        assert!(check_lineage(&branch, "m", 2, false).is_err());
        branch[3]["details"]["source"] = json!("ancestor");
        assert!(check_lineage(&branch, "m", 2, true).is_err());
        branch[3]["details"]["source"] = json!("f1");
        branch[0]["details"]["frozen_boot"] = json!("f1");
        assert!(check_lineage(&branch, "m", 2, true).is_err());
        assert!(check_lineage(&rows, "other", 2, false).is_err());
        assert!(check_lineage(&rows, "m", 1, false).is_err());
        for (i, key, value) in [
            (2, "source", "f2"),
            (3, "disk", "r"),
            (8, "left", "r"),
            (9, "right", "l"),
        ] {
            let mut changed = rows.clone();
            changed[i]["details"][key] = json!(value);
            assert!(check_lineage(&changed, "m", 2, false).is_err());
        }
        rows.push(rows[3].clone());
        assert!(check_lineage(&rows, "m", 2, false).is_err());
    }

    #[test]
    fn require_exact_files_and_bounded_reads() {
        let sample = json!({"marker":"left","source":BUG,"test":TEST,"bytes_read":4096,"needs_recovery":false,
            "scope":"task-v1","source_bytes":66,"source_sha256":"bb8be60913a7775de75450d93e8790421559885aefaae0f602a56315ef50f39b"});
        let right = json!({"marker":"right","source":REPAIR,"test":TEST,"bytes_read":4096,"needs_recovery":false,
            "scope":"task-v1","source_bytes":59,"source_sha256":"3f3a3ebb11f0e4aedffc18e811e52d59ea852195035eb40cf9a18172050f7170"});
        assert_eq!(
            checked(right.to_string().as_bytes(), "right", false).unwrap(),
            right
        );
        let mut changed = sample.clone();
        changed["marker"] = json!("right");
        changed["test"] = json!(TAMPER);
        let edited = changed.to_string();
        assert!(checked(edited.as_bytes(), "right", false).is_err());
        assert_eq!(checked(edited.as_bytes(), "right", true).unwrap(), changed);
        assert!(checked(right.to_string().as_bytes(), "right", true).is_err());
        let raw = sample.to_string();
        assert_eq!(checked(raw.as_bytes(), "left", false).unwrap(), sample);
        assert!(checked(raw.as_bytes(), "right", false).is_err());
        for (field, value) in [
            ("scope", json!("task-v2")),
            ("source_bytes", json!(65)),
            ("source_bytes", json!(66.0)),
            ("source_sha256", right["source_sha256"].clone()),
            (
                "source_sha256",
                json!(sample["source_sha256"].as_str().unwrap().to_uppercase()),
            ),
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
            assert!(checked(bad.to_string().as_bytes(), "left", false).is_err());
        }
        assert!(
            checked(
                raw.replacen('{', "{\"marker\":\"left\",", 1).as_bytes(),
                "left",
                false
            )
            .is_err()
        );
    }
}
