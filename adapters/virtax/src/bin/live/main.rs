//! Operator-only smoke experiment on a disposable, exclusive Virtax lab.
mod admission;
mod attachment;
mod branch;
mod branch_inspect;
mod branch_recovery;
mod candidates;
mod checkpoint;
mod checkpoint_inspect;
#[cfg(feature = "disk-pool")]
mod disk_pool;
mod file_probe;
mod fork;
mod fork_inspect;
mod grade;
mod grade_inspect;
mod grade_recovery;
mod inspect;
mod lost;
mod meter;
mod native;
mod pair_inspect;
mod pair_recovery;
mod platform;
mod prefix;
mod proof;
mod receipts;
mod recovery;
mod reject_inspect;
mod repo_fork;
mod repo_ledger;
mod repo_recovery;
mod repo_scan;
mod storage_probe;
mod submission;
mod template_recovery;
#[cfg(feature = "fault-drills")]
mod transport_fault;
mod unsealed;
mod witness;
mod worker;

use platform::Lab;
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    process::ExitCode,
    time::{Duration, Instant},
};
use tokio::time::timeout;
use tokio_stream::{Stream, StreamExt};
use virtax::{Client, Ended, Exec, Typed, Written};

type Result<T> = std::result::Result<T, String>;
type Metrics = BTreeMap<&'static str, u128>;
const LIMIT: usize = 4096;

async fn collect<E>(
    mut events: impl Stream<Item = std::result::Result<Written, E>> + Unpin,
) -> Result<Vec<u8>> {
    let mut output = Vec::new();
    let mut errors = 0;
    while let Some(item) = events.next().await {
        match item.map_err(|_| "guest stream failed")? {
            Written::Output(bytes) => {
                if bytes.len() > LIMIT - output.len() {
                    return Err("guest stdout limit".into());
                }
                output.extend(bytes);
            }
            Written::Errors(bytes) => {
                if bytes.len() > LIMIT - errors {
                    return Err("guest stderr limit".into());
                }
                errors += bytes.len();
            }
            Written::Exited(Ended::Code(0)) if errors == 0 => return Ok(output),
            _ => return Err("guest command failed or produced diagnostics".into()),
        }
    }
    Err("missing guest exit".into())
}

async fn exec(client: &Client, id: &str, command: Exec, input: Vec<u8>) -> Result<Vec<u8>> {
    timeout(Duration::from_secs(25), async {
        let mut chunks = input
            .chunks(16 * 1024)
            .map(|part| Typed::Chunk(part.to_vec()))
            .collect::<Vec<_>>();
        chunks.push(Typed::End);
        let typed = tokio_stream::iter(chunks);
        let events = client
            .machine(id)
            .exec(command.timeout(Duration::from_secs(20)), typed)
            .await
            .map_err(|_| "guest command rejected")?;
        collect(events).await
    })
    .await
    .map_err(|_| "guest deadline exceeded")?
}

async fn sample(
    lab: &Lab,
    id: &str,
    action: &str,
    key: &str,
    samples: &mut BTreeMap<String, String>,
) -> Result<()> {
    let script = witness::request(action);
    let bytes = exec(&lab.client, id, Exec::new(["sh", "-ec", &script]), vec![])
        .await
        .map_err(|e| format!("{key}: {e}"))?;
    let response = String::from_utf8(bytes).map_err(|_| "invalid witness encoding")?;
    if samples.insert(key.into(), response).is_some() {
        return Err("duplicate sample".into());
    }
    Ok(())
}

async fn timed<T>(
    metrics: &mut Metrics,
    name: &'static str,
    task: impl Future<Output = Result<T>>,
) -> Result<T> {
    let start = Instant::now();
    let v = task.await.map_err(|e| format!("{name}: {e}"))?;
    metrics.insert(name, start.elapsed().as_millis());
    Ok(v)
}

