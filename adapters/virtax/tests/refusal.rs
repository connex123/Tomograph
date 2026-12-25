use std::process::Command;

#[test]
fn no_implicit_connection_or_secret_echo() {
    for (args, endpoint, reason) in [
        (vec![], "https://example.invalid", "Usage"),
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
