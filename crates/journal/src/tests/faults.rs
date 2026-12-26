use super::*;

#[test]
fn full_rolls_back_reply_and_event_then_reconciles_without_dispatch() {
    let fixture = Fixture::new();
    let mut db = fixture.open();
    let run = acquire(&mut db);
    let request = "native/14/restore";
    let digest = [42; 32];
    let reply = br#"{"stage":"receipt","action":"restore","details":{"role":"a","operation":14,"machine":"child","disk":"copy"}}"#;
    let id = db.submit(&run, request, &digest).unwrap().id;
    db.dispatch(&run, id, || ()).unwrap();
    let before = db.events_after(&run, 0).unwrap();
    db.arm_completion_full(&run, id).unwrap();
    let err = db.complete(&run, id, reply).unwrap_err();
    assert!(err.is_disk_full(), "{err:?}");
    assert!(db.db.is_autocommit());
    let outstanding = db.lookup(&run, request, &digest).unwrap();
    assert_eq!(outstanding.state, "dispatching");
    assert_eq!(outstanding.reply, None);
    assert_eq!(db.events_after(&run, 0).unwrap(), before);
    drop(db);

    let mut db = fixture.open();
    let current = acquire(&mut db);
    assert_eq!(db.lookup(&current, request, &digest).unwrap(), outstanding);
    assert_eq!(db.events_after(&current, 0).unwrap(), before);
    assert!(matches!(
        db.dispatch(&current, id, || panic!("duplicate dispatch")),
        Err(Error::InvalidTransition)
    ));
    db.complete(&current, id, reply).unwrap();
    assert_eq!(
        db.lookup(&current, request, &digest)
            .unwrap()
            .reply
            .as_deref(),
        Some(reply.as_slice())
    );
    let events = db.events_after(&current, 0).unwrap();
    assert_eq!(
        events
            .iter()
            .map(|e| (e.kind.as_str(), e.generation))
            .collect::<Vec<_>>(),
        [("intent", 1), ("dispatch", 1), ("completed", 2)]
    );
}

#[test]
fn refuses_non_restore_or_wrong_generation_without_arming() {
    let fixture = Fixture::new();
    let mut db = fixture.open();
    let run = acquire(&mut db);
    for name in [
        "native/14/boot",
        "native/0/restore",
        "native/2/x/restore",
        "native/01/restore",
        "restore",
    ] {
        let id = db.submit(&run, name, &[0; 32]).unwrap().id;
        db.dispatch(&run, id, || ()).unwrap();
        assert!(matches!(
            db.arm_completion_full(&run, id),
            Err(Error::InvalidTransition)
        ));
        db.complete(&run, id, b"normal").unwrap();
    }
    let id = db.submit(&run, "native/14/restore", &[0; 32]).unwrap().id;
    assert!(matches!(
        db.arm_completion_full(&run, id),
        Err(Error::InvalidTransition)
    ));
    db.dispatch(&run, id, || ()).unwrap();
    let current = acquire(&mut db);
    assert!(matches!(
        db.arm_completion_full(&run, id),
        Err(Error::StaleGeneration)
    ));
    assert!(matches!(
        db.arm_completion_full(&current, id),
        Err(Error::InvalidTransition)
    ));
    db.complete(&current, id, b"reconciled").unwrap();
    assert!(matches!(
        db.arm_completion_full(&current, id),
        Err(Error::InvalidTransition)
    ));
}

#[test]
fn successful_allocation_still_aborts_the_entire_completion() {
    let fixture = Fixture::new();
    let mut db = fixture.open();
    let run = acquire(&mut db);
    let id = db.submit(&run, "native/14/restore", &[1; 32]).unwrap().id;
    db.dispatch(&run, id, || ()).unwrap();
    db.arm_completion_full(&run, id).unwrap();
    // Permit the injected write so that only the fallback abort can fire.
    db.db
        .execute_batch("PRAGMA main.max_page_count=100000;")
        .unwrap();
    let error = db.complete(&run, id, b"reply").unwrap_err();
    assert!(!error.is_disk_full());
    assert!(
        matches!(error,Error::Sql(ref e) if e.sqlite_error_code()==Some(rusqlite::ErrorCode::ConstraintViolation))
    );
    assert_eq!(
        db.lookup(&run, "native/14/restore", &[1; 32])
            .unwrap()
            .reply,
        None
    );
    assert_eq!(db.events_after(&run, 0).unwrap().len(), 2);
}
