use super::*;

#[test]
fn missing_or_uninitialized_journal_is_not_bootstrapped() {
    let f = Fixture::new();
    assert!(matches!(Journal::open_existing(&f.0), Err(Error::Io(_))));
    assert!(!f.0.exists());
    File::create(&f.0).unwrap();
    assert!(matches!(
        Journal::open_existing(&f.0),
        Err(Error::Schema(0))
    ));
    assert_eq!(std::fs::metadata(&f.0).unwrap().len(), 0);
    let db = Connection::open(&f.0).unwrap();
    db.execute_batch(include_str!("../schema.sql")).unwrap();
    assert!(matches!(
        Journal::open_existing(&f.0),
        Err(Error::Schema(1))
    ));
    let version: i64 = db
        .query_row("PRAGMA user_version", [], |r| r.get(0))
        .unwrap();
    assert_eq!(version, 1);
    db.execute_batch("PRAGMA user_version=3").unwrap();
    assert!(matches!(
        Journal::open_existing(&f.0),
        Err(Error::Schema(3))
    ));
}

#[test]
fn resume_needs_the_original_run_and_exclusive_writer() {
    let f = Fixture::new();
    let mut db = f.open();
    let old = acquire(&mut db);
    assert!(matches!(Journal::open_existing(&f.0), Err(Error::Io(_))));
    assert!(matches!(
        db.resume_run("test", "other", &[1; 32]),
        Err(Error::Conflict)
    ));
    assert!(matches!(
        db.resume_run("other", "one", &[1; 32]),
        Err(Error::Conflict)
    ));
    assert!(matches!(
        db.resume_run("test", "one", &[2; 32]),
        Err(Error::Conflict)
    ));
    assert_eq!(
        db.db
            .query_row("SELECT count(*) FROM runs", [], |r| r.get::<_, i64>(0))
            .unwrap(),
        1
    );
    db.append_native(&old, 1, b"existing").unwrap();
    let next = db.resume_run("test", "one", &[1; 32]).unwrap();
    assert_eq!(next.generation(), 2);
    assert!(matches!(
        db.native_events(&old),
        Err(Error::StaleGeneration)
    ));
    drop(db);
    let mut db = Journal::open_existing(&f.0).unwrap();
    let run = db.resume_run("test", "one", &[1; 32]).unwrap();
    assert_eq!(run.generation(), 3);
    assert_eq!(db.native_events(&run).unwrap(), [b"existing"]);
}

#[test]
fn generation_exhaustion_never_recycles_a_handle() {
    let f = Fixture::new();
    let mut db = f.open();
    acquire(&mut db);
    db.db
        .execute("UPDATE runs SET generation=?1", [i64::MAX - 1])
        .unwrap();
    let last = db.resume_run("test", "one", &[1; 32]).unwrap();
    assert_eq!(last.generation(), i64::MAX);
    assert!(matches!(
        db.resume_run("test", "one", &[1; 32]),
        Err(Error::Conflict)
    ));
    assert!(matches!(
        db.begin_run("test", "one", &[1; 32]),
        Err(Error::Conflict)
    ));
    assert!(db.events_after(&last, 0).unwrap().is_empty());
}

#[test]
fn deferred_commit_failure_never_returns_generation() {
    let f = Fixture::new();
    let mut db = f.open();
    let run = acquire(&mut db);
    db.db
        .execute_batch(
            "CREATE TABLE fail(run INTEGER REFERENCES runs(id) DEFERRABLE INITIALLY DEFERRED);
         CREATE TRIGGER fail_advance AFTER UPDATE ON runs BEGIN
            INSERT INTO fail(run) VALUES(-1);
         END;",
        )
        .unwrap();
    assert!(matches!(
        db.resume_run("test", "one", &[1; 32]),
        Err(Error::Sql(_))
    ));
    assert!(db.events_after(&run, 0).unwrap().is_empty());
}

#[test]
fn recovery_requires_wal_and_does_not_convert_the_journal() {
    let f = Fixture::new();
    drop(f.open());
    let mode = |sql: &str| {
        Connection::open(&f.0)
            .unwrap()
            .query_row(sql, [], |row| row.get::<_, String>(0))
            .unwrap()
    };
    assert_eq!(mode("PRAGMA journal_mode=DELETE"), "delete");
    assert!(matches!(
        Journal::open_existing(&f.0),
        Err(Error::WalUnavailable)
    ));
    assert_eq!(mode("PRAGMA journal_mode"), "delete");
}

#[test]
fn epoch_commit_failure_preserves_both_counter_and_receipt() {
    let f = Fixture::new();
    let mut db = f.open();
    let run = acquire(&mut db);
    db.initialize_epochs(&run).unwrap();
    db.db
        .execute_batch(
            "CREATE TABLE fault(run INTEGER REFERENCES runs(id) DEFERRABLE INITIALLY DEFERRED);
         CREATE TRIGGER reject_issue AFTER INSERT ON epoch_receipts BEGIN
            INSERT INTO fault(run) VALUES(-1);
         END;
         CREATE TRIGGER reject_retirement AFTER UPDATE ON epoch_receipts BEGIN
            INSERT INTO fault(run) VALUES(-1);
         END;",
        )
        .unwrap();
    assert!(matches!(
        db.issue_epoch(&run, 0, &[1; 32], &[2; 32]),
        Err(Error::Sql(_))
    ));
    db.db.execute_batch("DROP TRIGGER reject_issue").unwrap();
    assert_eq!(db.issue_epoch(&run, 0, &[1; 32], &[2; 32]).unwrap(), 1);
    assert!(matches!(db.retire_epoch(&run, 1), Err(Error::Sql(_))));
    assert!(matches!(
        db.issue_epoch(&run, 1, &[3; 32], &[2; 32]),
        Err(Error::Conflict)
    ));
    let recovery = acquire(&mut db);
    assert!(matches!(db.recover_epochs(&recovery), Err(Error::Sql(_))));
    db.db
        .execute_batch("DROP TRIGGER reject_retirement")
        .unwrap();
    let next = acquire(&mut db);
    assert_eq!(db.recover_epochs(&next).unwrap(), 1);
    assert_eq!(db.issue_epoch(&next, 1, &[3; 32], &[2; 32]).unwrap(), 2);
    assert!(matches!(
        db.retire_epoch(&run, 1),
        Err(Error::StaleGeneration)
    ));
}

#[test]
fn damage_to_epoch_history_stops_recovery() {
    for damage in [
        "DELETE FROM epoch_receipts WHERE epoch=1",
        "DELETE FROM epoch_receipts WHERE epoch=2",
        "UPDATE epoch_head SET high=1",
        "UPDATE epoch_receipts SET writer=9 WHERE epoch=2",
        "UPDATE epoch_receipts SET retired_by=9 WHERE epoch=1",
    ] {
        let f = Fixture::new();
        let mut db = f.open();
        let run = acquire(&mut db);
        db.initialize_epochs(&run).unwrap();
        db.issue_epoch(&run, 0, &[1; 32], &[2; 32]).unwrap();
        db.retire_epoch(&run, 1).unwrap();
        db.issue_epoch(&run, 1, &[3; 32], &[4; 32]).unwrap();
        db.db.execute_batch(damage).unwrap();
        let resumed = acquire(&mut db);
        assert!(
            matches!(db.recover_epochs(&resumed), Err(Error::InvalidTransition)),
            "{damage}"
        );
    }
}
