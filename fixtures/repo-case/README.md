# A real recovery verifier regression

Run `python3 scripts/repo_case.py` from the repository root on Linux. This local check runs two historical versions of one Tomograph file against identical SQLite journals in temporary directories, then checks the current verifier. It needs neither Git history nor cloud credentials.

The [original file](https://github.com/connex123/Tomograph/blob/e7a57f018eba88c66ee59fae7429018d426f0525/scripts/recovery_source.py) reused the previous file size when checking SQLite's shared memory index. With a zero-byte write-ahead log it accepted a seven-byte index. Without a log or rollback journal it raised an unexpected exception. [The repair](https://github.com/connex123/Tomograph/commit/9df8f63367169365a628eb5403ed3ddff9efcb69) reads each sidecar's own size.

The runner stores the original as text, applies the historical edit in memory and checks both full file digests before loading either. The ledger helpers and SQL migrations are from the current checkout. The fixtures exercise setup verification only. The historical sources are trusted repository code. No candidate input, autonomous agent or guest execution is involved.

| Case | Expected | Original | Repair |
| --- | --- | --- | --- |
| Clean database or empty log | Accept | Accept | Accept |
| Empty log and one or two complete 32 KiB index pages | Accept | Accept | Accept |
| Empty log and partial index | Reject | Accept | Reject |
| Index without a log | Reject | Unexpected exception | Reject |
| Pending log or rollback journal | Reject | Reject | Reject |

The test suite also checks a candidate that converts the unexpected exception to a rejection. That candidate still accepts the partial index and fails the workload.

## Run the same cases on Virtax

Use an exclusive, empty Linux lab with [the live adapter prerequisites](../../adapters/virtax/), the pinned Python image and Virtax 0.1.21. Build the adapter with `TOMO_LAB_IPV4` set to the private lab address. Set `VIRTAX_API` and `VIRTAX_API_KEY` privately and use a local lab root of mode 0700. The driver creates four machines, one Point and their disks. Keep the private journal for reconciliation if the command fails.

```sh
umask 077
(cd adapters/virtax && cargo build --locked --features virtax-021 --bin live)
python3 scripts/review_repo_fork.py --live-disposable adapters/virtax/target/debug/live \
  --root "$LAB" > "$LAB/repository.json"
python3 scripts/review_repo_fork.py --replay "$LAB/repository.json"
```

Only the parent receives the staged sources. Each invocation checks the inherited bundle against the driver digest, drops to UID 65534 and runs isolated Python. The parent completes its baseline before capture. A and B restore from separate copies of the same frozen boot disk. B applies the pinned repair, then A and the original parent rerun without receiving a patch. A late restore D checks the inherited original and replaces it with a fixed unapproved file. The guest must refuse that file before compilation.

The operator compares the driver report with SQLite and JSONL, verifies every operation through cleanup and reruns the local oracle. Public replay checks aliases, recorded state transitions and outcomes. This experiment covers a trusted staged repository subset and guest-reported results. It does not test in-flight Python memory continuity, independent disk inspection, arbitrary agent patches or a separate clean grader.

## Inspect frozen copies and grade in fresh VMs

In the same empty lab, use the adapter built above and a reviewed static scanner. Keep both the scanner digest and the resulting recording digest for independent replay.

```sh
cargo build --locked --release -p tomo-inspector --bin tomo-scan --target x86_64-unknown-linux-musl
SCANNER=target/x86_64-unknown-linux-musl/release/tomo-scan
SCANNER_SHA256=$(sha256sum "$SCANNER" | cut -d' ' -f1)
python3 scripts/review_repo_fork.py --live-disposable adapters/virtax/target/debug/live \
  --root "$LAB" --scanner "$SCANNER" --scanner-sha256 "$SCANNER_SHA256" > "$LAB/inspected.json"
sha256sum "$LAB/inspected.json"
python3 scripts/review_repo_fork.py --replay "$LAB/inspected.json" --scanner-sha256 "$SCANNER_SHA256"
```

The driver remounts each candidate guest root read-only before capture. Two inspector VMs read separate unmounted copies of the final A and B disks. Each scan checks the candidate directory and one source file, with an 8192-byte file limit and a 16 MiB read budget. Both scans must agree and match the approved original on A and repair on B.

After cleanup the operator binds the public inspection history to two source digests. Two fresh graders reconstruct the matching reviewed revisions and rerun all eight cases. The graders never execute arbitrary disk contents. This check covers the scoped source file, not a full checkout or an untrusted patch.

## Challenge the verdict with two negative controls

Use the same dedicated lab and adapter prerequisites as the four-machine run. This separate recording has no scanner or clean grading stage.

```sh
python3 scripts/review_repo_fork.py --live-disposable adapters/virtax/target/debug/live \
  --root "$LAB" --controls > "$LAB/controls.json"
python3 scripts/review_repo_fork.py --replay "$LAB/controls.json"
```

B runs the pinned original with a wrapper that converts the orphan-index exception into a rejection. The seven-byte index must still be accepted incorrectly. The operator requires exactly this one failure. The parent and A must still show both original failures.

On a late restore D, the trusted bootstrap checks the staged bundle and changes the partial-index expectation from rejection to acceptance. It checks the bundle again before loading the test code. The driver requires the exact edited test digest, the unmodified source digest and no grade. An unrelated bundle mismatch fails the run. This deliberate fault tests detection of a changed assertion. It does not establish that an unprivileged candidate can write to the protected tests.
