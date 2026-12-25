# Tomograph

Rust tools for testing continuity and isolation when branching a running machine on Virtax. The first milestone supplies a real volatile worker, an offline transcript verifier and a transactional command journal. A separate read-only Virtax inventory client compiles against the native SDK. Live VM continuity remains unverified.

## Try the offline checks

Use x86-64 Linux with rustup, a C compiler and a writable temporary directory supporting Unix sockets. The first build downloads Rust 1.88 and locked dependencies. No cluster or API keys are needed.

```sh
cargo build --workspace --locked
cargo test --workspace --locked
target/debug/tomo --version
target/debug/tomo events fixtures/contracts/v1/reconciled.json
target/debug/tomo verify crates/verify/fixtures/synthetic.json
```

Try `target/debug/tomo events fixtures/contracts/v1/invalid.json` to see a duplicate completion rejected with nonzero status. A valid history can contain failures or unresolved operations. The verifier checks the internal consistency of one synthetic or recorded single-disk transcript. It cannot authenticate a recording, reproduce a secret-dependent digest offline or qualify a live platform.

## Components and limits

| Component | What runs today |
|---|---|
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

The supplied project concept and planning documents predate this implementation. The Rust workspace, worker, journal, offline checks, protocol and CI were authored for this repository with AI assistance. The transcript fixture is synthetic. Virtax and its SDK are external projects. No upstream runtime is bundled. Cargo.lock records exact dependencies including serde, serde_json, sha2, fs2 and rusqlite with bundled SQLite. Review dependency licenses and the dated contribution history before release. The owner has not selected a distribution license.
