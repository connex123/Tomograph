# Two-file SQLite ledger regression

Run `python3 scripts/multifile_case.py` from the repository root. This synthetic local fixture uses a fresh in-memory SQLite database for every version and case. It makes no AWS calls and supplies no VM performance evidence.

Two ledgers can reuse both a request ID and an account name. Within a ledger, replaying a posting should insert zero new rows. Looking up a balance must only include postings from the requested ledger.

| Version | Write behavior | Read behavior | Passing cases |
| --- | --- | --- | ---: |
| Original | Request IDs collide across ledgers | Balances mix ledgers | 4/8 |
| Writer only | Key includes ledger | Balances mix ledgers | 6/8 |
| Reader only | Request IDs collide across ledgers | Query includes ledger | 6/8 |
| Both files | Key includes ledger | Query includes ledger | 8/8 |

The two partial repairs score equally and fail different tests. For instance, the writer-only fix still reports 700 cents for an absent ledger. The reader-only fix drops a valid debit because another ledger used the same request ID.

The [runner](../../scripts/multifile_case.py) pins the bytes of [all eight protected cases](cases.json) and the four source snapshots before compiling any code. It checks both the insert counts and the balance, then requires the specific failure results for each negative control. The snapshots are trusted examples. The runner has no patch input and provides no sandbox for untrusted code. The cases exercise new databases only. Migrating existing postings and resolving conflicting retries are outside this fixture.

## Inspecting a pair on ext4

The [scanner](../../crates/inspector/src/bin/tomo-scan.rs) accepts `tomo-scan DEVICE SLOT SIZE_BYTES --repo-pair` on a quiescent, unmounted whole virtio attachment. The existing `--repo` scope remains single-file. The pair scope requires exactly `balance.py` and `journal.py` in `/tomo-repository/work`. The parent is root-owned with mode 0755. The work directory has mode 0700. Files have mode 0600 and 1–8192 bytes each. The work directory and both files require UID and GID 65534. One device handle and one 16 MiB read budget cover both files and all metadata checks. A missing, extra, linked or invalid file blocks the entire report.

A successful report has scope `repo-pair-v1`, a `files` object keyed by both filenames with `sha256` and `bytes` for each, a shared `bytes_read` counter and `needs_recovery` set to false. The scanner measures bytes without running them. A well-formed report alone cannot authorize grading.

Run `cargo test --locked -p tomo-inspector --bin tomo-scan` with e2fsprogs installed. Tests build real ext4 images at two block sizes, scan the complete repair snapshots and check the serialized report and rejection cases. They exercise the filesystem reader locally. The [live qualification](../../docs/runs/multifile/) combined two independent scans per branch with a handoff binding the approved manifest and protected case digest to clean grading. Keep the protected cases outside the writable candidate tree.

## Run the inspected ledger profiles

Follow the [dedicated lab setup](../repo-case/README.md) with a current driver and a reviewed static scanner supporting `--repo-pair`. Keep the plan digest independently before starting.

```sh
OUT=$LAB/ledger-pairs-01
PLAN=$(python3 scripts/review_multifile.py freeze "$OUT" --binary "$DRIVER" --scanner-pin "$SCANNER_SHA256")
python3 scripts/review_multifile.py live-disposable "$OUT" "$PLAN" --binary "$DRIVER" --scanner "$SCANNER" --root "$LAB"
python3 scripts/review_multifile.py replay "$OUT" "$RECORDING_SHA256"
```

The first fork compares the original and full repair. The second compares writer-only and reader-only changes. Each grader reconstructs one pinned revision in a clean VM. The handoff binds the complete fork history and protected cases to both inspected manifests. Only plan.json, complete.json and partials.json are needed for public replay. Retain the private journals separately. Preserve any interrupted attempt and reconcile lab resources before another run.

### Recovering the operator

Keep the latest phase name and digest printed to stderr in a separate trusted log. After an operator interruption, repeat the same live command with `--resume DIGEST` using the latest saved value. Retain the original private results directory, lab root, journals, driver and scanner. Recovery checks the records under the exclusive lab lock. A completed run can be replayed offline.

An intent without matching evidence means the job may already have run. Stop and reconcile the private journals and lab inventory manually. Never delete the intent, derive a replacement receipt from the run directory or issue the same job again on the assumption that an empty lab means it never ran.

