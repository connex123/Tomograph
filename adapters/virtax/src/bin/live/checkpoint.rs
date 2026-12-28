//! The only managed writer in this fixture is the serial batch worker.
//! Identifiers bind public evidence to a run. They are not credentials.
use super::{Lab, Result, worker};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;

fn hash(input: String) -> String {
    format!("{:x}", Sha256::digest(input.as_bytes()))
}
fn alias(marker: &str, id: &str) -> String {
    hash(format!("{marker}/{id}"))
}

// A random run token salts the challenge commitment. Reject a different
// challenge before acquiring a writer fence or contacting the provider.
pub(super) fn recovery_marker(token: &str, secret: &[u8; 32]) -> String {
    let digest = Sha256::new()
        .chain_update(b"tomo-held-recovery-v1/")
        .chain_update(token.as_bytes())
        .chain_update(secret)
        .finalize();
    format!("{digest:x}")[..32].to_owned()
}

pub(super) fn barrier_id(marker: &str, n: u32, parent: &str, boot: &str, pin: &str) -> String {
    hash(format!(
        "tomo-held-v1/{marker}/{n}/{}/{}/1/10/{pin}",
        alias(marker, parent),
        alias(marker, boot)
    ))
}

pub(super) struct Checkpoint {
    marker: String,
    barrier: String,
    point: String,
    frozen: String,
    sessions: BTreeMap<String, String>,
}

impl Checkpoint {
    pub async fn capture(
        lab: &mut Lab,
        parent: &str,
        n: u32,
        marker: &str,
        pin: &str,
        disconnect: bool,
    ) -> Result<Self> {
        let boot = lab.checkpoint_source(parent)?.to_owned();
        let barrier = barrier_id(marker, n, parent, &boot, pin);
        let ack = worker::call(lab, parent, &["seal", &barrier], vec![]).await?;
        let sum = u64::from(n) * (u64::from(n) + 1) / 2;
        if ack
            != json!({"status":"held","barrier":barrier,"n":n,"marker":marker,"sum":sum,"flushed":true})
        {
            return Err("checkpoint acknowledgment mismatch".into());
        }
        lab.record("observed","checkpoint_held",json!({"machine":parent,"boot":boot,"generation":1,"capture":10,"barrier":barrier,"worker":pin,"ack":ack}))?;
        let (point, frozen) = lab.capture_held(parent, &barrier, disconnect).await?;
        Self::release(lab, parent, marker, barrier, point, frozen).await
    }

    pub(super) async fn release(
        lab: &mut Lab,
        parent: &str,
        marker: &str,
        barrier: String,
        point: String,
        frozen: String,
    ) -> Result<Self> {
        let mut checkpoint = Self {
            marker: marker.into(),
            barrier,
            point,
            frozen,
            sessions: BTreeMap::new(),
        };
        checkpoint.bind(lab, parent, "parent").await?;
        Ok(checkpoint)
    }

    async fn bind(&mut self, lab: &mut Lab, machine: &str, role: &str) -> Result<()> {
        if self.sessions.contains_key(machine)
            || ["parent", "a", "b", "d"].get(self.sessions.len()) != Some(&role)
        {
            return Err("unexpected checkpoint participant".into());
        }
        let id = |s: &str| alias(&self.marker, s);
        let session = hash(format!(
            "tomo-bound-v1/{}/{}/{}/{role}/{}",
            self.barrier,
            id(&self.point),
            id(&self.frozen),
            id(machine)
        ));
        let ack = worker::call(lab, machine, &["bind", &self.barrier, &session], vec![]).await?;
        if ack != json!({"status":"bound","barrier":self.barrier,"session":session}) {
            return Err("worker did not bind to checkpoint".into());
        }
        lab.record(
            "observed",
            "checkpoint_bound",
            json!({"machine":machine,"role":role,"point":self.point,
            "frozen_boot":self.frozen,"barrier":self.barrier,"session":session}),
        )?;
        self.sessions.insert(machine.into(), session);
        Ok(())
    }
}

pub(super) async fn restore(
    lab: &mut Lab,
    checkpoint: &mut Option<Checkpoint>,
    role: &str,
) -> Result<String> {
    let id = lab.child(role, true, "").await?;
    if let Some(cp) = checkpoint {
        cp.bind(lab, &id, &role.to_ascii_lowercase()).await?;
    }
    Ok(id)
}

pub(super) async fn call(
    lab: &Lab,
    checkpoint: Option<&Checkpoint>,
    machine: &str,
    args: &[&str],
) -> Result<Value> {
    if let Some(cp) = checkpoint {
        let session = cp.sessions.get(machine).ok_or("unbound worker")?;
        let mut request = vec!["session", session.as_str()];
        request.extend_from_slice(args);
        worker::call(lab, machine, &request, vec![]).await
    } else {
        worker::call(lab, machine, args, vec![]).await
    }
}
