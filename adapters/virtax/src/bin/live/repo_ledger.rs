//! Pinned two-module ledger revisions. A source identity covers both files,
//! their lengths and logical paths, the revision and the protected case digest.
use super::Result;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Revision {
    Before,
    Writer,
    Reader,
    After,
}

impl Revision {
    pub(super) fn name(self) -> &'static str {
        match self {
            Self::Before => "before",
            Self::Writer => "writer_only",
            Self::Reader => "reader_only",
            Self::After => "after",
        }
    }

    pub(super) fn grade(self) -> &'static str {
        match self {
            Self::Before => "grade_before",
            Self::Writer => "grade_writer_only",
            Self::Reader => "grade_reader_only",
            Self::After => "grade_after",
        }
    }

    pub(super) fn pin(self) -> &'static str {
        match self {
            Self::Before => "74d8106330ab644c903674fd4ebe98ac82856c20febf4d12449106f2311b58ef",
            Self::Writer => "cd1dc068ed1a9ec34a4c11ceb9c5f339905c7a1d47fdfdc24254a0244aeae248",
            Self::Reader => "09e313555b85fc492e9b42c949748f1e5558c5cf6b487fad7fa5e57afb38e46c",
            Self::After => "fc3e41d24fea441f7c0aa89b94d7277bb47535f5d212f5cdf0f94c35b7794ba1",
        }
    }

    pub(super) fn failures(self) -> Value {
        let mut failures = json!({});
        if matches!(self, Self::Before | Self::Writer) {
            failures["shared_account_name"] = json!({"inserted":[1,1],"balance":400});
            failures["absent_ledger"] = json!({"inserted":[1],"balance":700});
        }
        if matches!(self, Self::Before | Self::Reader) {
            failures["same_request_different_ledgers"] = json!({"inserted":[1,0],"balance":0});
            failures["retry_after_ledger_switch"] = json!({"inserted":[1,0,0],"balance":0});
        }
        failures
    }
}

pub(super) fn checked(raw: &[u8], action: &str) -> Result<Value> {
    let expected = if action == "tamper" {
        json!({"action":action,"source_sha256":format!("{:x}",Sha256::digest(b"unapproved")),
               "passed":null,"failed":null})
    } else {
        let version = match action {
            "prepare" | "baseline" => Revision::Before,
            _ => [
                Revision::Before,
                Revision::Writer,
                Revision::Reader,
                Revision::After,
            ]
            .into_iter()
            .find(|v| action == v.name() || action == v.grade())
            .ok_or("unknown ledger action")?,
        };
        let failed = version.failures();
        let passed = 8 - failed.as_object().ok_or("invalid failed cases")?.len();
        json!({"action":action,"source_sha256":version.pin(),"passed":passed,"failed":failed})
    };
    if raw != format!("{expected}\n").as_bytes() {
        return Err(format!("unexpected ledger result for {action}"));
    }
    Ok(expected)
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    bytes: u64,
    sha256: String,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Files {
    #[serde(rename = "balance.py")]
    balance: Entry,
    #[serde(rename = "journal.py")]
    journal: Entry,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Scan {
    scope: String,
    files: Files,
    bytes_read: u64,
    needs_recovery: bool,
}

fn manifest(files: &Files, version: Revision) -> String {
    let cases = include_bytes!("../../../../../fixtures/multifile-case/cases.json");
    let data = json!({"schema":"tomo.multifile.manifest.v1", "version":version.name(),
                      "cases_sha256":format!("{:x}",Sha256::digest(cases)), "files":files});
    format!("{:x}", Sha256::digest(data.to_string().as_bytes()))
}

pub(super) fn verify(raw: &[u8], version: Revision) -> Result<Value> {
    let scan: Scan = serde_json::from_slice(raw).map_err(|_| "invalid ledger scanner report")?;
    if scan.scope != "repo-pair-v1"
        || scan.needs_recovery
        || !(1024..=16 * 1024 * 1024).contains(&scan.bytes_read)
        || manifest(&scan.files, version) != version.pin()
    {
        return Err("ledger disk does not match pinned manifest".into());
    }
    serde_json::to_value(scan).map_err(|_| "invalid ledger report".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entry(source: &[u8]) -> Entry {
        Entry {
            bytes: source.len() as u64,
            sha256: format!("{:x}", Sha256::digest(source)),
        }
    }

    #[test]
    fn scan_pins_the_complete_revision_and_protected_cases() {
        let versions = [
            Revision::Before,
            Revision::Writer,
            Revision::Reader,
            Revision::After,
        ];
        for version in versions {
            let journal = if matches!(version, Revision::Writer | Revision::After) {
                entry(include_bytes!(
                    "../../../../../fixtures/multifile-case/after/journal.py.txt"
                ))
            } else {
                entry(include_bytes!(
                    "../../../../../fixtures/multifile-case/before/journal.py.txt"
                ))
            };
            let balance = if matches!(version, Revision::Reader | Revision::After) {
                entry(include_bytes!(
                    "../../../../../fixtures/multifile-case/after/balance.py.txt"
                ))
            } else {
                entry(include_bytes!(
                    "../../../../../fixtures/multifile-case/before/balance.py.txt"
                ))
            };
            let mut scan = Scan {
                scope: "repo-pair-v1".into(),
                files: Files { journal, balance },
                bytes_read: 8192,
                needs_recovery: false,
            };
            let check = |s: &Scan, v| verify(&serde_json::to_vec(s).unwrap(), v).is_ok();
            for other in versions {
                assert_eq!(check(&scan, other), version == other);
            }
            scan.files.balance.bytes += 1;
            assert!(!check(&scan, version));
            scan.files.balance.bytes -= 1;
            scan.needs_recovery = true;
            assert!(!check(&scan, version));
            scan.needs_recovery = false;
            let mut extra = serde_json::to_value(&scan).unwrap();
            extra["files"]["extra.py"] = extra["files"]["journal.py"].clone();
            assert!(verify(&serde_json::to_vec(&extra).unwrap(), version).is_err());
        }
    }

    #[test]
    fn equally_scored_partial_repairs_cannot_swap_their_failures() {
        for version in [Revision::Writer, Revision::Reader] {
            for action in [version.name(), version.grade()] {
                let raw = json!({"action":action, "source_sha256":version.pin(),
                                 "passed":6,"failed":Revision::Writer.failures()});
                assert_eq!(
                    checked(format!("{raw}\n").as_bytes(), action).is_ok(),
                    version == Revision::Writer
                );
            }
        }
    }
}
