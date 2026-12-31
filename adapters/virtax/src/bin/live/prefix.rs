//! Compare replay, fresh boots from a captured disk and paired restores.
use super::{Lab, Result, exec};
use serde_json::{Value, json};
use std::time::Duration;
use tokio::time::timeout;
use virtax::Exec;

const LIBRARY: &str = include_str!("../../../../../scripts/e1_prefix.py");
const GUEST: &str = include_str!("../../../../../scripts/e1_guest.py");

pub(super) fn repeated_rounds(strategy: &str) -> Option<usize> {
    match strategy {
        "repeat-restore" => Some(3),
        "repeat-six" => Some(6),
        _ => None,
    }
}

struct Trial<'a> {
    strategy: &'a str,
    size: &'a str,
    hashes: [&'static str; 3],
    payload: Vec<u8>,
    results: Vec<Value>,
}

impl<'a> Trial<'a> {
    fn new(strategy: &'a str, size: &'a str) -> Result<Self> {
        if !matches!(strategy, "cold-replay" | "paired-restore" | "disk-copy")
            && (size != "100000" || repeated_rounds(strategy).is_none())
        {
            return Err("unsupported prefix strategy".into());
        }
        let hashes = match size {
            "1000" => [
                "1fb2e76a80e3fa51dc8470bb5aa5552deeef806ac49248318d6f7caeaf637cb1",
                "dad2041024d430688dd11149eb6e07b7c4d0626bd7e77ab0c0b719c5122ed0bc",
                "18adad90599a4b43fcbe8f4078a08c17f7342cb600a79030dd1cc1195d385a2a",
            ],
            "100000" => [
                "5ca990250edb1496effa6a4eb46d2b7cb5af347c799ecb5e37c064c88ae2db89",
                "e8421fd90529f98a1ef9f138989b9f872501869ff25854c6105976dabdc26dec",
                "c95498660c97bc6a51b533403c9aff8698184ada41a4ce7a62e0d2a19c0880e2",
            ],
            _ => return Err("unsupported prefix size".into()),
        };
        let (library, _) = LIBRARY
            .split_once("if __name__ ==")
            .ok_or("missing workload boundary")?;
        let payload = format!("{library}\n{GUEST}").into_bytes();
        if payload.len() > 32768 {
            return Err("oversize prefix workload".into());
        }
        Ok(Self {
            strategy,
            size,
            hashes,
            payload,
            results: vec![],
        })
    }

    fn checked(&self, action: &str, raw: &[u8]) -> Result<Value> {
        let hash = match action {
            "prepare" | "check" => self.hashes[0],
            "A" | "verify-A" => self.hashes[1],
            "B" | "verify-B" => self.hashes[2],
            _ => return Err("unknown prefix operation".into()),
        };
        let expected = json!({"action":action,"sha256":hash});
        if format!("{expected}\n").as_bytes() != raw {
            return Err(format!("prefix state mismatch for {action}"));
        }
        Ok(expected)
    }

    async fn step(&mut self, lab: &mut Lab, machine: &str, role: &str, action: &str) -> Result<()> {
        let command = Exec::new([
            "/usr/local/bin/python3",
            "-I",
            "-S",
            "-B",
            "-",
            self.size,
            action,
        ]);
        let raw = exec(&lab.client, machine, command, self.payload.clone())
            .await
            .map_err(|e| format!("prefix {role} {action}: {e}"))?;
        let mut trial = self.checked(action, &raw)?;
        trial["role"] = json!(role);
        self.results.push(trial.clone());
        trial["machine"] = json!(machine);
        lab.record("observed", "prefix_trial", trial)
    }

