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
    needs_recovered_receipt: bool,
    #[cfg(feature = "fault-drills")]
    pub(super) interrupt_projection: Option<bool>,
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

// Only recover a complete failed write of the last child observation.
// Round-trip through the actual writer format to reject duplicate fields,
// embedded line breaks, noncanonical numbers and trailing bytes.
fn missing_line(events: &[Vec<u8>], prefix_len: usize) -> Result<String> {
    if events.len() != 16 || prefix_len > 32768 {
        return Err(ERROR.into());
    }
    let bytes = &events[15];
    if bytes.len() > 16384 || prefix_len + bytes.len() + 1 > 32768 {
        return Err(ERROR.into());
    }
    let row: Value = serde_json::from_slice(bytes).map_err(failed)?;
    let d = &row["details"];
    let exact = json!({
        "elapsed_us":row["elapsed_us"].as_u64().ok_or(ERROR)?,
        "stage":"observed", "action":"running",
        "details":{"role":"a","machine":identity(d,"machine")?,"disk":identity(d,"disk")?,"nics":0}
    })
    .to_string();
    if exact.as_bytes() != bytes {
        return Err(ERROR.into());
    }
    Ok(format!("{exact}\n"))
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Mode {
    Initial,
    Repair,
    Resolved,
    TemplateCleanup(usize),
    SeededCleanup,
    LedgerCleanup,
    LedgerSecond,
    InspectorRemoved,
    CapturePending,
    InspectorStopPending,
    InspectorRemovalPending,
    DiskRemovalPending,
}

fn identity<'a>(d: &'a Value, key: &str) -> Result<&'a str> {
    d[key]
        .as_str()
        .filter(|v| {
            (1..=128).contains(&v.len())
                && v.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
        })
        .ok_or_else(|| ERROR.into())
}

// The caller checks the complete fork lineage. Only a reconciled restore,
// its running observation, or a fully removed child can end generation two.
fn resolved_tail(events: &[Vec<u8>]) -> Result<()> {
    if !matches!(events.len(), 15 | 16 | 20) {
        return Err(ERROR.into());
    }
    let receipt: Value = serde_json::from_slice(&events[14]).map_err(failed)?;
    let machine = identity(&receipt["details"], "machine")?;
    let disk = identity(&receipt["details"], "disk")?;
    if machine == disk {
        return Err(ERROR.into());
    }
    let mut previous = 0;
    for (index, bytes) in events.iter().enumerate().skip(14) {
        let row: Value = serde_json::from_slice(bytes).map_err(failed)?;
        let elapsed = row["elapsed_us"].as_u64().ok_or(ERROR)?;
        let (stage, action, details) = match index + 1 {
            15 => (
                "receipt",
                "restore",
                json!({"role":"a","machine":machine,"disk":disk,"operation":14,"recovered":true}),
            ),
            16 => (
                "observed",
                "running",
                json!({"role":"a","machine":machine,"disk":disk,"nics":0}),
            ),
            17 => ("intent", "stop", json!({"machine":machine,"operation":17})),
            18 => ("receipt", "stop", json!({"machine":machine,"operation":17})),
            19 => (
                "intent",
                "remove_machine",
                json!({"machine":machine,"operation":19}),
            ),
            20 => (
                "receipt",
                "remove_machine",
                json!({"machine":machine,"operation":19}),
            ),
            _ => return Err(ERROR.into()),
        };
        let exact = json!({"stage":stage,"action":action,"details":details,"elapsed_us":elapsed});
        if elapsed < previous || elapsed >= (1 << 53) || exact.to_string().as_bytes() != bytes {
            return Err(ERROR.into());
        }
        previous = elapsed;
    }
    Ok(())
}

// The grading parser checks both seeded trials. Bind the only permissible
// cleanup dispatch to the same right-hand VM in the SQLite transcript.
fn seeded_tail(events: &[Vec<u8>]) -> Result<()> {
    if events.len() != 18 {
        return Err(ERROR.into());
    }
    let running: Value = serde_json::from_slice(&events[13]).map_err(failed)?;
    let machine = identity(&running["details"], "machine")?;
    if running["stage"] != "observed"
        || running["action"] != "running"
        || running["details"]["role"] != "graderight"
    {
        return Err(ERROR.into());
    }
    super::grade_recovery::seeded_removal_tail(machine, events[15..].iter().map(Vec::as_slice))
}