async fn experiment(lab: &mut Lab, batch: u32, times: &mut Metrics) -> Result<Value> {
    let worker = witness::WORKER.replacen("batch=10", &format!("batch={batch}"), 1);
    let mut samples = BTreeMap::new();
    let parent = timed(times, "parent", lab.parent(&worker)).await?;
    let echo = b"tomo\x00probe\xff\n";
    if exec(&lab.client, &parent, Exec::new(["cat"]), echo.to_vec()).await? != echo {
        return Err("binary echo mismatch".into());
    }
    sample(lab, &parent, "read", "parent_before", &mut samples).await?;
    timed(times, "capture", lab.capture(&parent)).await?;
    sample(lab, &parent, "parent", "parent_after", &mut samples).await?;
    let mut machines = BTreeMap::from([("parent", parent)]);
    for role in ["A", "B", "cold", "D"] {
        let id = timed(times, role, lab.child(role, role != "cold", &worker)).await?;
        if machines.values().any(|v| v == &id) {
            return Err("duplicate machine identity".into());
        }
        if role == "cold" {
            sample(lab, &id, "read", "cold", &mut samples).await?;
        } else {
            sample(lab, &id, "read", &format!("{role}_before"), &mut samples).await?;
            sample(lab, &id, role, &format!("{role}_after"), &mut samples).await?;
        }
        machines.insert(role, id);
    }
    for role in ["parent", "A", "B"] {
        sample(
            lab,
            &machines[role],
            "read",
            &format!("{role}_final"),
            &mut samples,
        )
        .await?;
    }
    let verdict = witness::verify(&samples)?;
    if verdict["batch_size"] != batch {
        return Err("unexpected fixture batch".into());
    }
    Ok(verdict)
}

async fn run(batch: u32) -> Result<Value> {
    let start = Instant::now();
    let mut times = Metrics::new();
    let mut lab = timeout(Duration::from_secs(30), Lab::connect())
        .await
        .map_err(|_| "connection deadline")??;
    let outcome = timeout(
        Duration::from_secs(420),
        experiment(&mut lab, batch, &mut times),
    )
    .await
    .unwrap_or_else(|_| Err("experiment deadline".into()));
    // Only reconcile IDs for which the provider returned receipts. Never repeat a timed-out mutation.
    if let Err(ref msg) = outcome {
        eprintln!("experiment: {msg}");
    }
    timeout(
        Duration::from_secs(240),
        timed(&mut times, "cleanup", lab.cleanup()),
    )
    .await
    .map_err(|_| "cleanup deadline, reconcile private journal")??;
    let witness = outcome?;
    times.insert("total", start.elapsed().as_millis());
    Ok(
        json!({"schema":"tomo.live.v1","build":platform::BUILD,"sdk":tomo_inventory::SDK,
        "timings_ms":times,"inventory_empty":true,"verified":true,"witness":witness}),
    )
}

