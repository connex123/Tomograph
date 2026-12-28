//! Capture the actual proof siblings after divergence and inspect their final disks.
use super::{Lab, Result, exec, file_probe, proof, worker};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio::time::{Duration, timeout};
use virtax::Exec;

async fn capture(
    lab: &mut Lab,
    worker: Vec<u8>,
    scanner: &[u8],
    secret: [u8; 32],
    tamper: bool,
) -> Result<Value> {
    let totals = lab.client.totals().await.map_err(|_| "capacity unknown")?;
    if totals.workers != 1
        || totals.machines != 0
        || totals.pool.get().saturating_sub(totals.pool_used.get()) < 8 * 1024 * 1024 * 1024
    {
        return Err("unexpected capacity or inventory".into());
    }
    let hash = |bytes: &[u8]| format!("{:x}", Sha256::digest(bytes));
    let plan =
        json!({"worker_sha256":hash(&worker),"scanner_sha256":hash(scanner),"tamper":tamper});
    let (proof, [a, b]) = proof::exercise(lab, 317, worker, proof::Mode::Branch, secret).await?;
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
    let (mut lab, prior) =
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
            (lab, Some(proof))
        } else {
            let lab = timeout(Duration::from_secs(30), Lab::connect())
                .await
                .map_err(|_| "connection deadline")??;
            (lab, None)
        };
    let outcome = timeout(Duration::from_secs(540), async {
        let proof = match prior {
            Some(proof) => proof,
            None => capture(&mut lab, worker, &scanner, secret, tamper).await?,
        };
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
