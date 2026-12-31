use std::process::Command;

#[test]
fn no_implicit_connection_or_secret_echo() {
    for (args, endpoint, reason) in [
        (vec![], "https://example.invalid", "Usage"),
        (vec!["--placement"], "https://example.invalid", "Usage"),
        (
            vec!["--read-only", "--placement", "extra"],
            "https://example.invalid",
            "Usage",
        ),
        (
            vec!["--read-only", "--placement"],
            "http://example.invalid",
            "HTTPS",
        ),
        (
            vec!["--read-only", "--placement"],
            "https://example.invalid",
            "invalid API key",
        ),
        (vec!["--read-only"], "http://example.invalid", "HTTPS"),
        (
            vec!["--read-only"],
            "https://example.invalid",
            "invalid API key",
        ),
    ] {
        let result = Command::new(env!("CARGO_BIN_EXE_tomo-inventory"))
            .env_clear()
            .args(args)
            .env("VIRTAX_API", endpoint)
            .env("VIRTAX_API_KEY", "private sentinel")
            .output()
            .unwrap();
        assert!(!result.status.success());
        assert!(result.stdout.is_empty());
        let error = String::from_utf8(result.stderr).unwrap();
        assert!(error.contains(reason), "{error}");
        assert!(!error.contains("sentinel"));
    }
}

#[test]
fn disposable_lab_requires_an_exact_gate_and_an_explicit_private_endpoint() {
    for args in [
        vec![],
        vec!["--live-disposable"],
        vec!["--live-placement-demo"],
        vec!["--live-placement-demo", "extra"],
        vec!["--live-file-probe"],
        vec!["--live-file-probe", "/missing", "bad"],
        vec!["--live-attachment-probe"],
        vec!["--live-attachment-probe", "extra"],
        vec!["--live-disposable", "1"],
        vec!["--live-disposable", "17", "--extra"],
        vec!["--live-disposable", "17"],
    ] {
        let result = Command::new(env!("CARGO_BIN_EXE_live"))
            .env_clear()
            .args(args)
            .env("VIRTAX_API", "http://example.invalid:7400")
            .env("VIRTAX_API_KEY", "private sentinel")
            .output()
            .unwrap();
        assert!(!result.status.success());
        assert!(result.stdout.is_empty());
        let error = String::from_utf8(result.stderr).unwrap();
        assert!(!error.contains("sentinel"));
        assert!(!error.contains("connection"));
    }
}

#[test]
fn submission_gate_runs_before_any_provider_call() {
    for (file, reason) in [
        ("examples/correct.json", "VIRTAX_API required"),
        ("examples/value.json", "VIRTAX_API required"),
        ("examples/buggy.json", "VIRTAX_API required"),
        ("Cargo.toml", "expected a JSON object"),
        ("examples", "regular file"),
    ] {
        let result = Command::new(env!("CARGO_BIN_EXE_live"))
            .env_clear()
            .args(["--live-submit", "17", file])
            .output()
            .unwrap();
        assert!(!result.status.success());
        assert!(result.stdout.is_empty());
        assert!(String::from_utf8_lossy(&result.stderr).contains(reason));
    }
}

#[test]
fn review_requires_exact_binary_challenge_before_loading_worker() {
    use std::{io::Write, process::Stdio};
    let mut flags = vec!["--review-proof", "--review-reset-control"];
    if cfg!(feature = "virtax-021") {
        flags.push("--review-checkpoint");
    }
    for flag in flags {
        for size in [0, 31, 32, 33] {
            let mut child = Command::new(env!("CARGO_BIN_EXE_live"))
                .env_clear()
                .args([flag, "17", "missing-worker", &"0".repeat(64)])
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .spawn()
                .unwrap();
            child
                .stdin
                .take()
                .unwrap()
                .write_all(&vec![b'Z'; size])
                .unwrap();
            let result = child.wait_with_output().unwrap();
            assert!(!result.status.success());
            assert!(result.stdout.is_empty());
            let error = String::from_utf8(result.stderr).unwrap();
            assert_eq!(error.contains("32-byte review challenge"), size != 32);
            assert!(!error.contains("ZZZ"));
        }
    }
}
