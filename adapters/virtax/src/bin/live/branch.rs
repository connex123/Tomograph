//! Capture the actual proof siblings after divergence and inspect their final disks.
use super::{Lab, Result, checkpoint::Checkpoint, exec, file_probe, proof, worker};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio::time::{Duration, timeout};
use virtax::Exec;

const BATCH: u32 = 317;

// The worker still answers the original reviewer challenge. Only the
// recovery marker commits to the grading artifacts and the selected arm.
fn marker_key(scanner: &str, tamper: bool, secret: &[u8; 32]) -> [u8; 32] {
    Sha256::new()
        .chain_update(b"tomo-held-branch-v1/")
        .chain_update(scanner.as_bytes())
        .chain_update([u8::from(tamper)])
        .chain_update(secret)
        .finalize()
        .into()
}

enum Start {
    Fresh(proof::Mode),
    Parent(String, String, Checkpoint),
    InspectedPrefix(Value),
}

async fn capture(
    lab: &mut Lab,
    worker: Vec<u8>,
    plan: Value,
    secret: [u8; 32],
    tamper: bool,
    start: Start,
) -> Result<Value> {
    let (proof, [a, b]) = match start {
        Start::InspectedPrefix(proof) => return Ok(proof),
        Start::Parent(parent, marker, cp) => {
            proof::finish(
                lab,
                BATCH,
                parent,
                marker,
                Some(cp),
                proof::Mode::Checkpoint,
                secret,
            )
            .await?
        }
        Start::Fresh(mode) => {
            let totals = lab.client.totals().await.map_err(|_| "capacity unknown")?;
            if totals.workers != 1
                || totals.machines != 0
                || totals.pool.get().saturating_sub(totals.pool_used.get()) < 8 * 1024 * 1024 * 1024
            {
                return Err("unexpected capacity or inventory".into());
            }
            proof::exercise(lab, BATCH, worker, mode, secret).await?
        }
    };
    let hash = |bytes: &[u8]| format!("{:x}", Sha256::digest(bytes));
    lab.record("observed", "branch_plan", plan)?;
    for (role, id, side) in [("a", a, "left"), ("b", b, "right")] {
        if side == "right" {
            file_probe::write(lab, &id, side, tamper).await?;
        }
        let (source, test) = file_probe::fixture(side, tamper)?;
        let cmd = Exec::new([
            "sh",
            "-ec",
            r#"printf '%s' "$1" > /tomo-fixture
chmod 0644 /tomo-fixture
sync
cat /tomo-fixture /testbed/solution.py /testbed/tests/test_solution.py"#,
            "fixture",
            side,
        ]);
        if exec(&lab.client, &id, cmd, vec![]).await? != [side, source, test].concat().as_bytes() {
            return Err("branch readback mismatch".into());
        }
        file_probe::remount(lab, &id, "ro").await?;
        lab.record("observed","branch_ready",json!({"role":role,"machine":id,"side":side,"source_sha256":hash(source.as_bytes()),"test_sha256":hash(test.as_bytes())}))?;
        lab.capture_branch(&id, role).await?;
    }
    Ok(proof)
}

#[derive(Clone, Copy, PartialEq)]
pub(super) enum Mode {
    Run,
    Held,
    DisconnectHeld,
    ResumeHeld,
    Interrupt,
    Resume,
    InterruptInspection,
    InterruptProjection,
    ResumeInspection,
    RefuseInspection,
    InterruptScan,
    ResumeScan,
    DisconnectStop,
    ResumePendingStop,
    DisconnectDisk(usize),
    ResumePendingDisk,
    DisconnectRetirement,
    ResumePendingRetirement,
    InterruptRetirement,
    ResumeRetirement,
}

pub(super) fn mode(flag: &str) -> Option<(Mode, bool)> {
    let (prefix, side) = flag.rsplit_once('-')?;
    let mode = match prefix {
        "--disconnect-stop-retirement" => Mode::DisconnectStop,
        "--resume-stop-retirement" => Mode::ResumePendingStop,
        "--disconnect-disk-retirement" => Mode::DisconnectDisk(74),
        "--disconnect-left-retirement" => Mode::DisconnectDisk(76),
        "--disconnect-boot-retirement" => Mode::DisconnectDisk(78),
        "--resume-disk-retirement" => Mode::ResumePendingDisk,
        "--disconnect-retirement" => Mode::DisconnectRetirement,
        "--resume-pending-retirement" => Mode::ResumePendingRetirement,
        "--interrupt-retirement" => Mode::InterruptRetirement,
        "--resume-retirement" => Mode::ResumeRetirement,
        "--interrupt-scan" => Mode::InterruptScan,
        "--resume-scan" => Mode::ResumeScan,
        "--live-branch" => Mode::Run,
        "--held-branch" => Mode::Held,
        "--disconnect-held-branch" => Mode::DisconnectHeld,
        "--resume-held-branch" => Mode::ResumeHeld,
        "--interrupt-branch" => Mode::Interrupt,
        "--resume-branch" => Mode::Resume,
        "--interrupt-projection" => Mode::InterruptProjection,
        "--interrupt-inspection" => Mode::InterruptInspection,
        "--resume-inspection" => Mode::ResumeInspection,
        "--refuse-inspection" => Mode::RefuseInspection,
        _ => return None,
    };
    match side {
        "grade" => Some((mode, false)),
        "tamper" => Some((mode, true)),
        _ => None,
    }
}

