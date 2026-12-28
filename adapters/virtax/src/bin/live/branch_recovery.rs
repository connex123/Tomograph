//! Validate a branch journal before the next inspection or reconciliation.
//! No cleanup or provider access is authorized by these records alone.
use super::{Result, file_probe, platform::IMAGE, proof::answer};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;

const INVALID: &str = "invalid branch capture prefix";
const N: u64 = 317;
const SUM: u64 = N * (N + 1) / 2;

fn decode<const SIZE: usize>(s: &str) -> Result<[u8; SIZE]> {
    if s.len() != 2 * SIZE
        || !s
            .bytes()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
    {
        return Err(INVALID.into());
    }
    let mut bytes = [0; SIZE];
    for (i, byte) in bytes.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&s[i * 2..i * 2 + 2], 16).map_err(|_| INVALID)?;
    }
    Ok(bytes)
}

struct Prefix<'a> {
    rows: &'a [Value],
    next: usize,
    used: BTreeSet<&'a str>,
}

impl<'a> Prefix<'a> {
    fn field(&self, offset: usize, key: &str) -> Result<&'a str> {
        self.rows
            .get(self.next + offset)
            .and_then(|r| r["details"][key].as_str())
            .ok_or_else(|| INVALID.into())
    }

    fn fresh(&mut self, offset: usize, key: &str) -> Result<&'a str> {
        let id = self.field(offset, key)?;
        if id.is_empty()
            || id.len() > 256
            || !id.bytes().all(|b| b.is_ascii_graphic())
            || !self.used.insert(id)
        {
            return Err(INVALID.into());
        }
        Ok(id)
    }

    fn take(&mut self, stage: &str, action: &str, details: Value) -> Result<()> {
        let row = self.rows.get(self.next).ok_or(INVALID)?;
        if row["action"] != action || row["stage"] != stage || row["details"] != details {
            return Err(INVALID.into());
        }
        self.next += 1;
        Ok(())
    }

    fn operation(&mut self, action: &str, mut intent: Value, mut receipt: Value) -> Result<()> {
        let op = self.next + 1;
        intent["operation"] = json!(op);
        receipt["operation"] = json!(op);
        self.take("intent", action, intent)?;
        self.take("receipt", action, receipt)
    }

    fn disk(&mut self, role: &str, frozen: Option<&str>) -> Result<&'a str> {
        let (action, source) = match frozen {
            None => ("import_image", IMAGE),
            Some(source) => ("copy_disk", source),
        };
        let disk = self.fresh(1, "disk")?;
        self.operation(
            action,
            json!({"role":role,"source":source}),
            json!({"role":role,"disk":disk}),
        )?;
        self.take("observed", "disk_ready", json!({"role":role,"disk":disk}))?;
        Ok(disk)
    }

    fn launch(&mut self, role: &str, origin: Option<(&str, &str)>) -> Result<&'a str> {
        let disk = self.disk(role, origin.map(|(_, frozen)| frozen))?;
        let point = origin.map(|(point, _)| point);
        let machine = self.fresh(1, "machine")?;
        let restore = matches!(role, "a" | "b" | "d");
        self.operation(
            if restore { "restore" } else { "boot" },
            json!({"role":role,"disk":disk,"point":point,"restore":restore}),
            json!({"role":role,"disk":disk,"machine":machine}),
        )?;
        self.take(
            "observed",
            "running",
            json!({"role":role,"disk":disk,"machine":machine,"nics":0}),
        )?;
        Ok(machine)
    }

    fn launch_inspector(&mut self, sources: [&str; 2]) -> Result<()> {
        // One identity set covers both the proof and the inspector. The
        // attachment names must refer to copies of A and B in that order.
        let role = "inspector";
        let boot = self.disk(role, None)?;
        let left = self.disk("left", Some(sources[0]))?;
        let right = self.disk("right", Some(sources[1]))?;
        let machine = self.fresh(1, "machine")?;
        self.operation(
            "boot",
            json!({"role":role, "disk":boot,"left":left,"right":right,"point":null,"restore":false}),
            json!({"role":role,"disk":boot,"left":left,"right":right,"machine":machine}),
        )?;
        self.take(
            "observed",
            "running",
            json!({"role":role,"disk":boot,"left":left,"right":right,"machine":machine,"nics":0}),
        )
    }

    fn file_check(&mut self, scan_pin: &str, tamper: bool) -> Result<()> {
        let row = self.rows.get(self.next).ok_or(INVALID)?;
        if row["stage"] != "observed" || row["action"] != "file_check" {
            return Err(INVALID.into());
        }
        file_probe::validate_recorded(&row["details"], scan_pin, tamper)?;
        self.next += 1;
        Ok(())
    }

    fn capture(&mut self, parent: &str) -> Result<(&'a str, &'a str)> {
        let point = self.fresh(1, "point")?;
        self.operation(
            "capture",
            json!({"parent":parent}),
            json!({"parent":parent,"point":point}),
        )?;
        let frozen = self.fresh(0, "frozen_boot")?;
        self.take(
            "observed",
            "point_ready",
            json!({"point":point,"frozen_boot":frozen}),
        )?;
        Ok((point, frozen))
    }

    fn continuity(&mut self, secret: &[u8; 32]) -> Result<(Value, [&'a str; 2])> {
        let parent = self.launch("parent", None)?;
        let marker = self.field(0, "marker")?;
        decode::<16>(marker)?;
        self.take(
            "observed",
            "prepared",
            json!({"machine":parent,"n":N,"marker":marker}),
        )?;
        let origin = Some(self.capture(parent)?);
        let a = self.launch("a", origin)?;
        let b = self.launch("b", origin)?;
        let cold = self.launch("cold", origin)?;
        let first = self.field(0, "nonce")?;
        let initial = answer(secret, &decode(first)?, SUM);
        let ready = |marker: &str, sum: u64, digest: &str| {
            json!({
                "status":"ready","n":N,"marker":marker,"sum":sum,"digest":digest
            })
        };
        let empty = json!({"status":"empty","n":N,"marker":marker,"sum":null,"digest":null});
        let before = ready(marker, SUM, &initial);
        for machine in [parent, a, b, cold] {
            let response = if machine == cold { &empty } else { &before };
            self.take(
                "observed",
                "query",
                json!({"machine":machine,"nonce":first,"response":response}),
            )?;
        }
        self.take("observed", "write_a", json!({"machine":a}))?;
        self.take(
            "observed",
            "query",
            json!({"machine":b,"nonce":first,"response":before}),
        )?;
        self.take("observed", "write_b", json!({"machine":b}))?;
        let d = self.launch("d", origin)?;
        let second = self.field(0, "nonce")?;
        if first == second {
            return Err(INVALID.into());
        }
        let nonce = decode(second)?;
        let unchanged = answer(secret, &nonce, SUM);
        let changed = answer(secret, &nonce, SUM + 1);
        for (machine, response) in [
            (parent, ready(marker, SUM, &unchanged)),
            (a, ready(&format!("{marker}-A"), SUM + 1, &changed)),
            (b, ready(&format!("{marker}-B"), SUM, &unchanged)),
            (d, ready(marker, SUM, &unchanged)),
        ] {
            self.take(
                "observed",
                "query",
                json!({"machine":machine,"nonce":second,"response":response}),
            )?;
        }
        self.take(
            "observed",
            "cold_final",
            json!({"machine":cold,"nonce":second,"response":empty}),
        )?;
        let header = json!({"schema":"tomograph/continuity/v1","source":"recorded","n":N,
            "marker":marker,"nonces":[first,second],"expired_waits":0,
            "expected":[initial,unchanged,changed]});
        Ok((header, [a, b]))
    }
}