    async fn execute(mut self, lab: &mut Lab, placement: bool) -> Result<Value> {
        let rows = self.size.parse::<u32>().map_err(|_| "invalid size")?;
        let mut start = json!({"strategy":self.strategy,"rows":rows});
        if placement {
            start["placement_validation"] = json!(2);
        }
        lab.record("observed", "prefix_start", start)?;
        if self.strategy == "cold-replay" {
            let a = lab.prefix_boot("repoleft").await?;
            self.step(lab, &a, "repoleft", "prepare").await?;
            let b = lab.prefix_boot("reporight").await?;
            self.step(lab, &b, "reporight", "prepare").await?;
            self.step(lab, &a, "repoleft", "A").await?;
            self.step(lab, &b, "reporight", "B").await?;
        } else {
            let parent = lab.prefix_boot("repo").await?;
            self.step(lab, &parent, "repo", "prepare").await?;
            lab.capture(&parent).await?;
            let rounds = repeated_rounds(self.strategy).unwrap_or(1);
            for round in 1..=rounds {
                let (a, b, left, right) = if self.strategy == "disk-copy" {
                    (
                        lab.prefix_boot("repoleft").await?,
                        lab.prefix_boot("reporight").await?,
                        "repoleft",
                        "reporight",
                    )
                } else {
                    let (a, b) = lab.pair().await?;
                    (a, b, "a", "b")
                };
                let before = if placement {
                    Some(lab.prefix_placement().await?)
                } else {
                    None
                };
                self.step(lab, &a, left, "A").await?;
                self.step(lab, &b, right, "B").await?;
                if placement {
                    self.step(lab, &a, left, "verify-A").await?;
                    self.step(lab, &b, right, "verify-B").await?;
                }
                self.step(lab, &parent, "repo", "check").await?;
                if let Some(before) = before
                    && before != lab.prefix_placement().await?
                {
                    return Err("machine changed during workload".into());
                }
                if round < rounds {
                    lab.retire_prefix_pair(&a, &b).await?;
                }
            }
        }
        Ok(
            json!({"schema":"tomo.prefix.v1","strategy":self.strategy,"rows":rows,"trials":self.results}),
        )
    }
}

pub(super) async fn run(strategy: &str, size: &str) -> Result<Value> {
    experiment(strategy, size, false).await
}

pub(super) async fn placement_demo() -> Result<Value> {
    experiment("paired-restore", "1000", true).await
}

async fn experiment(strategy: &str, size: &str, placement: bool) -> Result<Value> {
    if placement && (strategy, size) != ("paired-restore", "1000") {
        return Err("invalid placement workload".into());
    }
    let trial = Trial::new(strategy, size)?;
    if !cfg!(feature = "virtax-021") {
        return Err("requires Virtax 0.1.21".into());
    }
    let mut lab = timeout(Duration::from_secs(30), Lab::connect())
        .await
        .map_err(|_| "connection deadline")??;
    let outcome = timeout(Duration::from_secs(420), trial.execute(&mut lab, placement)).await;
    timeout(Duration::from_secs(240), lab.cleanup())
        .await
        .map_err(|_| "prefix cleanup deadline")??;
    let mut report = outcome.map_err(|_| "prefix deadline")??;
    report["inventory_empty"] = json!(true);
    if placement {
        report["schema"] = json!("tomo.placement-demo.v2");
        report["build"] = json!(tomo_inventory::BUILD);
        report["sdk"] = json!(tomo_inventory::SDK);
        report["rules"] = json!(tomo_inventory::RULES);
        report["placement"] = json!({"machines":3,"workers":1,"machine_reads":4,"worker_reads":2,
            "process_binding_verified":false,"automatic_enforcement":false});
    }
    Ok(report)
}

#[test]
fn binds_size_and_distinct_sibling_hashes() {
    assert!(Trial::new("repeat-restore", "1000").is_err());
    assert!(Trial::new("repeat-restore", "100000").is_ok());
    assert!(Trial::new("repeat-six", "1000").is_err());
    assert!(Trial::new("repeat-six", "100000").is_ok());
    assert!(Trial::new("repeat-seven", "100000").is_err());
    assert!(Trial::new("direct", "1000").is_err());
    assert!(Trial::new("disk-copy", "01000").is_err());
    let small = Trial::new("disk-copy", "1000").unwrap();
    let large = Trial::new("disk-copy", "100000").unwrap();
    let result = format!("{}\n", json!({"action":"A","sha256":small.hashes[1]}));
    assert!(small.checked("A", result.as_bytes()).is_ok());
    assert!(large.checked("A", result.as_bytes()).is_err());
    let wrong = format!("{}\n", json!({"action":"B","sha256":small.hashes[1]}));
    assert!(small.checked("B", wrong.as_bytes()).is_err());
}

#[test]
fn final_reads_require_a_new_action_and_the_correct_branch() {
    let demo = Trial::new("paired-restore", "1000").unwrap();
    for (read, write, index) in [("verify-A", "A", 1), ("verify-B", "B", 2)] {
        let reply =
            |action, i: usize| format!("{}\n", json!({"action":action,"sha256":demo.hashes[i]}));
        assert!(demo.checked(read, reply(read, index).as_bytes()).is_ok());
        assert!(demo.checked(read, reply(write, index).as_bytes()).is_err());
        assert!(
            demo.checked(read, reply(read, 3 - index).as_bytes())
                .is_err()
        );
        assert!(demo.checked(read, reply(read, 0).as_bytes()).is_err());
    }
}