fn batch(args: &[String]) -> Option<u32> {
    let [flag, n] = args else { return None };
    if flag != "--live-disposable" || !n.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    n.parse().ok().filter(|v| (2..=10000).contains(v))
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> ExitCode {
    let args = std::env::args().skip(1).collect::<Vec<_>>();
    // Local capability check only. Never construct a provider client here.
    #[cfg(all(
        feature = "disk-pool",
        feature = "virtax-021",
        feature = "fault-drills"
    ))]
    if args == ["--check-pool-build"] {
        let supplied = std::env::var("VIRTAX_API").unwrap_or_default();
        if platform::endpoint(option_env!("TOMO_LAB_IPV4"), &supplied).is_err() {
            eprintln!("pooled driver requires the pinned private lab endpoint");
            return ExitCode::FAILURE;
        }
        println!("tomo.pool-build.v1");
        return ExitCode::SUCCESS;
    }
    #[cfg(feature = "disk-pool")]
    if !disk_pool::allowed(&args) {
        eprintln!("disk-pool build requires the pooled review operator");
        return ExitCode::FAILURE;
    }
    let result = if let Some(n) = batch(&args) {
        run(n).await
    } else if args == ["--live-placement-demo"] {
        prefix::placement_demo().await
    } else if let [flag, strategy, size] = args.as_slice()
        && flag == "--prefix-reuse"
    {
        prefix::run(strategy, size).await
    } else if let [flag, strategy] = args.as_slice()
        && flag == "--e1-repo"
    {
        repo_fork::benchmark(strategy).await
    } else if args == ["--control-repo-fork"] {
        repo_fork::run(repo_fork::Mode::Controls).await
    } else if args == ["--live-repo-fork"] {
        repo_fork::run(repo_fork::Mode::Baseline).await
    } else if let [flag, path, pin] = args.as_slice()
        && let Some(pair) = repo_fork::Pair::from_flag(flag, "--inspect-")
    {
        repo_fork::inspect(path, pin, pair).await
    } else if args == ["--interrupt-ledger-complete"] {
        repo_fork::interrupt_ledger().await
    } else if args == ["--recover-ledger-complete"] {
        repo_recovery::recover(repo_recovery::Mode::First).await
    } else if args == ["--interrupt-ledger-recovery"] {
        repo_recovery::recover(repo_recovery::Mode::Interrupt).await
    } else if args == ["--recover-ledger-second"] {
        repo_recovery::recover(repo_recovery::Mode::Second).await
    } else if let [flag] = args.as_slice()
        && let Some(pair) = repo_fork::Pair::from_flag(flag, "--grade-")
    {
        repo_fork::grade(pair).await
    } else if let [flag, worker, pin, scanner, scan_pin] = args.as_slice()
        && let Some((mode, tamper)) = branch::mode(flag)
    {
        branch::run(worker, pin, scanner, scan_pin, tamper, mode).await
    } else if args == ["--live-grade"] {
        grade::run(grade::Profile::Fixed, None).await
    } else if args == ["--live-seeded-grade"] {
        grade::run(grade::Profile::Seeded, None).await
    } else if args == ["--live-seeded-grade-interrupt", "after-record"] {
        grade::run(grade::Profile::Seeded, Some("after-record")).await
    } else if args == ["--recover-seeded-grade"] {
        grade::recover(grade::RecoveryMode::Seeded).await
    } else if args == ["--disconnect-seeded-removal"] {
        grade::recover(grade::RecoveryMode::DisconnectSeeded).await
    } else if args == ["--resume-seeded-cleanup"] {
        grade::recover(grade::RecoveryMode::ResumeSeeded).await
    } else if args == ["--live-template-grade"] {
        grade::run(grade::Profile::Template, None).await
    } else if args == ["--prepared-template-grade"] {
        grade::run(grade::Profile::PreparedTemplate, None).await
    } else if args == ["--cancel-template-grade"] {
        grade::run(grade::Profile::Template, Some("between-pairs")).await
    } else if args == ["--recover-template-grade"] {
        grade::recover_template(false, None).await
    } else if args == ["--disconnect-template-removal"] {
        grade::recover_template(false, Some(grade::CleanupDrill::Disconnect)).await
    } else if args == ["--resume-template-cleanup"] {
        grade::recover_template(true, None).await
    } else if let [flag, delta] = args.as_slice()
        && flag == "--interrupt-template-cleanup"
        && matches!(
            delta.as_str(),
            "2" | "3" | "4" | "5" | "6" | "7" | "10" | "11" | "14" | "15"
        )
    {
        grade::recover_template(false, delta.parse().ok().map(grade::CleanupDrill::Kill)).await
    } else if let [flag, cut] = args.as_slice()
        && flag == "--interrupt-template-grade"
    {
        grade::run(grade::Profile::Template, Some(cut)).await
    } else if args == ["--recover-active-grade"] {
        grade::recover(grade::RecoveryMode::Fixed).await
    } else if let [flag, cut] = args.as_slice()
        && flag == "--interrupt-grade"
    {
        grade::run(grade::Profile::Fixed, Some(cut)).await
    } else if args == ["--live-attachment-probe"] {
        attachment::run().await
    } else if args == ["--live-storage-probe"] {
        storage_probe::run().await
    } else if let [flag, path, digest] = args.as_slice()
        && matches!(flag.as_str(), "--live-file-probe" | "--live-tamper-probe")
    {
        file_probe::run(path, digest, flag == "--live-tamper-probe").await
    } else if let [flag, value, path, digest] = args.as_slice()
        && matches!(
            flag.as_str(),
            "--disconnect-checkpoint"
                | "--resume-checkpoint"
                | "--review-checkpoint"
                | "--live-proof"
                | "--live-reset-control"
                | "--review-proof"
                | "--review-reset-control"
        )
    {
        let Some(n) = batch(&["--live-disposable".into(), value.clone()]) else {
            return ExitCode::FAILURE;
        };
        proof::run(n, path, digest, flag).await
    } else if let [flag, value, path] = args.as_slice()
        && flag == "--live-submit"
    {
        let Some(n) = batch(&["--live-disposable".into(), value.clone()]) else {
            return ExitCode::FAILURE;
        };
        match submission::load(path) {
            Ok(source) => candidates::submit(n, &source).await,
            Err(e) => Err(e),
        }
    } else if let [flag, value] = args.as_slice()
        && flag == "--live-candidates"
    {
        let Some(n) = batch(&["--live-disposable".into(), value.clone()]) else {
            return ExitCode::FAILURE;
        };
        candidates::run(n).await
    } else if let [mode, role] = args.as_slice()
        && matches!(
            mode.as_str(),
            "--arm-rejection" | "--recover-rejection" | "--arm-unsealed" | "--recover-unsealed"
        )
    {
        timeout(
            Duration::from_secs(420),
            unsealed::drive(
                mode.starts_with("--arm-"),
                mode.ends_with("-unsealed"),
                role,
            ),
        )
        .await
        .unwrap_or_else(|_| Err("unsealed drill deadline, inspect private journal".into()))
    } else if let [mode, cut] = args.as_slice()
        && matches!(
            mode.as_str(),
            "--arm-fork" | "--recover-fork" | "--arm-pair" | "--recover-pair"
        )
    {
        timeout(
            Duration::from_secs(420),
            fork::drive(mode.starts_with("--arm-"), cut, mode.ends_with("-pair")),
        )
        .await
        .unwrap_or_else(|_| Err("fork deadline, inspect receipts".into()))
    } else if let [mode] = args.as_slice()
        && matches!(
            mode.as_str(),
            "--arm-disposable-crash"
                | "--recover-disposable-parent"
                | "--arm-lost-receipt"
                | "--recover-lost-receipt"
        )
    {
        timeout(
            Duration::from_secs(300),
            recovery::drive(mode.starts_with("--arm-"), mode.ends_with("lost-receipt")),
        )
        .await
        .unwrap_or_else(|_| Err("recovery deadline, inspect private state".into()))
    } else {
        eprintln!("Usage: live --live-disposable BATCH (2..10000)");
        return ExitCode::FAILURE;
    };
    match result {
        Ok(value) => {
            println!("{value}");
            ExitCode::SUCCESS
        }
        Err(message) => {
            eprintln!("live: {message}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn ok() -> Written {
        Written::Exited(Ended::Code(0))
    }
    async fn read(events: Vec<Written>) -> Result<Vec<u8>> {
        collect(tokio_stream::iter(events.into_iter().map(Ok::<_, ()>))).await
    }
    #[tokio::test]
    async fn binary_chunks_and_exit() {
        assert_eq!(
            read(vec![
                Written::Output(vec![0]),
                Written::Output(vec![255]),
                ok()
            ])
            .await
            .unwrap(),
            [0, 255]
        );
        for events in [
            vec![],
            vec![Written::Taken],
            vec![Written::Errors(vec![1]), ok()],
            vec![Written::Exited(Ended::Code(1))],
            vec![Written::Exited(Ended::Signal("TERM".into()))],
            vec![
                Written::Output(vec![0; LIMIT]),
                Written::Output(vec![1]),
                ok(),
            ],
            vec![Written::Errors(vec![0; LIMIT + 1]), ok()],
        ] {
            assert!(read(events).await.is_err());
        }
        assert!(collect(tokio_stream::iter([Err(())])).await.is_err());
    }
    #[test]
    fn strict_gate() {
        for n in ["", "1", "10001", "+2", "2;echo", "-3", "9999999999999"] {
            assert_eq!(batch(&["--live-disposable".into(), n.into()]), None);
        }
        assert_eq!(batch(&["--live-disposable".into(), "17".into()]), Some(17));
        assert_eq!(batch(&["--read-only".into(), "17".into()]), None);
    }
}
