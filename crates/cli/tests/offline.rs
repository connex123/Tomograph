use std::process::Command;
fn invoke(args: &[&str]) -> std::process::Output {
    Command::new(env!("CARGO_BIN_EXE_tomo"))
        .args(args)
        .output()
        .unwrap()
}
#[test]
fn history_exit_status() {
    let ok = invoke(&["events", "../../fixtures/contracts/v1/reconciled.json"]);
    assert!(ok.status.success());
    assert!(String::from_utf8_lossy(&ok.stdout).contains("1 completed"));
    assert!(
        !invoke(&["events", "../../fixtures/contracts/v1/invalid.json"])
            .status
            .success()
    );
    assert!(!invoke(&["events", "does-not-exist"]).status.success());
}
#[test]
fn synthetic_evidence_never_claims_live_success() {
    let result = invoke(&["verify", "../verify/fixtures/synthetic.json"]);
    assert!(result.status.success());
    assert!(String::from_utf8_lossy(&result.stdout).contains("offline check only"));
    assert!(
        !invoke(&["verify", "../../fixtures/contracts/v1/reconciled.json"])
            .status
            .success()
    );
}

#[test]
fn reset_is_a_separate_negative_control() {
    use std::{io::Write, process::Stdio};
    let input = include_str!("../../verify/fixtures/synthetic.json");
    let recorded = input.replace("\"synthetic\"", "\"recorded\"");
    // Only A's last response changes. No real VM data is used in this test.
    let (before, after) = recorded.split_once("\"seq\": 20,").unwrap();
    let after =
        after
            .replacen("\"ready\"", "\"empty\"", 1)
            .replacen("\"sum\": 56", "\"sum\": null", 1);
    let (start, tail) = after.split_once("\"digest\": \"").unwrap();
    let (_, end) = tail.split_once('"').unwrap();
    let reset = format!("{before}\"seq\": 20,{start}\"digest\": null{end}");
    let run = |cmd: &str, data: &str| {
        let mut child = Command::new(env!("CARGO_BIN_EXE_tomo"))
            .args([cmd, "/dev/stdin"])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        child
            .stdin
            .take()
            .unwrap()
            .write_all(data.as_bytes())
            .unwrap();
        child.wait_with_output().unwrap()
    };
    assert!(run("verify", &recorded).status.success());
    assert!(!run("verify-reset", &recorded).status.success());
    assert!(!run("verify", &reset).status.success());
    let outcome = run("verify-reset", &reset);
    assert!(outcome.status.success());
    assert!(String::from_utf8_lossy(&outcome.stdout).contains("offline negative control"));
}
