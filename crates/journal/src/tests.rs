use super::*;
use std::{
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
};

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let root = std::env::temp_dir().join(format!(
            "tomo-journal-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        std::fs::create_dir(&root).unwrap();
        Self(root.join("journal.sqlite"))
    }
    fn open(&self) -> Journal {
        Journal::open(&self.0).unwrap()
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        std::fs::remove_dir_all(self.0.parent().unwrap()).unwrap();
    }
}

fn acquire(db: &mut Journal) -> Run {
    db.begin_run("test", "one", &[1; 32]).unwrap()
}

#[test]
fn duplicate_and_reordered_requests_replay_one_result_per_key() {
    let f = Fixture::new();
    let mut db = f.open();
    let run = acquire(&mut db);
    let mut expected = vec![];
    for key in 0..16 {
        let id = db.submit(&run, &key.to_string(), &[key; 32]).unwrap().id;
        db.dispatch(&run, id, || ()).unwrap();
        db.complete(&run, id, &[key]).unwrap();
        expected.push(id);
    }
    for key in (0..16).rev().chain(0..16) {
        let replay = db.submit(&run, &key.to_string(), &[key; 32]).unwrap();
        assert_eq!(replay.id, expected[key as usize]);
        assert_eq!(replay.reply, Some(vec![key]));
        assert!(matches!(
            db.submit(&run, &key.to_string(), &[99; 32]),
            Err(Error::Conflict)
        ));
    }
    assert_eq!(db.events_after(&run, 0).unwrap().len(), 48);
    assert!(matches!(
        db.begin_run("test", "one", &[2; 32]),
        Err(Error::Conflict)
    ));
}

#[test]
fn lock_generation_and_outbox_survive_restart() {
    let f = Fixture::new();
    let mut db = f.open();
    assert!(matches!(Journal::open(&f.0), Err(Error::Io(_))));
    let old = acquire(&mut db);
    let id = db.submit(&old, "create", &[0; 32]).unwrap().id;
    db.dispatch(&old, id, || ()).unwrap();
    let run = acquire(&mut db);
    assert!(run.generation() > old.generation());
    assert!(matches!(
        db.complete(&old, id, b"late"),
        Err(Error::StaleGeneration)
    ));
    assert!(matches!(
        db.events_after(&old, 0),
        Err(Error::StaleGeneration)
    ));
    let before = db.events_after(&run, 0).unwrap();
    drop(db);
    let mut db = f.open();
    assert!(matches!(
        db.complete(&run, id, b"late"),
        Err(Error::StaleGeneration)
    ));
    let current = acquire(&mut db);
    assert_eq!(before, db.events_after(&current, 0).unwrap());
    assert!(matches!(
        db.dispatch(&current, id, || panic!("duplicate")),
        Err(Error::InvalidTransition)
    ));
    db.complete(&current, id, b"reconciled").unwrap();
    assert!(matches!(
        db.complete(&current, id, b"twice"),
        Err(Error::InvalidTransition)
    ));
    let tail = db.events_after(&current, 2).unwrap();
    assert_eq!(tail.len(), 1);
    assert_eq!(tail[0].seq, 3);
    assert_eq!(tail[0].kind, "completed");
    assert_eq!(tail[0].generation, current.generation());
    assert!(db.events_after(&current, 3).unwrap().is_empty());
}

#[test]
fn disk_full_prevents_provider_call_and_rolls_back_intent() {
    let f = Fixture::new();
    let mut db = f.open();
    let run = acquire(&mut db);
    let pages: i64 = db
        .db
        .query_row("PRAGMA page_count", [], |r| r.get(0))
        .unwrap();
    db.db
        .query_row(&format!("PRAGMA max_page_count={pages}"), [], |_| Ok(()))
        .unwrap();
    let mut calls = 0;
    let result = db
        .submit(&run, &"x".repeat(1024 * 1024), &[0; 32])
        .and_then(|cmd| db.dispatch(&run, cmd.id, || calls += 1));
    assert!(
        matches!(result,Err(Error::Sql(rusqlite::Error::SqliteFailure(err,_))) if err.code==rusqlite::ErrorCode::DiskFull)
    );
    assert_eq!(calls, 0);
    assert!(db.events_after(&run, 0).unwrap().is_empty());
}

#[test]
fn failed_outbox_write_prevents_dispatch() {
    let f = Fixture::new();
    let mut db = f.open();
    let run = acquire(&mut db);
    let id = db.submit(&run, "fork", &[0; 32]).unwrap().id;
    db.db.execute_batch("CREATE TEMP TRIGGER fail BEFORE INSERT ON outbox BEGIN SELECT RAISE(ABORT,'fault'); END;").unwrap();
    assert!(db.dispatch(&run, id, || panic!("uncommitted")).is_err());
    assert_eq!(db.submit(&run, "fork", &[0; 32]).unwrap().state, "pending");
    assert_eq!(db.events_after(&run, 0).unwrap().len(), 1);
}

#[test]
fn newer_schema_is_rejected() {
    let f = Fixture::new();
    f.open().db.execute_batch("PRAGMA user_version=4").unwrap();
    assert!(matches!(Journal::open(&f.0), Err(Error::Schema(4))));
}

mod native_cases;
mod recovery_cases;

#[test]
fn disk_full_after_dispatch_requires_reconciliation_after_restart() {
    let f = Fixture::new();
    let mut db = f.open();
    let run = acquire(&mut db);
    let id = db.submit(&run, "restore", &[0; 32]).unwrap().id;
    db.dispatch(&run, id, || ()).unwrap();
    let pages: i64 = db
        .db
        .query_row("PRAGMA page_count", [], |r| r.get(0))
        .unwrap();
    db.db
        .query_row(&format!("PRAGMA max_page_count={pages}"), [], |_| Ok(()))
        .unwrap();
    let result = db.complete(&run, id, &vec![0; 1024 * 1024]);
    assert!(
        matches!(result,Err(Error::Sql(rusqlite::Error::SqliteFailure(err,_))) if err.code==rusqlite::ErrorCode::DiskFull)
    );
    drop(db);
    let mut db = f.open();
    let run = acquire(&mut db);
    let cmd = db.lookup(&run, "restore", &[0; 32]).unwrap();
    assert_eq!(cmd.state, "dispatching");
    assert!(cmd.reply.is_none());
    assert_eq!(db.events_after(&run, 0).unwrap().len(), 2);
    assert!(matches!(
        db.dispatch(&run, id, || panic!("duplicate")),
        Err(Error::InvalidTransition)
    ));
    db.complete(&run, id, b"confirmed").unwrap();
    assert_eq!(db.events_after(&run, 2).unwrap()[0].kind, "completed");
}

#[cfg(feature = "fault-drills")]
mod faults;

mod local_cases;
mod resume_cases;
