use super::*;
use crate::recovery::{Candidate, Effect, Evidence, Plan, Status};
use std::collections::BTreeSet;

fn copy(child: u32) -> Plan {
    Plan {
        batch: "fork".into(),
        child,
        step: "copy/boot".into(),
        kind: "disk".into(),
        spec: [4; 32],
        budget: 2,
    }
}

// The fake creates an object, drops its reply, then exposes a lagging listing.
// Repeated rows represent a duplicate provider notification.
#[derive(Default)]
struct Fake {
    creations: Vec<Candidate>,
}
impl Fake {
    fn create(&mut self, effect: &Effect) {
        self.creations.push(Candidate {
            id: format!("dsk_{}", self.creations.len()),
            owner: Some(effect.owner.clone()),
            kind: effect.plan.kind.clone(),
            spec: effect.plan.spec,
            ready: false,
        });
    }
    fn inventory(&self, index: usize, tick: u8) -> Evidence {
        match tick {
            0 => Evidence::Incomplete,
            1 => Evidence::Inventory(vec![]),
            _ => {
                let mut row = self.creations[index].clone();
                row.ready = tick >= 3;
                Evidence::Inventory(vec![row; 2])
            }
        }
    }
}

#[test]
fn lost_reply_and_delayed_listing_recover_each_sibling_once() {
    let f = Fixture::new();
    let mut db = f.open();
    let run = acquire(&mut db);
    let mut fake = Fake::default();
    let mut ops = Vec::new();
    for child in 0..2 {
        let e = db.plan_effect(&run, &copy(child), 1).unwrap();
        let id = e.owner.operation;
        assert_eq!(db.plan_effect(&run, &copy(child), 1).unwrap(), e);
        db.dispatch_effect(&run, id, |fx| fake.create(fx)).unwrap();
        ops.push(id);
    }
    db.reconcile(&run, ops[1], fake.inventory(1, 3)).unwrap();
    drop(db);
    let mut db = f.open();
    let run = acquire(&mut db);
    for tick in 0..=2 {
        let e = db.reconcile(&run, ops[0], fake.inventory(0, tick)).unwrap();
        assert_eq!(
            e.status,
            if tick < 2 {
                Status::Unknown
            } else {
                Status::Waiting
            }
        );
        assert!(db.plan_effect(&run, &copy(0), 2).is_err());
    }
    let partial = db.effects(&run, "fork").unwrap();
    assert_eq!(partial[0].status, Status::Waiting);
    assert_eq!(partial[1].status, Status::Ready);
    for (i, id) in ops.into_iter().enumerate() {
        assert!(db.dispatch_effect(&run, id, |fx| fake.create(fx)).is_err());
        let e = db.reconcile(&run, id, fake.inventory(i, 3)).unwrap();
        assert_eq!(e.status, Status::Ready);
        assert_eq!(e.observed, BTreeSet::from([format!("dsk_{i}")]));
        assert_eq!(db.reconcile(&run, id, fake.inventory(i, 3)).unwrap(), e);
    }
    assert_eq!(fake.creations.len(), 2);
    assert_eq!(
        db.events_after(&run, 0)
            .unwrap()
            .iter()
            .filter(|e| e.kind == "ready")
            .count(),
        2
    );
}

#[test]
fn unverified_ambiguous_or_changing_identity_stays_quarantined_after_restart() {
    let f = Fixture::new();
    let mut db = f.open();
    let run = acquire(&mut db);
    let mut fake = Fake::default();
    for child in 0..7 {
        let id = db
            .plan_effect(&run, &copy(child), 1)
            .unwrap()
            .owner
            .operation;
        db.dispatch_effect(&run, id, |fx| fake.create(fx)).unwrap();
        let mut row = fake.creations[child as usize].clone();
        row.ready = true;
        let mut rows = vec![];
        match child {
            0 => row.owner = None,
            1 => row.owner.as_mut().unwrap().deployment = "other".into(),
            2 => row.owner.as_mut().unwrap().token = "other".into(),
            3 => row.spec = [0; 32],
            4 => row.kind = "machine".into(),
            5 => {
                rows.push(row.clone());
                row.id = "another".into();
            }
            6 => {
                db.reconcile(&run, id, fake.inventory(6, 2)).unwrap();
                row.id = "swapped".into();
            }
            _ => unreachable!(),
        }
        rows.push(row);
        let e = db.reconcile(&run, id, Evidence::Inventory(rows)).unwrap();
        assert_eq!(e.status, Status::Quarantined);
        assert_eq!(e.observed.len(), if child < 5 { 1 } else { 2 });
    }
    drop(db);
    let mut db = f.open();
    let run = acquire(&mut db);
    for e in db.effects(&run, "fork").unwrap() {
        assert_eq!(e.status, Status::Quarantined);
        assert_eq!(
            db.reconcile(
                &run,
                e.owner.operation,
                fake.inventory(e.plan.child as usize, 3)
            )
            .unwrap(),
            e
        );
        assert!(db.plan_effect(&run, &e.plan, 2).is_err());
    }
}

