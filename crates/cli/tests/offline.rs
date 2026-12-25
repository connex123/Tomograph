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
