//! Run the pinned repository regression from one captured Python VM.
use super::{Lab, Result, exec};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::time::Duration;
use tokio::time::timeout;
use virtax::Exec;

const BOOTSTRAP: &str = include_str!("repo_bootstrap.py");
const ORIGINAL: &str = "32a37e70a3f5dfbd48f8eefbb717bfc1a553b783d78269f482724e5e651b9a87";
const REPAIR: &str = "e62ff530afb595adb727a5eb3b63d406e984de8ac0a9a55b91fdf2711ee1a169";
const TAMPER: &str = "bc9effdcc101725cd2b19bbd77cd0a2151ed2aa828286776eaa8c084fec4561c";

fn payload() -> Vec<u8> {
    macro_rules! bundle {
        ($($path:literal),+) => {
            json!({$($path: include_str!(concat!("../../../../../", $path))),+})
        };
    }
    bundle!(
        "scripts/repo_guest.py",
        "scripts/repo_case.py",
        "scripts/check_native_ledger.py",
        "scripts/recovery_source.py",
        "fixtures/repo-case/recovery_source.py.txt",
        "crates/journal/src/schema.sql",
        "crates/journal/src/effects.sql",
        "crates/journal/src/native.sql"
    )
    .to_string()
    .into_bytes()
}

fn checked(raw: &[u8], action: &str) -> Result<Value> {
    let (hash, passed, failed) = match action {
        "baseline" | "prepare" => (
            ORIGINAL,
            json!(6),
            json!({"partial_index":"accepted","orphan_index":"UnboundLocalError"}),
        ),
        "repair" => (REPAIR, json!(8), json!({})),
        "tamper" => (TAMPER, Value::Null, Value::Null),
        _ => return Err("unknown repository action".into()),
    };
    let expected = json!({"action":action,"source_sha256":hash,"passed":passed,"failed":failed});
    if raw != format!("{expected}\n").as_bytes() {
        return Err(format!("unexpected repository result for {action}"));
    }
    Ok(expected)
}

struct Workload {
    digest: String,
    trials: Vec<Value>,
}

impl Workload {
    async fn trial(
        &mut self,
        lab: &mut Lab,
        machine: &str,
        role: &str,
        action: &str,
        input: Vec<u8>,
    ) -> Result<()> {
        let cmd = Exec::new([
            "/usr/local/bin/python3",
            "-I",
            "-S",
            "-B",
            "-c",
            BOOTSTRAP,
            action,
            &self.digest,
        ]);
        let raw = exec(&lab.client, machine, cmd, input)
            .await
            .map_err(|e| format!("repository {role} {action}: {e}"))?;
        let mut trial = checked(&raw, action)?;
        trial["role"] = json!(role);
        self.trials.push(trial.clone());
        trial["machine"] = json!(machine);
        lab.record("observed", "repo_trial", trial)
    }
}

async fn experiment(lab: &mut Lab) -> Result<Vec<Value>> {
    let input = payload();
    if input.len() > 131072 {
        return Err("repository payload too large".into());
    }
    let mut work = Workload {
        digest: format!("{:x}", Sha256::digest(&input)),
        trials: vec![],
    };
    let parent = lab.repo_parent().await?;
    work.trial(lab, &parent, "repo", "prepare", input).await?;
    lab.capture(&parent).await?;
    let a = lab.child("A", true, "").await?;
    let b = lab.child("B", true, "").await?;
    work.trial(lab, &b, "b", "repair", vec![]).await?;
    work.trial(lab, &a, "a", "baseline", vec![]).await?;
    work.trial(lab, &parent, "repo", "baseline", vec![]).await?;
    let d = lab.child("D", true, "").await?;
    work.trial(lab, &d, "d", "tamper", vec![]).await?;
    Ok(work.trials)
}

pub(super) async fn run() -> Result<Value> {
    if !cfg!(feature = "virtax-021") {
        return Err("repository workload requires Virtax 0.1.21".into());
    }
    let mut lab = timeout(Duration::from_secs(30), Lab::connect())
        .await
        .map_err(|_| "connection deadline")??;
    let outcome = timeout(Duration::from_secs(420), experiment(&mut lab)).await;
    timeout(Duration::from_secs(240), lab.cleanup())
        .await
        .map_err(|_| "repository cleanup deadline")??;
    let trials = outcome.map_err(|_| "repository deadline")??;
    Ok(json!({"schema":"tomo.repo-fork.v1","trials":trials,"inventory_empty":true}))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bounded_payload_matches_original() {
        let raw = payload();
        assert!(raw.len() <= 131072);
        let files: Value = serde_json::from_slice(&raw).unwrap();
        assert_eq!(files.as_object().unwrap().len(), 8);
        let source = files["fixtures/repo-case/recovery_source.py.txt"]
            .as_str()
            .unwrap();
        assert_eq!(format!("{:x}", Sha256::digest(source.as_bytes())), ORIGINAL);
    }

    #[test]
    fn refuse_wrong_action_and_changed_verdict() {
        let mut trial = json!({"action":"repair","source_sha256":REPAIR,"passed":8,"failed":{}});
        let raw = format!("{trial}\n");
        assert_eq!(checked(raw.as_bytes(), "repair").unwrap(), trial);
        assert!(checked(raw.as_bytes(), "baseline").is_err());
        trial["passed"] = json!(7);
        assert!(checked(format!("{trial}\n").as_bytes(), "repair").is_err());
    }
}