To exercise four deliberate process deaths, freeze a fresh plan and substitute `scripts/multifile_drill.py` for `scripts/review_multifile.py` in the live command only. The Linux supervisor retains each receipt across child deaths. Use only on a dedicated disposable lab.

For the [active VM drill](../../docs/runs/multifile/active/), freeze a separate plan and use `scripts/multifile_active.py` in the live command. Run the supervisor as a dedicated Linux process with procfs and child subreaper support. Keep the supervisor alive until the final receipt. It kills only its own operator children. If a driver fails, a running event is missed, inventory remains or the supervisor loses its receipts, preserve the private directories and investigate before any further dispatch. Ordinary `--resume` continues to reject unclosed intents.

### Driver loss during cleanup

Use a separate empty disposable lab with the same setup as the inspected profiles above. Build the live adapter with `--features virtax-021,fault-drills` and pin its lab address. Keep the scanner digest independently. The supervisor deliberately kills its grading driver after the right VM removal succeeds and before the receipt is written.

```sh
OUT=$LAB/ledger-driver-01
PLAN=$(python3 scripts/multifile_driver.py freeze "$OUT" --binary "$DRIVER" --scanner-pin "$SCANNER_SHA256")
python3 scripts/multifile_driver.py live-disposable "$OUT" "$PLAN" --binary "$DRIVER" --scanner "$SCANNER" --root "$LAB"
```

Save the pending digest printed to stderr outside the run directory. The supervisor normally completes recovery itself. If it exits after printing that digest and before reserving cleanup, repeat the live command with `--resume "$PENDING"` using the saved digest. Keep the original lab root, endpoint, binaries and private directories. If the digest is unavailable or cleanup has already been reserved, preserve the journals and reconcile manually. Never clear an intent to retry. Only `plan.json` and `driver.json` belong in the [public recording](../../docs/runs/multifile/driver/).

### Two successive driver deaths

Use a fresh private directory and freeze the two-interruption schedule explicitly. The live command reads that schedule from the pinned plan.

```sh
OUT=$LAB/ledger-driver-02
PLAN=$(python3 scripts/multifile_driver.py freeze "$OUT" --twice --binary "$DRIVER" --scanner-pin "$SCANNER_SHA256")
python3 scripts/multifile_driver.py live-disposable "$OUT" "$PLAN" --binary "$DRIVER" --scanner "$SCANNER" --root "$LAB"
```

The supervisor kills the original driver after removing the right VM. It then kills the first replacement after removing the left VM. Keep both stderr receipts in a trusted log. If the supervisor itself stops after printing a receipt, use only the latest digest with `--resume`. The `pending` digest can authorize the first recovery before its reservation. The `second` digest binds the earlier checkpoint and can authorize final cleanup before its reservation. After either reservation without a corresponding result, preserve all private evidence and investigate. Never delete a reservation to force a retry.

### Live grading gate

Use the same pinned driver, lab endpoint and trusted scanner setup as above in an empty disposable lab. Reserve a new private run directory with the freeze command.

```sh
OUT=$LAB/ledger-gate-01
PLAN=$(python3 scripts/inspection_gate.py freeze "$OUT" --binary "$DRIVER" --scanner-pin "$SCANNER_SHA256")
python3 scripts/inspection_gate.py live-disposable "$OUT" "$PLAN" --binary "$DRIVER" --scanner "$SCANNER" --root "$LAB"
```

Record the returned sha256 separately. Only plan.json and gate.json belong in the [public recording](../../docs/runs/multifile/gate/). This run has no resume mode. After interruption preserve started.json and the private journals, reconcile the lab and use a fresh directory for another run.

### Cross-fork grading requests

Use a fresh private directory and the same pinned lab setup as the live grading gate. The operator holds one lock through two inspections, two swapped requests and two matched controls. Each accepted request grades the original and the repair.

```sh
OUT=$LAB/ledger-swap-01
PLAN=$(python3 scripts/fork_swap.py freeze "$OUT" --binary "$DRIVER" --scanner-pin "$SCANNER_SHA256")
python3 scripts/fork_swap.py live-disposable "$OUT" "$PLAN" --binary "$DRIVER" --scanner "$SCANNER" --root "$LAB"
```

Save the returned sha256 outside the lab. Publish only plan.json and swap.json from the run directory. If interrupted, preserve the reservation and private journals and reconcile the lab before starting a new run in another directory.