pub(super) async fn run(
    path: &str,
    pin: &str,
    scanner: &str,
    scan_pin: &str,
    tamper: bool,
    mode: Mode,
) -> Result<Value> {
    if !cfg!(feature = "virtax-021") || pin == scan_pin {
        return Err("requires Virtax 0.1.21 and separate artifacts".into());
    }
    if matches!(
        mode,
        Mode::Interrupt
            | Mode::DisconnectHeld
            | Mode::InterruptScan
            | Mode::DisconnectStop
            | Mode::DisconnectDisk(_)
            | Mode::DisconnectRetirement
            | Mode::InterruptRetirement
            | Mode::InterruptProjection
            | Mode::InterruptInspection
            | Mode::RefuseInspection
    ) && !cfg!(feature = "fault-drills")
    {
        return Err("branch interruption requires fault-drills".into());
    }
    let worker = worker::load(path, pin)?;
    let scanner = worker::load(scanner, scan_pin)?;
    let worker_hash = proof::hex(&Sha256::digest(&worker));
    let scanner_hash = proof::hex(&Sha256::digest(&scanner));
    if worker_hash == scanner_hash {
        return Err("worker and scanner must differ".into());
    }
    let plan = json!({"worker_sha256":worker_hash,"scanner_sha256":scanner_hash,"tamper":tamper});
    let secret = proof::challenge(std::io::stdin().lock())?;
    let refuse = mode == Mode::RefuseInspection;
    let retire = matches!(
        mode,
        Mode::ResumeScan
            | Mode::InterruptRetirement
            | Mode::ResumeRetirement
            | Mode::DisconnectStop
            | Mode::DisconnectDisk(_)
            | Mode::DisconnectRetirement
            | Mode::ResumePendingStop
            | Mode::ResumePendingDisk
            | Mode::ResumePendingRetirement
    );
    let (mut lab, start) =
        if retire || mode == Mode::Resume || mode == Mode::ResumeInspection || refuse {
            let receipts = super::receipts::Receipts::open(32768)?;
            // A later cut can be injected while recovering a previous lost reply.
            let source = match mode {
                Mode::DisconnectDisk(_) | Mode::DisconnectRetirement => {
                    match receipts.text.lines().count() {
                        70 => Mode::ResumePendingStop,
                        72 => Mode::ResumePendingRetirement,
                        74 | 76 => Mode::ResumePendingDisk,
                        _ => Mode::ResumeScan,
                    }
                }
                other => other,
            };
            let parse = if source == Mode::ResumePendingStop {
                super::branch_recovery::parse_pending_stop
            } else if source == Mode::ResumePendingDisk {
                super::branch_recovery::parse_pending_disk
            } else if source == Mode::ResumePendingRetirement {
                super::branch_recovery::parse_pending_retirement
            } else if mode == Mode::ResumeRetirement {
                super::branch_recovery::parse_retirement
            } else if retire {
                super::branch_recovery::parse_unfinished
            } else if mode == Mode::ResumeInspection || refuse {
                super::branch_recovery::parse_inspected
            } else {
                super::branch_recovery::parse
            };
            let (trace, proof) = parse(&receipts.text, pin, scan_pin, tamper, &secret)?;
            let lab = timeout(
                Duration::from_secs(if retire { 420 } else { 90 }),
                Lab::resume_branch(trace, receipts, mode),
            )
            .await
            .map_err(|_| "branch reconciliation deadline")??;
            (lab, Start::InspectedPrefix(proof))
        } else if mode == Mode::ResumeHeld {
            let key = marker_key(&scanner_hash, tamper, &secret);
            let (lab, parent, marker, cp) = timeout(
                Duration::from_secs(120),
                Lab::resume_checkpoint(BATCH, &worker_hash, &secret, &key),
            )
            .await
            .map_err(|_| "branch checkpoint reconciliation deadline")??;
            (lab, Start::Parent(parent, marker, cp))
        } else {
            let lab = timeout(Duration::from_secs(30), Lab::connect())
                .await
                .map_err(|_| "connection deadline")??;
            let profile = if matches!(mode, Mode::Held | Mode::DisconnectHeld) {
                proof::Mode::HeldBranch {
                    marker_key: marker_key(&scanner_hash, tamper, &secret),
                    disconnect: mode == Mode::DisconnectHeld,
                }
            } else {
                proof::Mode::Branch
            };
            (lab, Start::Fresh(profile))
        };
    let outcome = timeout(Duration::from_secs(540), async {
        let proof = capture(&mut lab, worker, plan, secret, tamper, start).await?;
        if mode == Mode::Interrupt {
            return super::unsealed::kill();
        }
        let data = if mode == Mode::ResumeInspection {
            file_probe::resume_pair(&mut lab, &scanner, tamper).await?
        } else {
            let inspector = lab.inspector().await?;
            if mode == Mode::InterruptScan {
                return file_probe::interrupt_scan(&lab, &inspector, &scanner).await;
            }
            #[cfg(feature = "fault-drills")]
            if mode == Mode::InterruptProjection {
                // The repair fork loses the whole line. The test-edit fork loses half.
                lab.interrupt_projection(tamper);
                file_probe::first_scan(&mut lab, &inspector, &scanner, tamper, true).await?;
                return Err("missed projection interruption".into());
            }
            if mode == Mode::InterruptInspection {
                file_probe::first_scan(&mut lab, &inspector, &scanner, tamper, true).await?;
                return super::unsealed::kill();
            }
            file_probe::scan_pair(&mut lab, &inspector, &scanner, tamper, true).await?
        };
        Ok::<_, String>((proof, data))
    })
    .await;
    timeout(Duration::from_secs(300), lab.cleanup())
        .await
        .map_err(|_| "cleanup deadline, reconcile private journal")??;
    let (proof, mut data) = outcome.map_err(|_| "branch deadline")??;
    proof::verify_branch(proof, &lab.trace)?;
    data["inventory_empty"] = json!(true);
    Ok(data)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn held_marker_binds_scanner_arm_and_challenge() {
        let scanner = "ab".repeat(32);
        let challenge = std::array::from_fn(|i| i as u8);
        let key = marker_key(&scanner, true, &challenge);
        assert_eq!(
            proof::hex(&key),
            "61c34269808036b8688206fcb933456fcada5be24d388f64d0ed83071a1d2630"
        );
        assert_ne!(key, marker_key(&"ac".repeat(32), true, &challenge));
        assert_ne!(key, marker_key(&scanner, false, &challenge));
        assert_ne!(key, marker_key(&scanner, true, &[0; 32]));
    }

    #[test]
    fn pending_capture_is_bound_to_the_selected_branch() {
        use super::super::branch_recovery::held_prefix;
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/unfinished.json"
        ))
        .unwrap();
        // Reuse a real boot prefix with independently computed marker and barrier.
        let mut rows = bundle["positive"].as_array().unwrap()[..8].to_vec();
        let marker = "039fa44866b005c2978bf1e2536d1ff2";
        let barrier = "e6b08bef043d9f3f543e262690ea6da5e47f043d4deddd3257d8242aa8a1261e";
        let worker = "cd".repeat(32);
        let secret = std::array::from_fn(|i| i as u8);
        let scanner = "ab".repeat(32);
        let key = marker_key(&scanner, true, &secret);
        rows[7]["details"]["marker"] = json!(marker);
        rows.push(json!({
            "action":"checkpoint_held", "stage":"observed", "elapsed_us":4000000,
            "details":{"machine":"r02", "boot":"r01", "generation":1, "capture":10,
                "barrier":barrier, "worker":worker, "ack":{"status":"held", "barrier":barrier,
                    "n":317, "sum":50403, "marker":marker, "flushed":true}}
        }));
        rows.push(json!({
            "action":"capture", "stage":"intent", "elapsed_us":4000001,
            "details":{"operation":10, "parent":"r02"}
        }));
        let encode = |events: &[Value]| {
            events
                .iter()
                .map(|row| format!("{row}\n"))
                .collect::<String>()
        };
        let raw = encode(&rows);
        assert_eq!(held_prefix(&raw, BATCH, &worker, &key).unwrap(), rows);
        for wrong in [
            secret,
            marker_key(&scanner, false, &secret),
            marker_key(&"ac".repeat(32), true, &secret),
            marker_key(&scanner, true, &[0; 32]),
        ] {
            assert!(held_prefix(&raw, BATCH, &worker, &wrong).is_err());
        }
        assert!(held_prefix(&raw, BATCH, &scanner, &key).is_err());
        assert!(held_prefix(&encode(&rows[..9]), BATCH, &worker, &key).is_err());
        rows[9]["details"]["parent"] = json!("r03");
        assert!(held_prefix(&encode(&rows), BATCH, &worker, &key).is_err());
    }

    #[tokio::test]
    async fn held_branches_require_an_arm_and_gate_interruption() {
        for (prefix, expected) in [
            ("--held-branch", Mode::Held),
            ("--disconnect-held-branch", Mode::DisconnectHeld),
            ("--resume-held-branch", Mode::ResumeHeld),
        ] {
            assert!(mode(prefix).is_none());
            assert!(mode(&format!("{prefix}-other")).is_none());
            for (side, tamper) in [("grade", false), ("tamper", true)] {
                assert!(mode(&format!("{prefix}-{side}")) == Some((expected, tamper)));
            }
        }
        if cfg!(feature = "virtax-021") && !cfg!(feature = "fault-drills") {
            let result = run("", "a", "", "b", false, Mode::DisconnectHeld).await;
            assert_eq!(
                result.unwrap_err(),
                "branch interruption requires fault-drills"
            );
        }
    }

    #[test]
    fn scan_recovery_requires_an_explicit_mode_and_arm() {
        for (side, tamper) in [("grade", false), ("tamper", true)] {
            assert!(
                mode(&format!("--interrupt-scan-{side}")) == Some((Mode::InterruptScan, tamper))
            );
            assert!(
                mode(&format!("--interrupt-retirement-{side}"))
                    == Some((Mode::InterruptRetirement, tamper))
            );
            assert!(
                mode(&format!("--resume-retirement-{side}"))
                    == Some((Mode::ResumeRetirement, tamper))
            );
            assert!(
                mode(&format!("--interrupt-projection-{side}"))
                    == Some((Mode::InterruptProjection, tamper))
            );
            assert!(
                mode(&format!("--disconnect-disk-retirement-{side}"))
                    == Some((Mode::DisconnectDisk(74), tamper))
            );
            assert!(
                mode(&format!("--disconnect-stop-retirement-{side}"))
                    == Some((Mode::DisconnectStop, tamper))
            );
            assert!(
                mode(&format!("--resume-stop-retirement-{side}"))
                    == Some((Mode::ResumePendingStop, tamper))
            );
            for (role, cut) in [("left", 76), ("boot", 78)] {
                assert!(
                    mode(&format!("--disconnect-{role}-retirement-{side}"))
                        == Some((Mode::DisconnectDisk(cut), tamper))
                );
            }
            assert!(
                mode(&format!("--resume-disk-retirement-{side}"))
                    == Some((Mode::ResumePendingDisk, tamper))
            );
            assert!(
                mode(&format!("--disconnect-retirement-{side}"))
                    == Some((Mode::DisconnectRetirement, tamper))
            );
            assert!(
                mode(&format!("--resume-pending-retirement-{side}"))
                    == Some((Mode::ResumePendingRetirement, tamper))
            );
            assert!(mode(&format!("--resume-scan-{side}")) == Some((Mode::ResumeScan, tamper)));
        }
        assert!(mode("--resume-retirement").is_none());
        assert!(mode("--interrupt-retirement-other").is_none());
        assert!(mode("--resume-scan").is_none());
        assert!(mode("--resume-scan-other").is_none());
    }

    #[tokio::test]
    async fn refusal_requires_the_drill_build_and_an_explicit_arm() {
        for (side, tamper) in [("grade", false), ("tamper", true)] {
            if cfg!(feature = "virtax-021") && !cfg!(feature = "fault-drills") {
                let result = run("", "a", "", "b", tamper, Mode::InterruptProjection).await;
                assert_eq!(
                    result.unwrap_err(),
                    "branch interruption requires fault-drills"
                );
                let result = run("", "a", "", "b", tamper, Mode::DisconnectRetirement).await;
                assert_eq!(
                    result.unwrap_err(),
                    "branch interruption requires fault-drills"
                );
                let result = run("", "a", "", "b", tamper, Mode::InterruptRetirement).await;
                assert_eq!(
                    result.unwrap_err(),
                    "branch interruption requires fault-drills"
                );
            }
            let (mode, actual) = mode(&format!("--refuse-inspection-{side}")).unwrap();
            assert!(mode == Mode::RefuseInspection);
            assert_eq!(actual, tamper);
            if cfg!(feature = "virtax-021") && !cfg!(feature = "fault-drills") {
                let result = run("", "a", "", "b", tamper, mode).await;
                assert_eq!(
                    result.unwrap_err(),
                    "branch interruption requires fault-drills"
                );
            }
        }
        for flag in [
            "--refuse-inspection",
            "--refuse-inspection-other",
            "--refuse-branch-grade",
        ] {
            assert!(mode(flag).is_none());
        }
    }
}