pub(super) fn parse(
    raw: &str,
    worker_pin: &str,
    scan_pin: &str,
    tamper: bool,
    secret: &[u8; 32],
) -> Result<(Vec<Value>, Value)> {
    parse_prefix(raw, worker_pin, scan_pin, tamper, secret, 56)
}

/// The running observation proves neither scanner liveness nor completion.
/// This prefix can only identify the inspector that must be retired.
pub(super) fn parse_unfinished(
    raw: &str,
    worker_pin: &str,
    scan_pin: &str,
    tamper: bool,
    secret: &[u8; 32],
) -> Result<(Vec<Value>, Value)> {
    parse_prefix(raw, worker_pin, scan_pin, tamper, secret, 68)
}

/// A pending stop requires fresh evidence of a stopped, still attached VM.
pub(super) fn parse_pending_stop(
    raw: &str,
    worker_pin: &str,
    scan_pin: &str,
    tamper: bool,
    secret: &[u8; 32],
) -> Result<(Vec<Value>, Value)> {
    parse_prefix(raw, worker_pin, scan_pin, tamper, secret, 70)
}

/// The stop is confirmed but the removal has no recorded outcome. Only
/// reconciliation of the original dispatch is legal at this boundary.
pub(super) fn parse_pending_retirement(
    raw: &str,
    worker_pin: &str,
    scan_pin: &str,
    tamper: bool,
    secret: &[u8; 32],
) -> Result<(Vec<Value>, Value)> {
    parse_prefix(raw, worker_pin, scan_pin, tamper, secret, 72)
}

/// The second writer stopped and removed only the first inspector. Its
/// three disks are still owned, and no disk removal has been dispatched.
pub(super) fn parse_retirement(
    raw: &str,
    worker_pin: &str,
    scan_pin: &str,
    tamper: bool,
    secret: &[u8; 32],
) -> Result<(Vec<Value>, Value)> {
    parse_prefix(raw, worker_pin, scan_pin, tamper, secret, 73)
}

