//! One private durable stream per run. SQLite commits before the JSONL
//! projection. Any gap between them requires review before another mutation.
use super::{
    Result,
    platform::{BUILD, IMAGE},
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fs::{self, File},
    io::{Read, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::Path,
};
use tomo_journal::{Command, Journal, Run};

const ERROR: &str = "native ledger unavailable or inconsistent";
fn failed<T>(_: T) -> String {
    ERROR.into()
}

pub fn token() -> Result<String> {
    let mut raw = [0; 16];
    File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut raw))
        .map_err(failed)?;
    Ok(format!("{:032x}", u128::from_be_bytes(raw)))
}

pub struct Native {
    db: Journal,
    run: Run,
    next: i64,
    pending: BTreeMap<String, (i64, Command)>,
    poisoned: bool,
}

fn key(action: &str, d: &Value) -> Result<String> {
    let name = match action {
        "capture" => "parent",
        "boot" | "restore" | "copy_disk" | "import_image" => "role",
        "stop" | "remove_machine" => "machine",
        "remove_disk" | "remove_point" => "id",
        _ => return Err(ERROR.into()),
    };
    let target = d[name].as_str().filter(|s| !s.is_empty()).ok_or(ERROR)?;
    Ok(format!("{action}/{target}"))
}

impl Native {
    pub fn open(token: &str, log: Option<&str>) -> Result<Self> {
        Self::at(
            Path::new("native.sqlite"),
            token,
            &std::env::var("VIRTAX_API").map_err(failed)?,
            log,
        )
    }

    fn at(path: &Path, token: &str, endpoint: &str, log: Option<&str>) -> Result<Self> {
        if token.len() != 32
            || !token
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
        {
            return Err(ERROR.into());
        }
        if log.is_none() {
            File::options()
                .create_new(true)
                .write(true)
                .mode(0o600)
                .open(path)
                .map_err(failed)?;
        }
        let meta = fs::symlink_metadata(path).map_err(failed)?;
        if !meta.is_file()
            || meta.nlink() != 1
            || meta.mode() & 0o077 != 0
            || (log.is_some() && meta.len() == 0)
        {
            return Err(ERROR.into());
        }
        let mut db = Journal::open(path).map_err(failed)?;
        let policy = Sha256::digest(
            json!(["native-v1", endpoint, BUILD, tomo_inventory::RULES, IMAGE]).to_string(),
        )
        .into();
        let run = db
            .begin_run("tomograph-lab", token, &policy)
            .map_err(failed)?;
        let mut ledger = Self {
            db,
            run,
            next: 1,
            pending: BTreeMap::new(),
            poisoned: false,
        };
        if let Some(raw) = log {
            let events = ledger.db.native_events(&ledger.run).map_err(failed)?;
            if events.is_empty()
                || !raw.ends_with('\n')
                || !events.iter().map(Vec::as_slice).eq(raw
                    .as_bytes()
                    .split_inclusive(|b| *b == b'\n')
                    .map(|s| &s[..s.len() - 1]))
            {
                return Err(ERROR.into());
            }
            // Supported checkpoints are all from the initial writer. A
            // refused inspection may have advanced the current generation.
            let mut outbox = ledger
                .db
                .events_after(&ledger.run, 0)
                .map_err(failed)?
                .into_iter()
                .enumerate();
            let mut expect = |id, kind: &str| -> Result<()> {
                let (index, e) = outbox.next().ok_or(ERROR)?;
                if e.seq != index as i64 + 1
                    || e.generation != 1
                    || e.operation != id
                    || e.kind != kind
                {
                    return Err(ERROR.into());
                }
                Ok(())
            };
            for bytes in events {
                let row: Value = serde_json::from_slice(&bytes).map_err(failed)?;
                let d = &row["details"];
                let action = row["action"].as_str().ok_or(ERROR)?;
                if ledger.next == 1
                    && (action != "inventory"
                        || d["run_token"] != token
                        || !tomo_inventory::matches_inventory(d))
                {
                    return Err(ERROR.into());
                }
                match row["stage"].as_str() {
                    Some("intent") => {
                        let seq = ledger.next;
                        let cmd = ledger
                            .db
                            .lookup(
                                &ledger.run,
                                &format!("native/{seq}/{action}"),
                                &Sha256::digest(&bytes).into(),
                            )
                            .map_err(failed)?;
                        expect(cmd.id, "intent")?;
                        expect(cmd.id, "dispatch")?;
                        if d["operation"] != seq
                            || ledger.pending.insert(key(action, d)?, (seq, cmd)).is_some()
                        {
                            return Err(ERROR.into());
                        }
                    }
                    Some("receipt") => {
                        let (seq, cmd) = ledger.pending.remove(&key(action, d)?).ok_or(ERROR)?;
                        expect(cmd.id, "completed")?;
                        if d["operation"] != seq
                            || cmd.state != "completed"
                            || cmd.reply.as_deref() != Some(bytes.as_slice())
                        {
                            return Err(ERROR.into());
                        }
                    }
                    Some("observed") if action != "final_inventory" => {}
                    _ => return Err(ERROR.into()),
                }
                ledger.next += 1;
            }
            // Only one pending command is recoverable. The caller must also
            // verify the exact action and target against its sealed checkpoint.
            if ledger.pending.len() > 1
                || ledger.pending.iter().any(|(k, (_, c))| {
                    let supported = matches!(k.as_str(), "boot/parent" | "restore/a" | "restore/b")
                        || k.split_once('/').is_some_and(|(action, _)| {
                            matches!(action, "remove_machine" | "remove_disk" | "remove_point")
                        });
                    !supported || c.state != "dispatching"
                })
                || outbox.next().is_some()
            {
                return Err(ERROR.into());
            }
        }
        Ok(ledger)
    }

