use super::*;

const POLICY: [u8; 32] = [4; 32];
fn jobs() -> Vec<(&'static str, [u8; 32], Vec<u8>)> {
    vec![
        ("one", [1; 32], vec![1, 0, 255]),
        ("two", [2; 32], vec![2]),
        ("three", [3; 32], vec![3]),
    ]
}
fn fixture() -> Fixture {
    let f = Fixture::new();
    let mut db = f.open();
    let run = db.begin_run("local", "profile", &POLICY).unwrap();
    for (name, digest, reply) in jobs() {
        let cmd = db.submit(&run, name, &digest).unwrap();
        db.dispatch(&run, cmd.id, || ()).unwrap();
        db.complete(&run, cmd.id, &reply).unwrap();
    }
    f
}
fn verify(path: &Path) -> Result<()> {
    verify_local(path, "profile", &POLICY, &jobs())
}

#[test]
fn reads_closed_file_without_changes() {
    let f = fixture();
    let path = f.0.with_file_name("literal ?mode=rw#%.db");
    std::fs::rename(&f.0, &path).unwrap();
    let before = std::fs::read(&path).unwrap();
    verify(&path).unwrap();
    verify(&path).unwrap();
    assert_eq!(std::fs::read(&path).unwrap(), before);
    assert_eq!(
        std::fs::read_dir(path.parent().unwrap()).unwrap().count(),
        1
    );
    assert!(verify_local(&path, "wrong", &POLICY, &jobs()).is_err());
    assert!(verify_local(&path, "profile", &[0; 32], &jobs()).is_err());
    let mut changed = jobs();
    changed.swap(0, 1);
    assert!(verify_local(&path, "profile", &POLICY, &changed).is_err());
    assert!(verify_local(&path, "profile", &POLICY, &changed[..2]).is_err());
}

#[test]
fn rejects_changed_evidence() {
    for sql in [
        "UPDATE runs SET generation=2",
        "INSERT INTO runs VALUES(2,'other','profile',zeroblob(32),1)",
        "UPDATE commands SET reply=x'0100FE' WHERE id=1",
        "UPDATE commands SET digest=zeroblob(32) WHERE id=3",
        "UPDATE commands SET state='dispatching',reply=NULL WHERE id=2",
        "UPDATE commands SET request='wrong' WHERE id=2",
        "INSERT INTO commands VALUES(4,1,'extra',zeroblob(32),'completed',x'00')",
        "DELETE FROM outbox WHERE seq=6",
        "INSERT INTO outbox VALUES(1,10,1,1,'extra')",
        "UPDATE outbox SET generation=2 WHERE seq=4",
        "UPDATE outbox SET kind='other' WHERE seq=7",
        "UPDATE outbox SET seq=20 WHERE seq=2",
        "INSERT INTO native_events VALUES(1,1,1,x'01')",
        "INSERT INTO effects(operation,run,batch,child,step,attempt,budget,kind) VALUES(1,1,'b',1,'s',1,1,'x')",
        "CREATE VIEW extra AS SELECT * FROM runs",
        "PRAGMA user_version=2",
    ] {
        let f = fixture();
        Connection::open(&f.0).unwrap().execute_batch(sql).unwrap();
        assert!(verify(&f.0).is_err(), "{sql}");
    }
}

#[test]
fn rejects_live_links_sidecars_and_nonregular_files() {
    let f = fixture();
    let root = f.0.parent().unwrap();
    let alias = root.join("other");
    assert!(verify(&alias).is_err() && !alias.exists());
    assert!(verify(root).is_err());
    std::os::unix::fs::symlink(&f.0, &alias).unwrap();
    assert!(verify(&alias).is_err());
    std::fs::remove_file(&alias).unwrap();
    std::fs::hard_link(&f.0, &alias).unwrap();
    assert!(verify(&f.0).is_err());
    std::fs::remove_file(&alias).unwrap();
    for suffix in ["-wal", "-shm", "-journal"] {
        let sidecar = root.join(format!("journal.sqlite{suffix}"));
        File::create_new(&sidecar).unwrap();
        assert!(verify(&f.0).is_err());
        std::fs::remove_file(sidecar).unwrap();
    }
    let writer = f.open();
    assert!(verify(&f.0).is_err());
    drop(writer);
    verify(&f.0).unwrap();
    File::options()
        .write(true)
        .open(&f.0)
        .unwrap()
        .set_len(16 * 1024 * 1024 + 1)
        .unwrap();
    assert!(verify(&f.0).is_err());
}
