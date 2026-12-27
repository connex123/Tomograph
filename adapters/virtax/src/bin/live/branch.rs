//! Capture the actual proof siblings after divergence and inspect their final disks.
use super::{Lab, Result, exec, file_probe, proof, worker};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio::time::{Duration, timeout};
use virtax::Exec;

async fn trial(
    lab: &mut Lab,
    worker: Vec<u8>,
    scanner: Vec<u8>,
    secret: [u8; 32],
    tamper: bool,
) -> Result<(Value, Value)> {
    let totals = lab.client.totals().await.map_err(|_| "capacity unknown")?;
    if totals.workers != 1
        || totals.machines != 0
        || totals.pool.get().saturating_sub(totals.pool_used.get()) < 8 * 1024 * 1024 * 1024
    {
        return Err("unexpected capacity or inventory".into());
    }
    let hash = |bytes: &[u8]| format!("{:x}", Sha256::digest(bytes));
    let plan =
        json!({"worker_sha256":hash(&worker),"scanner_sha256":hash(&scanner),"tamper":tamper});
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
    let inspector = lab.inspector().await?;
    Ok((
        proof,
        file_probe::scan_pair(lab, &inspector, &scanner, tamper, true).await?,
    ))
}

pub async fn run(
    path: &str,
    pin: &str,
    scanner: &str,
    scan_pin: &str,
    tamper: bool,
) -> Result<Value> {
    if !cfg!(feature = "virtax-021") || pin == scan_pin {
        return Err("requires Virtax 0.1.21 and separate artifacts".into());
    }
    let worker = worker::load(path, pin)?;
    let scanner = worker::load(scanner, scan_pin)?;
    let secret = proof::challenge(std::io::stdin().lock())?;
    let mut lab = timeout(Duration::from_secs(30), Lab::connect())
        .await
        .map_err(|_| "connection deadline")??;
    let outcome = timeout(
        Duration::from_secs(540),
        trial(&mut lab, worker, scanner, secret, tamper),
    )
    .await;
    timeout(Duration::from_secs(300), lab.cleanup())
        .await
        .map_err(|_| "cleanup deadline, reconcile private journal")??;
    let (proof, mut data) = outcome.map_err(|_| "branch deadline")??;
    proof::verify_branch(proof, &lab.trace)?;
    data["inventory_empty"] = json!(true);
    Ok(data)
}
