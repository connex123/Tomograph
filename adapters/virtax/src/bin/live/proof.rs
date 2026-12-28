//! Two fresh questions for a single prepared Rust process and its forks.
use super::{
    Lab, Result,
    checkpoint::{self, Checkpoint},
    worker,
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{fs::File, io::Read, time::Duration};
use tokio::time::timeout;

pub(super) fn random() -> Result<[u8; 32]> {
    let mut value = [0; 32];
    File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut value))
        .map_err(|_| "missing randomness")?;
    Ok(value)
}

pub(super) fn hex(bytes: &[u8]) -> String {
    use std::fmt::Write;
    let mut s = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        write!(s, "{byte:02x}").unwrap();
    }
    s
}

pub(super) fn answer(secret: &[u8; 32], nonce: &[u8; 32], total: u64) -> String {
    let mut h = Sha256::new();
    h.update(b"tomograph/worker/v1");
    h.update(secret);
    h.update(nonce);
    h.update(total.to_be_bytes());
    hex(&h.finalize())
}

async fn query(lab: &mut Lab, cp: Option<&Checkpoint>, id: &str, nonce: &str) -> Result<()> {
    let response = checkpoint::call(lab, cp, id, &["query", nonce]).await?;
    lab.record(
        "observed",
        "query",
        json!({"machine":id,"nonce":nonce,"response":response}),
    )
}

#[derive(PartialEq)]
pub(super) enum Mode {
    Control,
    Checkpoint,
    Disconnect,
    Reset,
    Branch,
    HeldBranch {
        marker_key: [u8; 32],
        disconnect: bool,
    },
}

pub(super) async fn exercise(
    lab: &mut Lab,
    n: u32,
    bytes: Vec<u8>,
    mode: Mode,
    secret: [u8; 32],
) -> Result<(Value, [String; 2])> {
    let parent = lab.parent(worker::START).await?;
    let pin = matches!(
        mode,
        Mode::Checkpoint | Mode::Disconnect | Mode::HeldBranch { .. }
    )
    .then(|| hex(&Sha256::digest(&bytes)));
    worker::install(lab, &parent, bytes).await?;
    if matches!(mode, Mode::Branch | Mode::HeldBranch { .. }) {
        super::file_probe::write(lab, &parent, "left", false).await?;
    }
    let (marker, disconnect) = match &mode {
        Mode::Disconnect => (checkpoint::recovery_marker(&lab.token, &secret), true),
        Mode::HeldBranch {
            marker_key,
            disconnect,
        } => (
            checkpoint::recovery_marker(&lab.token, marker_key),
            *disconnect,
        ),
        _ => (hex(&random()?[..16]), false),
    };
    worker::call(
        lab,
        &parent,
        &["prepare", &n.to_string(), &marker],
        secret.to_vec(),
    )
    .await?;
    lab.record(
        "observed",
        "prepared",
        json!({"machine":parent,"n":n,"marker":marker}),
    )?;
    let checkpoint = if let Some(pin) = pin {
        Some(Checkpoint::capture(lab, &parent, n, &marker, &pin, disconnect).await?)
    } else {
        lab.capture(&parent).await?;
        None
    };
    finish(lab, n, parent, marker, checkpoint, mode, secret).await
}

