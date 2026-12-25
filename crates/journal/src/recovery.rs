//! Durable creation effects. Provider inventory is fetched outside transactions.
//! See the crate README for the inventory adapter's trust and coverage requirements.
use super::{Error, Journal, Result, Run, emit};
use rusqlite::{OptionalExtension, Transaction, params};
use std::collections::BTreeSet;

pub(super) const PREFIX: &str = "tomo.effect.v1/";

/// A logical step within a child. Attempts are one-based and share the same spec.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Plan {
    pub batch: String,
    pub child: u32,
    pub step: String,
    pub kind: String,
    pub spec: [u8; 32],
    pub budget: u16,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Owner {
    pub deployment: String,
    pub run: String,
    pub operation: i64,
    pub token: String,
}

#[derive(Debug, Eq, PartialEq)]
pub enum Status {
    Pending,
    Unknown,
    Waiting,
    Quarantined,
    Ready,
    NoEffect,
}

#[derive(Debug, Eq, PartialEq)]
pub struct Effect {
    pub owner: Owner,
    pub plan: Plan,
    pub attempt: u16,
    pub status: Status,
    pub observed: BTreeSet<String>,
    pub reason: Option<String>,
}

/// Candidate selection must include ambiguous matches. A missing owner is not proof.
#[derive(Clone, Debug)]
pub struct Candidate {
    pub id: String,
    pub owner: Option<Owner>,
    pub kind: String,
    pub spec: [u8; 32],
    pub ready: bool,
}

pub enum Evidence {
    /// Outage, inconsistent pagination or delayed inventory.
    Incomplete,
    /// Complete candidate set for the dispatched token, including suspect matches.
    Inventory(Vec<Candidate>),
    /// Provider explicitly guarantees this attempt created nothing. Never infer from absence.
    NoEffect { owner: Owner, reason: String },
}

impl Journal {
    /// Replay an attempt or allocate the next one after an authoritative no-effect result.
    pub fn plan_effect(&mut self, run: &Run, plan: &Plan, attempt: u16) -> Result<Effect> {
        if attempt == 0
            || attempt > plan.budget
            || [&plan.batch, &plan.step, &plan.kind]
                .iter()
                .any(|s| s.trim().is_empty())
        {
            return Err(Error::InvalidTransition);
        }
        let tx = self.transaction(run)?;
        let lookup = |n: u16| {
            tx.query_row(
                "SELECT operation FROM effects WHERE run=?1 AND batch=?2
                 AND child=?3 AND step=?4 AND attempt=?5",
                params![run.id, plan.batch, plan.child, plan.step, n],
                |r| r.get::<_, i64>(0),
            )
            .optional()
        };
        if let Some(id) = lookup(attempt)? {
            let effect = read(&tx, run, id)?;
            return if effect.plan == *plan {
                Ok(effect)
            } else {
                Err(Error::Conflict)
            };
        }
        if attempt > 1 {
            let prev = read(
                &tx,
                run,
                lookup(attempt - 1)?.ok_or(Error::InvalidTransition)?,
            )?;
            if prev.plan != *plan {
                return Err(Error::Conflict);
            }
            if prev.status != Status::NoEffect {
                return Err(Error::InvalidTransition);
            }
        }
        let key = format!(
            "{PREFIX}{}:{}/{}/{}:{}/{}",
            plan.batch.len(),
            plan.batch,
            plan.child,
            plan.step.len(),
            plan.step,
            attempt
        );
        tx.execute(
            "INSERT INTO commands(run,request,digest,state) VALUES (?1,?2,?3,'pending')",
            params![run.id, key, plan.spec],
        )?;
        let id = tx.last_insert_rowid();
        tx.execute(
            "INSERT INTO effects(operation,run,batch,child,step,attempt,budget,kind)
                    VALUES (?1,?2,?3,?4,?5,?6,?7,?8)",
            params![
                id,
                run.id,
                plan.batch,
                plan.child,
                plan.step,
                attempt,
                plan.budget,
                plan.kind
            ],
        )?;
        emit(&tx, run, id, "intent")?;
        let effect = read(&tx, run, id)?;
        tx.commit()?;
        Ok(effect)
    }

    /// Persist unknown outcome before making exactly one local dispatch attempt.
    pub fn dispatch_effect<T>(
        &mut self,
        run: &Run,
        id: i64,
        call: impl FnOnce(&Effect) -> T,
    ) -> Result<T> {
        let tx = self.transaction(run)?;
        if tx.execute(
            "UPDATE effects SET status='unknown'
             WHERE run=?1 AND operation=?2 AND status='pending'",
            params![run.id, id],
        )? != 1
        {
            return Err(Error::InvalidTransition);
        }
        tx.execute("UPDATE commands SET state='dispatching' WHERE id=?1", [id])?;
        emit(&tx, run, id, "dispatch")?;
        let effect = read(&tx, run, id)?;
        tx.commit()?;
        Ok(call(&effect))
    }