/// The journal must end at a disk intent. Earlier removals may have
/// recovered receipts, each with its own writer in the native ledger.
pub(super) fn parse_pending_disk(
    raw: &str,
    worker_pin: &str,
    scan_pin: &str,
    tamper: bool,
    secret: &[u8; 32],
) -> Result<(Vec<Value>, Value)> {
    let count = raw.lines().take(79).count();
    if !matches!(count, 74 | 76 | 78) {
        return Err(INVALID.into());
    }
    parse_prefix(raw, worker_pin, scan_pin, tamper, secret, count)
}

fn retirement_receipt(tail: &mut Prefix<'_>, action: &str) -> Result<()> {
    let mut details = tail.rows[tail.next - 1]["details"].clone();
    if tail.rows.get(tail.next).ok_or(INVALID)?["details"]["recovered"] == true {
        details["recovered"] = json!(true);
        details[if action == "stop" {
            "stopped_reads"
        } else {
            "absent_reads"
        }] = json!(2);
    }
    tail.take("receipt", action, details)
}

pub(super) fn validate_pending_disk_tail(trace: &[Value]) -> Result<()> {
    if !matches!(trace.len(), 74 | 76 | 78) {
        return Err(INVALID.into());
    }
    let mut tail = retirement_intent(trace)?;
    retirement_receipt(&mut tail, "remove_machine")?;
    for role in ["right", "left", "disk"] {
        let id = trace[67]["details"][role]
            .as_str()
            .filter(|id| !id.is_empty())
            .ok_or(INVALID)?;
        tail.take(
            "intent",
            "remove_disk",
            json!({"id":id,"operation":tail.next+1}),
        )?;
        if tail.next == trace.len() {
            return Ok(());
        }
        retirement_receipt(&mut tail, "remove_disk")?;
    }
    Err(INVALID.into())
}

/// The journal alone cannot establish that the removal succeeded.
pub(super) fn validate_pending_retirement_tail(trace: &[Value]) -> Result<()> {
    if trace.len() != 72 {
        return Err(INVALID.into());
    }
    retirement_intent(trace).map(|_| ())
}

/// The ordinary 73-event path always requires the original receipt.
pub(super) fn validate_retirement_tail(trace: &[Value]) -> Result<()> {
    if trace.len() != 73 {
        return Err(INVALID.into());
    }
    let mut tail = retirement_intent(trace)?;
    tail.take("receipt", "remove_machine", trace[71]["details"].clone())
}

pub(super) fn validate_pending_stop_tail(trace: &[Value]) -> Result<()> {
    if trace.len() != 70 {
        return Err(INVALID.into());
    }
    stop_intent(trace).map(|_| ())
}

fn stop_intent(trace: &[Value]) -> Result<Prefix<'_>> {
    let running = &trace[67];
    let id = running["details"]["machine"].as_str().ok_or(INVALID)?;
    if id.is_empty()
        || running["stage"] != "observed"
        || running["action"] != "running"
        || running["details"]["role"] != "inspector"
    {
        return Err(INVALID.into());
    }
    let mut tail = Prefix {
        rows: trace,
        next: 68,
        used: BTreeSet::new(),
    };
    tail.take(
        "observed",
        "scan_abandoned",
        json!({"machine":id,"round":1}),
    )?;
    tail.take("intent", "stop", json!({"machine":id,"operation":70}))?;
    Ok(tail)
}

fn retirement_intent(trace: &[Value]) -> Result<Prefix<'_>> {
    let mut tail = stop_intent(trace)?;
    if trace.len() == 73 {
        // The confirmed-removal restart uses a single retirement writer.
        tail.take("receipt", "stop", trace[69]["details"].clone())?;
    } else {
        retirement_receipt(&mut tail, "stop")?;
    }
    let id = &trace[67]["details"]["machine"];
    tail.take(
        "intent",
        "remove_machine",
        json!({"machine":id,"operation":72}),
    )?;
    Ok(tail)
}

pub(super) fn parse_inspected(
    raw: &str,
    worker_pin: &str,
    scan_pin: &str,
    tamper: bool,
    secret: &[u8; 32],
) -> Result<(Vec<Value>, Value)> {
    parse_prefix(raw, worker_pin, scan_pin, tamper, secret, 69)
}

