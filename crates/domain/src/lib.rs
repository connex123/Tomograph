//! Strict, single-run v1 operation evidence. Files are untrusted input.
use serde::{Deserialize, Serialize};
use std::collections::HashMap;

macro_rules! identifier {
    ($name:ident) => {
        #[derive(Debug, Clone, PartialEq, Eq, Hash, Serialize, Deserialize)]
        #[serde(try_from = "String")]
        pub struct $name(String);
        impl TryFrom<String> for $name {
            type Error = String;
            fn try_from(value: String) -> Result<Self, String> {
                if value.is_empty()
                    || value.len() > 128
                    || !value
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
                {
                    return Err(concat!("invalid ", stringify!($name)).into());
                }
                Ok(Self(value))
            }
        }
    };
}
identifier!(RunId);
identifier!(RequestId);
identifier!(OperationId);
identifier!(ResourceId);
identifier!(Label);

#[derive(Debug, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CapabilityStatus {
    Supported,
    Failed,
    Unknown,
    Unavailable,
}
#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Capability {
    pub check: Label,
    pub status: CapabilityStatus,
    pub observed: String,
    pub source: Label,
    pub required_for: Vec<Label>,
    pub remediation: String,
}
#[derive(Debug, Copy, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum State {
    Accepted,
    Dispatched,
    Unknown,
    Observed,
    Completed,
    Failed,
}
impl State {
    fn allows(self, next: Self) -> bool {
        use State::*;
        matches!(
            (self, next),
            (Accepted, Dispatched | Failed)
                | (Dispatched, Unknown | Observed | Failed)
                | (Unknown, Observed | Failed)
                | (Observed, Completed | Failed)
        )
    }
}
#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Event {
    pub version: u32,
    pub run: RunId,
    pub sequence: u64,
    pub request: RequestId,
    pub operation: OperationId,
    pub actor: Label,
    pub kind: State,
    pub subject: ResourceId,
    pub generation: u64,
    pub boot: Label,
    pub clock: Label,
    pub elapsed_us: u64,
    pub source: Label,
    pub evidence: Label,
}

/// A valid history can contain pending operations. Only observed completions count.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Summary {
    pub completed: usize,
    pub failed: usize,
    pub pending: usize,
}

pub fn check_events(input: &str) -> Result<Summary, String> {
    let events: Vec<Event> = serde_json::from_str(input).map_err(|e| e.to_string())?;
    let first = events.first().ok_or("empty event stream")?;
    let mut latest: HashMap<&OperationId, &Event> = HashMap::new();
    let mut generations = HashMap::new();
    let mut clocks = HashMap::new();
    for (i, e) in events.iter().enumerate() {
        let n = i + 1;
        if e.version != 1
            || e.run != first.run
            || e.sequence != n as u64
            || e.generation == 0
            || e.clock.0 != "monotonic"
        {
            return Err(format!("event {n}: invalid envelope"));
        }
        if clocks
            .insert(&e.boot, e.elapsed_us)
            .is_some_and(|last| last > e.elapsed_us)
        {
            return Err(format!("event {n}: clock regression"));
        }
        if generations
            .insert(&e.subject, e.generation)
            .is_some_and(|last| last > e.generation)
        {
            return Err(format!("event {n}: stale generation"));
        }
        match latest.insert(&e.operation, e) {
            None if e.kind == State::Accepted => (),
            Some(prev)
                if prev.request == e.request
                    && prev.subject == e.subject
                    && prev.generation == e.generation
                    && prev.kind.allows(e.kind) => {}
            _ => return Err(format!("event {n}: illegal operation transition")),
        }
    }
    let mut result = Summary::default();
    for e in latest.values() {
        match e.kind {
            State::Completed => result.completed += 1,
            State::Failed => result.failed += 1,
            _ => result.pending += 1,
        }
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    const OK: &str = include_str!("../../../fixtures/contracts/v1/reconciled.json");
    #[test]
    fn golden() {
        assert_eq!(
            check_events(OK).unwrap(),
            Summary {
                completed: 1,
                failed: 0,
                pending: 0
            }
        );
        assert!(check_events(include_str!("../../../fixtures/contracts/v1/invalid.json")).is_err());
    }
    #[test]
    fn corruption() {
        use serde_json::{Value, json};
        let events: Vec<Value> = serde_json::from_str(OK).unwrap();
        for (index, key, value) in [
            (0, "version", json!(2)),
            (2, "sequence", json!(1)),
            (3, "generation", json!(1)),
            (1, "source", json!("")),
            (4, "request", json!("other")),
            (4, "elapsed_us", json!(0)),
            (3, "kind", json!("completed")),
            (3, "extra", json!(true)),
        ] {
            let mut bad = events.clone();
            bad[index][key] = value;
            assert!(check_events(&json!(bad).to_string()).is_err(), "{key}");
        }
        assert_eq!(
            check_events(&json!(&events[..3]).to_string())
                .unwrap()
                .pending,
            1
        );
        let mut fail = events[..4].to_vec();
        fail[3]["kind"] = json!("failed");
        assert_eq!(check_events(&json!(fail).to_string()).unwrap().failed, 1);
    }
}