pub(super) async fn finish(
    lab: &mut Lab,
    n: u32,
    parent: String,
    marker: String,
    mut checkpoint: Option<Checkpoint>,
    mode: Mode,
    secret: [u8; 32],
) -> Result<(Value, [String; 2])> {
    let first = random()?;
    let a = checkpoint::restore(lab, &mut checkpoint, "A").await?;
    let b = checkpoint::restore(lab, &mut checkpoint, "B").await?;
    let c = lab.child("cold", false, worker::START).await?;
    for id in [&parent, &a, &b, &c] {
        query(
            lab,
            if id == &c { None } else { checkpoint.as_ref() },
            id,
            &hex(&first),
        )
        .await?;
    }
    checkpoint::call(lab, checkpoint.as_ref(), &a, &["increment"]).await?;
    checkpoint::call(
        lab,
        checkpoint.as_ref(),
        &a,
        &["mark", &format!("{marker}-A")],
    )
    .await?;
    lab.record("observed", "write_a", json!({"machine":a}))?;
    query(lab, checkpoint.as_ref(), &b, &hex(&first)).await?;
    checkpoint::call(
        lab,
        checkpoint.as_ref(),
        &b,
        &["mark", &format!("{marker}-B")],
    )
    .await?;
    lab.record("observed", "write_b", json!({"machine":b}))?;
    let d = checkpoint::restore(lab, &mut checkpoint, "D").await?;
    let sum = u64::from(n) * (u64::from(n) + 1) / 2;
    if mode == Mode::Reset {
        let probe = random()?;
        let before = worker::call(lab, &a, &["query", &hex(&probe)], vec![]).await?;
        if before
            != json!({"n":n,"status":"ready","marker":format!("{marker}-A"),
                           "sum":sum+1,"digest":answer(&secret,&probe,sum+1)})
        {
            return Err("reset precondition failed".into());
        }
        worker::call(lab, &a, &["reset"], vec![]).await?;
        lab.record(
            "observed",
            "reset_a",
            json!({"machine":a,"prior_state_checked":true,"probe":hex(&probe),"before":before}),
        )?;
    }
    let second = random()?;
    for id in [&parent, &a, &b, &d] {
        query(lab, checkpoint.as_ref(), id, &hex(&second)).await?;
    }
    // The cold worker is still running. Check durable input and lack of
    // volatile state again after both writes, without changing v1 exports.
    let cold = worker::call(lab, &c, &["query", &hex(&second)], vec![]).await?;
    lab.record(
        "observed",
        "cold_final",
        json!({"machine":c,"nonce":hex(&second),"response":cold}),
    )?;
    if cold != json!({"n":n,"status":"empty","marker":marker,"sum":null,"digest":null}) {
        return Err("cold control changed after writes".into());
    }
    Ok((
        json!({"schema":"tomograph/continuity/v1","source":"recorded","n":n,
        "marker":marker,"nonces":[hex(&first),hex(&second)],"expired_waits":0,
        "expected":[answer(&secret,&first,sum),answer(&secret,&second,sum),answer(&secret,&second,sum+1)]}),
        [a, b],
    ))
}

// The live continuity transcript ends at cold_final. Subsequent Point
// captures belong to the file inspection. Only use the actual closing
// inventory from the shared run, and preserve every observation index.
pub(super) fn verify_branch(out: Value, trace: &[Value]) -> Result<()> {
    let end = trace
        .iter()
        .position(|e| e["action"] == "branch_plan")
        .ok_or("missing branch plan")?;
    if end == 0 || trace[end - 1]["action"] != "cold_final" {
        return Err("missing cold control".into());
    }
    let mut prefix = trace[..end].to_vec();
    prefix.push(trace.last().ok_or("missing final inventory")?.clone());
    export(out, &prefix, false).map(|_| ())
}

// Use one-based positions in the synced journal. An ID reused across
// resource kinds gets the same alias so the verifier detects collisions.
fn export(mut out: Value, trace: &[Value], reset: bool) -> Result<Value> {
    let one = |stage: &str, action: &str, role: Option<&str>| -> Result<(usize, &Value)> {
        let mut found = trace.iter().enumerate().filter(|(_, e)| {
            e["stage"] == stage
                && e["action"] == action
                && role.is_none_or(|r| e["details"]["role"] == r)
        });
        let (i, e) = found.next().ok_or("missing proof event")?;
        if found.next().is_some() {
            return Err("duplicate proof event".into());
        }
        Ok((i + 1, &e["details"]))
    };
    let salt = out["marker"].as_str().ok_or("missing marker")?.to_owned();
    let alias = |id: &Value| -> Result<String> {
        let id = id
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or("missing identity")?;
        Ok(hex(&Sha256::digest(format!("{salt}/{id}"))))
    };
    let (seq, point) = one("observed", "point_ready", None)?;
    out["point_ready"] = json!(seq);
    out["point"] = json!(alias(&point["point"])?);
    out["frozen_boot"] = json!(alias(&point["frozen_boot"])?);
    let mut machines = vec![];
    for (role, label) in [
        ("parent", "parent"),
        ("a", "A"),
        ("b", "B"),
        ("cold", "C"),
        ("d", "D"),
    ] {
        let restore = matches!(role, "a" | "b" | "d");
        let action = if restore { "restore" } else { "boot" };
        let (_, intent) = one("intent", action, Some(role))?;
        let (created, m) = one("receipt", action, Some(role))?;
        let (ready, r) = one("observed", "running", Some(role))?;
        if r["machine"] != m["machine"]
            || r["disk"] != m["disk"]
            || intent["disk"] != m["disk"]
            || r["nics"] != 0
        {
            return Err("inconsistent launch receipts".into());
        }
        let source = if role == "parent" {
            None
        } else {
            Some(alias(&one("intent", "copy_disk", Some(role))?.1["source"])?)
        };
        let from = if restore {
            Some(alias(&intent["point"])?)
        } else {
            None
        };
        machines.push(json!({"role":label,"created":created,"ready":ready,
            "id":alias(&m["machine"])?,"boot":alias(&m["disk"])?,"copied_from":source,"point":from}));
    }
    for (key, index) in [("write_a", 1), ("write_b", 2)] {
        let (i, details) = one("observed", key, None)?;
        if machines[index]["id"] != alias(&details["machine"])? {
            return Err("write target mismatch".into());
        }
        out[key] = json!(i);
    }
    let mut observations = vec![];
    for (i, e) in trace.iter().enumerate() {
        if e["action"] == "query" && e["stage"] == "observed" {
            let d = &e["details"];
            observations.push(json!({"seq":i+1,"machine":alias(&d["machine"])?,
                "nonce":d["nonce"],"response":d["response"]}));
        }
    }
    let (start, before) = one("observed", "inventory", None)?;
    let (end, after) = one("observed", "final_inventory", None)?;
    if start != 1 || end != trace.len() || before != after || before["empty_reads"] != 2 {
        return Err("inventory mismatch".into());
    }
    out["inventory"] = json!({"source":"external","before":[],"after":[],"cleanup_complete":true});
    out["machines"] = json!(machines);
    out["observations"] = json!(observations);
    let raw = out.to_string();
    if reset {
        tomo_verify::check_reset(&raw)?;
        if tomo_verify::check(&raw).is_ok() {
            return Err("reset escaped detection".into());
        }
    } else {
        tomo_verify::check(&raw)?;
    }
    Ok(out)
}

