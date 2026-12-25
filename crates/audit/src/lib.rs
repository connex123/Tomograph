//! R3 offline inventory comparison. No network, mutations or apply mode.
use serde::{
    Deserialize, Deserializer,
    de::{self, MapAccess, Visitor},
};
use serde_json::json;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Deserialize, Debug, PartialEq, Eq)]
#[serde(tag = "kind", rename_all = "lowercase", deny_unknown_fields)]
enum Resource {
    Machine {
        phase: String,
        disks: Vec<String>,
        networks: Vec<String>,
    },
    Disk {
        state: String,
    },
    Network {},
    Point {
        state: String,
        source: String,
        frozen_disks: Vec<String>,
    },
}
impl Resource {
    fn kind(&self) -> &'static str {
        match self {
            Self::Machine { .. } => "machine",
            Self::Disk { .. } => "disk",
            Self::Network {} => "network",
            Self::Point { .. } => "point",
        }
    }
}

type Rows = BTreeMap<String, Resource>;

// An ordinary serde map silently overwrites repeated keys.
fn rows<'de, D: Deserializer<'de>>(d: D) -> Result<Rows, D::Error> {
    struct Unique;
    impl<'de> Visitor<'de> for Unique {
        type Value = Rows;
        fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            f.write_str("unique inventory IDs")
        }
        fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Rows, A::Error> {
            let mut out = Rows::new();
            while let Some((id, row)) = map.next_entry::<String, Resource>()? {
                if id.trim().is_empty() || out.insert(id, row).is_some() {
                    return Err(de::Error::custom("blank or duplicate inventory ID"));
                }
            }
            Ok(out)
        }
    }
    d.deserialize_map(Unique)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Snapshot {
    schema: String,
    sdk: String,
    build: String,
    rules: u32,
    atomic: bool,
    ownership_verified: bool,
    #[serde(deserialize_with = "rows")]
    resources: Rows,
}

#[derive(Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Claim {
    id: String,
    kind: String,
    deployment: String,
    run: String,
    generation: u64,
    operation: u64,
    token: String,
    spec: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    schema: String,
    deployment: String,
    run: String,
    generation: u64,
    observed_generation: u64,
    complete: bool,
    baseline: Option<Snapshot>,
    current: Option<Snapshot>,
    intents: Vec<Claim>,
    owners: Vec<Claim>,
    holds: Vec<String>,
}

