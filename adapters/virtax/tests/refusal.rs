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
