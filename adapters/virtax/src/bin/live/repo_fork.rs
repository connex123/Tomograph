//! Run the pinned repository regression from one captured Python VM.
use super::{
    Lab, Result, exec,
    repo_ledger::{self, Revision},
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::time::Duration;
use tokio::time::timeout;
use virtax::Exec;

const BOOTSTRAP: &str = include_str!("repo_bootstrap.py");
pub(super) const ORIGINAL: &str =
    "32a37e70a3f5dfbd48f8eefbb717bfc1a553b783d78269f482724e5e651b9a87";
pub(super) const REPAIR: &str = "e62ff530afb595adb727a5eb3b63d406e984de8ac0a9a55b91fdf2711ee1a169";
const MASK: &str = "db8692d0f0dd40671001ea0c071cd459ceae76ba8f10d37ac1d88482bb67d392";
const EDIT: &str = "c84aaaa62efcccbb30818d7de413de1ee0416a638505cf6a9e5e06621061ff1f";
const TAMPER: &str = "bc9effdcc101725cd2b19bbd77cd0a2151ed2aa828286776eaa8c084fec4561c";

fn payload(ledger: bool) -> Vec<u8> {
    macro_rules! bundle {
        ($($path:literal),+) => {
            json!({$($path: include_str!(concat!("../../../../../", $path))),+})
        };
    }
    if ledger {
        return bundle!(
            "scripts/ledger_guest.py",
            "fixtures/multifile-case/cases.json",
            "fixtures/multifile-case/before/journal.py.txt",
            "fixtures/multifile-case/before/balance.py.txt",
            "fixtures/multifile-case/after/journal.py.txt",
            "fixtures/multifile-case/after/balance.py.txt"
        )
        .to_string()
        .into_bytes();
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
        "baseline" | "prepare" | "repoleft" => (
            ORIGINAL,
            json!(6),
            json!({"partial_index":"accepted","orphan_index":"UnboundLocalError"}),
        ),
        "repair" | "reporight" => (REPAIR, json!(8), json!({})),
        "mask" | "repomask" => (MASK, json!(7), json!({"partial_index":"accepted"})),
        "test_edit" => (ORIGINAL, Value::Null, Value::Null),
        "tamper" => (TAMPER, Value::Null, Value::Null),
        _ => return Err("unknown repository action".into()),
    };
    let mut expected =
        json!({"action":action,"source_sha256":hash,"passed":passed,"failed":failed});
    if action == "test_edit" {
        expected["test_sha256"] = json!(EDIT);
    }
    if raw != format!("{expected}\n").as_bytes() {
        return Err(format!("unexpected repository result for {action}"));
    }
    Ok(expected)
}

struct Workload {
    ledger: bool,
    digest: String,
    trials: Vec<Value>,
    handoff: Option<String>,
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
        let mut trial = if self.ledger {
            repo_ledger::checked(&raw, action)?
        } else {
            checked(&raw, action)?
        };
        trial["role"] = json!(role);
        let event = if let Some(digest) = &self.handoff {
            trial
                .as_object_mut()
                .ok_or("invalid grade")?
                .remove("action");
            trial["handoff_sha256"] = json!(digest);
            "repo_grade"
        } else {
            "repo_trial"
        };
        self.trials.push(trial.clone());
        trial["machine"] = json!(machine);
        lab.record("observed", event, trial)
    }
}

#[derive(Clone, Copy, PartialEq)]
pub(super) enum Strategy {
    Cold,
    Serial,
    Pair,
}

impl Strategy {
    fn name(self) -> &'static str {
        match self {
            Self::Cold => "cold-replay",
            Self::Serial => "direct-virtax",
            Self::Pair => "tomograph",
        }
    }
}

pub(super) async fn benchmark(name: &str) -> Result<Value> {
    let strategy = [Strategy::Cold, Strategy::Serial, Strategy::Pair]
        .into_iter()
        .find(|s| s.name() == name)
        .ok_or("unknown E1 strategy")?;
    run(Mode::Benchmark(strategy)).await
}