    /// Return a stable per-child progress map, including past attempts.
    pub fn effects(&mut self, run: &Run, batch: &str) -> Result<Vec<Effect>> {
        let tx = self.transaction(run)?;
        let mut q = tx.prepare(
            "SELECT operation FROM effects WHERE run=?1 AND batch=?2 ORDER BY child,step,attempt",
        )?;
        q.query_map(params![run.id, batch], |r| r.get(0))?
            .map(|id| read(&tx, run, id?))
            .collect()
    }

    /// Only trusted, complete inventory can confirm readiness. Quarantine is sticky.
    pub fn reconcile(&mut self, run: &Run, id: i64, evidence: Evidence) -> Result<Effect> {
        let tx = self.transaction(run)?;
        let effect = read(&tx, run, id)?;
        match effect.status {
            Status::Pending => return Err(Error::InvalidTransition),
            Status::Unknown | Status::Waiting => {}
            _ => return Ok(effect),
        }
        let (status, reason, reply) = match evidence {
            Evidence::Incomplete => return Ok(effect),
            Evidence::NoEffect { owner, reason } => {
                if owner != effect.owner || reason.trim().is_empty() {
                    return Err(Error::Conflict);
                }
                if effect.observed.is_empty() {
                    ("no_effect", Some(reason), Some(b"no_effect".to_vec()))
                } else {
                    (
                        "quarantined",
                        Some("contradictory provider rejection".into()),
                        None,
                    )
                }
            }
            Evidence::Inventory(rows) => {
                if rows.is_empty() {
                    return Ok(effect);
                }
                let mut ids = effect.observed.clone();
                let mut verified = true;
                let mut ready = true;
                for row in rows {
                    verified &= row.owner.as_ref() == Some(&effect.owner)
                        && row.kind == effect.plan.kind
                        && row.spec == effect.plan.spec
                        && !row.id.trim().is_empty();
                    ready &= row.ready;
                    if ids.insert(row.id.clone()) {
                        tx.execute(
                            "INSERT INTO observed_ids(operation,external) VALUES (?1,?2)",
                            params![id, row.id],
                        )?;
                    }
                }
                // An external ID previously seen under a different intent in the
                // same deployment and resource namespace cannot be adopted again.
                let collision = tx
                    .prepare(
                        "SELECT 1 FROM observed_ids seen
                     JOIN effects e ON e.operation=seen.operation
                     JOIN runs r ON r.id=e.run
                     WHERE r.deployment=?1 AND e.kind=?2 AND e.operation<>?3
                     AND seen.external IN (SELECT external FROM observed_ids WHERE operation=?3)",
                    )?
                    .exists(params![effect.owner.deployment, effect.plan.kind, id])?;
                if !verified || ids.len() != 1 || collision {
                    (
                        "quarantined",
                        Some("ambiguous identity, ownership or specification".into()),
                        None,
                    )
                } else if ready {
                    let external = ids.first().expect("one verified ID");
                    (
                        "ready",
                        None,
                        Some(format!("ready:{external}").into_bytes()),
                    )
                } else if effect.status == Status::Waiting {
                    return Ok(effect);
                } else {
                    ("waiting", None, None)
                }
            }
        };
        tx.execute(
            "UPDATE effects SET status=?2,reason=?3 WHERE operation=?1",
            params![id, status, reason],
        )?;
        if let Some(bytes) = reply {
            tx.execute(
                "UPDATE commands SET state='completed',reply=?2 WHERE id=?1",
                params![id, bytes],
            )?;
        }
        emit(&tx, run, id, status)?;
        let result = read(&tx, run, id)?;
        tx.commit()?;
        Ok(result)
    }
}

fn read(tx: &Transaction<'_>, run: &Run, id: i64) -> Result<Effect> {
    let mut effect = tx
        .query_row(
            "SELECT r.deployment,r.name,e.token,e.batch,e.child,e.step,e.kind,c.digest,
                e.budget,e.attempt,e.status,e.reason
         FROM effects e JOIN runs r ON r.id=e.run JOIN commands c ON c.id=e.operation
         WHERE e.run=?1 AND e.operation=?2",
            params![run.id, id],
            |r| {
                Ok(Effect {
                    owner: Owner {
                        deployment: r.get(0)?,
                        run: r.get(1)?,
                        operation: id,
                        token: r.get(2)?,
                    },
                    plan: Plan {
                        batch: r.get(3)?,
                        child: r.get(4)?,
                        step: r.get(5)?,
                        kind: r.get(6)?,
                        spec: r.get(7)?,
                        budget: r.get(8)?,
                    },
                    attempt: r.get(9)?,
                    status: match r.get::<_, String>(10)?.as_str() {
                        "pending" => Status::Pending,
                        "unknown" => Status::Unknown,
                        "waiting" => Status::Waiting,
                        "quarantined" => Status::Quarantined,
                        "ready" => Status::Ready,
                        "no_effect" => Status::NoEffect,
                        _ => return Err(rusqlite::Error::InvalidQuery),
                    },
                    observed: BTreeSet::new(),
                    reason: r.get(11)?,
                })
            },
        )
        .optional()?
        .ok_or(Error::InvalidTransition)?;
    let mut q = tx.prepare("SELECT external FROM observed_ids WHERE operation=?1")?;
    effect.observed = q
        .query_map([id], |r| r.get(0))?
        .collect::<rusqlite::Result<_>>()?;
    Ok(effect)
}
