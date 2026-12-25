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
    assert_ne!(changed["digest"], r["digest"]);
    g.stop();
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
    assert_eq!(fs::read(batch).unwrap(), before);
}
