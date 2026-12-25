//! Fixed-source workload comparison in two children of a clean Point. Only the
//! numeric event stream crosses stdin during a trial. No answer enters the guest.
use super::{
    admission::Admission,
    exec,
    platform::{BUILD, Lab},
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{collections::BTreeMap, fmt::Write, time::Duration};
use tokio::time::timeout;
use virtax::Exec;

const WORKER: &str = "exec sleep 1200";
const ABSENT: &str = "test ! -e /tomo-candidate.sh && test ! -L /tomo-candidate.sh || exit 1";
const INSTALL: &str = "umask 077; set -C; cat > /tomo-candidate.sh; sync";
const BUG: &str = "exec awk '{ total += $2 } END { printf \"%.0f\\n\", total }'\n";
const REPAIR: &str =
    "exec awk '!($1 in seen) { seen[$1] = 1; total += $2 } END { printf \"%.0f\\n\", total }'\n";

type Batch = Vec<(u32, u32)>;

// Replay with the same event ID and value. Equal-valued events with distinct
// IDs must still count. No expected answers or branch labels occur in the input.
fn cases(n: u32) -> Vec<Batch> {
    let base: Batch = (1..=n).map(|v| (v, v)).collect();
    let mut retry = base.clone();
    retry.push(base[0]);
    let repeated = vec![(11, 7), (3, 7), (11, 7), (2, 0), (3, 7)];
    let mut reversed: Batch = base.iter().rev().step_by(2).copied().collect();
    reversed.extend_from_within(..);
    vec![base, retry, repeated, reversed]
}

fn input(events: &Batch) -> Vec<u8> {
    let mut s = String::new();
    for (id, value) in events {
        writeln!(s, "{id} {value}").unwrap();
    }
    s.into_bytes()
}

fn reference(events: &Batch) -> u64 {
    let mut by_id = BTreeMap::new();
    for &(id, value) in events {
        by_id.entry(id).or_insert(u64::from(value));
    }
    by_id.values().sum()
}

fn parse(bytes: &[u8]) -> Result<u64, String> {
    let n = std::str::from_utf8(bytes)
        .ok()
        .and_then(|s| s.strip_suffix('\n'))
        .and_then(|s| s.parse::<u64>().ok())
        .filter(|n| format!("{n}\n").as_bytes() == bytes)
        .ok_or("invalid candidate output")?;
    Ok(n)
}

fn digest(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

async fn absent(lab: &Lab, id: &str) -> Result<(), String> {
    exec(&lab.client, id, Exec::new(["sh", "-ec", ABSENT]), vec![]).await?;
    Ok(())
}

async fn check_source(lab: &Lab, id: &str, source: &str) -> Result<(), String> {
    let bytes = exec(
        &lab.client,
        id,
        Exec::new(["cat", "/tomo-candidate.sh"]),
        vec![],
    )
    .await?;
    if bytes != source.as_bytes() {
        return Err("candidate readback mismatch".into());
    }
    Ok(())
}

async fn install(lab: &Lab, id: &str, source: &str) -> Result<(), String> {
    absent(lab, id).await?;
    exec(
        &lab.client,
        id,
        Exec::new(["sh", "-ec", INSTALL]),
        source.as_bytes().to_vec(),
    )
    .await?;
    check_source(lab, id, source).await
}

async fn trial(lab: &Lab, id: &str, cases: &[Batch]) -> Result<Vec<u64>, String> {
    let mut observed = Vec::new();
    for events in cases {
        let bytes = exec(
            &lab.client,
            id,
            Exec::new(["sh", "-e", "/tomo-candidate.sh"]),
            input(events),
        )
        .await?;
        observed.push(parse(&bytes)?);
    }
    Ok(observed)
}

fn compare(cases: &[Batch], a: &[u64], b: &[u64]) -> Result<Value, String> {
    let expected: Vec<_> = cases.iter().map(reference).collect();
    let naive: Vec<u64> = cases
        .iter()
        .map(|batch| batch.iter().map(|(_, v)| u64::from(*v)).sum())
        .collect();
    if cases.is_empty()
        || naive == expected
        || naive[0] != expected[0]
        || a != naive
        || b != expected
    {
        return Err("candidate controls disagree with host reference".into());
    }
    let grade = |source: &str, observed: &[u64]| {
        json!({
            "candidate_sha256":digest(source.as_bytes()),
            "observed":observed,"reward":u8::from(observed==expected)
        })
    };
    let encoded = serde_json::to_vec(cases).map_err(|_| "case encoding failed")?;
    Ok(json!({
        "cases":cases.len(),"cases_sha256":digest(&encoded),"expected":expected,
        "grades":{"A":grade(BUG,a),"B":grade(REPAIR,b)}
    }))
}

async fn experiment(lab: &mut Lab, batch: u32) -> Result<Value, String> {
    let parent = lab.parent(WORKER).await?;
    absent(lab, &parent).await?;
    lab.capture(&parent).await?;
    let a = lab.child("A", true, WORKER).await?;
    let b = lab.child("B", true, WORKER).await?;
    if parent == a || parent == b || a == b {
        return Err("non-distinct machines".into());
    }
    install(lab, &a, BUG).await?;
    // B must lack A's file. B's write to the same path must preserve A's file.
    install(lab, &b, REPAIR).await?;
    check_source(lab, &a, BUG).await?;
    let cases = cases(batch);
    let buggy = trial(lab, &a, &cases).await?;
    let repaired = trial(lab, &b, &cases).await?;
    check_source(lab, &a, BUG).await?;
    check_source(lab, &b, REPAIR).await?;
    absent(lab, &parent).await?;
    compare(&cases, &buggy, &repaired)
}

pub async fn run(batch: u32) -> Result<Value, String> {
    if !(2..=10000).contains(&batch) {
        return Err("invalid candidate batch".into());
    }
    let mut lab = timeout(Duration::from_secs(30), Lab::connect())
        .await
        .map_err(|_| "connection deadline")??;
    let outcome = timeout(Duration::from_secs(420), experiment(&mut lab, batch))
        .await
        .unwrap_or_else(|_| Err("candidate experiment deadline".into()));
    if let Err(ref reason) = outcome {
        eprintln!("candidate experiment: {reason}");
    }
    timeout(Duration::from_secs(240), lab.cleanup())
        .await
        .map_err(|_| "cleanup deadline, reconcile private journal")??;
    let mut report = outcome?;
    report["schema"] = json!("tomo.live.candidates.v1");
    report["build"] = json!(BUILD);
    report["sdk"] = json!(tomo_inventory::SDK);
    report["batch_size"] = json!(batch);
    report["branch_isolation"] = json!(true);
    report["inventory_empty"] = json!(true);
    report["verified"] = json!(true);
    Ok(report)
}

async fn measured(
    lab: &Lab,
    id: &str,
    events: &[Batch],
    clock: std::time::Instant,
) -> Result<(Vec<u64>, Value, u128, u128), String> {
    let before = super::meter::sample(&lab.client, id).await?;
    let start = clock.elapsed().as_micros();
    let answers = trial(lab, id, events).await?;
    let end = clock.elapsed().as_micros();
    let after = super::meter::sample(&lab.client, id).await?;
    Ok((answers, super::meter::delta(&before, &after)?, start, end))
}

async fn evaluate(lab: &mut Lab, n: u32, source: &str) -> Result<Value, String> {
    let policy = Admission::before_parent()?;
    let parent = lab.parent(WORKER).await?;
    absent(lab, &parent).await?;
    lab.capture(&parent).await?;
    let inputs = cases(n);
    let expected: Vec<_> = inputs.iter().map(reference).collect();
    let (parallel, mut admission) = policy.before_children()?;
    let start = std::time::Instant::now();
    let (left, right, ready_us, serial_ready_us) = if parallel == 2 {
        let (a, b) = lab.pair().await?;
        let ready_us = start.elapsed().as_micros();
        if parent == a || parent == b || a == b {
            return Err("non-distinct machines".into());
        }
        let (left, right) = tokio::join!(install(lab, &a, BUG), install(lab, &b, source));
        left?;
        right?;
        let clock = std::time::Instant::now();
        let (left, right) = tokio::join!(
            measured(lab, &a, &inputs, clock),
            measured(lab, &b, &inputs, clock)
        );
        let measured_pair = (left?, right?, Some(ready_us), Value::Null);
        check_source(lab, &a, BUG).await?;
        check_source(lab, &b, source).await?;
        measured_pair
    } else {
        // A and B never coexist. Retire A before reserving capacity for B.
        let a = lab.child("A", true, WORKER).await?;
        let a_ready = start.elapsed().as_micros();
        if parent == a {
            return Err("non-distinct baseline machine".into());
        }
        install(lab, &a, BUG).await?;
        let clock = std::time::Instant::now();
        let left = measured(lab, &a, &inputs, clock).await?;
        check_source(lab, &a, BUG).await?;
        lab.retire_child(&a).await?;
        admission["before_replacement"] = Admission::before_replacement()?;
        let b_start = std::time::Instant::now();
        let b = lab.child("B", true, WORKER).await?;
        let b_ready = b_start.elapsed().as_micros();
        if parent == b || a == b {
            return Err("non-distinct submission machine".into());
        }
        install(lab, &b, source).await?;
        let right = measured(lab, &b, &inputs, clock).await?;
        check_source(lab, &b, source).await?;
        (
            left,
            right,
            None,
            json!({"baseline":a_ready,"submission":b_ready}),
        )
    };
    let (baseline, ma, sa, ea) = left;
    let (actual, mb, sb, eb) = right;
    let naive: Vec<u64> = inputs
        .iter()
        .map(|c| c.iter().map(|e| u64::from(e.1)).sum())
        .collect();
    if baseline != naive || baseline == expected {
        return Err("baseline control failed".into());
    }
    absent(lab, &parent).await?;
    let passed = actual.iter().zip(&expected).filter(|(a, b)| a == b).count();
    Ok(
        json!({"schema":"tomo.submission.v1","build":BUILD,"batch_size":n,
 "source_sha256":digest(source.as_bytes()),"baseline":baseline,"expected":expected,"observed":actual,
 "passed":passed,"reward":u8::from(actual==expected),"pair_ready_us":ready_us,
 "execution_mode":if parallel==2 {"parallel"} else {"serial"},
 "admission":admission,"serial_ready_us":serial_ready_us,
 "trial_windows_us":{"baseline":[sa,ea],"submission":[sb,eb]},
 "overlap_us":ea.min(eb).saturating_sub(sa.max(sb)),"guest_counters":{"baseline":ma,"submission":mb}}),
    )
}

pub async fn submit(n: u32, source: &str) -> Result<Value, String> {
    let mut lab = timeout(Duration::from_secs(30), Lab::connect())
        .await
        .map_err(|_| "connection deadline")??;
    let outcome = timeout(Duration::from_secs(420), evaluate(&mut lab, n, source)).await;
    timeout(Duration::from_secs(240), lab.cleanup())
        .await
        .map_err(|_| "cleanup deadline")??;
    let mut result = outcome.map_err(|_| "submission deadline")??;
    result["inventory_empty"] = json!(true);
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        io::Write,
        process::{Command, Stdio},
    };

    fn fixed_fixture(source: &str, cases: &[Batch]) -> Vec<u64> {
        cases
            .iter()
            .map(|batch| {
                let mut child = Command::new("/bin/sh")
                    .args(["-ec", source])
                    .stdin(Stdio::piped())
                    .stdout(Stdio::piped())
                    .spawn()
                    .unwrap();
                child
                    .stdin
                    .take()
                    .unwrap()
                    .write_all(&input(batch))
                    .unwrap();
                let result = child.wait_with_output().unwrap();
                assert!(result.status.success());
                parse(&result.stdout).unwrap()
            })
            .collect()
    }

    #[test]
    fn local_scripts_match_independent_oracle() {
        for n in [2, 17, 10000] {
            let cases = cases(n);
            let a = fixed_fixture(BUG, &cases);
            let b = fixed_fixture(REPAIR, &cases);
            let report = compare(&cases, &a, &b).unwrap();
            assert_eq!(report["grades"]["A"]["reward"], 0);
            assert_eq!(report["grades"]["B"]["reward"], 1);
            assert_eq!(a[0], b[0]);
            assert_eq!(b[0], u64::from(n) * (u64::from(n) + 1) / 2);
            assert!(compare(&cases, &b, &a).is_err());
            assert!(compare(&cases, &a, &b[..3]).is_err());
            assert!(compare(&cases[..1], &a[..1], &b[..1]).is_err());
        }
    }

    #[test]
    fn no_extra_or_noncanonical_output() {
        for invalid in [
            "",
            "0",
            "01\n",
            "+1\n",
            "-1\n",
            "7\r\n",
            "7\n8\n",
            "7\n\0",
            "18446744073709551616\n",
        ] {
            assert!(parse(invalid.as_bytes()).is_err());
        }
        assert_eq!(parse(b"0\n").unwrap(), 0);
    }
}