    pub fn restore_dispatches(&self) -> Result<usize> {
        let events = self.db.events_after(&self.run, 0).map_err(failed)?;
        Ok(events
            .iter()
            .filter(|e| e.kind == "dispatch" && e.request.ends_with("/restore"))
            .count())
    }

    pub fn pending_target(&self, action: &str, target: &str) -> bool {
        !self.poisoned
            && self.pending.len() == 1
            && self.pending.contains_key(&format!("{action}/{target}"))
    }

    pub fn settled(&self) -> bool {
        !self.poisoned && self.pending.is_empty()
    }

    pub fn record(&mut self, file: &mut File, mut row: Value) -> Result<Value> {
        if self.poisoned {
            return Err(ERROR.into());
        }
        self.poisoned = true;
        let action = row["action"].as_str().ok_or(ERROR)?.to_owned();
        let stage = row["stage"].as_str().ok_or(ERROR)?.to_owned();
        let seq = self.next;
        match stage.as_str() {
            "intent" => {
                let k = key(&action, &row["details"])?;
                if !self.pending.is_empty()
                    && !(k == "restore/b"
                        && self.pending.len() == 1
                        && self.pending.contains_key("restore/a"))
                {
                    return Err("native ledger has an unresolved dispatch".into());
                }
                row["details"]["operation"] = json!(seq);
                let digest = Sha256::digest(row.to_string()).into();
                let cmd = self
                    .db
                    .submit(&self.run, &format!("native/{seq}/{action}"), &digest)
                    .map_err(failed)?;
                self.db.dispatch(&self.run, cmd.id, || ()).map_err(failed)?;
                self.pending.insert(k, (seq, cmd));
            }
            "receipt" => {
                let (operation, cmd) = self
                    .pending
                    .remove(&key(&action, &row["details"])?)
                    .ok_or(ERROR)?;
                row["details"]["operation"] = json!(operation);
                self.db
                    .complete(&self.run, cmd.id, row.to_string().as_bytes())
                    .map_err(failed)?;
            }
            "observed" if self.pending.is_empty() => {}
            _ => return Err(ERROR.into()),
        }
        let bytes = serde_json::to_vec(&row).map_err(failed)?;
        self.db
            .append_native(&self.run, seq, &bytes)
            .map_err(failed)?;
        file.write_all(&bytes)
            .and_then(|_| file.write_all(b"\n"))
            .and_then(|_| file.sync_all())
            .map_err(failed)?;
        self.next += 1;
        self.poisoned = false;
        Ok(row)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn with_ledger(test: impl FnOnce(Native, &mut File, &Path, &Path, &str)) {
        let id = token().unwrap();
        let dir = std::env::temp_dir().join(format!("tomograph-{id}"));
        fs::create_dir(&dir).unwrap();
        let db = dir.join("native.sqlite");
        let log = dir.join("lab.jsonl");
        let mut f = File::create_new(&log).unwrap();
        let mut n = Native::at(&db, &id, "endpoint", None).unwrap();
        n.record(&mut f,json!({"stage":"observed","action":"inventory","details":{"build":BUILD,"rules":tomo_inventory::RULES,"empty_reads":2,"run_token":id}})).unwrap();
        test(n, &mut f, &db, &log, &id);
        fs::remove_dir_all(dir).unwrap();
    }
    fn event(stage: &str, action: &str, role: &str) -> Value {
        json!({"stage":stage,"action":action,"details":{"role":role}})
    }
    #[test]
    fn reverse_receipts_and_divergent_projections() {
        with_ledger(|mut n, f, db, log, id| {
            for role in ["a", "b"] {
                n.record(f, event("intent", "restore", role)).unwrap();
            }
            for (role, op) in [("b", 3), ("a", 2)] {
                assert_eq!(
                    n.record(f, event("receipt", "restore", role)).unwrap()["details"]["operation"],
                    op
                );
            }
            assert!(n.settled());
            drop(n);
            let raw = fs::read_to_string(log).unwrap();
            assert!(Native::at(db, id, "other", Some(&raw)).is_err());
            for bad in [
                raw.replace("restore", "boot"),
                raw.trim_end().to_string(),
                format!("{}\n", raw.lines().next().unwrap()),
            ] {
                assert!(Native::at(db, id, "endpoint", Some(&bad)).is_err());
            }
            assert!(
                Native::at(db, id, "endpoint", Some(&raw))
                    .unwrap()
                    .settled()
            );
        })
    }
    #[test]
    fn unresolved_boot_blocks_cleanup_until_reconciliation() {
        with_ledger(|mut n, f, db, log, id| {
            n.record(f, event("intent", "boot", "parent")).unwrap();
            assert!(!n.settled());
            assert!(
                n.record(
                    f,
                    json!({"stage":"intent","action":"remove_disk","details":{"id":"d"}})
                )
                .is_err()
            );
            drop(n);
            let raw = fs::read_to_string(log).unwrap();
            let mut resumed = Native::at(db, id, "endpoint", Some(&raw)).unwrap();
            assert!(!resumed.settled());
            resumed
                .record(f, event("receipt", "boot", "parent"))
                .unwrap();
            assert!(resumed.settled());
        })
    }
    #[test]
    fn missing_deletion_receipts_complete_the_original_command() {
        for (action, field) in [
            ("remove_machine", "machine"),
            ("remove_disk", "id"),
            ("remove_point", "id"),
        ] {
            with_ledger(|mut n, f, db, log, id| {
                let intent = json!({"stage":"intent","action":action,"details":{(field):"target"}});
                n.record(f, intent.clone()).unwrap();
                drop(n);
                let raw = fs::read_to_string(log).unwrap();
                let mut resumed = Native::at(db, id, "endpoint", Some(&raw)).unwrap();
                assert!(resumed.pending_target(action, "target"));
                assert!(!resumed.pending_target(action, "other"));
                assert!(!resumed.pending_target("restore", "a"));
                assert!(resumed.record(f, intent).is_err());
                drop(resumed);
                let mut resumed = Native::at(db, id, "endpoint", Some(&raw)).unwrap();
                let receipt = json!({"stage":"receipt","action":action,"details":{(field):"target","recovered":true,"absent_reads":2}});
                let bound = resumed.record(f, receipt.clone()).unwrap();
                assert_eq!(bound["details"]["operation"], 2);
                assert!(resumed.settled());
                assert!(resumed.record(f, receipt).is_err());
                let history = resumed.db.events_after(&resumed.run, 0).unwrap();
                assert_eq!(
                    history.iter().map(|e| e.kind.as_str()).collect::<Vec<_>>(),
                    ["intent", "dispatch", "completed"]
                );
                assert_eq!(history[0].operation, history[2].operation);
                assert_eq!(history[2].generation, 3);
            });
        }
    }

    #[test]
    fn failed_projection_is_terminal() {
        with_ledger(|mut n, f, db, log, id| {
            let mut ro = File::open(log).unwrap();
            assert!(n.record(&mut ro, event("intent", "restore", "a")).is_err());
            assert!(n.record(f, event("intent", "restore", "b")).is_err());
            drop(n);
            assert!(
                Native::at(db, id, "endpoint", Some(&fs::read_to_string(log).unwrap())).is_err()
            );
        })
    }
}
