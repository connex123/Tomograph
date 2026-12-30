# Local batch experiment

Run `tomo experiment --local results-local 17` on a trusted Linux host with mkfs.ext4 on PATH and /usr/bin/python3. The directory must be new. Sizes 2 through 1000 are accepted. Each experiment keeps four sparse 32 MiB ext4 images, their source trees, a SQLite journal, three individual grading records and report.json. Reserve at least 150 MiB. The output stays on the local host. The experiment creates no external resources.

1. Enqueue three grade jobs in a deterministic scheduler replay. A simulated 128 MiB workload ceiling permits one at a time. Advance on completion. The capacity input is synthetic and the reservation is logical.
2. Commit each intent and dispatch to SQLite. Populate a clean test filesystem from the fixed fixtures and compare it with the baseline using the userspace scanner. Check expected directory types, file content, mode and the source tree's link count. Link topology on arbitrary guest images remains unknown.
3. Run the grading policy before starting Python. With the changed visible test, require rejection and omit the trial. For the other two jobs execute the compiled-in fixture corresponding to the checked bytes under the trusted local subprocess harness. Only the batch size is configurable. The controller never passes image or report bytes as code.
4. Score all returned answers against the independent Rust oracle. Commit the response under the active generation and replay the same request key to check the stored reply. Failures interrupt the experiment. An incomplete directory is diagnostic evidence only. Start a new run in another directory.
5. Recheck the recorded claims before writing report.json. The original program must double-count the first ID on retry. The repair must keep the sum unchanged. A separate case checks distinct IDs with equal values.

## Check a closed experiment

Run `tomo replay --evidence results-local` after the writer exits. This reads the original v2 JSON files, checks a closed SQLite journal in immutable mode, rescans all four images and compares their full SHA-256 digests against the recorded jobs. The scanner checks both complete seven-path fixture trees, including unchanged files. Replay runs no candidate code and writes no results. Any mismatch exits with status 1 and no grade on stdout.

Keep the original JSON encoding and artifact names. Reformatting the files, adding duplicate keys or leaving SQLite sidecars prevents full replay. Preserve interrupted experiments for diagnosis. Do not delete sidecars to force acceptance. Source directories are staging inputs and are ignored during replay. Use a trusted directory with no concurrent writers. Consistency across local artifacts cannot establish authenticity against a coordinated rewrite.

See the [317-item comparison](../../docs/runs/grading/) for the original bug, changed test and repair.

Use `tomo replay results-local/report.json` to validate these specific controls, the simulated reservation sequence, the nine journal event records, reported change paths, changed file digests and recomputed grades. This report-only mode accepts v1 and v2 and reads only that JSON. It cannot authenticate origin or prove an arbitrary reported program ran. It does not reread disk images or SQLite. The independent Python integration test compares the actual SQLite replies and outbox to the exported report at both size boundaries.

The local process limits do not constitute a VM sandbox. Keep PATH, working directories and fixture sources trusted. This experiment has no live forks, CPU enforcement, hidden test guarantee, user-provided execution or automated resumption of interrupted trials. The journal crash tests exercise separate file-backed provider fixtures.

## Durable advisory identity

[DurableGuard](src/identity.rs) owns a dedicated single-writer SQLite journal and an in-memory shadow guard for one controller slot. The journal records the highest issued epoch, a fingerprint of each binding, a unique observation digest, and the writer generations that issued and retired it. It never restores CPU counters or pending advice.

1. Provision a new file once with `create` in a trusted private directory (0700). Use a stable nonzero 32-byte slot identifier. Store the slot identifier independently. After interruption call `recover` on that exact database. Recovery never creates a missing database.
2. Reconcile the provider and obtain a fresh authoritative observation. Supply its canonical digest and the corresponding binding to `bind`. The caller must verify freshness, identity and exclusivity. The library detects receipt reuse but cannot authenticate caller-supplied observations.
3. Tag samples with the returned epoch at collection. Use `observe` and consume a fresh advisory once via `take` under the controller lock. This library has no actuator.
4. Call `retire` before a provider transition or after the guard invalidates a faulty binding. Wait for success before continuing. On a storage failure stop, drop the writer and recover. A crash may consume an epoch without publishing it. Never reuse it.

Keep the file and SQLite sidecars together on a durable local filesystem with working advisory locks. After loss or rollback of that state, quarantine the slot. An independent monotonic witness would be required to detect rollback to a consistent older snapshot. Receipt history grows with each issuance. The controller currently retains it to reject replay.

[Run the SIGKILL campaign](../../docs/runs/siblings/identity/#kill-the-controller-between-identities)