#[test]
fn rejection_requires_exact_owner_and_preserves_retry_budget() {
    let f = Fixture::new();
    let mut db = f.open();
    let run = acquire(&mut db);
    let first = db.plan_effect(&run, &copy(0), 1).unwrap();
    let id = first.owner.operation;
    assert!(db.dispatch(&run, id, || panic!("bypassed")).is_err());
    db.dispatch_effect(&run, id, |_| ()).unwrap();
    assert!(db.complete(&run, id, b"unsafe").is_err());
    let mut wrong = first.owner.clone();
    wrong.run = "foreign".into();
    assert!(matches!(
        db.reconcile(
            &run,
            id,
            Evidence::NoEffect {
                owner: wrong,
                reason: "invalid".into()
            }
        ),
        Err(Error::Conflict)
    ));
    let rejected = db
        .reconcile(
            &run,
            id,
            Evidence::NoEffect {
                owner: first.owner.clone(),
                reason: "capacity".into(),
            },
        )
        .unwrap();
    assert_eq!(rejected.status, Status::NoEffect);
    assert_eq!(rejected.reason.as_deref(), Some("capacity"));
    let mut changed = copy(0);
    changed.budget = 3;
    assert!(matches!(
        db.plan_effect(&run, &changed, 2),
        Err(Error::Conflict)
    ));
    let next = db.plan_effect(&run, &copy(0), 2).unwrap();
    assert_ne!(first.owner.token, next.owner.token);
    assert!(db.plan_effect(&run, &copy(0), 3).is_err());
}

#[test]
fn stale_generation_and_failed_commit_cannot_adopt_an_id() {
    let f = Fixture::new();
    let mut db = f.open();
    let old = acquire(&mut db);
    let id = db.plan_effect(&old, &copy(0), 1).unwrap().owner.operation;
    let mut fake = Fake::default();
    db.dispatch_effect(&old, id, |fx| fake.create(fx)).unwrap();
    let run = acquire(&mut db);
    assert!(matches!(
        db.reconcile(&old, id, fake.inventory(0, 3)),
        Err(Error::StaleGeneration)
    ));
    db.db.execute_batch("CREATE TEMP TRIGGER fail BEFORE INSERT ON outbox BEGIN SELECT RAISE(ABORT,'fault'); END;").unwrap();
    assert!(db.reconcile(&run, id, fake.inventory(0, 3)).is_err());
    let e = db.plan_effect(&run, &copy(0), 1).unwrap();
    assert_eq!(e.status, Status::Unknown);
    assert!(e.observed.is_empty());
}

#[test]
fn migration_preserves_old_outbox() {
    let f = Fixture::new();
    let db = Connection::open(&f.0).unwrap();
    db.execute_batch(include_str!("../schema.sql")).unwrap();
    db.execute_batch(
        "INSERT INTO runs VALUES(1,'test','one',zeroblob(32),1);
                      INSERT INTO commands VALUES(1,1,'old',zeroblob(32),'pending',NULL);
                      INSERT INTO outbox VALUES(1,1,1,1,'intent');",
    )
    .unwrap();
    drop(db);
    let mut db = f.open();
    let run = db.begin_run("test", "one", &[0; 32]).unwrap();
    db.plan_effect(&run, &copy(0), 1).unwrap();
    let events = db.events_after(&run, 0).unwrap();
    assert_eq!(events[0].request, "old");
    assert_eq!(events[1].seq, 2);
}

#[test]
fn second_intent_cannot_adopt_an_external_id_already_seen_in_the_deployment() {
    let f = Fixture::new();
    let mut db = f.open();
    let run = acquire(&mut db);
    for (child, expected) in [(0, Status::Ready), (1, Status::Quarantined)] {
        let id = db
            .plan_effect(&run, &copy(child), 1)
            .unwrap()
            .owner
            .operation;
        let mut fake = Fake::default(); // Each instance returns the same dsk_0 ID.
        db.dispatch_effect(&run, id, |fx| fake.create(fx)).unwrap();
        let e = db.reconcile(&run, id, fake.inventory(0, 3)).unwrap();
        assert_eq!(e.status, expected);
    }
}