/// Compare two inventory snapshots plus separately supplied creation evidence.
/// Invalid encoding is an error. Ambiguity emits an incomplete report with an empty plan.
pub fn audit(input: &str) -> Result<String, String> {
    let doc: Input = serde_json::from_str(input).map_err(|e| e.to_string())?;
    if doc.schema != "tomo.audit.v1"
        || doc.run.trim().is_empty()
        || doc.deployment.trim().is_empty()
    {
        return Err("invalid audit schema or scope".into());
    }
    let mut issues = BTreeSet::new();
    let mut protected = BTreeMap::new();
    let mut plan = vec![];
    if !doc.complete {
        issues.insert("incomplete enumeration or timeout".to_owned());
    }
    if doc.generation == 0 || doc.generation != doc.observed_generation {
        issues.insert("stale controller generation".to_owned());
    }
    if let (Some(base), Some(now)) = (&doc.baseline, &doc.current) {
        if base.schema != "tomo.inventory.v1"
            || base.schema != now.schema
            || base.sdk != now.sdk
            || !matches!(base.sdk.as_str(), "0.1.15" | "0.1.21")
            || base.build.trim().is_empty()
            || base.build != now.build
            || base.rules != now.rules
            || base.atomic != now.atomic
            || base.ownership_verified != now.ownership_verified
        {
            issues.insert("incompatible snapshots".to_owned());
        }
        let rows = &now.resources;
        for (id, row) in &base.resources {
            if rows.get(id) != Some(row) {
                issues.insert(format!("{id}: baseline resource changed or missing"));
            }
            protected.insert(id, "baseline");
        }
        for id in &doc.holds {
            if !rows.contains_key(id) {
                issues.insert(format!("{id}: missing hold"));
            }
            protected.insert(id, "hold");
        }
        let mut frozen = BTreeMap::new();
        for (id, row) in rows {
            match row {
                Resource::Point {
                    frozen_disks,
                    state,
                    source,
                } => {
                    if source.trim().is_empty() || state != "ready" || frozen_disks.is_empty() {
                        issues.insert(format!("{id}: unresolved Point"));
                    }
                    for disk in frozen_disks {
                        if !matches!(rows.get(disk), Some(Resource::Disk { .. }))
                            || frozen.insert(disk, id).is_some()
                            || base.resources.contains_key(id) != base.resources.contains_key(disk)
                        {
                            issues.insert(format!("{id}: ambiguous frozen disk {disk}"));
                        }
                        if protected.contains_key(disk) {
                            protected.insert(id, "protected frozen disk");
                        }
                    }
                }
                Resource::Machine {
                    phase,
                    disks,
                    networks,
                } => {
                    if phase != "stopped" {
                        protected.entry(id).or_insert("machine not stopped");
                    }
                    for (ids, kind) in [(disks, "disk"), (networks, "network")] {
                        for dep in ids {
                            // A later creation cannot repair a gap in the baseline
                            // inventory. Resolve protected edges in both snapshots.
                            if rows.get(dep).map(Resource::kind) != Some(kind)
                                || (base.resources.contains_key(id)
                                    && base.resources.get(dep).map(Resource::kind) != Some(kind))
                            {
                                issues.insert(format!("{id}: unresolved {kind} {dep}"));
                            }
                            if protected.contains_key(id) {
                                protected.entry(dep).or_insert("protected consumer");
                            }
                        }
                    }
                }
                Resource::Disk { state } if state != "ready" => {
                    issues.insert(format!("{id}: disk not ready"));
                }
                _ => {}
            }
        }
        for (disk, point) in &frozen {
            if protected.contains_key(point) {
                protected.insert(*disk, "Point managed");
            }
        }
        for (id, row) in rows {
            if let Resource::Machine { disks, .. } = row {
                for disk in disks {
                    if frozen.contains_key(disk) {
                        issues.insert(format!("{id}: attached frozen disk {disk}"));
                    }
                }
            }
        }
        let mut evidence = vec![];
        for claims in [&doc.intents, &doc.owners] {
            let mut ops = BTreeSet::new();
            let mut tokens = BTreeSet::new();
            let mut index = BTreeMap::new();
            for c in claims {
                if c.deployment != doc.deployment
                    || c.run != doc.run
                    || c.generation != doc.generation
                    || c.operation == 0
                    || !ops.insert(c.operation)
                    || c.token.trim().is_empty()
                    || !tokens.insert(&c.token)
                    || c.spec.len() != 64
                    || !c.spec.bytes().all(|b| b.is_ascii_hexdigit())
                    || rows.get(&c.id).map(Resource::kind) != Some(c.kind.as_str())
                    || base.resources.contains_key(&c.id)
                    || frozen.contains_key(&c.id)
                    || index.insert(&c.id, c).is_some()
                {
                    issues.insert(format!("{}: invalid or ambiguous claim", c.id));
                }
            }
            evidence.push(index);
        }
        for (id, row) in rows {
            if base.resources.contains_key(id) || frozen.contains_key(id) {
                continue;
            }
            if !evidence[0].contains_key(id) || evidence[0].get(id) != evidence[1].get(id) {
                issues.insert(format!("{id}: no matching committed intent and owner"));
            }
            if protected.contains_key(id) {
                continue;
            }
            // Edges are machine -> disk/network and Point -> managed frozen disk.
            // Providers are a later phase and frozen disks never get a separate action.
            let (phase, cascade) = match row {
                Resource::Machine { .. } => (1, &[][..]),
                Resource::Point { frozen_disks, .. } => (2, frozen_disks.as_slice()),
                _ => (3, &[][..]),
            };
            plan.push(json!({"phase":phase,"id":id,"kind":row.kind(),"cascade":cascade}));
        }
    } else {
        issues.insert("missing inventory snapshot".to_owned());
    }
    if !issues.is_empty() {
        plan.clear();
    }
    plan.sort_by_key(|row| row["phase"].as_u64());
    serde_json::to_string_pretty(&json!({
        "schema":"tomo.audit.report.v1","deployment":doc.deployment,"run":doc.run,
        "generation":doc.generation,"dry_run":true,"complete":issues.is_empty(),
        "issues":issues,"protected":protected,"plan":plan
    }))
    .map_err(|e| e.to_string())
}
