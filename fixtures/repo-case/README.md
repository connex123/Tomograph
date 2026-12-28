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