// Reviewers can independently compute all three answers. Require one exact
// binary frame and EOF before any provider access. Never log the payload.
pub(super) fn challenge(mut input: impl Read) -> Result<[u8; 32]> {
    let mut value = [0; 32];
    let invalid = "expected a 32-byte review challenge";
    input.read_exact(&mut value).map_err(|_| invalid)?;
    if input.read(&mut [0]).map_err(|_| invalid)? != 0 {
        return Err(invalid.into());
    }
    Ok(value)
}

pub async fn run(n: u32, path: &str, digest: &str, flag: &str) -> Result<Value> {
    let reset = flag.ends_with("-reset-control");
    let resume = flag == "--resume-checkpoint";
    let mode = match flag {
        "--disconnect-checkpoint" if !cfg!(feature = "fault-drills") => {
            return Err("capture interruption requires fault-drills".into());
        }
        "--disconnect-checkpoint" => Mode::Disconnect,
        "--review-checkpoint" | "--resume-checkpoint" => Mode::Checkpoint,
        _ if reset => Mode::Reset,
        _ => Mode::Control,
    };
    if matches!(mode, Mode::Checkpoint | Mode::Disconnect) && !cfg!(feature = "virtax-021") {
        return Err("requires Virtax 0.1.21 checkpoint review".into());
    }
    let secret = if flag.starts_with("--live-") {
        random()?
    } else {
        challenge(std::io::stdin().lock())?
    };
    let bytes = worker::load(path, digest)?;
    let mut lab;
    let result = if resume {
        let pin = hex(&Sha256::digest(&bytes));
        let (recovered, parent, marker, cp) = timeout(
            Duration::from_secs(120),
            Lab::resume_checkpoint(n, &pin, &secret, &secret),
        )
        .await
        .map_err(|_| "checkpoint reconciliation deadline")??;
        lab = recovered;
        timeout(
            Duration::from_secs(420),
            finish(&mut lab, n, parent, marker, Some(cp), mode, secret),
        )
        .await
    } else {
        lab = timeout(Duration::from_secs(30), Lab::connect())
            .await
            .map_err(|_| "connection deadline")??;
        timeout(
            Duration::from_secs(420),
            exercise(&mut lab, n, bytes, mode, secret),
        )
        .await
    };
    timeout(Duration::from_secs(240), lab.cleanup())
        .await
        .map_err(|_| "cleanup deadline, reconcile private journal")??;
    let (out, _) = result.map_err(|_| "proof deadline")??;
    export(out, &lab.trace, reset)
}

#[test]
fn oracle_matches_independent_big_endian_vector() {
    assert_eq!(
        answer(&[1; 32], &[2; 32], 50_005_001),
        "4938d6702778aae5b2b461fce93e5685554ff326a0ab58aaf9a757f170e0e1e1"
    );
}
