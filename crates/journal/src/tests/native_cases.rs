use super::*;

#[test]
fn migrates_existing_journals_without_losing_commands() {
    for version in [1, 2] {
        let f = Fixture::new();
        let db = Connection::open(&f.0).unwrap();
        db.execute_batch(include_str!("../schema.sql")).unwrap();
        if version == 2 {
            db.execute_batch(include_str!("../effects.sql")).unwrap();
        }
        db.execute(
            "INSERT INTO runs(deployment,name,policy,generation) VALUES('test','one',?1,1)",
            [[1_u8; 32]],
        )
        .unwrap();
        db.execute(
            "INSERT INTO commands(run,request,digest,state,reply) VALUES(1,'old',?1,'completed',?2)",
            params![[9_u8; 32], b"preserved"],
        ).unwrap();
        drop(db);
        let mut db = f.open();
        let run = acquire(&mut db);
        assert_eq!(
            db.db
                .query_row("PRAGMA user_version", [], |r| r.get::<_, i64>(0))
                .unwrap(),
            3
        );
        assert_eq!(
            db.submit(&run, "old", &[9; 32]).unwrap().reply.unwrap(),
            b"preserved"
        );
        assert!(db.native_events(&run).unwrap().is_empty());
        db.append_native(&run, 1, b"first").unwrap();
        drop(db);
        let mut db = f.open();
        let run = acquire(&mut db);
        assert_eq!(db.native_events(&run).unwrap(), [b"first"]);
    }
}

#[test]
fn native_stream_is_ordered_bounded_and_independent_of_outbox() {
    let f = Fixture::new();
    let mut db = f.open();
    let run = acquire(&mut db);
    for seq in [-1, 0, 2, i64::MAX] {
        assert!(db.append_native(&run, seq, b"bad").is_err());
    }
    assert!(db.append_native(&run, 1, b"").is_err());
    assert!(db.append_native(&run, 1, &[7; 16385]).is_err());
    db.append_native(&run, 1, &[0xff; 16384]).unwrap();
    assert!(db.append_native(&run, 1, &[0xff; 16384]).is_err());
    assert!(db.append_native(&run, 3, b"gap").is_err());
    for seq in 2_i64..=1024 {
        db.append_native(&run, seq, &seq.to_be_bytes()).unwrap();
    }
    assert!(db.append_native(&run, 1025, b"extra").is_err());
    let data = db.native_events(&run).unwrap();
    assert_eq!(data.len(), 1024);
    assert_eq!(data[0], [0xff; 16384]);
    for seq in 2_i64..=1024 {
        assert_eq!(data[seq as usize - 1], seq.to_be_bytes());
    }
    assert!(db.events_after(&run, 0).unwrap().is_empty());
}

#[test]
fn native_stream_fences_stale_handles_and_scopes_history() {
    let f = Fixture::new();
    let mut db = f.open();
    let old = acquire(&mut db);
    db.append_native(&old, 1, b"one").unwrap();
    let current = acquire(&mut db);
    assert!(matches!(
        db.append_native(&old, 2, b"late"),
        Err(Error::StaleGeneration)
    ));
    assert!(matches!(
        db.native_events(&old),
        Err(Error::StaleGeneration)
    ));
    let other = db.begin_run("other", "one", &[1; 32]).unwrap();
    db.append_native(&other, 1, b"foreign").unwrap();
    assert_eq!(db.initial_native_events(&current).unwrap(), [b"one"]);
    db.append_native(&current, 2, b"two").unwrap();
    assert!(matches!(
        db.initial_native_events(&current),
        Err(Error::InvalidTransition)
    ));
    assert_eq!(db.native_events(&other).unwrap(), [b"foreign"]);
    assert_eq!(db.native_events(&current).unwrap(), [b"one", b"two"]);
    drop(db);
    let db = f.open();
    assert!(matches!(
        db.native_events(&current),
        Err(Error::StaleGeneration)
    ));
}

#[test]
fn failed_insert_does_not_consume_a_sequence_and_corruption_blocks_replay() {
    let f = Fixture::new();
    let mut db = f.open();
    let run = acquire(&mut db);
    db.db.execute_batch("CREATE TEMP TRIGGER fail BEFORE INSERT ON native_events BEGIN SELECT RAISE(ABORT,'fault'); END;").unwrap();
    assert!(db.append_native(&run, 1, b"missing").is_err());
    assert!(db.native_events(&run).unwrap().is_empty());
    db.db.execute_batch("DROP TRIGGER fail").unwrap();
    db.append_native(&run, 1, b"first").unwrap();
    db.append_native(&run, 2, b"second").unwrap();
    db.db
        .execute_batch("UPDATE native_events SET generation=2 WHERE seq=1")
        .unwrap();
    assert!(db.native_events(&run).is_err());
    let run = acquire(&mut db);
    assert!(db.native_events(&run).is_err());
    db.db
        .execute_batch("DELETE FROM native_events WHERE seq=1")
        .unwrap();
    assert!(db.native_events(&run).is_err());
    assert!(db.append_native(&run, 3, b"third").is_err());
}

#[test]
fn lookup_is_read_only_bound_to_payload_and_generation() {
    let f = Fixture::new();
    let mut db = f.open();
    let run = acquire(&mut db);
    let digest = [3; 32];
    assert!(matches!(
        db.lookup(&run, "op", &digest),
        Err(Error::Conflict)
    ));
    assert!(db.events_after(&run, 0).unwrap().is_empty());
    let command = db.submit(&run, "op", &digest).unwrap();
    assert_eq!(db.lookup(&run, "op", &digest).unwrap(), command);
    assert!(matches!(
        db.lookup(&run, "op", &[0; 32]),
        Err(Error::Conflict)
    ));
    db.dispatch(&run, command.id, || ()).unwrap();
    assert_eq!(db.lookup(&run, "op", &digest).unwrap().state, "dispatching");
    db.complete(&run, command.id, b"done").unwrap();
    let current = acquire(&mut db);
    assert!(matches!(
        db.lookup(&run, "op", &digest),
        Err(Error::StaleGeneration)
    ));
    assert_eq!(
        db.lookup(&current, "op", &digest).unwrap().reply.unwrap(),
        b"done"
    );
    assert_eq!(db.events_after(&current, 0).unwrap().len(), 3);
}

#[test]
fn exact_native_generations_reject_partial_extra_current_and_stale_rows() {
    let f = Fixture::new();
    let mut db = f.open();
    let first = acquire(&mut db);
    db.append_native(&first, 1, b"one").unwrap();
    let second = acquire(&mut db);
    db.append_native(&second, 2, b"two").unwrap();
    assert!(db.native_events_for_generations(&second, &[1, 2]).is_err());
    let third = acquire(&mut db);
    assert!(matches!(
        db.native_events_for_generations(&second, &[1, 2]),
        Err(Error::StaleGeneration)
    ));
    assert_eq!(
        db.native_events_for_generations(&third, &[1, 2]).unwrap(),
        [b"one", b"two"]
    );
    for plan in [&[][..], &[1], &[1, 2, 2], &[1, 1], &[2, 2]] {
        assert!(matches!(
            db.native_events_for_generations(&third, plan),
            Err(Error::InvalidTransition)
        ));
    }
    let fourth = acquire(&mut db);
    assert_eq!(
        db.native_events_for_generations(&fourth, &[1, 2]).unwrap(),
        [b"one", b"two"]
    );
}
