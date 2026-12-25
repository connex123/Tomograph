# Native Virtax tools

This independent Rust workspace pins the official virtax crate to 0.1.15, the version used in the initial API review. Its minimum Rust version is 1.100. The primary workspace remains on Rust 1.88. Enter this directory before running Cargo so rustup selects the adapter toolchain.

```sh
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
```

The tests require no cluster. For an authorized live inventory, inject VIRTAX_API (an explicit HTTPS endpoint) and VIRTAX_API_KEY through the runtime's secret mechanism. Use a read-only identity. Run `cargo run --locked -- --read-only` on the designated host. The default inventory binary has no login fallback, cloud provisioning or lifecycle mutation. Failure returns a nonzero exit and no partial report. Keep inventory IDs private.

The reader checks the control version and lists machines, disks, networks and Points twice within one 30-second budget. It reports a stable ID-sorted view with dependency IDs, phase or storage state where applicable, build and rules. Changed reads, duplicate IDs or mixed builds fail. Two identical observations cannot establish that every resource is visible, that the view is atomic or that a resource belongs to this controller. This report must never authorize deletion or adoption. Verify cluster identity, release compatibility, label round-trip, permission scope and inventory visibility in G0 before wiring a trusted provider into recovery.

## Live experiment

The separate `live` binary creates and removes real resources. Use an exclusive, empty, disposable [single-host lab](../../infra/) only. Build on the control host with TOMO_LAB_IPV4 set to its private address. An unpinned build refuses to connect. Verify the exact build identifier in platform.rs before deployment. The adapter uses the private HTTP API on port 7400, without transport encryption. Keep the endpoint on the same host and inaccessible from external clients. A pinned IP and matching software build do not authenticate a cluster.

From this directory build as an unprivileged user without operator credentials.

```sh
TOMO_LAB_IPV4="$PRIVATE_IP" cargo build --locked --bin live
```

Install the reviewed binary in a trusted path. Use a single operator and the same lock file across runs. On the lab host supply VIRTAX_API_KEY privately at runtime, set LIVE to the installed binary's absolute path and run from a new private directory. Do not enable shell tracing.

```sh
umask 077
export VIRTAX_API="http://${PRIVATE_IP}:7400"
run=$(mktemp -d)
cd "$run" || exit 1
flock -n /run/lock/tomograph-live "$LIVE" --live-disposable 17 >report.json
```

Use a batch of 2 to 10,000. The parent computes a pending sum and keeps a random challenge in its running process. Two children restore from the same Point. A double-counts the retry, B deduplicates it. A third copy boots from disk alone. A late restore checks the original Point again after the writes. The host validates twelve observations, including the final states of the parent, A and B. Each command uses a separate nonterminal stream. Only a successful run with two empty inventory reads after cleanup emits a report.

Treat a nonzero exit or a missing report as inconclusive. Preserve lab.jsonl privately. It contains IDs and synced mutation intents and receipts. Reconcile uncertain outcomes against the actual inventory before retrying. Never authorize cleanup by name or inherited label. The driver attempts cleanup of returned IDs even after an error. A process crash or an uncertain remote mutation can leave resources behind. This driver has no automated crash recovery.

Render a successful report offline from the repository root with `python3 scripts/live_report.py report.json report.html`. The aggregate report omits credentials, provider IDs and challenges. It checks a fixed trusted BusyBox fixture with a mutable 1.37 image tag. It cannot prove guest authenticity, hostile isolation or general correctness of candidate patches. The HTML reader checks the grade arithmetic and displays the driver's observations. It cannot authenticate its input.
