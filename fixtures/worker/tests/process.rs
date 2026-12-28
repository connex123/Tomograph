use serde_json::Value;
use std::{
    fs,
    io::Write,
    path::PathBuf,
    process::{Child, Command, Stdio},
    thread,
    time::Duration,
};

struct Guest {
    root: PathBuf,
    worker: Option<Child>,
}
impl Guest {
    fn cmd(&self) -> Command {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_tomo-worker"));
        cmd.env("TOMO_ROOT", &self.root);
        cmd
    }
    fn start(&mut self) {
        self.worker = Some(self.cmd().arg("serve").spawn().unwrap());
        for _ in 0..100 {
            if self.call(&["ping"], &[]).is_some() {
                return;
            }
            thread::sleep(Duration::from_millis(20));
        }
        panic!("worker unavailable");
    }
    fn stop(&mut self) {
        if let Some(mut worker) = self.worker.take() {
            let _ = worker.kill();
            worker.wait().unwrap();
        }
    }
    fn call(&self, args: &[&str], input: &[u8]) -> Option<Value> {
        let mut c = self
            .cmd()
            .arg("client")
            .args(args)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        c.stdin.take().unwrap().write_all(input).unwrap();
        let result = c.wait_with_output().unwrap();
        result
            .status
            .success()
            .then(|| serde_json::from_slice(&result.stdout).unwrap())
    }
}
impl Drop for Guest {
    fn drop(&mut self) {
        self.stop();
        let _ = fs::remove_dir_all(&self.root);
    }
}

