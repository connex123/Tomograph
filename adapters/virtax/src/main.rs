//! P01. Read-only SDK probe. No mutation, automatic sign-in, or cluster discovery.
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    env,
    process::ExitCode,
    time::Duration,
};
use virtax::{Api, ApiKey, Client, DiskState, PointState};

type Result<T> = std::result::Result<T, &'static str>;
type Records = BTreeMap<String, Value>;

fn insert(rows: &mut Records, id: String, record: Value) -> Result<()> {
    if id.trim().is_empty() || rows.contains_key(&id) {
        return Err("ambiguous inventory ID");
    }
    rows.insert(id, record);
    Ok(())
}

// Compare complete SDK resources privately, including fields omitted from JSON.
#[derive(PartialEq, Eq)]
enum Resource {
    Machine(Box<virtax::Machine>),
    Disk(Box<virtax::Disk>),
    Network(Box<virtax::Network>),
    Point(Box<virtax::Point>),
}

struct Snapshot<T> {
    private: BTreeMap<String, T>,
    report: Value,
}

async fn collect(client: &Client) -> Result<Snapshot<Resource>> {
    let version = client
        .version()
        .await
        .map_err(|_| "cluster version unavailable")?;
    tomo_inventory::require_runtime(&version)?;
    let mut rows = Records::new();
    let mut private = BTreeMap::new();
    for m in client
        .machines()
        .list()
        .await
        .map_err(|_| "machine inventory unavailable")?
    {
        let disks: Vec<_> = m.shape.blocks().map(|b| b.disk.to_string()).collect();
        let networks: Vec<_> = m.shape.nets().map(|n| n.network.to_string()).collect();
        insert(
            &mut rows,
            m.id.to_string(),
            json!({"kind":"machine","phase":m.phase.to_string(),"disks":disks,"networks":networks}),
        )?;
        private.insert(m.id.to_string(), Resource::Machine(Box::new(m)));
    }
    for d in client
        .disks()
        .list()
        .await
        .map_err(|_| "disk inventory unavailable")?
    {
        let state = match d.state {
            DiskState::Ready => "ready",
            DiskState::Making { .. } => "making",
            DiskState::Failed { .. } => "failed",
        };
        insert(
            &mut rows,
            d.id.to_string(),
            json!({"kind":"disk","state":state}),
        )?;
        private.insert(d.id.to_string(), Resource::Disk(Box::new(d)));
    }
    for n in client
        .networks()
        .list()
        .await
        .map_err(|_| "network inventory unavailable")?
    {
        insert(&mut rows, n.id.to_string(), json!({"kind":"network"}))?;
        private.insert(n.id.to_string(), Resource::Network(Box::new(n)));
    }
    for p in client
        .points()
        .list()
        .await
        .map_err(|_| "point inventory unavailable")?
    {
        let disks: Vec<_> = p.disks.iter().map(|d| d.disk.to_string()).collect();
        let state = match p.state {
            PointState::Ready => "ready",
            PointState::Keeping => "keeping",
            PointState::Failed { .. } => "failed",
        };
        insert(
            &mut rows,
            p.id.to_string(),
            json!({"kind":"point","state":state,"source":p.of.to_string(),"frozen_disks":disks}),
        )?;
        private.insert(p.id.to_string(), Resource::Point(Box::new(p)));
    }
    Ok(Snapshot {
        private,
        report: json!({"schema":"tomo.inventory.v1","sdk":tomo_inventory::SDK,"build":version.build,"rules":version.rules,"resources":rows,"atomic":false,"ownership_verified":false}),
    })
}

fn stable<T: Eq>(first: Snapshot<T>, second: Snapshot<T>) -> Result<Value> {
    if first.private != second.private || first.report != second.report {
        return Err("inventory changed between reads");
    }
    Ok(first.report)
}

fn assignments(snapshot: &Snapshot<Resource>) -> Result<BTreeSet<String>> {
    let mut assigned = BTreeSet::new();
    for record in snapshot.private.values() {
        if let Resource::Machine(m) = record {
            if !tomo_inventory::placement::settled(m) {
                return Err("machine placement unsettled");
            }
            if let Some(name) = &m.on {
                assigned.insert(name.to_string());
            }
        }
    }
    Ok(assigned)
}

async fn probe(placement: bool) -> Result<Value> {
    let endpoint = env::var("VIRTAX_API").map_err(|_| "VIRTAX_API required")?;
    if !endpoint.starts_with("https://") {
        return Err("explicit HTTPS endpoint required");
    }
    let api = endpoint.parse::<Api>().map_err(|_| "invalid endpoint")?;
    let key = env::var("VIRTAX_API_KEY")
        .map_err(|_| "VIRTAX_API_KEY required")?
        .parse::<ApiKey>()
        .map_err(|_| "invalid API key")?;
    let client = Client::connect(&api, key)
        .await
        .map_err(|_| "connection failed")?;
    let first = collect(&client).await?;
    if !placement {
        return stable(first, collect(&client).await?);
    }
    let assigned = assignments(&first)?;
    verify_placement(
        first,
        &assigned,
        async {
            let nodes = client
                .nodes()
                .await
                .map_err(|_| "worker inventory unavailable")?;
            tomo_inventory::workers::verify(&nodes, &assigned)
        },
        collect(&client),
    )
    .await
}