// The repository parser checks the complete original pair. Independently
// bind the second writer's four SQLite events to the original boot IDs.
fn ledger_second_tail(events: &[Vec<u8>]) -> Result<()> {
    if events.len() != 22 {
        return Err(ERROR.into());
    }
    let boot = |i: usize, role: &str| -> Result<String> {
        let row: Value = serde_json::from_slice(&events[i]).map_err(failed)?;
        let details = &row["details"];
        if row["stage"] != "receipt" || row["action"] != "boot" || details["role"] != role {
            return Err(ERROR.into());
        }
        Ok(details["machine"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or(ERROR)?
            .to_owned())
    };
    let left = boot(5, "repoleft")?;
    let right = boot(12, "reporight")?;
    if left == right {
        return Err(ERROR.into());
    }
    let mut previous = 0;
    for (bytes, (stage, action, details)) in events[18..].iter().zip([
        (
            "receipt",
            "remove_machine",
            json!({"machine":right,"operation":18,"absent_reads":2,"recovered":true}),
        ),
        ("intent", "stop", json!({"machine":left,"operation":20})),
        ("receipt", "stop", json!({"machine":left,"operation":20})),
        (
            "intent",
            "remove_machine",
            json!({"machine":left,"operation":22}),
        ),
    ]) {
        let row: Value = serde_json::from_slice(bytes).map_err(failed)?;
        let elapsed = row["elapsed_us"].as_u64().ok_or(ERROR)?;
        let exact = json!({"stage":stage,"action":action,"details":details,"elapsed_us":elapsed});
        if elapsed < previous || elapsed >= (1 << 53) || exact.to_string().as_bytes() != bytes {
            return Err(ERROR.into());
        }
        previous = elapsed;
    }
    Ok(())
}

// Recover writer boundaries from the private outbox. Replay below checks
// the exact sequence, operation IDs and kinds against the native events.
fn retirement_writer(
    history: &[tomo_journal::Event],
    op: usize,
    action: &str,
    kind: &str,
) -> Result<i64> {
    let request = format!("native/{op}/{action}");
    history
        .iter()
        .find(|e| e.request == request && e.kind == kind)
        .map(|e| e.generation)
        .ok_or_else(|| ERROR.into())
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

    /// The caller checks the complete held-worker proof and independently
    /// identifies one matching Point before acknowledging this dispatch.
    pub(super) fn open_pending_capture(token: &str, log: &str) -> Result<Self> {
        Self::load(
            Path::new("native.sqlite"),
            token,
            &std::env::var("VIRTAX_API").map_err(failed)?,
            Some(log),
            Mode::CapturePending,
        )
        .map(|(native, _)| native)
    }

    /// The inspector VM is gone but its three disk receipts are still live.
    pub(super) fn open_retirement(token: &str, log: &str) -> Result<Self> {
        Self::load(
            Path::new("native.sqlite"),
            token,
            &std::env::var("VIRTAX_API").map_err(failed)?,
            Some(log),
            Mode::InspectorRemoved,
        )
        .map(|(native, _)| native)
    }

    /// The caller must confirm the stopped VM and its original attachments
    /// twice before acknowledging this dispatch.
    pub(super) fn open_pending_stop(token: &str, log: &str) -> Result<Self> {
        Self::load(
            Path::new("native.sqlite"),
            token,
            &std::env::var("VIRTAX_API").map_err(failed)?,
            Some(log),
            Mode::InspectorStopPending,
        )
        .map(|(native, _)| native)
    }

    /// Validate the original dispatch only. The caller must confirm absence
    /// and retained disk ownership before completing the outstanding command.
    pub(super) fn open_pending_retirement(token: &str, log: &str) -> Result<Self> {
        Self::load(
            Path::new("native.sqlite"),
            token,
            &std::env::var("VIRTAX_API").map_err(failed)?,
            Some(log),
            Mode::InspectorRemovalPending,
        )
        .map(|(native, _)| native)
    }

    /// Reopen only the pending inspector disk dispatch. Live absence and
    /// ownership checks must succeed before recording its recovered receipt.
    pub(super) fn open_pending_disk(token: &str, log: &str) -> Result<Self> {
        Self::load(
            Path::new("native.sqlite"),
            token,
            &std::env::var("VIRTAX_API").map_err(failed)?,
            Some(log),
            Mode::DiskRemovalPending,
        )
        .map(|(native, _)| native)
    }

    /// Recover the missing line in memory only. The caller must check the
    /// complete fork history and live ownership before appending the bytes.
    pub fn open_full(token: &str, log: &str) -> Result<(Self, String)> {
        Self::load(
            Path::new("native.sqlite"),
            token,
            &std::env::var("VIRTAX_API").map_err(failed)?,
            Some(log),
            Mode::Repair,
        )
    }

    /// Resume only after generation two durably reconciled a lost restore.
    /// Only the matching running observation and complete child removal may follow.
    pub fn open_resolved(token: &str, log: &str) -> Result<Self> {
        Self::load(
            Path::new("native.sqlite"),
            token,
            &std::env::var("VIRTAX_API").map_err(failed)?,
            Some(log),
            Mode::Resolved,
        )
        .map(|(native, _)| native)
    }

    /// The template parser verifies the complete lineage and cleanup order.
    /// Reconcile its two writing generations before consulting live inventory.
    pub fn open_template_cleanup(token: &str, log: &str, cut: usize) -> Result<Self> {
        Self::load(
            Path::new("native.sqlite"),
            token,
            &std::env::var("VIRTAX_API").map_err(failed)?,
            Some(log),
            Mode::TemplateCleanup(cut),
        )
        .map(|(native, _)| native)
    }

    /// The original ledger writer dispatched machine removal as operation 18.
    /// Reopen only that first-generation prefix, never a resumed cleanup.
    pub(super) fn open_ledger_cleanup(token: &str, log: &str) -> Result<Self> {
        Self::load(
            Path::new("native.sqlite"),
            token,
            &std::env::var("VIRTAX_API").map_err(failed)?,
            Some(log),
            Mode::LedgerCleanup,
        )
        .map(|(native, _)| native)
    }

    /// The replacement writer closed operation 18 and lost the left removal
    /// receipt. Only a third writer may reconcile this exact two-writer history.
    pub(super) fn open_ledger_second(token: &str, log: &str) -> Result<Self> {
        Self::load(
            Path::new("native.sqlite"),
            token,
            &std::env::var("VIRTAX_API").map_err(failed)?,
            Some(log),
            Mode::LedgerSecond,
        )
        .map(|(native, _)| native)
    }

    /// Recovery stopped the right seeded grader and lost the removal reply.
    /// A newly fenced writer may only reconcile that original dispatch.
    pub fn open_seeded_cleanup(token: &str, log: &str) -> Result<Self> {
        Self::load(
            Path::new("native.sqlite"),
            token,
            &std::env::var("VIRTAX_API").map_err(failed)?,
            Some(log),
            Mode::SeededCleanup,
        )
        .map(|(native, _)| native)
    }

    fn at(path: &Path, token: &str, endpoint: &str, log: Option<&str>) -> Result<Self> {
        Self::load(path, token, endpoint, log, Mode::Initial).map(|(native, _)| native)
    }

    fn load(
        path: &Path,
        token: &str,
        endpoint: &str,
        log: Option<&str>,
        mode: Mode,
    ) -> Result<(Self, String)> {
        if mode != Mode::Initial && log.is_none() {
            return Err(ERROR.into());
        }
        let mut missing = String::new();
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
        let pending_retirement = matches!(
            mode,
            Mode::InspectorStopPending | Mode::InspectorRemovalPending | Mode::DiskRemovalPending
        );
        let mut ledger = Self {
            db,
            run,
            next: 1,
            pending: BTreeMap::new(),
            poisoned: false,
            needs_recovered_receipt: pending_retirement
                || matches!(
                    mode,
                    Mode::CapturePending | Mode::LedgerCleanup | Mode::LedgerSecond
                ),
            #[cfg(feature = "fault-drills")]
            interrupt_projection: None,
        };
        if let Some(raw) = log {
            let history = ledger.db.events_after(&ledger.run, 0).map_err(failed)?;
            let (events, generations) = if pending_retirement
                || matches!(
                    mode,
                    Mode::Resolved
                        | Mode::TemplateCleanup(_)
                        | Mode::SeededCleanup
                        | Mode::LedgerSecond
                        | Mode::InspectorRemoved
                ) {
                if ledger.run.generation() < 3 || raw.len() > 32768 {
                    return Err(ERROR.into());
                }
                let count = raw.lines().count();
                // Refused attempts may advance the fence without writing.
                // Single-writer cleanup suffixes share their last dispatch's
                // generation. Retirement can span several verified writers.
                let cleanup_generation = || -> Result<i64> {
                    let generation = history.last().ok_or(ERROR)?.generation;
                    if !(2..ledger.run.generation()).contains(&generation) {
                        return Err(ERROR.into());
                    }
                    Ok(generation)
                };
                let (cut, generation) = match mode {
                    Mode::InspectorStopPending if count == 70 => (68, cleanup_generation()?),
                    Mode::InspectorRemovalPending if count == 72 => {
                        (68, retirement_writer(&history, 70, "stop", "dispatch")?)
                    }
                    Mode::DiskRemovalPending if matches!(count, 74 | 76 | 78) => {
                        (68, retirement_writer(&history, 70, "stop", "dispatch")?)
                    }
                    Mode::InspectorRemoved if count == 73 => (68, cleanup_generation()?),
                    Mode::LedgerSecond if count == 22 && ledger.run.generation() == 3 => (18, 2),
                    Mode::SeededCleanup if count == 18 => (15, cleanup_generation()?),
                    Mode::Resolved if matches!(count, 15 | 16 | 20) => (14, 2),
                    Mode::TemplateCleanup(cut)
                        if matches!(cut, 17 | 18 | 43 | 44)
                            && matches!(
                                count.checked_sub(cut),
                                Some(2..=7 | 10 | 11 | 14 | 15)
                            ) =>
                    {
                        (cut, cleanup_generation()?)
                    }
                    _ => return Err(ERROR.into()),
                };
                let mut expected = vec![1; count];
                expected[cut..].fill(generation);
                if pending_retirement {
                    if generation < 2 {
                        return Err(ERROR.into());
                    }
                    // Each retirement completion and the next dispatch must
                    // share a writer. The journal checks monotonicity.
                    for op in (70..count).step_by(2) {
                        let action = match op {
                            70 => "stop",
                            72 => "remove_machine",
                            _ => "remove_disk",
                        };
                        expected[op..op + 2].fill(retirement_writer(
                            &history,
                            op,
                            action,
                            "completed",
                        )?);
                    }
                }
                let events = ledger
                    .db
                    .native_events_for_generations(&ledger.run, &expected)
                    .map_err(failed)?;
                if mode == Mode::Resolved {
                    resolved_tail(&events)?;
                } else if mode == Mode::SeededCleanup {
                    seeded_tail(&events)?;
                } else if mode == Mode::LedgerSecond {
                    ledger_second_tail(&events)?;
                } else if pending_retirement || mode == Mode::InspectorRemoved {
                    let trace = events
                        .iter()
                        .map(|row| serde_json::from_slice(row).map_err(failed))
                        .collect::<Result<Vec<Value>>>()?;
                    match mode {
                        Mode::InspectorStopPending => {
                            super::branch_recovery::validate_pending_stop_tail(&trace)?
                        }
                        Mode::InspectorRemovalPending => {
                            super::branch_recovery::validate_pending_retirement_tail(&trace)?
                        }
                        Mode::DiskRemovalPending => {
                            super::branch_recovery::validate_pending_disk_tail(&trace)?
                        }
                        _ => super::branch_recovery::validate_retirement_tail(&trace)?,
                    }
                    for op in (70..count).step_by(2) {
                        let recovered = trace[op]["details"]["recovered"] == true;
                        if recovered != (expected[op] > expected[op - 1]) {
                            return Err(ERROR.into());
                        }
                    }
                } else {
                    let marker: Value = serde_json::from_slice(&events[cut]).map_err(failed)?;
                    let elapsed = marker["elapsed_us"].as_u64().ok_or(ERROR)?;
                    let exact = json!({"elapsed_us":elapsed,"stage":"observed",
                        "action":"grade_aborted","details":{"cut":cut}});
                    if elapsed >= (1 << 53) || exact.to_string().as_bytes() != events[cut] {
                        return Err(ERROR.into());
                    }
                }
                (events, expected)
            } else {
                let events = ledger
                    .db
                    .initial_native_events(&ledger.run)
                    .map_err(failed)?;
                let generations = vec![1; events.len()];
                (events, generations)
            };
            if mode == Mode::LedgerCleanup
                && (events.len() != 18 || raw.len() > 32768 || ledger.run.generation() < 2)
            {
                return Err(ERROR.into());
            }
            if mode == Mode::CapturePending {
                // The hold and dispatch must both belong to the initial writer.
                // Empty generations left by unsuccessful checks are harmless.
                if events.len() != 10
                    || raw.len() > 32768
                    || ledger.run.generation() < 2
                    || history
                        .iter()
                        .filter(|e| e.kind == "dispatch" && e.request.ends_with("/capture"))
                        .count()
                        != 1
                {
                    return Err(ERROR.into());
                }
                let held: Value = serde_json::from_slice(&events[8]).map_err(failed)?;
                let intent: Value = serde_json::from_slice(&events[9]).map_err(failed)?;
                let d = &held["details"];
                if held["stage"] != "observed"
                    || held["action"] != "checkpoint_held"
                    || d["generation"] != 1
                    || d["capture"] != 10
                    || intent["stage"] != "intent"
                    || intent["action"] != "capture"
                    || intent["details"] != json!({"parent":identity(d,"machine")?, "operation":10})
                {
                    return Err(ERROR.into());
                }
            }
            let projected = if mode == Mode::Repair {
                missing = missing_line(&events, raw.len())?;
                &events[..15]
            } else {
                events.as_slice()
            };
            if projected.is_empty()
                || !raw.ends_with('\n')
                || !projected.iter().map(Vec::as_slice).eq(raw
                    .as_bytes()
                    .split_inclusive(|b| *b == b'\n')
                    .map(|s| &s[..s.len() - 1]))
            {
                return Err(ERROR.into());
            }
            let mut outbox = history.into_iter().enumerate();
            let mut expect = |id, kind: &str, generation: i64| -> Result<()> {
                let (index, e) = outbox.next().ok_or(ERROR)?;
                if e.seq != index as i64 + 1
                    || e.generation != generation
                    || e.operation != id
                    || e.kind != kind
                {
                    return Err(ERROR.into());
                }
                Ok(())
            };
            for (bytes, generation) in events.into_iter().zip(generations) {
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
                        expect(cmd.id, "intent", generation)?;
                        expect(cmd.id, "dispatch", generation)?;
                        if d["operation"] != seq
                            || ledger.pending.insert(key(action, d)?, (seq, cmd)).is_some()
                        {
                            return Err(ERROR.into());
                        }
                    }
                    Some("receipt") => {
                        let (seq, cmd) = ledger.pending.remove(&key(action, d)?).ok_or(ERROR)?;
                        expect(cmd.id, "completed", generation)?;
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
                                || (action == "capture" && mode == Mode::CapturePending)
                                || (action == "stop"
                                    && matches!(
                                        mode,
                                        Mode::TemplateCleanup(_) | Mode::InspectorStopPending
                                    ))
                        });
                    !supported || c.state != "dispatching"
                })
                || outbox.next().is_some()
            {
                return Err(ERROR.into());
            }
        }
        match mode {
            Mode::TemplateCleanup(cut) => {
                let delta = ledger.next - 1 - cut as i64;
                let expected = match delta {
                    2 | 6 => Some("stop/"),
                    4 => Some("remove_machine/"),
                    10 | 14 => Some("remove_disk/"),
                    3 | 5 | 7 | 11 | 15 => None,
                    _ => return Err(ERROR.into()),
                };
                let actual = ledger.pending.first_key_value();
                match (expected, actual) {
                    (None, None) => {}
                    (Some(action), Some((key, (seq, _))))
                        if key.starts_with(action) && *seq == ledger.next - 1 => {}
                    _ => return Err(ERROR.into()),
                }
            }
            Mode::CapturePending
            | Mode::LedgerCleanup
            | Mode::LedgerSecond
            | Mode::SeededCleanup
            | Mode::InspectorStopPending
            | Mode::InspectorRemovalPending
            | Mode::DiskRemovalPending => {
                let (seq, prefix) = match mode {
                    Mode::CapturePending => (10, "capture/"),
                    Mode::LedgerSecond => (22, "remove_machine/"),
                    Mode::SeededCleanup | Mode::LedgerCleanup => (18, "remove_machine/"),
                    Mode::InspectorStopPending => (70, "stop/"),
                    Mode::InspectorRemovalPending => (72, "remove_machine/"),
                    _ => (ledger.next - 1, "remove_disk/"),
                };
                if !matches!(ledger.pending.first_key_value(), Some((action, (op, _))) if *op == seq && action.starts_with(prefix))
                {
                    return Err(ERROR.into());
                }
            }
            Mode::Resolved | Mode::Repair | Mode::InspectorRemoved if !ledger.settled() => {
                return Err(ERROR.into());
            }
            _ => {}
        }
        Ok((ledger, missing))
    }

    pub(super) fn admit_retirement(&self) -> Result<()> {
        if !self.settled()
            || self.next != 69
            || self.run.generation() < 2
            || self.restore_dispatches()? != 3
        {
            return Err("invalid unfinished scan ledger".into());
        }
        Ok(())
    }

    pub(super) fn admit_branch(&self, refuse: bool) -> Result<()> {
        // No pending platform mutation does not imply a completed scan.
        // Admit only after the captures or the first durable file check.
        if !self.settled() || !matches!(self.next, 57 | 70) {
            return Err("unsettled branch or unsupported inspection boundary".into());
        }
        if !refuse {
            return Ok(());
        }
        if !cfg!(feature = "fault-drills") || self.next != 70 || self.run.generation() != 2 {
            return Err("unexpected inspector refusal drill state".into());
        }
        Err("injected inspector admission refusal".into())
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

    pub(super) fn generation(&self) -> i64 {
        self.run.generation()
    }

    pub fn settled(&self) -> bool {
        !self.poisoned && self.pending.is_empty()
    }

    #[cfg(feature = "fault-drills")]
    pub fn force_restore_full(&mut self) -> Result<()> {
        if !self.pending_target("restore", "a") || self.next != 15 {
            return Err(ERROR.into());
        }
        let (_, cmd) = self.pending.get("restore/a").ok_or(ERROR)?;
        self.db
            .arm_completion_full(&self.run, cmd.id)
            .map_err(failed)
    }

    pub fn record(&mut self, file: &mut File, mut row: Value) -> Result<Value> {
        if self.poisoned {
            return Err(ERROR.into());
        }
        self.poisoned = true;
        let action = row["action"].as_str().ok_or(ERROR)?.to_owned();
        let stage = row["stage"].as_str().ok_or(ERROR)?.to_owned();
        let seq = self.next;
        if self.needs_recovered_receipt {
            let d = &row["details"];
            let mut exact = match seq {
                11 => {
                    let parent = identity(d, "parent")?;
                    let point = identity(d, "point")?;
                    if parent == point {
                        return Err(ERROR.into());
                    }
                    json!({"parent":parent,"point":point,"recovered":true,"inventory_reads":2})
                }
                71 => json!({"machine": d["machine"], "recovered": true, "stopped_reads": 2}),
                19 | 23 | 73 => {
                    json!({"machine": d["machine"], "recovered": true, "absent_reads": 2})
                }
                75 | 77 | 79 => json!({"id": d["id"], "recovered": true, "absent_reads": 2}),
                _ => return Err(ERROR.into()),
            };
            if d.get("operation").is_some() {
                exact["operation"] = json!(seq - 1);
            }
            // The receipt path below also matches the pending action and identity.
            if stage != "receipt" || d != &exact {
                return Err(ERROR.into());
            }
        }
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
                    .map_err(|err| {
                        if action == "restore" && err.is_disk_full() {
                            "restore receipt SQLITE_FULL".to_string()
                        } else {
                            failed(err)
                        }
                    })?;
            }
            "observed" if self.pending.is_empty() => {}
            _ => return Err(ERROR.into()),
        }
        let bytes = serde_json::to_vec(&row).map_err(failed)?;
        self.db
            .append_native(&self.run, seq, &bytes)
            .map_err(failed)?;
        #[cfg(feature = "fault-drills")]
        if seq == 69
            && action == "file_check"
            && stage == "observed"
            && let Some(torn) = self.interrupt_projection
        {
            if torn {
                file.write_all(&bytes[..bytes.len() / 2]).map_err(failed)?;
            }
            return super::unsealed::kill();
        }
        file.write_all(&bytes)
            .and_then(|_| file.write_all(b"\n"))
            .and_then(|_| file.sync_all())
            .map_err(|err| {
                if err.raw_os_error() == Some(libc::ENOSPC) {
                    "receipt projection ENOSPC".to_owned()
                } else {
                    failed(err)
                }
            })?;
        self.next += 1;
        self.needs_recovered_receipt = false;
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
    fn held_prefix() -> Vec<Value> {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/unfinished.json"
        ))
        .unwrap();
        let mut rows = bundle["positive"].as_array().unwrap()[1..8].to_vec();
        rows.push(json!({"stage":"observed","action":"checkpoint_held",
            "details":{"generation":1,"machine":"r02","boot":"r01","capture":10}}));
        rows.push(json!({"stage":"intent","action":"capture","details":{"parent":"r02"}}));
        rows
    }

    #[test]
    fn pending_capture_closes_the_original_dispatch_after_empty_fences() {
        with_ledger(|mut n, f, db, log, id| {
            for row in held_prefix() {
                n.record(f, row).unwrap();
            }
            drop(n);
            let raw = fs::read_to_string(log).unwrap();
            assert!(Native::at(db, id, "endpoint", Some(&raw)).is_err());
            let open = || {
                Native::load(db, id, "endpoint", Some(&raw), Mode::CapturePending).map(|(n, _)| n)
            };
            let receipt = json!({"stage":"receipt","action":"capture",
                "details":{"parent":"r02","point":"r03","recovered":true,"inventory_reads":2}});
            let first = open().unwrap();
            assert!(first.pending_target("capture", "r02"));
            assert!(!first.pending_target("capture", "r01"));
            assert!(open().is_err()); // The first writer still owns the lock.
            drop(first);
            drop(open().unwrap());
            for (field, value) in [
                ("operation", json!(9)),
                ("parent", json!("other")),
                ("point", json!("r02")),
                ("point", json!("")),
                ("recovered", json!(1)),
                ("inventory_reads", json!(1)),
                ("unexpected", json!(true)),
            ] {
                let mut invalid = receipt.clone();
                invalid["details"][field] = value;
                let mut retry = open().unwrap();
                assert!(retry.record(f, invalid).is_err());
                assert!(retry.record(f, receipt.clone()).is_err());
            }
            assert!(
                open()
                    .unwrap()
                    .record(f, held_prefix().pop().unwrap())
                    .is_err()
            );
            assert_eq!(fs::read_to_string(log).unwrap(), raw);
            let mut retry = open().unwrap();
            let complete = retry.record(f, receipt).unwrap();
            assert_eq!(complete["details"]["operation"], 10);
            assert!(retry.settled());
            let history = retry.db.events_after(&retry.run, 0).unwrap();
            let capture: Vec<_> = history
                .iter()
                .filter(|e| e.request == "native/10/capture")
                .collect();
            assert_eq!(
                capture
                    .iter()
                    .map(|e| (e.generation, e.kind.as_str()))
                    .collect::<Vec<_>>(),
                [
                    (1, "intent"),
                    (1, "dispatch"),
                    (retry.generation(), "completed")
                ]
            );
            assert!(capture.iter().all(|e| e.operation == capture[0].operation));
            drop(retry);
            assert!(open().is_err());
            let closed = fs::read_to_string(log).unwrap();
            assert!(closed.starts_with(&raw));
            assert!(Native::load(db, id, "endpoint", Some(&closed), Mode::CapturePending).is_err());
        });
    }

    #[test]
    fn pending_capture_refuses_wrong_hold_parent_cut_and_projection() {
        for case in [
            "parent",
            "generation",
            "missing",
            "hold",
            "cut",
            "projection",
            "endpoint",
        ] {
            with_ledger(|mut n, f, db, log, id| {
                let mut rows = held_prefix();
                match case {
                    "parent" => rows[8]["details"]["parent"] = json!("other"),
                    "generation" => rows[7]["details"]["generation"] = json!(2),
                    "missing" => {
                        rows.pop();
                    }
                    "hold" => rows[7]["action"] = json!("prepared"),
                    "cut" => rows[7]["details"]["capture"] = json!(9),
                    _ => {}
                }
                for row in rows {
                    n.record(f, row).unwrap();
                }
                drop(n);
                let original = fs::read_to_string(log).unwrap();
                let raw = if case == "projection" {
                    original.replace("r02", "other")
                } else {
                    original.clone()
                };
                let endpoint = if case == "endpoint" {
                    "other"
                } else {
                    "endpoint"
                };
                assert!(
                    Native::load(db, id, endpoint, Some(&raw), Mode::CapturePending).is_err(),
                    "{case}"
                );
                assert_eq!(fs::read_to_string(log).unwrap(), original);
            });
        }
    }

    #[test]
    fn refused_branch_admission_advances_only_the_fence() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/inspection.json"
        ))
        .unwrap();
        for arm in ["positive", "negative"] {
            let rows = bundle[arm].as_array().unwrap();
            for cut in [56, 69] {
                with_ledger(|mut n, f, db, log, id| {
                    for row in &rows[1..cut] {
                        n.record(f, row.clone()).unwrap();
                    }
                    drop(n);
                    let raw = fs::read_to_string(log).unwrap();
                    let refused = Native::at(db, id, "endpoint", Some(&raw)).unwrap();
                    assert!(refused.settled());
                    assert_eq!(refused.run.generation(), 2);
                    let expected = if cut == 69 && cfg!(feature = "fault-drills") {
                        "injected inspector admission refusal"
                    } else {
                        "unexpected inspector refusal drill state"
                    };
                    assert_eq!(refused.admit_branch(true).unwrap_err(), expected);
                    drop(refused);
                    let mut retry = Native::at(db, id, "endpoint", Some(&raw)).unwrap();
                    assert_eq!(retry.run.generation(), 3);
                    assert_eq!(retry.restore_dispatches().unwrap(), 3);
                    assert_eq!(fs::read_to_string(log).unwrap(), raw);
                    assert_eq!(
                        retry.admit_branch(true).unwrap_err(),
                        "unexpected inspector refusal drill state"
                    );
                    retry.admit_branch(false).unwrap();
                    for mut next in rows[cut..].iter().cloned() {
                        next.as_object_mut().unwrap().remove("writer_generation");
                        retry.record(f, next).unwrap();
                    }
                    assert!(retry.settled());
                    assert_eq!(retry.restore_dispatches().unwrap(), 3);
                    assert!(fs::read_to_string(log).unwrap().starts_with(&raw));
                    let events = retry.db.events_after(&retry.run, 0).unwrap();
                    assert_eq!(events.last().unwrap().generation, 3);
                    assert!(events.iter().all(|e| e.generation != 2));
                });
            }
        }
    }

    #[test]
    fn pending_retirement_completes_only_original_dispatch_across_empty_fences() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/unfinished.json"
        ))
        .unwrap();
        for arm in ["positive", "negative"] {
            for (mode, op_seq, action, field) in [
                (Mode::InspectorStopPending, 70, "stop", "machine"),
                (
                    Mode::InspectorRemovalPending,
                    72,
                    "remove_machine",
                    "machine",
                ),
                (Mode::DiskRemovalPending, 74, "remove_disk", "id"),
                (Mode::DiskRemovalPending, 76, "remove_disk", "id"),
                (Mode::DiskRemovalPending, 78, "remove_disk", "id"),
            ] {
                for case in ["ok", "wrong_target", "wrong_cut", "missing", "receipt"] {
                    let mut rows = bundle[arm].as_array().unwrap()[..=op_seq].to_vec();
                    rows[68]
                        .as_object_mut()
                        .unwrap()
                        .remove("writer_generation");
                    if case == "wrong_target" {
                        rows[op_seq - 1]["details"][field] = json!("other");
                    }
                    let cut = if case == "wrong_cut" { 69 } else { 68 };
                    let end = match case {
                        "missing" => op_seq - 1,
                        "receipt" => op_seq + 1,
                        _ => op_seq,
                    };
                    with_ledger(|mut n, f, db, log, id| {
                        for row in &rows[1..cut] {
                            n.record(f, row.clone()).unwrap();
                        }
                        drop(n);
                        let prefix = fs::read_to_string(log).unwrap();
                        drop(Native::at(db, id, "endpoint", Some(&prefix)).unwrap());
                        let mut writer = Native::at(db, id, "endpoint", Some(&prefix)).unwrap();
                        for row in &rows[cut..end] {
                            writer.record(f, row.clone()).unwrap();
                        }
                        drop(writer);
                        let raw = fs::read_to_string(log).unwrap();
                        let reopen = |log: &str| Native::load(db, id, "endpoint", Some(log), mode);
                        if case != "ok" {
                            assert!(reopen(&raw).is_err(), "{case}");
                            return;
                        }
                        let (mut first, _) = reopen(&raw).unwrap();
                        assert!(first.record(f, rows[op_seq].clone()).is_err());
                        assert_eq!(fs::read_to_string(log).unwrap(), raw);
                        drop(first);
                        let (mut retry, _) = reopen(&raw).unwrap();
                        let target = rows[op_seq - 1]["details"][field].as_str().unwrap();
                        assert_eq!(retry.run.generation(), 5);
                        assert_eq!(retry.next, op_seq as i64 + 1);
                        assert!(retry.pending_target(action, target));
                        assert_eq!(retry.restore_dispatches().unwrap(), 3);
                        let mut receipt = rows[op_seq].clone();
                        receipt["details"]["recovered"] = json!(true);
                        receipt["details"][if action == "stop" {
                            "stopped_reads"
                        } else {
                            "absent_reads"
                        }] = json!(2);
                        let completed = retry.record(f, receipt).unwrap();
                        assert_eq!(completed["details"]["operation"], op_seq);
                        assert!(retry.settled());
                        let outbox = retry.db.events_after(&retry.run, 0).unwrap();
                        let request = format!("native/{op_seq}/{action}");
                        let history: Vec<_> = outbox
                            .iter()
                            .filter(|e| e.request == request)
                            .map(|e| (e.operation, e.generation, e.kind.as_str()))
                            .collect();
                        let op = history[0].0;
                        assert_eq!(
                            history,
                            [(op, 3, "intent"), (op, 3, "dispatch"), (op, 5, "completed")]
                        );
                        drop(retry);
                        let closed = fs::read_to_string(log).unwrap();
                        assert!(closed.starts_with(&raw));
                        assert!(reopen(&closed).is_err());
                        assert!(reopen(&raw).is_err());
                    });
                }
            }
        }
    }

    #[test]
    fn pending_boot_requires_matching_writers_for_each_recovered_reply() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/unfinished.json"
        ))
        .unwrap();
        // Bits correspond to stop, VM, right and left. Exercise every combination
        // before boot removal, plus false claims and an unmarked takeover.
        for (writers, markers) in
            (0..16)
                .map(|mask| (mask, mask))
                .chain([(0, 1), (0, 2), (0, 4), (0, 8), (1, 0)])
        {
            let mut rows = bundle["positive"].as_array().unwrap()[..79].to_vec();
            rows[68]
                .as_object_mut()
                .unwrap()
                .remove("writer_generation");
            with_ledger(|mut n, f, db, log, id| {
                for row in &rows[1..68] {
                    n.record(f, row.clone()).unwrap();
                }
                drop(n);
                let prefix = fs::read_to_string(log).unwrap();
                let mut writer = Native::at(db, id, "endpoint", Some(&prefix)).unwrap();
                for row in &rows[68..70] {
                    writer.record(f, row.clone()).unwrap();
                }
                for (bit, op) in [70, 72, 74, 76, 78].into_iter().enumerate() {
                    if op == 78 || writers & (1 << bit) != 0 {
                        drop(writer);
                        let raw = fs::read_to_string(log).unwrap();
                        let mode = if op == 70 {
                            Mode::InspectorStopPending
                        } else if op == 72 {
                            Mode::InspectorRemovalPending
                        } else {
                            Mode::DiskRemovalPending
                        };
                        let reopen = || Native::load(db, id, "endpoint", Some(&raw), mode);
                        if op == 78 && writers != markers {
                            assert!(reopen().is_err());
                            assert_eq!(fs::read_to_string(log).unwrap(), raw);
                            return;
                        }
                        drop(reopen().unwrap());
                        writer = reopen().unwrap().0;
                    }
                    let mut receipt = rows[op].clone();
                    if op == 78 || markers & (1 << bit) != 0 {
                        receipt["details"]["recovered"] = json!(true);
                        receipt["details"][if op == 70 {
                            "stopped_reads"
                        } else {
                            "absent_reads"
                        }] = json!(2);
                    }
                    if writers & (1 << bit) != 0 && markers & (1 << bit) == 0 {
                        assert!(writer.record(f, receipt).is_err());
                        return;
                    }
                    writer.record(f, receipt).unwrap();
                    if op < 78 {
                        writer.record(f, rows[op + 1].clone()).unwrap();
                    }
                }
                assert_eq!(writers, markers);
                assert!(writer.settled());
                let history = writer.db.events_after(&writer.run, 0).unwrap();
                for op in [74, 76, 78] {
                    let request = format!("native/{op}/remove_disk");
                    let kinds = history
                        .iter()
                        .filter(|e| e.request == request)
                        .map(|e| e.kind.as_str())
                        .collect::<Vec<_>>();
                    assert_eq!(kinds, ["intent", "dispatch", "completed"]);
                }
            });
        }
    }

    #[test]
    fn retirement_resume_requires_two_verified_writers_and_the_exact_receipt() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/unfinished.json"
        ))
        .unwrap();
        for arm in ["positive", "negative"] {
            for case in ["ok", "missing", "wrong_target", "wrong_cut", "extra"] {
                let rows = bundle[arm].as_array().unwrap();
                with_ledger(|mut n, f, db, log, id| {
                    let cut = if case == "wrong_cut" { 69 } else { 68 };
                    let mut record = |n: &mut Native, index: usize| {
                        let mut row = rows[index].clone();
                        row.as_object_mut().unwrap().remove("writer_generation");
                        if case == "wrong_target" && (71..=72).contains(&index) {
                            row["details"]["machine"] = json!("other");
                        }
                        n.record(f, row).unwrap();
                    };
                    for i in 1..cut {
                        record(&mut n, i);
                    }
                    drop(n);
                    let raw = fs::read_to_string(log).unwrap();
                    let mut second = Native::at(db, id, "endpoint", Some(&raw)).unwrap();
                    let end = match case {
                        "missing" => 72,
                        "extra" => 74,
                        _ => 73,
                    };
                    for i in cut..end {
                        record(&mut second, i);
                    }
                    drop(second);
                    let raw = fs::read_to_string(log).unwrap();
                    let reopen =
                        || Native::load(db, id, "endpoint", Some(&raw), Mode::InspectorRemoved);
                    if case != "ok" {
                        assert!(reopen().is_err(), "{case}");
                        return;
                    }
                    // A no-event fence advance must not change the actual writer.
                    drop(reopen().unwrap());
                    let (mut retry, _) = reopen().unwrap();
                    assert_eq!(retry.run.generation(), 4);
                    assert_eq!(retry.next, 74);
                    assert!(retry.settled());
                    assert_eq!(retry.restore_dispatches().unwrap(), 3);
                    for row in &rows[73..] {
                        retry.record(f, row.clone()).unwrap();
                    }
                    assert!(retry.settled());
                    assert!(fs::read_to_string(log).unwrap().starts_with(&raw));
                    let events = retry.db.events_after(&retry.run, 0).unwrap();
                    assert_eq!(events.last().unwrap().generation, 4);
                    assert!(events.iter().all(|e| e.generation != 3));
                });
            }
        }
    }

    #[test]
    fn only_a_new_writer_can_abandon_the_unfinished_scan() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/inspection.json"
        ))
        .unwrap();
        for arm in ["positive", "negative"] {
            let rows = bundle[arm].as_array().unwrap();
            with_ledger(|mut n, f, db, log, id| {
                for row in &rows[1..68] {
                    n.record(f, row.clone()).unwrap();
                }
                assert!(n.admit_retirement().is_err());
                drop(n);
                let raw = fs::read_to_string(log).unwrap();
                let mut retry = Native::at(db, id, "endpoint", Some(&raw)).unwrap();
                assert!(retry.admit_branch(false).is_err());
                retry.admit_retirement().unwrap();
                retry.record(f,json!({"stage":"observed","action":"scan_abandoned","details":{"machine":rows[67]["details"]["machine"],"round":1}})).unwrap();
                assert!(retry.admit_retirement().is_err());
                drop(retry);
                let suffix = fs::read_to_string(log).unwrap();
                assert!(suffix.starts_with(&raw));
                assert!(Native::at(db, id, "endpoint", Some(&suffix)).is_err());
            });
        }
    }

    #[test]
    fn incomplete_or_unprojected_first_scan_cannot_admit_cleanup() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/inspection.json"
        ))
        .unwrap();
        for arm in ["positive", "negative"] {
            let rows = bundle[arm].as_array().unwrap();
            with_ledger(|mut n, f, db, log, id| {
                for row in &rows[1..68] {
                    n.record(f, row.clone()).unwrap();
                }
                // The inspector is running. A scan may already be in flight.
                assert!(n.settled());
                assert!(n.admit_branch(false).is_err());
                let prefix = fs::read_to_string(log).unwrap();
                let mut full = File::options().write(true).open("/dev/full").unwrap();
                assert_eq!(
                    n.record(&mut full, rows[68].clone()).unwrap_err(),
                    "receipt projection ENOSPC"
                );
                assert!(n.admit_branch(false).is_err());
                drop(n);
                // SQLite committed 69, but the projection still ends at 68.
                assert!(Native::at(db, id, "endpoint", Some(&prefix)).is_err());
                assert_eq!(fs::read_to_string(log).unwrap(), prefix);
            });
        }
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
    fn ordinary_recovery_cannot_adopt_an_unconfirmed_stop() {
        with_ledger(|mut n, f, db, log, id| {
            n.record(
                f,
                json!({"stage":"intent","action":"stop","details":{"machine":"right"}}),
            )
            .unwrap();
            drop(n);
            let raw = fs::read_to_string(log).unwrap();
            assert!(Native::at(db, id, "endpoint", Some(&raw)).is_err());
        });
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

    fn template_tail(cut: usize) -> Vec<Value> {
        let mut rows = vec![json!({"stage":"observed","action":"grade_aborted",
            "details":{"cut":cut},"elapsed_us":1})];
        for (action, field, id) in [
            ("stop", "machine", "right"),
            ("remove_machine", "machine", "right"),
            ("stop", "machine", "left"),
            ("remove_machine", "machine", "left"),
            ("remove_disk", "id", "copy2"),
            ("remove_disk", "id", "copy1"),
            ("remove_disk", "id", "template"),
        ] {
            for stage in ["intent", "receipt"] {
                rows.push(json!({"stage":stage,"action":action,
                    "details":{(field):id},"elapsed_us":rows.len()+1}));
            }
        }
        rows
    }

    fn seeded_prefix(n: &mut Native, f: &mut File) {
        for _ in 2..14 {
            n.record(f, event("observed", "ready", "grade")).unwrap();
        }
        let mut running = event("observed", "running", "graderight");
        running["details"]["machine"] = json!("right");
        n.record(f, running).unwrap();
        n.record(f, event("observed", "grade_trial", "graderight"))
            .unwrap();
    }

    #[test]
    fn ledger_cleanup_only_closes_original_dispatch_with_absence_proof() {
        with_ledger(|mut n, f, db, log, id| {
            seeded_prefix(&mut n, f);
            let tail = template_tail(15);
            for row in &tail[1..4] {
                n.record(f, row.clone()).unwrap();
            }
            drop(n);
            let raw = fs::read_to_string(log).unwrap();
            let open = || Native::load(db, id, "endpoint", Some(&raw), Mode::LedgerCleanup);
            assert!(Native::load(db, id, "other", Some(&raw), Mode::LedgerCleanup).is_err());
            assert!(
                Native::load(
                    db,
                    id,
                    "endpoint",
                    Some(&raw.replace("right", "left")),
                    Mode::LedgerCleanup
                )
                .is_err()
            );
            let mut receipt = tail[4].clone();
            receipt["details"]["recovered"] = json!(true);
            receipt["details"]["absent_reads"] = json!(2);
            for (key, value) in [
                ("machine", json!("left")),
                ("absent_reads", json!(1)),
                ("recovered", json!(false)),
            ] {
                let (mut retry, _) = open().unwrap();
                let mut wrong = receipt.clone();
                wrong["details"][key] = value;
                assert!(retry.record(f, wrong).is_err());
            }
            let (mut retry, _) = open().unwrap();
            assert!(retry.pending_target("remove_machine", "right"));
            assert_eq!(
                retry.record(f, receipt).unwrap()["details"]["operation"],
                18
            );
            let outbox = retry.db.events_after(&retry.run, 0).unwrap();
            assert_eq!(outbox.len(), 6);
            assert_eq!(outbox[4].operation, outbox[5].operation);
            assert_eq!(outbox[4].generation, 1);
            assert_eq!(outbox[5].generation, retry.run.generation());
            assert!(retry.settled());
            drop(retry);
            assert!(open().is_err());
        });
    }

    fn ledger_second_rows() -> Vec<Value> {
        let fixture: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/multifile/driver/driver.json"
        ))
        .unwrap();
        fixture["grade"].as_array().unwrap().clone()
    }

    #[test]
    fn ledger_second_closes_left_dispatch_without_reissuing_it() {
        for change in [
            "none",
            "new",
            "wrong_id",
            "unproved",
            "wrong_writer",
            "projection",
        ] {
            with_ledger(|mut first, f, db, log, id| {
                let rows = ledger_second_rows();
                for row in &rows[1..18] {
                    first.record(f, row.clone()).unwrap();
                }
                drop(first);
                let prefix = fs::read_to_string(log).unwrap();
                if change == "wrong_writer" {
                    drop(
                        Native::load(db, id, "endpoint", Some(&prefix), Mode::LedgerCleanup)
                            .unwrap(),
                    );
                }
                let (mut second, _) =
                    Native::load(db, id, "endpoint", Some(&prefix), Mode::LedgerCleanup).unwrap();
                for row in &rows[18..22] {
                    second.record(f, row.clone()).unwrap();
                }
                drop(second);
                let mut raw = fs::read_to_string(log).unwrap();
                if change == "projection" {
                    raw.pop();
                }
                let open = || Native::load(db, id, "endpoint", Some(&raw), Mode::LedgerSecond);
                if matches!(change, "wrong_writer" | "projection") {
                    assert!(open().is_err());
                    return;
                }
                let (mut third, _) = open().unwrap();
                let mut receipt = rows[22].clone();
                let left = rows[5]["details"]["machine"].as_str().unwrap();
                assert!(third.pending_target("remove_machine", left));
                receipt["details"]["recovered"] = json!(true);
                receipt["details"]["absent_reads"] = json!(2);
                match change {
                    "new" => receipt = rows[21].clone(),
                    "wrong_id" => {
                        receipt["details"]["machine"] = rows[12]["details"]["machine"].clone()
                    }
                    "unproved" => receipt["details"]["absent_reads"] = json!(1),
                    _ => {}
                }
                let result = third.record(f, receipt);
                if change != "none" {
                    assert!(result.is_err());
                    return;
                }
                assert_eq!(result.unwrap()["details"]["operation"], 22);
                assert!(third.settled());
                let outbox = third.db.events_after(&third.run, 0).unwrap();
                let last = &outbox[outbox.len() - 2..];
                assert_eq!(last[0].kind, "dispatch");
                assert_eq!(last[1].kind, "completed");
                assert_eq!(last[0].operation, last[1].operation);
                assert_eq!((last[0].generation, last[1].generation), (2, 3));
                drop(third);
                assert!(open().is_err());
            });
        }
    }

    #[test]
    fn ledger_second_rejects_wrong_recovery_proof_and_swapped_targets() {
        let rows = ledger_second_rows();
        let check = |rows: &[Value]| {
            ledger_second_tail(
                &rows
                    .iter()
                    .map(|row| serde_json::to_vec(row).unwrap())
                    .collect::<Vec<_>>(),
            )
        };
        assert!(check(&rows[..22]).is_ok());
        for (i, key, value) in [
            (18, "absent_reads", json!(1)),
            (18, "operation", json!(22)),
            (18, "machine", rows[5]["details"]["machine"].clone()),
            (19, "machine", rows[12]["details"]["machine"].clone()),
            (20, "operation", json!(21)),
            (21, "machine", rows[12]["details"]["machine"].clone()),
        ] {
            let mut altered = rows[..22].to_vec();
            altered[i]["details"][key] = value;
            assert!(check(&altered).is_err());
        }
    }

    #[test]
    fn seeded_cleanup_matches_original_removal_across_empty_fences() {
        with_ledger(|mut n, f, db, log, id| {
            seeded_prefix(&mut n, f);
            drop(n);
            let prefix = fs::read_to_string(log).unwrap();
            drop(Native::at(db, id, "endpoint", Some(&prefix)).unwrap());
            let mut second = Native::at(db, id, "endpoint", Some(&prefix)).unwrap();
            let tail = template_tail(15);
            for row in &tail[1..4] {
                second.record(f, row.clone()).unwrap();
            }
            drop(second);
            let raw = fs::read_to_string(log).unwrap();
            let resume =
                |value: &str| Native::load(db, id, "endpoint", Some(value), Mode::SeededCleanup);
            assert!(Native::at(db, id, "endpoint", Some(&raw)).is_err());
            assert!(resume(&raw.replace("right", "left")).is_err());
            let (mut third, _) = resume(&raw).unwrap();
            assert!(third.pending_target("remove_machine", "right"));
            let mut receipt = tail[4].clone();
            receipt["details"]["recovered"] = json!(true);
            receipt["details"]["absent_reads"] = json!(2);
            let completed = third.record(f, receipt).unwrap();
            assert_eq!(completed["details"]["operation"], 18);
            let outbox = third.db.events_after(&third.run, 0).unwrap();
            assert_eq!(outbox.len(), 6);
            assert_eq!(outbox[4].operation, outbox[5].operation);
            assert_eq!(outbox[4].generation, 3);
            assert_eq!(outbox[5].generation, third.run.generation());
            assert!(third.settled());
            drop(third);
            assert!(resume(&fs::read_to_string(log).unwrap()).is_err());
        });
    }

    #[test]
    fn seeded_cleanup_rejects_wrong_target_cut_and_generation() {
        for case in [
            "left",
            "wrong-stop",
            "generation",
            "receipt",
            "clock",
            "extra",
        ] {
            with_ledger(|mut n, f, db, log, id| {
                seeded_prefix(&mut n, f);
                let mut tail = template_tail(15)[1..4].to_vec();
                match case {
                    "left" => tail[2]["details"]["machine"] = json!("left"),
                    "wrong-stop" => {
                        for row in &mut tail[..2] {
                            row["details"]["machine"] = json!("left");
                        }
                    }
                    "generation" => {
                        n.record(f, tail.remove(0)).unwrap();
                        n.record(f, tail.remove(0)).unwrap();
                    }
                    "receipt" => tail.push(template_tail(15)[4].clone()),
                    "clock" => tail[2]["elapsed_us"] = json!(1),
                    "extra" => tail[1]["details"]["recovered"] = json!(true),
                    _ => unreachable!(),
                }
                drop(n);
                let prefix = fs::read_to_string(log).unwrap();
                let mut second = Native::at(db, id, "endpoint", Some(&prefix)).unwrap();
                for row in tail {
                    second.record(f, row).unwrap();
                }
                drop(second);
                let raw = fs::read_to_string(log).unwrap();
                assert!(Native::load(db, id, "endpoint", Some(&raw), Mode::SeededCleanup).is_err());
            });
        }
    }

    #[test]
    fn template_cleanup_keeps_the_original_operation_across_fence_gaps() {
        for (cut, delta) in [
            (17, 2),
            (18, 3),
            (17, 4),
            (18, 5),
            (43, 6),
            (44, 7),
            (43, 10),
            (44, 11),
            (17, 14),
            (44, 15),
        ] {
            with_ledger(|mut n, f, db, log, id| {
                for _ in 1..cut {
                    n.record(f, event("observed", "ready", "grade")).unwrap();
                }
                drop(n);
                let prefix = fs::read_to_string(log).unwrap();
                // A refused inspection may fence the run without writing.
                drop(Native::at(db, id, "endpoint", Some(&prefix)).unwrap());
                let mut second = Native::at(db, id, "endpoint", Some(&prefix)).unwrap();
                let tail = template_tail(cut);
                for row in &tail[..delta] {
                    second.record(f, row.clone()).unwrap();
                }
                drop(second);
                let raw = fs::read_to_string(log).unwrap();
                assert!(Native::at(db, id, "endpoint", Some(&raw)).is_err());
                let resume = |v: &str, boundary| {
                    Native::load(db, id, "endpoint", Some(v), Mode::TemplateCleanup(boundary))
                };
                assert!(resume(&raw, cut + 1).is_err());
                assert!(resume(&raw.replace("grade_aborted", "partial"), cut).is_err());
                let (mut third, missing) = resume(&raw, cut).unwrap();
                assert!(missing.is_empty());
                if delta % 2 == 0 {
                    let mut receipt = tail[delta].clone();
                    receipt["details"]["recovered"] = json!(true);
                    if matches!(delta, 2 | 6) {
                        let target = if delta == 2 { "right" } else { "left" };
                        assert!(third.pending_target("stop", target));
                        assert!(!third.pending_target("stop", "other"));
                        assert!(!third.pending_target("remove_machine", target));
                        receipt["details"]["stopped_reads"] = json!(2);
                    } else {
                        receipt["details"]["absent_reads"] = json!(2);
                    }
                    let bound = third.record(f, receipt).unwrap();
                    assert_eq!(bound["details"]["operation"], cut + delta);
                    let history = third.db.events_after(&third.run, 0).unwrap();
                    let dispatched = &history[history.len() - 2];
                    let completed = history.last().unwrap();
                    assert_eq!(dispatched.generation, 3);
                    assert_eq!(dispatched.operation, completed.operation);
                    assert_eq!(completed.generation, third.run.generation());
                    assert_eq!(completed.kind, "completed");
                    drop(third);
                    // Reopening as a two-writer prefix cannot absorb a third writer.
                    assert!(resume(&fs::read_to_string(log).unwrap(), cut).is_err());
                } else {
                    assert!(third.settled());
                }
            });
        }
    }

    #[test]
    fn template_cleanup_checks_sqlite_marker_and_generation_boundary() {
        let cut = 18;
        for case in [
            "marker",
            "generation",
            "wrong-action",
            "misplaced-stop",
            "retired",
        ] {
            with_ledger(|mut n, f, db, log, id| {
                for _ in 1..cut {
                    n.record(f, event("observed", "ready", "grade")).unwrap();
                }
                let mut rows = template_tail(cut);
                if case == "marker" {
                    rows[0]["details"]["extra"] = json!(true);
                }
                if case == "wrong-action" {
                    rows[1]["action"] = json!("remove_machine");
                }
                if case == "misplaced-stop" {
                    rows[3]["action"] = json!("stop");
                }
                if case == "generation" {
                    n.record(f, rows.remove(0)).unwrap();
                }
                drop(n);
                let prefix = fs::read_to_string(log).unwrap();
                let mut second = Native::at(db, id, "endpoint", Some(&prefix)).unwrap();
                let count = match case {
                    "generation" => 4,
                    "wrong-action" => 2,
                    "misplaced-stop" => 4,
                    "retired" => 13,
                    _ => 5,
                };
                for row in rows.into_iter().take(count) {
                    second.record(f, row).unwrap();
                }
                drop(second);
                let raw = fs::read_to_string(log).unwrap();
                assert!(
                    Native::load(db, id, "endpoint", Some(&raw), Mode::TemplateCleanup(cut))
                        .is_err()
                );
            });
        }
    }

    fn running() -> Value {
        json!({"elapsed_us":91,"stage":"observed","action":"running",
               "details":{"role":"a","machine":"child","disk":"copy","nics":0}})
    }

    fn restore_prefix(n: &mut Native, f: &mut File) {
        for (role, action) in [
            ("parent", "import_image"),
            ("parent", "boot"),
            ("origin", "capture"),
            ("a", "copy_disk"),
        ] {
            for stage in ["intent", "receipt"] {
                let mut row = event(stage, action, role);
                if action == "capture" {
                    row["details"]["parent"] = json!("parent");
                }
                n.record(f, row).unwrap();
            }
            n.record(f, event("observed", "ready", role)).unwrap();
        }
        n.record(f, event("intent", "restore", "a")).unwrap();
    }

    fn recovered() -> Value {
        json!({"stage":"receipt","action":"restore","elapsed_us":15,
              "details":{"role":"a","machine":"child","disk":"copy","operation":14,"recovered":true}})
    }

    fn teardown() -> Vec<Value> {
        let mut rows = vec![recovered(), running()];
        for (action, operation) in [("stop", 17), ("remove_machine", 19)] {
            for stage in ["intent", "receipt"] {
                rows.push(
                    json!({"stage":stage,"action":action,"elapsed_us":100+rows.len(),
                    "details":{"operation":operation,"machine":"child"}}),
                );
            }
        }
        rows
    }

    #[test]
    fn resolved_supports_only_closed_recovery_cuts() {
        for count in 15..=20 {
            with_ledger(|mut n, f, db, log, id| {
                restore_prefix(&mut n, f);
                drop(n);
                let prefix = fs::read_to_string(log).unwrap();
                let mut second = Native::at(db, id, "endpoint", Some(&prefix)).unwrap();
                for row in teardown().into_iter().take(count - 14) {
                    second.record(f, row).unwrap();
                }
                drop(second);
                let raw = fs::read_to_string(log).unwrap();
                let result = Native::load(db, id, "endpoint", Some(&raw), Mode::Resolved);
                if matches!(count, 15 | 16 | 20) {
                    let (third, missing) = result.unwrap();
                    assert!(third.settled() && missing.is_empty());
                    assert_eq!(third.next, count as i64 + 1);
                    assert_eq!(third.restore_dispatches().unwrap(), 1);
                } else {
                    assert!(result.is_err());
                }
            });
        }
    }

    #[test]
    fn teardown_requires_ordered_exact_child_receipts() {
        let mut rows = vec![vec![]; 14];
        let tail = teardown();
        rows.extend(tail.iter().map(|row| serde_json::to_vec(row).unwrap()));
        resolved_tail(&rows).unwrap();
        for index in 2..6 {
            for (key, value) in [
                ("machine", json!("parent")),
                ("operation", json!(99)),
                ("extra", json!(true)),
            ] {
                let mut changed = rows.clone();
                let mut row = tail[index].clone();
                row["details"][key] = value;
                changed[14 + index] = serde_json::to_vec(&row).unwrap();
                assert!(resolved_tail(&changed).is_err());
            }
        }
        rows.swap(16, 18);
        assert!(resolved_tail(&rows).is_err());
    }

    #[test]
    fn resolved_is_distinct_from_initial_and_repair() {
        with_ledger(|mut n, f, db, log, id| {
            restore_prefix(&mut n, f);
            drop(n);
            let prefix = fs::read_to_string(log).unwrap();
            let mut second = Native::at(db, id, "endpoint", Some(&prefix)).unwrap();
            second.record(f, recovered()).unwrap();
            second.record(f, running()).unwrap();
            drop(second);
            let raw = fs::read_to_string(log).unwrap();
            let resolved = |v: &str| Native::load(db, id, "endpoint", Some(v), Mode::Resolved);
            let (third, missing) = resolved(&raw).unwrap();
            assert!(third.settled() && missing.is_empty());
            assert_eq!((third.run.generation(), third.next), (3, 17));
            drop(third);
            assert!(Native::at(db, id, "endpoint", Some(&raw)).is_err());
            assert!(Native::load(db, id, "endpoint", Some(&raw), Mode::Repair).is_err());
            assert!(resolved(&prefix).is_err());
            assert!(resolved(&raw.replace("child", "other")).is_err());
            let (mut later, _) = resolved(&raw).unwrap();
            later.record(f, event("observed", "extra", "a")).unwrap();
            drop(later);
            assert!(resolved(&fs::read_to_string(log).unwrap()).is_err());
        })
    }

    #[test]
    fn resolved_refuses_completion_from_initial_outbox_even_if_projection_is_later() {
        with_ledger(|mut n, f, db, log, id| {
            restore_prefix(&mut n, f);
            let bytes = serde_json::to_vec(&recovered()).unwrap();
            let op = n.pending["restore/a"].1.id;
            n.db.complete(&n.run, op, &bytes).unwrap();
            drop(n);
            let mut store = Journal::open(db).unwrap();
            let policy = Sha256::digest(
                json!(["native-v1", "endpoint", BUILD, tomo_inventory::RULES, IMAGE]).to_string(),
            )
            .into();
            let run = store.begin_run("tomograph-lab", id, &policy).unwrap();
            for (seq, line) in [(15, bytes), (16, serde_json::to_vec(&running()).unwrap())] {
                store.append_native(&run, seq, &line).unwrap();
                f.write_all(&line).unwrap();
                f.write_all(b"\n").unwrap();
            }
            drop(store);
            let raw = fs::read_to_string(log).unwrap();
            assert!(Native::load(db, id, "endpoint", Some(&raw), Mode::Resolved).is_err());
        })
    }

    #[test]
    fn resolved_receipt_requires_exact_identity_and_recovery_flag() {
        let mut rows = vec![vec![]; 16];
        rows[15] = serde_json::to_vec(&running()).unwrap();
        rows[14] = serde_json::to_vec(&recovered()).unwrap();
        resolved_tail(&rows).unwrap();
        let mut late = recovered();
        late["elapsed_us"] = json!(92);
        rows[14] = serde_json::to_vec(&late).unwrap();
        assert!(resolved_tail(&rows).is_err());
        for (field, value) in [
            ("recovered", json!(false)),
            ("role", json!("b")),
            ("disk", json!("other")),
            ("operation", json!(13)),
            ("machine", json!("other")),
        ] {
            let mut row = recovered();
            row["details"][field] = value;
            rows[14] = serde_json::to_vec(&row).unwrap();
            assert!(resolved_tail(&rows).is_err());
        }
    }

    #[test]
    fn only_one_whole_missing_projection_is_recoverable() {
        with_ledger(|mut n, f, db, log, id| {
            for _ in 2..14 {
                n.record(f, event("observed", "disk_ready", "a")).unwrap();
            }
            n.record(f, event("intent", "restore", "a")).unwrap();
            n.record(f, event("receipt", "restore", "a")).unwrap();
            let raw = fs::read_to_string(log).unwrap();
            let mut full = File::options().write(true).open("/dev/full").unwrap();
            assert_eq!(
                n.record(&mut full, running()).unwrap_err(),
                "receipt projection ENOSPC"
            );
            assert!(!n.settled());
            drop(n);
            assert!(Native::at(db, id, "endpoint", Some(&raw)).is_err());
            let repair =
                |prefix: &str| Native::load(db, id, "endpoint", Some(prefix), Mode::Repair);
            let last = format!("{}\n", running());
            for bad in [
                raw.trim_end().to_owned(),
                raw.replace("inventory", "other"),
                format!("{raw}{{"),
                format!("{raw}{last}"),
                format!("{raw}\n"),
            ] {
                assert!(repair(&bad).is_err());
            }
            let (resumed, missing) = repair(&raw).unwrap();
            assert_eq!(missing, last);
            assert_eq!(resumed.next, 17);
            assert!(resumed.settled());
            assert_eq!(fs::read_to_string(log).unwrap(), raw);
            drop(resumed);
            assert!(Native::at(db, id, "endpoint", Some(&format!("{raw}{missing}"))).is_ok());
        })
    }

    #[test]
    fn repair_rejects_noncanonical_or_unexpected_final_observations() {
        let valid = running().to_string();
        let mut events = vec![valid.as_bytes().to_vec(); 16];
        assert!(missing_line(&events[..15], 0).is_err());
        assert!(missing_line(&events, 32768).is_err());
        events.push(vec![]);
        assert!(missing_line(&events, 0).is_err());
        events.pop();
        for bad in [
            valid.replace("running", "stopped"),
            valid.replace("observed", "intent"),
            valid.replace("91", "-1"),
            valid.replace("91", "1.0"),
            valid.replace("91", "null"),
            valid.replace("91", "18446744073709551616"),
            valid.replacen('{', "{\"extra\":1,", 1),
            valid.replacen('{', "{\"stage\":\"intent\",", 1),
            valid.replace("child", ""),
            valid.replace("child", "a\\nb"),
            valid.replace("copy", " "),
            valid.replace(":", ":\n"),
            format!("{valid}\n"),
            "x".repeat(16385),
        ] {
            events[15] = bad.into_bytes();
            assert!(missing_line(&events, 0).is_err());
        }
    }

    #[test]
    fn failed_projection_is_terminal() {
        with_ledger(|mut n, f, db, log, id| {
            let mut ro = File::open(log).unwrap();
            assert_eq!(
                n.record(&mut ro, event("intent", "restore", "a"))
                    .unwrap_err(),
                ERROR
            );
            assert!(n.record(f, event("intent", "restore", "b")).is_err());
            drop(n);
            assert!(
                Native::at(db, id, "endpoint", Some(&fs::read_to_string(log).unwrap())).is_err()
            );
        })
    }
}