fn decode_rows(raw: &str, count: usize) -> Result<Vec<Value>> {
    let mut rows = Vec::with_capacity(count);
    let mut elapsed = 0;
    for line in raw.split_terminator('\n') {
        let row: Value = serde_json::from_str(line).map_err(|_| INVALID)?;
        // Writer clocks restart only at abandonment and reconciled receipts.
        // The exact receipt and corresponding writer change are checked below
        // and by the native ledger respectively.
        if count >= 70
            && (rows.len() == 68
                || matches!(rows.len(), 70 | 72 | 74 | 76) && row["details"]["recovered"] == true)
        {
            elapsed = 0;
        }
        let time = row["elapsed_us"].as_u64().ok_or(INVALID)?;
        // Reject duplicate keys, noncanonical representations and extra fields.
        if row.as_object().is_none_or(|obj| obj.len() != 4)
            || time < elapsed
            || time >= 1 << 53
            || row.to_string().as_bytes() != line.as_bytes()
        {
            return Err(INVALID.into());
        }
        elapsed = time;
        rows.push(row);
    }
    Ok(rows)
}

pub(super) fn held_prefix(raw: &str, n: u32, pin: &str, secret: &[u8; 32]) -> Result<Vec<Value>> {
    if raw.len() > 16384 || !raw.ends_with('\n') || raw.lines().count() != 10 {
        return Err(INVALID.into());
    }
    decode::<32>(pin)?;
    let rows = decode_rows(raw, 10)?;
    let mut prefix = Prefix {
        rows: &rows,
        next: 0,
        used: BTreeSet::new(),
    };
    let token = prefix.field(0, "run_token")?;
    decode::<16>(token)?;
    prefix.take(
        "observed",
        "inventory",
        json!({"build":"8c7846ee18fee6db","rules":10,"empty_reads":2,"run_token":token}),
    )?;
    let parent = prefix.launch("parent", None)?;
    let boot = rows[6]["details"]["disk"].as_str().ok_or(INVALID)?;
    let marker = super::checkpoint::recovery_marker(token, secret);
    prefix.take(
        "observed",
        "prepared",
        json!({"machine":parent,"marker":marker,"n":n}),
    )?;
    let barrier = super::checkpoint::barrier_id(&marker, n, parent, boot, pin);
    let sum = u64::from(n) * (u64::from(n) + 1) / 2;
    prefix.take("observed","checkpoint_held",json!({"machine":parent,"boot":boot,"generation":1,"capture":10,"worker":pin,"barrier":barrier,
        "ack":{"status":"held","barrier":barrier,"n":n,"marker":marker,"sum":sum,"flushed":true}}))?;
    prefix.take("intent", "capture", json!({"parent":parent,"operation":10}))?;
    Ok(rows)
}

fn parse_prefix(
    raw: &str,
    worker_pin: &str,
    scan_pin: &str,
    tamper: bool,
    secret: &[u8; 32],
    count: usize,
) -> Result<(Vec<Value>, Value)> {
    if raw.len() > 32768
        || !raw.ends_with('\n')
        || raw.lines().count() != count
        || worker_pin == scan_pin
    {
        return Err(INVALID.into());
    }
    decode::<32>(worker_pin)?;
    decode::<32>(scan_pin)?;
    let rows = decode_rows(raw, count)?;
    let mut prefix = Prefix {
        rows: &rows,
        next: 0,
        used: BTreeSet::new(),
    };
    let token = prefix.field(0, "run_token")?;
    decode::<16>(token)?;
    prefix.take(
        "observed",
        "inventory",
        json!({"build":"8c7846ee18fee6db","rules":10,"empty_reads":2,"run_token":token}),
    )?;
    let (header, [a, b]) = prefix.continuity(secret)?;
    prefix.take(
        "observed",
        "branch_plan",
        json!({"worker_sha256":worker_pin,"scanner_sha256":scan_pin,"tamper":tamper}),
    )?;
    let mut sources = ["", ""];
    for (source_disk, (role, machine, side)) in sources
        .iter_mut()
        .zip([("a", a, "left"), ("b", b, "right")])
    {
        let (source, test) = file_probe::fixture(side, tamper)?;
        let hash = |data: &str| format!("{:x}", Sha256::digest(data.as_bytes()));
        prefix.take(
            "observed",
            "branch_ready",
            json!({"role":role,"machine":machine,"side":side,
            "source_sha256":hash(source),"test_sha256":hash(test)}),
        )?;
        *source_disk = prefix.capture(machine)?.1;
    }
    if count >= 68 {
        prefix.launch_inspector(sources)?;
    }
    if count == 69 {
        prefix.file_check(scan_pin, tamper)?;
    }
    match (count, prefix.next) {
        (70, 68) => validate_pending_stop_tail(&rows)?,
        (72, 68) => validate_pending_retirement_tail(&rows)?,
        (73, 68) => validate_retirement_tail(&rows)?,
        (74 | 76 | 78, 68) => validate_pending_disk_tail(&rows)?,
        (_, consumed) if consumed == rows.len() => {}
        _ => return Err(INVALID.into()),
    }
    Ok((rows, header))
}

#[cfg(test)]
mod tests {
    use super::*;

    const WORKER: &str = "21607ea668593fed464d241f083b74b2d8289337707aadf30c9fdf839d7f9e38";
    const SCANNER: &str = "cf79cebd9d0f8cf9f60b15d0a31d3d9c9321c352cc3c78bd58512a911498c744";

