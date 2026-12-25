# Tomograph

Rust tools for testing continuity and isolation when branching a running machine on Virtax. The first milestone supplies a real volatile worker, an offline transcript verifier and a transactional command journal. A separate read-only Virtax inventory client compiles against the native SDK. Live VM continuity remains unverified.

## Try the offline checks

Use x86-64 Linux with rustup, a C compiler, Python 3, e2fsprogs (mkfs.ext4) and a writable temporary directory supporting Unix sockets. The first build downloads Rust 1.88 and locked dependencies. No cluster or API keys are needed.

```sh
cargo build --workspace --locked
cargo test --workspace --locked
target/debug/tomo demo --offline results-demo
target/debug/tomo verify results-demo
target/debug/tomo grade crates/grader/fixtures/tamper.json
target/debug/tomo audit crates/audit/fixtures/example.json
python3 scripts/check_offline.py
target/debug/tomo events fixtures/contracts/v1/reconciled.json
target/debug/tomo verify crates/verify/fixtures/synthetic.json
```

The demo requires a fresh output directory. It writes a [synthetic evidence bundle](crates/verify/README.md) and immediately verifies the lineage, event transitions, public witness values and repair verdict. No candidate code executes. The audit prints a proposed order and protected resources without changing anything. A successful command means a report was generated. Inspect its policy, reward or completeness fields before interpreting it.

The integration script builds real ext4 images from trusted fixture files, compares them without mounting, and checks the detected paths against the independent grade cases. The original bug scores zero, an edit to the tests is rejected without a reward, and the repair scores one. Answers are synthetic. For your own clean, controlled test images use `target/debug/tomo diff before.ext4 after.ext4`. Never pass an untrusted guest image to the local fixture scanner.

Try `target/debug/tomo events fixtures/contracts/v1/invalid.json` to see a duplicate completion rejected with nonzero status. A valid history can contain failures or unresolved operations. The verifier checks the internal consistency of one synthetic or recorded single-disk transcript. It cannot authenticate a recording, reproduce a secret-dependent digest offline or qualify a live platform.

## Components and limits

| Component | What runs today |
|---|---|
| [Inspector](crates/inspector/) | Bounded userspace comparison of clean test images. Hard-link topology, ACLs, xattrs, timestamps and volatile state are excluded. |
| [Grader](crates/grader/) | Fixed-path policy, independent numeric oracle, candidate digest and case binding for offline transcripts |
| [Inventory audit](crates/audit/) | Compare inventory snapshots and ownership records, protect retained dependencies and suppress unsafe cleanup plans |
| [Batch worker](fixtures/worker/README.md) | Long-running Rust process and Unix socket client, durable sequence and marker, transient challenge and accumulator. Restart and reset are negative controls. |
| [Fork verifier](crates/verify/) | Five machine roles, independent sum, observed digest comparisons, disk lineage, two observation rounds and before/after inventory checks |
| [Operation evidence](proto/v1/README.md) | Typed event validation, protobuf contract and independent Python wire check |
| [Command journal](crates/journal/) | Single local SQLite writer, durable command intents, generation checks, idempotent request keys, ordered outbox and restart tests. Caller supplies the canonical request digest. Local recovery handles delayed provider listings, ambiguous ownership and retry budgets. The live provider is pending. |
| [Virtax inventory](adapters/virtax/) | Read-only Rust SDK client with a separate pinned toolchain and fail-closed inventory checks |
| [Guest lifecycle](crates/guest/) | Local socket harness with incarnation fencing and bounded messages |
| [Scheduler](crates/scheduler/) | Deterministic replay with fair admission, memory reservations and delayed hibernation outcomes |

No live orchestrator, remote provider mutations, guest grading, host telemetry or performance measurements are included yet. The components have separate tests. The journal and event archive still require a controller adapter. Use disposable local fixture data only.

## Development

Run `cargo fmt --all --check` and `cargo clippy --workspace --all-targets --locked -- -D warnings`. The [CI workflow](.github/workflows/ci.yml) includes protobuf and static musl checks. See the [implementation roadmap](docs/implementation/roadmap.md), [ticket graph](docs/implementation/backlog.csv) and [master design](docs/master-plan.md). The queue takes accepted IDs explicitly. It does not infer live qualification from a successful local test.

### Reproduce the crash boundary

Run `cargo test --locked -p tomo-journal --test process_crash`. A disposable child creates a local provider receipt and pauses before returning. The parent kills only that child, reopens SQLite, verifies the uncertain outcome, reconciles the existing receipt, rejects another dispatch and checks an unrelated sentinel. This exercises a real process crash with a simulated provider. It does not certify live recovery.

Next, verify version compatibility and inventory visibility on a qualified Virtax installation, then run an owned disposable boot probe and native fork matrix (P04–P06). Keep credentials and raw evidence outside the repository.

## Provenance

The supplied project concept and planning documents predate this implementation. The Rust workspace, worker, journal, offline checks, protocol and CI were authored for this repository with AI assistance. The transcript fixture is synthetic. Virtax and its SDK are external projects. No upstream runtime is bundled. Cargo.lock records exact dependencies including serde, serde_json, ext4-view, sha2, fs2 and rusqlite with bundled SQLite. Review dependency licenses and the dated contribution history before release. The owner has not selected a distribution license.
