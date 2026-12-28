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