// Neither the second read nor report construction may run before the worker
// check succeeds. All three stages share the outer deadline.
async fn verify_placement<T: Eq>(
    first: Snapshot<T>,
    assigned: &BTreeSet<String>,
    verify: impl Future<Output = Result<()>>,
    second: impl Future<Output = Result<Snapshot<T>>>,
) -> Result<Value> {
    if assigned.is_empty() {
        return Err("no assigned workers to verify");
    }
    verify.await?;
    let mut report = stable(first, second.await?)?;
    report["schema"] = json!("tomo.inventory.placement.v1");
    report["placement"] = json!({
        "workers_checked": assigned.len(), "machine_reads": 2, "worker_reads": 1,
        "process_binding_verified":false, "automatic_enforcement":false
    });
    Ok(report)
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> ExitCode {
    let mut args = env::args_os().skip(1);
    let placement = match (args.next(), args.next(), args.next()) {
        (Some(mode), None, None) if mode == "--read-only" => false,
        (Some(mode), Some(flag), None) if mode == "--read-only" && flag == "--placement" => true,
        _ => {
            eprintln!("Usage: tomo-inventory --read-only [--placement]");
            return ExitCode::FAILURE;
        }
    };
    match tokio::time::timeout(Duration::from_secs(30), probe(placement))
        .await
        .unwrap_or(Err("inventory deadline exceeded"))
    {
        Ok(value) => {
            println!("{value}");
            ExitCode::SUCCESS
        }
        Err(message) => {
            eprintln!("tomo-inventory: {message}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn private_change_rejects_identical_reports() {
        let sample = |worker, made, wanted| Snapshot {
            private: BTreeMap::from([("m".into(), (worker, made, wanted))]),
            report: json!({"phase":"running"}),
        };
        let base = || sample("private-worker", 1, "running");
        let output = stable(base(), base()).unwrap();
        assert_eq!(output, json!({"phase":"running"}));
        for altered in [
            sample("other", 1, "running"),
            sample("private-worker", 2, "running"),
            sample("private-worker", 1, "stopped"),
        ] {
            assert_eq!(
                stable(base(), altered),
                Err("inventory changed between reads")
            );
        }
        let mut changed = base();
        changed.report["phase"] = json!("paused");
        assert!(stable(base(), changed).is_err());
    }
    #[tokio::test]
    async fn worker_check_is_bracketed_and_private() {
        let assigned = BTreeSet::from(["private-worker".to_owned()]);
        let sample = |generation| Snapshot {
            private: BTreeMap::from([("m".into(), ("private-worker", generation))]),
            report: json!({"schema":"tomo.inventory.v1","atomic":false,"ownership_verified":false}),
        };
        let checked = std::cell::Cell::new(false);
        let report = verify_placement(
            sample(1),
            &assigned,
            async {
                checked.set(true);
                Ok(())
            },
            async {
                assert!(checked.get());
                Ok(sample(1))
            },
        )
        .await
        .unwrap();
        assert_eq!(
            report,
            json!({
                "schema":"tomo.inventory.placement.v1","atomic":false,"ownership_verified":false,
                "placement":{"workers_checked":1,"worker_reads":1,"machine_reads":2,
                "process_binding_verified":false,"automatic_enforcement":false}
            })
        );
        assert!(
            verify_placement(sample(1), &assigned, async { Ok(()) }, async {
                Ok(sample(2))
            })
            .await
            .is_err()
        );
        assert!(
            verify_placement(
                sample(1),
                &assigned,
                async { Err("worker failed") },
                async { panic!("unexpected second read") }
            )
            .await
            .is_err()
        );
        assert!(
            verify_placement(
                sample(1),
                &BTreeSet::new(),
                async { panic!("unexpected node request") },
                async { panic!("unexpected second read") }
            )
            .await
            .is_err()
        );
        assert!(
            verify_placement(sample(1), &assigned, async { Ok(()) }, async {
                Err("inventory unavailable")
            })
            .await
            .is_err()
        );
    }

    #[test]
    fn ambiguous_identity_fails() {
        let mut records = Records::new();
        insert(&mut records, "d1".into(), json!(1)).unwrap();
        assert!(insert(&mut records, "d1".into(), json!(2)).is_err());
        assert_eq!(records["d1"], json!(1));
        assert!(insert(&mut records, "".into(), Value::Null).is_err());
    }
}
