//! Recover a single pending boot from an exclusive disposable lab. Caller holds
//! the lab lock from journal validation through final reconciliation.
use std::time::Duration;
use virtax::{Bytes, Client, Kind, Phase};

#[derive(Clone, Copy)]
struct Candidate<'a> {
    id: &'a str,
    run: Option<&'a str>,
    role: Option<&'a str>,
    boot: Option<&'a str>,
}

fn unique<'a>(rows: &[Candidate<'a>], disk: &str, token: &str) -> Result<&'a str, String> {
    let [row] = rows else {
        return Err("missing or ambiguous machine inventory, boot remains unresolved".into());
    };
    if disk.trim().is_empty()
        || token.trim().is_empty()
        || row.id.trim().is_empty()
        || row.id == disk
        || row.run != Some(token)
        || row.role != Some("parent")
        || row.boot != Some(disk)
    {
        return Err("machine does not corroborate the pending boot".into());
    }
    Ok(row.id)
}

pub async fn discover(client: &Client, disk: &str, token: &str) -> Result<String, String> {
    tokio::time::timeout(Duration::from_secs(60), async {
        tomo_inventory::require_runtime(
            &client
                .version()
                .await
                .map_err(|_| "lost receipt version unavailable")?,
        )?;
        let machines = client
            .machines()
            .list()
            .await
            .map_err(|_| "lost receipt inventory unavailable")?;
        let candidates: Vec<_> = machines
            .iter()
            .map(|m| Candidate {
                id: m.id.as_str(),
                run: m.labels.get("tomo-run").map(String::as_str),
                role: m.labels.get("tomo").map(String::as_str),
                boot: m
                    .shape
                    .blocks()
                    .find(|b| b.is_boot())
                    .map(|b| b.disk.as_str()),
            })
            .collect();
        let id = unique(&candidates, disk, token)?;
        let m = &machines[0];
        if m.name != "tomo-parent"
            || m.shape.kind != Kind::Oci
            || m.shape.cpus != 1
            || m.shape.memory != Bytes::mib(512)
            || m.shape.devices.len() != 1
            || m.from.is_some()
            || m.wanted != Phase::Running
            || m.called_off.is_some()
        {
            return Err("machine shape or lifecycle differs from boot intent".into());
        }
        // A crash immediately after submission can leave the original start
        // in progress. Observe that start only, never issue another one.
        if m.phase != Phase::Running {
            client
                .machine(id)
                .until(Phase::Running)
                .await
                .map_err(|_| "original boot unresolved")?;
        }
        // Re-list all four resource kinds twice, checking the independent
        // writable boot receipt, build, ownership labels and stable running state.
        super::inspect::inspect(client, id, disk, token).await?;
        Ok(id.to_owned())
    })
    .await
    .map_err(|_| "lost receipt discovery deadline exceeded")?
}

#[cfg(test)]
mod tests {
    use super::*;
    const GOOD: Candidate<'static> = Candidate {
        id: "machine",
        run: Some("run"),
        role: Some("parent"),
        boot: Some("disk"),
    };

    #[test]
    fn empty_duplicate_or_additional_resources_block_adoption() {
        assert_eq!(unique(&[GOOD], "disk", "run").unwrap(), "machine");
        assert!(unique(&[], "disk", "run").is_err());
        assert!(unique(&[GOOD, GOOD], "disk", "run").is_err());
        let unrelated = Candidate {
            id: "other",
            run: None,
            ..GOOD
        };
        assert!(unique(&[GOOD, unrelated], "disk", "run").is_err());
    }

    #[test]
    fn every_identity_field_must_match() {
        for bad in [
            Candidate { id: "", ..GOOD },
            Candidate { id: "disk", ..GOOD },
            Candidate { run: None, ..GOOD },
            Candidate {
                run: Some("other"),
                ..GOOD
            },
            Candidate {
                role: Some("a"),
                ..GOOD
            },
            Candidate { boot: None, ..GOOD },
            Candidate {
                boot: Some("other"),
                ..GOOD
            },
        ] {
            assert!(unique(&[bad], "disk", "run").is_err());
        }
        assert!(unique(&[GOOD], "", "run").is_err());
        assert!(unique(&[GOOD], "disk", "").is_err());
    }
}
