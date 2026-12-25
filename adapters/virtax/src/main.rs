//! P01. Read-only SDK probe. No mutation, automatic sign-in, or cluster discovery.
use serde_json::{Value, json};
use std::{collections::BTreeMap, env, process::ExitCode, time::Duration};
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

async fn collect(client: &Client) -> Result<Value> {
    let version = client
        .version()
        .await
        .map_err(|_| "cluster version unavailable")?;
    if version.build.is_empty() || !version.differing.is_empty() {
        return Err("missing or mixed cluster builds");
    }
    let mut rows = Records::new();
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
    }
    for n in client
        .networks()
        .list()
        .await
        .map_err(|_| "network inventory unavailable")?
    {
        insert(&mut rows, n.id.to_string(), json!({"kind":"network"}))?;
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
    }
    Ok(
        json!({"schema":"tomo.inventory.v1","sdk":"0.1.15","build":version.build,"rules":version.rules,"resources":rows,"atomic":false,"ownership_verified":false}),
    )
}

fn stable(first: Value, second: Value) -> Result<Value> {
    if first != second {
        return Err("inventory changed between reads");
    }
    Ok(first)
}

async fn probe() -> Result<Value> {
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
    stable(collect(&client).await?, collect(&client).await?)
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> ExitCode {
    if !env::args_os()
        .skip(1)
        .eq([std::ffi::OsString::from("--read-only")])
    {
        eprintln!("Usage: tomo-inventory --read-only");
        return ExitCode::FAILURE;
    }
    match tokio::time::timeout(Duration::from_secs(30), probe())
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
    fn changed_observation_fails() {
        let a = json!({"id":"a"});
        assert!(stable(a.clone(), a.clone()).is_ok());
        assert!(stable(a, json!({"id":"b"})).is_err());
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