// Keep the scan, fork and clean grader bound to the same ordered revisions.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Source {
    Original,
    Mask,
    Repair,
    Ledger(Revision),
}

impl Source {
    pub(super) fn pin(self) -> &'static str {
        match self {
            Self::Original => ORIGINAL,
            Self::Mask => MASK,
            Self::Repair => REPAIR,
            Self::Ledger(version) => version.pin(),
        }
    }

    fn trial(self) -> &'static str {
        match self {
            Self::Original => "baseline",
            Self::Mask => "mask",
            Self::Repair => "repair",
            Self::Ledger(version) => version.name(),
        }
    }

    fn grade(self) -> &'static str {
        match self {
            Self::Original => "repoleft",
            Self::Mask => "repomask",
            Self::Repair => "reporight",
            Self::Ledger(version) => version.grade(),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Pair {
    OriginalRepair,
    OriginalMask,
    MaskRepair,
    LedgerPartials,
    LedgerComplete,
}

impl Pair {
    pub(super) fn from_flag(flag: &str, prefix: &str) -> Option<Self> {
        match flag.strip_prefix(prefix)? {
            "repo-fork" => Some(Self::OriginalRepair),
            "mask-fork" => Some(Self::OriginalMask),
            "candidates" => Some(Self::MaskRepair),
            "ledger-partials" => Some(Self::LedgerPartials),
            "ledger-complete" => Some(Self::LedgerComplete),
            _ => None,
        }
    }

    pub(super) fn sources(self) -> [Source; 2] {
        match self {
            Self::OriginalRepair => [Source::Original, Source::Repair],
            Self::OriginalMask => [Source::Original, Source::Mask],
            Self::MaskRepair => [Source::Mask, Source::Repair],
            Self::LedgerPartials => [
                Source::Ledger(Revision::Writer),
                Source::Ledger(Revision::Reader),
            ],
            Self::LedgerComplete => [
                Source::Ledger(Revision::Before),
                Source::Ledger(Revision::After),
            ],
        }
    }
}

pub(super) enum Mode {
    Benchmark(Strategy),
    Baseline,
    Controls,
    Inspect(Vec<u8>, Pair),
    Grade(String, Pair),
}

pub(super) async fn inspect(path: &str, pin: &str, pair: Pair) -> Result<Value> {
    run(Mode::Inspect(super::worker::load(path, pin)?, pair)).await
}

pub(super) fn handoff(raw: &[u8], pair: Pair) -> Result<String> {
    let [left, right] = pair.sources();
    let request: Value = serde_json::from_slice(raw).map_err(|_| "invalid repository handoff")?;
    let hash = request["handoff_sha256"]
        .as_str()
        .ok_or("missing handoff digest")?;
    if hash.len() != 64
        || !hash
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        || raw
            != json!({"handoff_sha256":hash,"left":left.pin(),"right":right.pin()})
                .to_string()
                .as_bytes()
    {
        return Err("wrong inspected repository sources".into());
    }
    Ok(hash.into())
}

pub(super) fn request() -> Result<Vec<u8>> {
    use std::io::Read;
    let mut raw = Vec::new();
    std::io::stdin()
        .lock()
        .take(513)
        .read_to_end(&mut raw)
        .map_err(|_| "repository request unavailable")?;
    Ok(raw)
}

pub(super) async fn grade(pair: Pair) -> Result<Value> {
    run(Mode::Grade(handoff(&request()?, pair)?, pair)).await
}

pub(super) async fn interrupt_ledger() -> Result<Value> {
    if !cfg!(feature = "fault-drills") {
        return Err("ledger interruption requires fault-drills".into());
    }
    let pair = Pair::LedgerComplete;
    drive(Mode::Grade(handoff(&request()?, pair)?, pair), true).await
}

async fn experiment(lab: &mut Lab, mode: Mode) -> Result<Value> {
    let ledger = match &mode {
        Mode::Grade(_, pair) | Mode::Inspect(_, pair) => {
            matches!(pair, Pair::LedgerPartials | Pair::LedgerComplete)
        }
        _ => false,
    };
    let input = payload(ledger);
    if input.len() > 131072 {
        return Err("repository payload too large".into());
    }
    let mut work = Workload {
        ledger,
        digest: format!("{:x}", Sha256::digest(&input)),
        trials: vec![],
        handoff: None,
    };
    if let Mode::Benchmark(strategy) = mode {
        lab.record("observed", "e1_start", json!({"strategy":strategy.name()}))?;
        let (a, b, left, right) = if strategy == Strategy::Cold {
            let a = lab.e1_boot("repoleft").await?;
            work.trial(lab, &a, "repoleft", "prepare", input.clone())
                .await?;
            let b = lab.e1_boot("reporight").await?;
            work.trial(lab, &b, "reporight", "prepare", input).await?;
            (a, b, "repoleft", "reporight")
        } else {
            let parent = lab.e1_boot("repo").await?;
            work.trial(lab, &parent, "repo", "prepare", input).await?;
            lab.capture(&parent).await?;
            // Both Point strategies share ownership checks and durable receipts.
            let (a, b) = if strategy == Strategy::Pair {
                lab.pair().await?
            } else {
                (
                    lab.child("A", true, "").await?,
                    lab.child("B", true, "").await?,
                )
            };
            (a, b, "a", "b")
        };
        work.trial(lab, &a, left, "baseline", vec![]).await?;
        work.trial(lab, &b, right, "repair", vec![]).await?;
        return Ok(
            json!({"schema":"tomo.e1.repo.v1","strategy":strategy.name(),"trials":work.trials}),
        );
    }
    if let Mode::Grade(digest, pair) = mode {
        work.handoff = Some(digest);
        for (role, source) in ["repoleft", "reporight"].into_iter().zip(pair.sources()) {
            let machine = lab.repo_grader(role).await?;
            work.trial(lab, &machine, role, source.grade(), input.clone())
                .await?;
        }
        return Ok(json!({"schema":"tomo.repo-grade.v1","trials":work.trials}));
    }
    let parent = lab.repo_parent().await?;
    work.trial(lab, &parent, "repo", "prepare", input).await?;
    lab.capture(&parent).await?;
    let a = lab.child("A", true, "").await?;
    let b = lab.child("B", true, "").await?;
    let (pair, negative) = match &mode {
        Mode::Controls => (Pair::OriginalMask, "test_edit"),
        Mode::Inspect(_, pair) => (*pair, "tamper"),
        Mode::Baseline => (Pair::OriginalRepair, "tamper"),
        _ => return Err("unexpected repository mode".into()),
    };
    let [left, right] = pair.sources();
    work.trial(lab, &b, "b", right.trial(), vec![]).await?;
    work.trial(lab, &a, "a", left.trial(), vec![]).await?;
    work.trial(lab, &parent, "repo", "baseline", vec![]).await?;
    let d = lab.child("D", true, "").await?;
    work.trial(lab, &d, "d", negative, vec![]).await?;
    let mut result = json!({"schema":"tomo.repo-fork.v1","trials":work.trials});
    if let Mode::Inspect(scanner, pair) = mode {
        result["inspections"] = super::repo_scan::inspect(lab, &a, &b, &scanner, pair).await?;
    }
    Ok(result)
}

pub(super) async fn run(mode: Mode) -> Result<Value> {
    drive(mode, false).await
}

async fn drive(mode: Mode, interrupt: bool) -> Result<Value> {
    if !cfg!(feature = "virtax-021") {
        return Err("repository workload requires Virtax 0.1.21".into());
    }
    let mut lab = timeout(Duration::from_secs(30), Lab::connect())
        .await
        .map_err(|_| "connection deadline")??;
    let outcome = timeout(Duration::from_secs(420), experiment(&mut lab, mode)).await;
    if interrupt && matches!(outcome, Ok(Ok(_))) {
        timeout(Duration::from_secs(240), lab.interrupt_ledger_removal())
            .await
            .map_err(|_| "ledger interruption deadline")??;
        return Err("missed ledger interruption".into());
    }
    timeout(Duration::from_secs(240), lab.cleanup())
        .await
        .map_err(|_| "repository cleanup deadline")??;
    let mut result = outcome.map_err(|_| "repository deadline")??;
    result["inventory_empty"] = json!(true);
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_pinned_sources_admitted() {
        let mut request = json!({"handoff_sha256":"a".repeat(64),"left":ORIGINAL,"right":REPAIR});
        assert!(handoff(request.to_string().as_bytes(), Pair::OriginalRepair).is_ok());
        request["right"] = json!(TAMPER);
        assert!(handoff(request.to_string().as_bytes(), Pair::OriginalRepair).is_err());
    }

    #[test]
    fn candidate_handoff_cannot_swap_approved_sources_or_profiles() {
        let profiles = [
            ("repo-fork", Pair::OriginalRepair, ORIGINAL, REPAIR),
            ("mask-fork", Pair::OriginalMask, ORIGINAL, MASK),
            ("candidates", Pair::MaskRepair, MASK, REPAIR),
            (
                "ledger-partials",
                Pair::LedgerPartials,
                Revision::Writer.pin(),
                Revision::Reader.pin(),
            ),
            (
                "ledger-complete",
                Pair::LedgerComplete,
                Revision::Before.pin(),
                Revision::After.pin(),
            ),
        ];
        for (name, profile, left, right) in profiles {
            for prefix in ["--inspect-", "--grade-"] {
                assert_eq!(
                    Pair::from_flag(&format!("{prefix}{name}"), prefix),
                    Some(profile)
                );
            }
            let raw =
                |a, b| json!({"handoff_sha256":"a".repeat(64),"left":a,"right":b}).to_string();
            assert!(handoff(raw(right, left).as_bytes(), profile).is_err());
            for (_, other, _, _) in profiles {
                assert_eq!(
                    handoff(raw(left, right).as_bytes(), other).is_ok(),
                    profile == other
                );
            }
        }
    }

    #[test]
    fn bounded_payload_matches_original() {
        let ledger = payload(true);
        assert!(ledger.len() <= 131072);
        let files: Value = serde_json::from_slice(&ledger).unwrap();
        assert_eq!(files.as_object().unwrap().len(), 6);
        assert!(files["scripts/ledger_guest.py"].is_string());
        let raw = payload(false);
        assert!(raw.len() <= 131072);
        let files: Value = serde_json::from_slice(&raw).unwrap();
        assert_eq!(files.as_object().unwrap().len(), 8);
        let source = files["fixtures/repo-case/recovery_source.py.txt"]
            .as_str()
            .unwrap();
        assert_eq!(format!("{:x}", Sha256::digest(source.as_bytes())), ORIGINAL);
    }

    #[test]
    fn controls_require_exact_failure_and_no_grade_for_edited_tests() {
        let mut mask = json!({"action":"mask","source_sha256":MASK,"passed":7,"failed":{"partial_index":"accepted"}});
        let mut edit = json!({"action":"test_edit","source_sha256":ORIGINAL,"test_sha256":EDIT,"passed":null,"failed":null});
        for trial in [&mask, &edit] {
            assert!(
                checked(
                    format!("{trial}\n").as_bytes(),
                    trial["action"].as_str().unwrap()
                )
                .is_ok()
            );
        }
        mask["failed"] = json!({"orphan_index":"UnboundLocalError"});
        edit["passed"] = json!(8);
        assert!(checked(format!("{mask}\n").as_bytes(), "mask").is_err());
        assert!(checked(format!("{edit}\n").as_bytes(), "test_edit").is_err());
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