#[test]
fn volatile_witness_and_cold_restart() {
    let root = std::env::temp_dir().join(format!("tomo-worker-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let mut g = Guest { root, worker: None };
    let nonce = "00".repeat(32);
    let query = ["query", &nonce];
    let challenge = (0..32).collect::<Vec<u8>>();
    let prepare = ["prepare", "10", "origin"];
    g.start();
    assert!(g.call(&prepare, &challenge[..31]).is_none());
    assert!(
        g.call(&["prepare", "10001", "origin"], &challenge)
            .is_none()
    );
    g.call(&prepare, &challenge).unwrap();
    assert!(g.call(&prepare, &challenge).is_none());
    let r = g.call(&query, &[]).unwrap();
    assert_eq!(r["sum"], 55);
    assert_eq!(
        r["digest"],
        "6d55ee883232c22f2e808f1ece3b95e3cb77aa7be982ff4670897547929c1f69"
    );
    assert_ne!(
        g.call(&["query", &"11".repeat(32)], &[]).unwrap()["digest"],
        r["digest"]
    );
    g.call(&["increment"], &[]).unwrap();
    g.call(&["mark", "A"], &[]).unwrap();
    let changed = g.call(&query, &[]).unwrap();
    assert_eq!(changed["sum"], 56);
    assert_eq!(
        changed["digest"],
        "178f92a84ad4e40aa17fc1426ed79dd4c3eca38b8a8a702251b78e4aa2831c24"
    );
    g.stop();
    assert!(g.root.join("run/tomo-worker.sock").exists());
    g.start();
    let empty = g.call(&query, &[]).unwrap();
    assert_eq!(empty["n"], 10);
    assert_eq!(empty["marker"], "A");
    assert_eq!(empty["status"], "empty");
    assert!(empty["digest"].is_null() && empty["sum"].is_null());
    assert!(g.call(&prepare, &challenge).is_none());
    assert!(g.call(&["increment"], &[]).is_none());
    fs::write(
        g.root.join("var/lib/tomo-worker/batch.json"),
        b"[[1,9],\"A\"]",
    )
    .unwrap();
    assert!(g.call(&query, &[]).is_none());
}

#[test]
fn explicit_negative_control_preserves_disk() {
    let root = std::env::temp_dir().join(format!("tomo-reset-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let mut g = Guest { root, worker: None };
    g.start();
    g.call(&["prepare", "1", "reset-test"], &[0; 32]).unwrap();
    let batch = g.root.join("var/lib/tomo-worker/batch.json");
    let before = fs::read(&batch).unwrap();
    g.call(&["reset"], &[]).unwrap();
    let answer = g.call(&["query", &"00".repeat(32)], &[]).unwrap();
    assert_eq!(answer["status"], "empty");
    assert_eq!(answer["digest"], Value::Null);
    assert_eq!(answer["sum"], Value::Null);
    assert!(g.call(&["increment"], &[]).is_none());
    assert!(g.call(&["prepare", "1", "reset-test"], &[1; 32]).is_none());
    assert_eq!(fs::read(batch).unwrap(), before);
}

#[test]
fn bounded_disk_input_and_failed_writes_preserve_worker() {
    use std::os::unix::fs::symlink;
    let root = std::env::temp_dir().join(format!("tomo-bounds-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let mut g = Guest { root, worker: None };
    g.start();
    let original = "x".repeat(64);
    g.call(&["prepare", "10000", &original], &[7; 32]).unwrap();
    let nonce = "22".repeat(32);
    let query = ["query", &nonce];
    let good = g.call(&query, &[]).unwrap();
    assert_eq!(good["sum"], 50_005_000);
    let dir = g.root.join("var/lib/tomo-worker");
    let batch = dir.join("batch.json");
    let saved = fs::read(&batch).unwrap();
    let mut oversized = saved.clone();
    oversized.resize(65537, b' ');
    for corrupt in [
        oversized,
        b"[[1],\"x\"]".to_vec(),
        b"[[1,2],\"bad label\"]".to_vec(),
        vec![255],
    ] {
        fs::write(&batch, &corrupt).unwrap();
        assert!(g.call(&query, &[]).is_none());
        assert!(g.call(&["mark", "ignored"], &[]).is_none());
        assert_eq!(fs::read(&batch).unwrap(), corrupt);
    }
    fs::remove_file(&batch).unwrap();
    let other = dir.join("other");
    fs::write(&other, &saved).unwrap();
    symlink(&other, &batch).unwrap();
    assert!(g.call(&query, &[]).is_none());
    fs::remove_file(&batch).unwrap();
    fs::write(&batch, &saved).unwrap();
    let pending = dir.join("pending");
    symlink(&other, &pending).unwrap();
    assert!(g.call(&["mark", "blocked"], &[]).is_none());
    assert_eq!(fs::read(other).unwrap(), saved);
    assert_eq!(g.call(&query, &[]).unwrap(), good);
    fs::remove_file(&pending).unwrap();
    fs::write(&pending, b"partial").unwrap();
    g.call(&["mark", "recovered"], &[]).unwrap();
    let result = g.call(&query, &[]).unwrap();
    assert_eq!(result["marker"], "recovered");
    assert_eq!(result["digest"], good["digest"]);
}

#[test]
fn restart_never_replaces_live_socket_or_regular_file() {
    let root = std::env::temp_dir().join(format!("tomo-socket-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let mut g = Guest { root, worker: None };
    g.start();
    assert!(!g.cmd().arg("serve").output().unwrap().status.success());
    assert!(g.call(&["ping"], &[]).is_some());
    g.stop();
    let socket = g.root.join("run/tomo-worker.sock");
    fs::remove_file(&socket).unwrap();
    fs::write(&socket, b"preserve").unwrap();
    assert!(!g.cmd().arg("serve").output().unwrap().status.success());
    assert_eq!(fs::read(socket).unwrap(), b"preserve");
}

fn running_guest(case: &str) -> Guest {
    let root = std::env::temp_dir().join(format!("tomo-seal-{case}-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let mut g = Guest { root, worker: None };
    g.start();
    g
}

#[test]
fn held_worker_only_accepts_a_single_fresh_binding() {
    let mut g = running_guest("binding");
    let barrier = "ab".repeat(32);
    let session = "cd".repeat(32);
    let stale = "ef".repeat(32);
    let nonce = "01".repeat(32);
    let seal = ["seal", &barrier];
    let bind = ["bind", &barrier, &session];
    let query = ["query", &nonce];
    let scoped = ["session", &session, "query", &nonce];
    let confirm = ["confirm", &barrier, &nonce];
    assert!(g.call(&confirm, &[]).is_none());
    assert!(g.call(&seal, &[]).is_none());
    g.call(&["prepare", "4", "origin"], &[9; 32]).unwrap();
    let before = g.call(&query, &[]).unwrap();
    assert!(g.call(&confirm, &[]).is_none());
    assert!(g.call(&bind, &[]).is_none());
    for invalid in [
        "a".repeat(63),
        "A".repeat(64),
        "x".repeat(64),
        "a".repeat(65),
    ] {
        assert!(g.call(&["seal", &invalid], &[]).is_none());
    }
    assert_eq!(
        g.call(&seal, &[]).unwrap(),
        serde_json::json!({
            "status":"held", "barrier":barrier, "n":4, "sum":10, "marker":"origin", "flushed":true
        })
    );
    assert!(g.call(&["ping"], &[]).is_some());
    for command in [
        seal.as_slice(),
        &["confirm", &stale, &nonce],
        &["confirm", &barrier, "short"],
        &["confirm", &barrier, &stale.to_uppercase()],
        &["reset"],
        &["increment"],
        &["mark", "drift"],
        &query,
        &scoped,
        &["bind", &stale, &session],
        &["bind", &barrier, &barrier],
        &["bind", &barrier, "invalid"],
        &["bind", &barrier, &session.to_uppercase()],
    ] {
        assert!(g.call(command, &[]).is_none());
    }
    let held = g.call(&confirm, &[]).unwrap();
    assert_eq!(
        held,
        serde_json::json!({
            "status":"held", "barrier":barrier, "n":4, "sum":10, "marker":"origin",
            "flushed":true, "digest":before["digest"]
        })
    );
    assert_ne!(
        g.call(&["confirm", &barrier, &stale], &[]).unwrap()["digest"],
        held["digest"]
    );
    assert_eq!(g.call(&confirm, &[]).unwrap(), held);
    assert_eq!(
        g.call(&bind, &[]).unwrap(),
        serde_json::json!({
            "status":"bound", "barrier":barrier, "session":session
        })
    );
    assert!(g.call(&["ping"], &[]).is_some());
    for command in [
        bind.as_slice(),
        &confirm,
        &["session", &session, "confirm", &barrier, &nonce],
        &["bind", &barrier, &stale],
        &seal,
        &query,
        &["increment"],
        &["mark", "unscoped"],
        &["reset"],
        &["session", &stale, "increment"],
        &["session", &stale, "query", &nonce],
        &["session", &session, "bind", &barrier, &stale],
        &["session", &session, "seal", &barrier],
        &["session", &session, "ping"],
    ] {
        assert!(g.call(command, &[]).is_none());
    }
    assert_eq!(g.call(&scoped, &[]).unwrap(), before);
    g.call(&["session", &session, "increment"], &[]).unwrap();
    g.call(&["session", &session, "mark", "child"], &[])
        .unwrap();
    let after = g.call(&scoped, &[]).unwrap();
    assert_eq!(after["sum"], 11);
    assert_eq!(after["marker"], "child");
    assert_ne!(after["digest"], before["digest"]);
    g.call(&["session", &session, "reset"], &[]).unwrap();
    assert!(g.call(&query, &[]).is_none());
    assert_eq!(g.call(&scoped, &[]).unwrap()["status"], "empty");
    g.stop();
    g.start();
    assert!(g.call(&scoped, &[]).is_none());
    assert!(g.call(&bind, &[]).is_none());
    assert!(g.call(&seal, &[]).is_none());
    assert_eq!(g.call(&query, &[]).unwrap()["status"], "empty");
}

#[test]
fn seal_confirm_and_bind_require_the_exact_durable_preparation() {
    let g = running_guest("drift");
    let barrier = "11".repeat(32);
    let session = "22".repeat(32);
    let seal = ["seal", &barrier];
    let bind = ["bind", &barrier, &session];
    g.call(&["prepare", "2", "snapshot"], &[42; 32]).unwrap();
    let directory = g.root.join("var/lib/tomo-worker");
    let batch = directory.join("batch.json");
    let pending = directory.join("pending");
    let original = fs::read(&batch).unwrap();
    let confirm = ["confirm", &barrier, &"33".repeat(32)];
    for command in [seal.as_slice(), confirm.as_slice(), bind.as_slice()] {
        fs::write(&pending, b"uncommitted").unwrap();
        assert!(g.call(command, &[]).is_none());
        fs::remove_file(&pending).unwrap();
        for changed in [
            r#"[[1,2],"edited"]"#,
            r#"[[1,2],"snapshot"] "#,
            r#"[[1,2,3],"snapshot"]"#,
        ] {
            fs::write(&batch, changed).unwrap();
            assert!(g.call(command, &[]).is_none());
            assert_eq!(fs::read_to_string(&batch).unwrap(), changed);
        }
        fs::remove_file(&batch).unwrap();
        assert!(g.call(command, &[]).is_none());
        fs::write(&batch, &original).unwrap();
        assert!(g.call(command, &[]).is_some());
        assert_eq!(fs::read(&batch).unwrap(), original);
    }
}

#[test]
fn mutations_disqualify_prepared_state_even_if_the_marker_is_reverted() {
    for command in [vec!["increment"], vec!["mark", "new"], vec!["reset"]] {
        let g = running_guest(command[0]);
        g.call(&["prepare", "2", "origin"], &[8; 32]).unwrap();
        g.call(&command, &[]).unwrap();
        if command[0] == "mark" {
            g.call(&["mark", "origin"], &[]).unwrap();
        }
        assert!(g.call(&["seal", &"33".repeat(32)], &[]).is_none());
    }
}
