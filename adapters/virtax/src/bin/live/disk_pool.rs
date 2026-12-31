//! Two dedicated source disks are present for the whole offline review.
//! The regular journal records the logical pinned image. pool.jsonl binds
//! each materialized copy to the exact disk used to obtain it.
use super::{
    Result,
    platform::{GRADE_IMAGE, IMAGE, TEMPLATE},
};
use serde::Deserialize;
use serde_json::json;
use std::{
    fs::{File, OpenOptions},
    io::{self, Read, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
};
use virtax::{Client, Disk, DiskState, Machine};

pub fn allowed(args: &[String]) -> bool {
    matches!(
        args.first().map(String::as_str),
        Some(
            "--disconnect-held-branch-grade"
                | "--disconnect-held-branch-tamper"
                | "--resume-held-branch-grade"
                | "--resume-held-branch-tamper"
                | "--prepared-template-grade"
        )
    )
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Pool {
    busybox: String,
    python: String,
}

impl Pool {
    fn parse(raw: &str) -> Result<Self> {
        let ids: Self = serde_json::from_str(raw).map_err(|_| "invalid disk pool")?;
        if ids.busybox == ids.python
            || [&ids.busybox, &ids.python].iter().any(|id| {
                !id.strip_prefix("dsk_").is_some_and(|s| {
                    (1..=124).contains(&s.len())
                        && s.bytes()
                            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit())
                })
            })
        {
            return Err("invalid disk pool identities".into());
        }
        Ok(ids)
    }

    fn load() -> Result<Self> {
        Self::parse(&std::env::var("TOMO_POOL").map_err(|_| "disk pool required")?)
    }

    fn contains(&self, id: &str) -> bool {
        id == self.busybox || id == self.python
    }

    fn source(&self, role: &str) -> Result<&str> {
        match role {
            "parent" | "inspector" | "inspector2" => Ok(&self.busybox),
            TEMPLATE => Ok(&self.python),
            _ => Err("unsupported pool role".into()),
        }
    }

    fn separate(&self, mut disks: Vec<Disk>, machines: &[Machine]) -> Result<Vec<Disk>> {
        if machines
            .iter()
            .any(|m| m.shape.blocks().any(|b| self.contains(b.disk.as_str())))
        {
            return Err("pool source attached".into());
        }
        for (role, id, pin) in [
            ("busybox", &self.busybox, IMAGE),
            ("python", &self.python, GRADE_IMAGE),
        ] {
            let index = disks
                .iter()
                .position(|d| d.id.as_str() == id)
                .ok_or("missing pool disk")?;
            let d = disks.swap_remove(index);
            if d.name != format!("tomo-pool-{role}")
                || d.labels.len() != 1
                || d.labels.get("tomo-pool").map(String::as_str) != Some(role)
                || d.frozen
                || d.doubtful.is_some()
                || d.size.whole() == 0
                || !matches!(d.state, DiskState::Ready)
                || d.says.as_ref().is_some_and(|s| s.image != pin)
            {
                return Err("pool ownership or state changed".into());
            }
        }
        if disks.iter().any(|d| self.contains(d.id.as_str())) {
            return Err("duplicate pool identity".into());
        }
        Ok(disks)
    }
}

pub fn workload(disks: Vec<Disk>, machines: &[Machine]) -> Result<Vec<Disk>> {
    Pool::load()?.separate(disks, machines)
}

pub async fn source(client: &Client, role: &str) -> Result<String> {
    let ids = Pool::load()?;
    let source = ids.source(role)?;
    let machines = super::platform::sdk("pool machines", client.machines().list()).await?;
    let disks = super::platform::sdk("pool disks", client.disks().list()).await?;
    ids.separate(disks, &machines)?;
    Ok(source.to_owned())
}

pub fn check_workload_disk(id: &str) -> Result<()> {
    if Pool::load()?.contains(id) {
        return Err("pool disk cannot belong to workload".into());
    }
    Ok(())
}

fn row(role: &str, source: &str, disk: &str) -> String {
    format!("{}\n", json!({"role":role,"source":source,"disk":disk}))
}

fn private_file(first: bool) -> io::Result<File> {
    let f = OpenOptions::new()
        .read(true)
        .append(true)
        .create_new(first)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .mode(0o600)
        .open("pool.jsonl")?;
    let m = f.metadata()?;
    if !m.is_file()
        || m.nlink() != 1
        || m.mode() & 0o077 != 0
        || m.uid() != File::open(".")?.metadata()?.uid()
        || m.len() > 2048
    {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(f)
}

pub fn verify_parent(boot: &str) -> Result<()> {
    let pool = Pool::load()?;
    let mut prior = String::new();
    private_file(false)
        .and_then(|mut f| f.read_to_string(&mut prior))
        .map_err(|_| "missing pool receipt")?;
    if prior != row("parent", &pool.busybox, boot) || pool.contains(boot) {
        return Err("held pool receipt mismatch".into());
    }
    Ok(())
}

pub fn record(role: &str, source: &str, disk: &str) -> Result<()> {
    let first = matches!(role, "parent" | TEMPLATE);
    private_file(first)
        .and_then(|mut f| {
            f.write_all(row(role, source, disk).as_bytes())?;
            f.sync_all()?;
            File::open(".")?.sync_all()
        })
        .map_err(|_| "cannot persist disk pool receipt".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn distinct_sources_and_exact_schema() {
        let ids = Pool::parse(r#"{"busybox":"dsk_1","python":"dsk_2"}"#).unwrap();
        for role in ["parent", "inspector", "inspector2"] {
            assert_eq!(ids.source(role).unwrap(), "dsk_1");
        }
        assert_eq!(ids.source(TEMPLATE).unwrap(), "dsk_2");
        assert!(ids.source("a").is_err());
        assert!(ids.separate(vec![], &[]).is_err());
        for bad in [
            r#"{"busybox":"dsk_1","python":"dsk_1"}"#,
            r#"{"busybox":"dsk_1","python":"dsk_2","extra":"dsk_3"}"#,
            r#"{"busybox":"dsk_1","busybox":"dsk_3","python":"dsk_2"}"#,
            r#"{"busybox":"dsk_","python":"dsk_2"}"#,
            r#"{"busybox":"mch_1","python":"dsk_2"}"#,
            r#"{"busybox":"dsk_1"}"#,
        ] {
            assert!(Pool::parse(bad).is_err());
        }
    }
}
