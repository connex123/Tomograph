//! Independent P03 replay of a single-boot-disk continuity experiment.
//! The challenge is never exported. A successful check means that the recorded
//! observations agree internally, not that a platform or a digest is authentic.

pub mod bundle;
use serde::Deserialize;
use std::collections::HashSet;

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum Source {
    Synthetic,
    Recorded,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Transcript {
    schema: String,
    source: Source,
    n: u64,
    marker: String,
    point: String,
    frozen_boot: String,
    point_ready: u64,
    expired_waits: u64,
    machines: [Machine; 5],
    nonces: [String; 2],
    // Initial digest, final unmodified digest, final incremented digest.
    expected: [String; 3],
    observations: [Observation; 9],
    write_a: u64,
    write_b: u64,
    inventory: Inventory,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Machine {
    role: String,
    id: String,
    boot: String,
    copied_from: Option<String>,
    point: Option<String>,
    created: u64,
    ready: u64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Observation {
    seq: u64,
    machine: String,
    nonce: String,
    response: Response,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Response {
    status: String,
    n: u64,
    marker: String,
    #[serde(deserialize_with = "Option::deserialize")]
    sum: Option<u64>,
    #[serde(deserialize_with = "Option::deserialize")]
    digest: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Inventory {
    source: String,
    before: Vec<String>,
    after: Vec<String>,
    cleanup_complete: bool,
}

fn is_hex32(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
}

/// Validate the P03 transcript. Both synthetic and recorded inputs are offline evidence.
pub fn check(input: &str) -> Result<(), String> {
    checked(input).map(|_| ())
}

fn checked(input: &str) -> Result<Transcript, String> {
    let t: Transcript = serde_json::from_str(input).map_err(|e| e.to_string())?;
    if t.expired_waits != 0 {
        return Err("expired wait in continuity experiment".into());
    }
    if t.schema != "tomograph/continuity/v1"
        || !(1..=10_000).contains(&t.n)
        || !(1..=62).contains(&t.marker.len())
        || !t
            .marker
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
    {
        return Err("invalid transcript schema, batch size or marker".into());
    }
    let mut witnesses = HashSet::new();
    for value in t.nonces.iter().chain(&t.expected) {
        if !is_hex32(value) || !witnesses.insert(value) {
            return Err("invalid or repeated nonce or expected digest".into());
        }
    }

    let mut owned = HashSet::new();
    for id in [&t.point, &t.frozen_boot]
        .into_iter()
        .chain(t.machines.iter().flat_map(|m| [&m.id, &m.boot]))
    {
        if id.trim().is_empty() || !owned.insert(id) {
            return Err(format!("empty or reused resource ID {id}"));
        }
    }
    for (role, machine) in ["parent", "A", "B", "C", "D"].into_iter().zip(&t.machines) {
        let point = matches!(role, "A" | "B" | "D").then_some(&t.point);
        let copy = (role != "parent").then_some(&t.frozen_boot);
        if machine.role != role
            || machine.point.as_ref() != point
            || machine.copied_from.as_ref() != copy
        {
            return Err(format!("{role}: wrong role, Point or boot lineage"));
        }
        if machine.created >= machine.ready
            || (role == "parent" && machine.ready >= t.point_ready)
            || (role != "parent" && machine.created <= t.point_ready)
        {
            return Err(format!("{role}: missing or out-of-order readiness"));
        }
    }
    let obs = &t.observations;
    if obs.windows(2).any(|pair| pair[0].seq >= pair[1].seq)
        || !(obs[3].seq < t.write_a
            && t.write_a < obs[4].seq
            && obs[4].seq < t.write_b
            && t.write_b < t.machines[4].created
            && t.machines[4].created < obs[5].seq)
    {
        return Err("expected A write, B isolation check, B write, then late D creation".into());
    }
    let sum = t.n * (t.n + 1) / 2;
    // Query B between writes to detect A contaminating B before B overwrites it.
    for (i, index) in [0, 1, 2, 3, 2, 0, 1, 2, 4].into_iter().enumerate() {
        let machine = &t.machines[index];
        let o = &obs[i];
        let r = &o.response;
        let final_round = i >= 5;
        let increment = final_round && index == 1;
        let marker = match (final_round, index) {
            (true, 1) => format!("{}-A", t.marker),
            (true, 2) => format!("{}-B", t.marker),
            _ => t.marker.clone(),
        };
        let error = |reason: &str| format!("{} observation {}: {reason}", machine.role, o.seq);
        if o.machine != machine.id
            || o.seq <= machine.ready
            || o.seq <= t.point_ready
            || o.nonce != t.nonces[usize::from(final_round)]
        {
            return Err(error("incorrect machine, readiness or nonce"));
        }
        if r.n != t.n || r.marker != marker {
            return Err(error("durable input or marker mismatch"));
        }
        if index == 3 {
            if r.status != "empty" || r.sum.is_some() || r.digest.is_some() {
                return Err(error("cold boot retained volatile state"));
            }
        } else {
            let expected = &t.expected[usize::from(final_round) + usize::from(increment)];
            if r.status != "ready"
                || r.sum != Some(sum + u64::from(increment))
                || r.digest.as_ref() != Some(expected)
            {
                return Err(error("lost volatile continuity or incorrect response"));
            }
        }
    }
    let inv = &t.inventory;
    let before: HashSet<_> = inv.before.iter().collect();
    let after: HashSet<_> = inv.after.iter().collect();
    if inv.source != "external"
        || !inv.cleanup_complete
        || before.len() != inv.before.len()
        || after.len() != inv.after.len()
        || before != after
        || before
            .iter()
            .any(|id| id.trim().is_empty() || owned.contains(*id))
    {
        return Err("invalid external inventory or incomplete cleanup".into());
    }
    let mut positions = HashSet::from([t.point_ready, t.write_a, t.write_b]);
    for seq in t
        .machines
        .iter()
        .flat_map(|m| [m.created, m.ready])
        .chain(obs.iter().map(|o| o.seq))
    {
        if seq == 0 || !positions.insert(seq) {
            return Err("duplicate or zero evidence sequence".into());
        }
    }
    Ok(t)
}