    fn recording(tamper: bool) -> (Vec<Value>, [u8; 32]) {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/removal.json"
        ))
        .unwrap();
        let pair = include_str!("../../../../../docs/runs/branch-grade/removal.hex").trim();
        let (arm, secret) = if tamper {
            ("negative", &pair[64..])
        } else {
            ("positive", &pair[..64])
        };
        (
            bundle[arm].as_array().unwrap().clone(),
            decode(secret).unwrap(),
        )
    }

    fn log(rows: &[Value]) -> String {
        rows.iter().map(|r| format!("{r}\n")).collect()
    }

    #[test]
    fn both_captures_recover_the_original_worker_witness() {
        for tamper in [false, true] {
            let (trace, secret) = recording(tamper);
            let raw = log(&trace[..56]);
            let (rows, header) = parse(&raw, WORKER, SCANNER, tamper, &secret).unwrap();
            assert_eq!(rows, trace[..56]);
            super::super::proof::verify_branch(header, &trace).unwrap();
            assert!(parse(&raw, WORKER, SCANNER, !tamper, &secret).is_err());
            assert!(parse(&raw, SCANNER, WORKER, tamper, &secret).is_err());
            assert!(parse(&raw, WORKER, SCANNER, tamper, &[0; 32]).is_err());
        }
    }

    #[test]
    fn first_inspection_reuses_the_original_proof_and_both_captures() {
        for tamper in [false, true] {
            let (trace, secret) = recording(tamper);
            let raw = log(&trace[..69]);
            let (rows, header) = parse_inspected(&raw, WORKER, SCANNER, tamper, &secret).unwrap();
            assert_eq!(rows, trace[..69]);
            let (_, original) =
                parse(&log(&trace[..56]), WORKER, SCANNER, tamper, &secret).unwrap();
            assert_eq!(original, header);
            assert!(parse(&raw, WORKER, SCANNER, tamper, &secret).is_err());
            assert!(parse_inspected(&raw, WORKER, SCANNER, tamper, &[0; 32]).is_err());
            assert!(parse_inspected(&raw, WORKER, SCANNER, !tamper, &secret).is_err());
        }
    }

    #[test]
    fn unfinished_inspection_requires_exact_launch_and_no_result() {
        for tamper in [false, true] {
            let (trace, secret) = recording(tamper);
            let raw = log(&trace[..68]);
            let parse = |raw: &str| parse_unfinished(raw, WORKER, SCANNER, tamper, &secret);
            let (rows, header) = parse(&raw).unwrap();
            assert_eq!(rows, trace[..68]);
            super::super::proof::verify_branch(header, &trace).unwrap();
            for count in [56, 67, 69, 70] {
                assert!(parse(&log(&trace[..count])).is_err());
            }
            assert!(parse(raw.trim_end()).is_err());
            assert!(parse_unfinished(&raw, WORKER, SCANNER, tamper, &[0; 32]).is_err());
            assert!(parse_unfinished(&raw, WORKER, SCANNER, !tamper, &secret).is_err());
            assert!(parse_unfinished(&raw, SCANNER, WORKER, tamper, &secret).is_err());
        }
    }

    #[test]
    fn pending_stop_requires_the_original_inspector_and_two_stopped_reads_to_continue() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/unfinished.json"
        ))
        .unwrap();
        let pair = include_str!("../../../../../docs/runs/branch-grade/unfinished.hex").trim();
        for (arm, tamper, input) in [
            ("positive", false, &pair[..64]),
            ("negative", true, &pair[64..]),
        ] {
            let secret = decode(input).unwrap();
            let trace = bundle[arm].as_array().unwrap();
            let scanner = trace[47]["details"]["scanner_sha256"].as_str().unwrap();
            let parse =
                |rows: &[Value]| parse_pending_stop(&log(rows), WORKER, scanner, tamper, &secret);
            let mut rows = trace[..73].to_vec();
            assert!(parse(&rows[..70]).is_err());
            rows[68]
                .as_object_mut()
                .unwrap()
                .remove("writer_generation");
            for n in [68, 69, 71, 72, 73] {
                assert!(parse(&rows[..n]).is_err());
                assert!(validate_pending_stop_tail(&rows[..n]).is_err());
            }
            let (parsed, header) = parse(&rows[..70]).unwrap();
            assert_eq!(parsed, rows[..70]);
            super::super::proof::verify_branch(header, trace).unwrap();
            for (index, key, value) in [
                (68, "round", json!(2)),
                (69, "operation", json!(72)),
                (69, "machine", json!("r06")),
                (69, "recovered", json!(true)),
            ] {
                let mut wrong = rows[..70].to_vec();
                wrong[index]["details"][key] = value;
                assert!(parse(&wrong).is_err());
            }
            rows[70]["elapsed_us"] = json!(0);
            rows[70]["details"]["recovered"] = json!(true);
            rows[70]["details"]["stopped_reads"] = json!(2);
            let pending = |rows: &[Value]| {
                parse_pending_retirement(&log(rows), WORKER, scanner, tamper, &secret)
            };
            assert_eq!(pending(&rows[..72]).unwrap().0, rows[..72]);
            assert!(validate_retirement_tail(&rows).is_err());
            for (key, value) in [
                ("stopped_reads", json!(1)),
                ("absent_reads", json!(2)),
                ("recovered", json!(1)),
                ("machine", json!("r06")),
            ] {
                let mut wrong = rows[..72].to_vec();
                wrong[70]["details"][key] = value;
                assert!(pending(&wrong).is_err());
            }
        }
    }

    #[test]
    fn pending_retirement_requires_a_confirmed_stop_and_only_the_removal_intent() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/unfinished.json"
        ))
        .unwrap();
        let pair = include_str!("../../../../../docs/runs/branch-grade/unfinished.hex").trim();
        for (arm, tamper, input) in [
            ("positive", false, &pair[..64]),
            ("negative", true, &pair[64..]),
        ] {
            let secret = decode(input).unwrap();
            let trace = bundle[arm].as_array().unwrap();
            let scanner = trace[47]["details"]["scanner_sha256"].as_str().unwrap();
            let parse = |raw: &str| parse_pending_retirement(raw, WORKER, scanner, tamper, &secret);
            let mut rows = trace[..73].to_vec();
            assert!(parse(&log(&rows[..72])).is_err());
            rows[68]
                .as_object_mut()
                .unwrap()
                .remove("writer_generation");
            for n in [68, 69, 70, 71, 73] {
                assert!(parse(&log(&rows[..n])).is_err());
                assert!(validate_pending_retirement_tail(&rows[..n]).is_err());
            }
            rows.truncate(72);
            let raw = log(&rows);
            let (parsed, header) = parse(&raw).unwrap();
            assert_eq!(parsed, rows);
            super::super::proof::verify_branch(header, trace).unwrap();
            assert!(parse(raw.trim_end()).is_err());
            assert!(parse_pending_retirement(&raw, WORKER, scanner, !tamper, &secret).is_err());
            assert!(parse_pending_retirement(&raw, WORKER, scanner, tamper, &[0; 32]).is_err());
            for index in 68..72 {
                let mut wrong = rows.clone();
                wrong[index]["details"]["machine"] = rows[6]["details"]["machine"].clone();
                assert!(parse(&log(&wrong)).is_err());
            }
            for (index, key, bad) in [
                (68, "round", json!(2)),
                (69, "operation", json!(72)),
                (70, "operation", json!(71)),
                (71, "operation", json!(70)),
                (71, "recovered", json!(true)),
            ] {
                let mut wrong = rows.clone();
                wrong[index]["details"][key] = bad;
                assert!(parse(&log(&wrong)).is_err());
            }
            for (index, key, bad) in [
                (70, "stage", json!("intent")),
                (71, "stage", json!("receipt")),
                (71, "action", json!("remove_disk")),
                (71, "elapsed_us", json!(0)),
            ] {
                let mut wrong = rows.clone();
                wrong[index][key] = bad;
                assert!(parse(&log(&wrong)).is_err());
            }
        }
    }

    #[test]
    fn pending_right_disk_requires_exact_retirement_and_intent() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/unfinished.json"
        ))
        .unwrap();
        let pair = include_str!("../../../../../docs/runs/branch-grade/unfinished.hex").trim();
        for (arm, tamper, input) in [
            ("positive", false, &pair[..64]),
            ("negative", true, &pair[64..]),
        ] {
            let secret = decode(input).unwrap();
            let trace = bundle[arm].as_array().unwrap();
            let scanner = trace[47]["details"]["scanner_sha256"].as_str().unwrap();
            let parse =
                |rows: &[Value]| parse_pending_disk(&log(rows), WORKER, scanner, tamper, &secret);
            let mut rows = trace[..75].to_vec();
            assert!(parse(&rows[..74]).is_err());
            rows[68]
                .as_object_mut()
                .unwrap()
                .remove("writer_generation");
            for count in [72, 73, 75] {
                assert!(parse(&rows[..count]).is_err());
                assert!(validate_pending_disk_tail(&rows[..count]).is_err());
            }
            rows.truncate(74);
            let (parsed, header) = parse(&rows).unwrap();
            assert_eq!(parsed, rows);
            super::super::proof::verify_branch(header, trace).unwrap();
            for (index, key, value) in [
                (72, "stage", json!("reconciled")),
                (73, "stage", json!("receipt")),
                (73, "action", json!("remove_machine")),
                (73, "elapsed_us", json!(0)),
            ] {
                let mut wrong = rows.clone();
                wrong[index][key] = value;
                assert!(parse(&wrong).is_err());
            }
            for (key, value) in [
                ("id", json!("r17")),
                ("id", json!("r18")),
                ("id", json!("r20")),
                ("operation", json!(72)),
                ("extra", json!(false)),
            ] {
                let mut wrong = rows.clone();
                wrong[73]["details"][key] = value;
                assert!(parse(&wrong).is_err());
            }
        }
    }

    #[test]
    fn every_pending_disk_accepts_only_the_matching_prior_receipts() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/unfinished.json"
        ))
        .unwrap();
        let pair = include_str!("../../../../../docs/runs/branch-grade/unfinished.hex").trim();
        for (arm, tamper, input) in [
            ("positive", false, &pair[..64]),
            ("negative", true, &pair[64..]),
        ] {
            let secret = decode(input).unwrap();
            let trace = bundle[arm].as_array().unwrap();
            let scanner = trace[47]["details"]["scanner_sha256"].as_str().unwrap();
            let parse =
                |rows: &[Value]| parse_pending_disk(&log(rows), WORKER, scanner, tamper, &secret);
            let mut base = trace[..79].to_vec();
            base[68]
                .as_object_mut()
                .unwrap()
                .remove("writer_generation");
            for cut in [74, 76, 78] {
                assert!(parse(&base[..cut + 1]).is_err());
                let receipts: Vec<_> = (70..cut).step_by(2).collect();
                for mask in 0..(1 << receipts.len()) {
                    let mut rows = base[..cut].to_vec();
                    for (bit, &i) in receipts.iter().enumerate() {
                        if mask & (1 << bit) != 0 {
                            rows[i]["details"]["recovered"] = json!(true);
                            rows[i]["details"][if i == 70 {
                                "stopped_reads"
                            } else {
                                "absent_reads"
                            }] = json!(2);
                            rows[i]["elapsed_us"] = json!(0);
                        }
                    }
                    assert_eq!(parse(&rows).unwrap().0, rows);
                    for &i in &receipts {
                        for (field, value) in [
                            ("recovered", json!(false)),
                            ("absent_reads", json!(1)),
                            ("operation", json!(71)),
                            ("extra", json!(true)),
                        ] {
                            let mut bad = rows.clone();
                            bad[i]["details"][field] = value;
                            assert!(validate_pending_disk_tail(&bad).is_err());
                        }
                    }
                }
                for i in (73..cut).step_by(2) {
                    let mut wrong = base[..cut].to_vec();
                    wrong[i]["details"]["id"] = json!("r20");
                    if i + 1 < cut {
                        wrong[i + 1]["details"]["id"] = json!("r20");
                    }
                    assert!(parse(&wrong).is_err());
                }
                let mut wrong = base[..cut].to_vec();
                wrong[cut - 2]["elapsed_us"] = json!(0);
                assert!(parse(&wrong).is_err());
                wrong[cut - 2]["details"]["recovered"] = json!(true);
                assert!(parse(&wrong).is_err());
            }
        }
    }

    #[test]
    fn retirement_requires_abandonment_and_two_confirmed_operations() {
        let bundle: Value = serde_json::from_str(include_str!(
            "../../../../../docs/runs/branch-grade/unfinished.json"
        ))
        .unwrap();
        let pair = include_str!("../../../../../docs/runs/branch-grade/unfinished.hex").trim();
        for (arm, tamper, input) in [
            ("positive", false, &pair[..64]),
            ("negative", true, &pair[64..]),
        ] {
            let secret = decode(input).unwrap();
            let trace = bundle[arm].as_array().unwrap();
            let scanner = trace[47]["details"]["scanner_sha256"].as_str().unwrap();
            let parse =
                |rows: &[Value]| parse_retirement(&log(rows), WORKER, scanner, tamper, &secret);
            let mut rows = trace[..74].to_vec();
            // Private writer changes live in SQLite, never in JSONL.
            assert!(parse(&rows[..73]).is_err());
            rows[68]
                .as_object_mut()
                .unwrap()
                .remove("writer_generation");
            for count in [68, 69, 70, 71, 72, 74] {
                assert!(parse(&rows[..count]).is_err());
            }
            rows.truncate(73);
            assert!(rows[68]["elapsed_us"].as_u64() < rows[67]["elapsed_us"].as_u64());
            let (parsed, header) = parse(&rows).unwrap();
            assert_eq!(parsed, rows);
            super::super::proof::verify_branch(header, trace).unwrap();
            for n in 68..73 {
                let mut wrong = rows.clone();
                wrong[n]["details"]["machine"] = rows[6]["details"]["machine"].clone();
                assert!(parse(&wrong).is_err());
                if n > 68 {
                    let mut wrong = rows.clone();
                    wrong[n]["details"]["operation"] = json!(71);
                    assert!(parse(&wrong).is_err());
                }
            }
            for n in [67, 69, 72] {
                let mut reversed = rows.clone();
                reversed[n]["elapsed_us"] = json!(0);
                assert!(parse(&reversed).is_err());
            }
            let mut wrong = rows.clone();
            wrong[68]["details"]["round"] = json!(2);
            assert!(parse(&wrong).is_err());
            let mut wrong = rows.clone();
            wrong[72]["action"] = json!("remove_disk");
            assert!(parse(&wrong).is_err());
            let mut wrong = rows.clone();
            wrong[70]["stage"] = json!("intent");
            assert!(parse(&wrong).is_err());
            assert!(parse_retirement(&log(&rows), WORKER, scanner, !tamper, &secret).is_err());
            assert!(parse_retirement(&log(&rows), WORKER, scanner, tamper, &[0; 32]).is_err());
        }
    }

    #[test]
    fn require_exact_inspector_identity_and_ordered_scan() {
        let (rows, secret) = recording(false);
        let refused =
            |raw: &str| assert!(parse_inspected(raw, WORKER, SCANNER, false, &secret).is_err());
        for count in [56, 68, 70, 82] {
            refused(&log(&rows[..count]));
        }
        let raw = log(&rows[..69]);
        refused(raw.trim_end());
        refused(&raw.replace("\"round\":1", "\"round\":1,\"round\":1"));
        for (seq, key, bad) in [
            (57, "source", json!("other")),
            (58, "disk", json!("r14")),
            (59, "role", json!("inspector2")),
            (60, "source", json!("r04")),
            (61, "operation", json!(57)),
            (62, "disk", json!("r19")),
            (63, "source", json!("r14")),
            (64, "disk", json!("r18")),
            (65, "role", json!("left")),
            (66, "left", json!("r19")),
            (67, "right", json!("r18")),
            (68, "nics", json!(1)),
            (69, "scanner_sha256", json!(WORKER)),
            (69, "round", json!(2)),
        ] {
            let mut changed = rows[..69].to_vec();
            changed[seq - 1]["details"][key] = bad;
            refused(&log(&changed));
            if seq <= 68 {
                assert!(
                    parse_unfinished(&log(&changed[..68]), WORKER, SCANNER, false, &secret)
                        .is_err()
                );
            }
        }
        let mut changed = rows[..69].to_vec();
        changed[56]["elapsed_us"] = json!(0);
        refused(&log(&changed));
        let mut changed = rows[..69].to_vec();
        for row in &mut changed[66..68] {
            row["details"]["machine"] = rows[16]["details"]["machine"].clone();
        }
        refused(&log(&changed));
        let mut changed = rows[..69].to_vec();
        changed[68]["details"]["files"]["right"]["test"] = json!("tampered");
        refused(&log(&changed));
    }

    #[test]
    fn only_an_exact_journal_at_the_capture_boundary_is_admitted() {
        let (rows, secret) = recording(false);
        let raw = log(&rows[..56]);
        for invalid in [
            log(&rows[..55]),
            log(&rows[..57]),
            raw.trim_end().to_owned(),
            raw.replacen('{', "{ ", 1),
            raw.replacen('{', "{\"stage\":\"observed\",", 1),
            raw.replacen("\"n\":317", "\"n\":317,\"n\":317", 1),
        ] {
            assert!(parse(&invalid, WORKER, SCANNER, false, &secret).is_err());
        }
        for (seq, key, wrong) in [
            (1, "rules", json!(9)),
            (2, "source", json!("other")),
            (5, "operation", json!(2)),
            (12, "source", json!("r14")),
            (16, "machine", json!("r08")),
            (27, "restore", json!(true)),
            (34, "machine", json!("r08")),
            (41, "disk", json!("r01")),
            (47, "nonce", rows[29]["details"]["nonce"].clone()),
            (49, "source_sha256", json!("0".repeat(64))),
            (50, "parent", json!("r08")),
            (53, "test_sha256", json!("f".repeat(64))),
            (55, "operation", json!(50)),
            (56, "frozen_boot", json!("r14")),
            (56, "frozen_boot", json!("r06")),
        ] {
            let mut changed = rows[..56].to_vec();
            changed[seq - 1]["details"][key] = wrong;
            assert!(
                parse(&log(&changed), WORKER, SCANNER, false, &secret).is_err(),
                "event {seq}"
            );
        }
        let mut changed = rows[..56].to_vec();
        changed[43]["details"]["response"]["sum"] = json!(50403);
        assert!(parse(&log(&changed), WORKER, SCANNER, false, &secret).is_err());
        let mut changed = rows[..56].to_vec();
        changed[55]["elapsed_us"] = json!(0);
        assert!(parse(&log(&changed), WORKER, SCANNER, false, &secret).is_err());
    }
}
