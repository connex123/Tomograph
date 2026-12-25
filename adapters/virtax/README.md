# P01 · Virtax inventory reader

This independent Rust workspace pins the official virtax crate to 0.1.15, the version used in the initial API review. Its minimum Rust version is 1.100. The primary workspace remains on Rust 1.88. Enter this directory before running Cargo so rustup selects the adapter toolchain.

```sh
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
```

The tests require no cluster. For an authorized live inventory, inject VIRTAX_API (an explicit HTTPS endpoint) and VIRTAX_API_KEY through the runtime's secret mechanism. Use a read-only identity. Run `cargo run --locked -- --read-only` on the designated host. No login fallback, cloud provisioning or lifecycle mutation is implemented. Failure returns a nonzero exit and no partial report. Keep inventory IDs private.

The reader checks the control version and lists machines, disks, networks and Points twice within one 30-second budget. It reports a stable ID-sorted view with dependency IDs, phase or storage state where applicable, build and rules. Changed reads, duplicate IDs or mixed builds fail. Two identical observations cannot establish that every resource is visible, that the view is atomic or that a resource belongs to this controller. This report must never authorize deletion or adoption. Verify cluster identity, release compatibility, label round-trip, permission scope and inventory visibility in G0 before wiring a trusted provider into recovery.
