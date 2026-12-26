# Live recovery and randomized branch tests

## Verify nine recoveries offline

[Download the reviewer kit](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/recovery/tomograph-recovery.zip) · [Walk through one restore](VERIFY.md) · [First three recordings](replay-021.json) · [SQLite and transport](replay-v2-021.json) · [Repeated recovery](replay-v3-021.json) · [Receipt and cleanup](replay-v4-021.json) · [Standalone verifier](../../../scripts/check_recovery.py)

Unzip the kit or use the repository root. Run on Linux with Python 3.10 or newer. No credentials or third-party packages are needed.

```sh
python3 scripts/check_recovery.py docs/runs/recovery/replay-021.json
python3 scripts/check_recovery.py docs/runs/recovery/replay-v2-021.json
python3 scripts/check_recovery.py docs/runs/recovery/replay-v3-021.json
python3 scripts/check_recovery.py docs/runs/recovery/replay-v4-021.json
python3 scripts/test_recovery.py
```

The verifier checks 279 ordered events, 108 native operations, 18 command histories and 18 inventory snapshots across the four files. It requires one restore dispatch in each trial. Each recovered receipt must match the original operation and the child identified in the inventory. The tests also change individual records to check that the verifier rejects inconsistent histories.

The [exporter](../../../scripts/export_recovery.py) ran on the original private records from the nine trials below. It checked the native ledger, the setup policy and token, the hash of the original JSONL prefix and the disposal result. It replaced private resource IDs and run tokens with trial-local aliases. The verifier can check these relationships without access to the lab. A consistent recording alone cannot prove its origin or distinguish the physical causes of two identical event sequences.

### Rebuild from new private trials

Use a separate private directory for each of the [unsealed drills](../../../adapters/virtax/README.md#restore-timeout-and-a-full-receipt-log). Supply their paths under the same private lab root and the original VIRTAX_API value. The exporter obtains the shared lab lock itself. Keep the raw records private.

```sh
python3 scripts/export_recovery.py "$TIMEOUT_DIR" "$FULL_DIR" "$RESTORE_DIR" > replay.json &&
python3 scripts/check_recovery.py replay.json
```

For the [SQLite and transport pair](../../../adapters/virtax/README.md#sqlite-rollback-and-transport-disconnect), supply exactly those two directories.

```sh
python3 scripts/export_recovery.py "$SQLITE_DIR" "$TRANSPORT_DIR" > replay-v2.json &&
python3 scripts/check_recovery.py replay-v2.json
```

For the [repeated recovery pair](../../../adapters/virtax/README.md#missing-child-and-interrupted-recovery), supply the two original trial directories. The exporter identifies each cut from the setup policy and checks the native and setup journals against the original 14 lines.

```sh
python3 scripts/export_recovery.py "$HIDDEN_DIR" "$TWICE_DIR" > replay-v3.json &&
python3 scripts/check_recovery.py replay-v3.json
```

For the two interruptions after a recovered receipt, run the following pair.

```sh
python3 scripts/export_recovery.py "$RECEIPT_DIR" "$CLEANUP_DIR" > replay-v4.json &&
python3 scripts/check_recovery.py replay-v4.json
```

The published kit includes only the public evidence, summary, verifier, tests and instructions. Rebuild with `python3 scripts/package_recovery.py`. CI compares the archive byte for byte with these sources.

## Recovery between writes and during disposal

[Driver 77a1f54](https://github.com/connex123/Tomograph/commit/77a1f5458740a5ac671a16e43dc7a98fd2bd93cf) · [Reports](faults-v4-021.json) · [Replay](replay-v4-021.json) · [Reproduction](../../../adapters/virtax/README.md#missing-child-and-interrupted-recovery)

Both runs lost the original restore response before a durable receipt. The harness confirmed that the restored child answered a guest command. A second SIGKILL interrupted recovery at two different points.

| Last durable event | Independent check | Restart behavior |
|---|---|---|
| 15, recovered receipt | The same child still answered | Revalidated the child and recorded the running observation |
| 20, child removal receipt | Only the parent remained and answered | Verified the original disposal dispatch and continued with the parent |

Both runs recorded one restore dispatch and one disposal dispatch. Each refused replay and left no machines, disks, Points or networks. The second case covers a durable removal receipt. It leaves open the case where the provider accepted removal but the recovering process died before recording it.

## Recovery after an incomplete listing or a second crash

[Driver f80d600](https://github.com/connex123/Tomograph/commit/f80d600e062ae6d8bc73ea50ec9ccb8472ae5923) · [Reports](faults-v3-021.json) · [Replay](replay-v3-021.json) · [Reproduction](../../../adapters/virtax/README.md#missing-child-and-interrupted-recovery)

Both trials began with a real restore and SIGKILL before the receipt. The original process left 14 events. The first recovery attempt had a different outcome in each trial.

| Trial | First recovery attempt | Next recovery attempt | Restore dispatches |
|---|---|---|---:|
| Hidden child | Refused cleanup and left 14 events | Matched the child, recorded events 15–16 and cleaned up | 1 |
| Second SIGKILL | Recorded events 15–16 and died before completing setup | Revalidated the child and began cleanup at event 17 | 1 |

For the visibility test the driver omitted the known child from its own listing. The independent CLI still saw it. The test covers temporary loss of visibility after acceptance. A permanently absent child leaves the operation unresolved.

In both trials the CLI confirmed the retained inventory and ran a guest command before and after the first recovery attempt. Each completed ledger contained 31 events and 12 native operations. Replay was refused. The final external inventory contained no machines, disks, Points or networks.

The second crash occurred after both the receipt and the running observation were durable. The later receipt and cleanup trials cover two adjacent boundaries.

## SQLite rollback and transport disconnect

[Driver eac3944](https://github.com/connex123/Tomograph/commit/eac394473b509bbe3920f8d50b02fdef886c1149) · [Reports](faults-v2-021.json) · [Replay](replay-v2-021.json) · [Reproduction](../../../adapters/virtax/README.md#sqlite-rollback-and-transport-disconnect)

| Live interruption | Last durable event | Restore dispatches | Child answered | Second recovery |
|---|---|---:|---|---|
| SQLite completion returned SQLITE_FULL | Restore intent 14 | 1 | Yes | Refused |
| Connection dropped during response DATA | Restore intent 14 | 1 | Yes | Refused |

The SQLite trial forced page allocation after the reply and its completion event were staged in a transaction. A connection-local cap caused SQLITE_FULL. The reopened journal showed the original dispatch with no reply or completion event. Host storage remained available.

The transport trial used the generated Virtax gRPC client on one dedicated TCP connection. The connector withheld response headers and closed on the first response DATA byte. The client failed before decoding a machine ID. This tests a lost reply after provider acceptance. It bypasses the high-level SDK's leader routing and does not establish behavior under a prolonged outage or an unaccepted request.

Each recovery found the same child as the separate CLI observation and recorded receipt 15 against intent 14. Each closed ledger contained 12 operations and 31 events across two generations. The harness checked both databases and final inventory after cleanup and after attempted replay. A final external inventory found no machines, disks, Points or networks.

## Controller timeout and receipt log exhaustion

[Driver 418fd39](https://github.com/connex123/Tomograph/commit/418fd39b4e67c3a18e216cbb6c5ea6f12c08699e) · [Redacted results](faults-021.json) · [Reproduction instructions](../../../adapters/virtax/README.md#restore-timeout-and-a-full-receipt-log)

Three trials on Virtax 0.1.21 tested recovery before the aggregate setup checkpoint. In each trial, the CLI independently found the child and ran a command on it before recovery. The driver identified that same child, completed cleanup and refused replay. The CLI confirmed an empty inventory.

| Interruption | SQLite events at failure | JSONL lines at failure | Restore dispatches | Recovery action |
|---|---:|---:|---:|---|
| Controller missed SDK reply | 14 | 14 | 1 | Completed the pending restore from inventory |
| JSONL write returned ENOSPC | 16 | 15 | 1 | Repaired the running observation from SQLite |
| SIGKILL before receipt | 14 | 14 | 1 | Completed the pending restore from inventory |

**Timeout.** A test channel withheld the successful SDK response until the controller's 250 ms deadline expired. The receiver closed before the SDK result could reach it. This establishes recovery after lost delivery inside the process. The experiment did not interrupt the network or test a provider that never accepted the request.

**Storage.** Linux /dev/full rejected one JSONL write after SQLite committed the observation. Recovery validated the first 15 lines byte for byte, the original writer's 16th event, the restore receipt and two matching inventories. It appended, synced and read back the missing line before cleanup. The test left the host filesystem and SQLite writable. A partially written line still blocks recovery.

The offline verifier checked each closed private ledger against its receipt log. Each had 12 operations and 31 events across two generations. The linked summaries omit raw identities and cannot independently authenticate the private records.

## Accepted restore before receipt and checkpoint

[Driver 3af3b81](https://github.com/connex123/Tomograph/commit/3af3b81e0a3cfd1c98991748e7029d593e0614c9) · [Redacted results](unsealed-021.json) · [Run the drill](../../../adapters/virtax/README.md#accepted-restore-without-a-receipt-or-checkpoint)

On Virtax 0.1.21 the driver sent itself SIGKILL immediately after a successful restore response. The last of 14 durable events was a restore intent. Neither the child ID nor a completed setup checkpoint was available to the recovery process.

1. The CLI listed the surviving resources twice. The child answered a command before recovery. The harness retained its ID separately.
2. The restarted driver validated the setup token, both native records and two inventory snapshots. It recorded the child against operation 14. The ID matched the CLI observation.
3. The harness verified a single restore dispatch, 31 events, 12 operations and refusal of a second recovery. The final CLI inventory was empty.

The two rejection cases below also passed on this binary. Across the three trials, the offline ledger verifier counted 42 operations and 109 events. The records summarize an internal experiment on a dedicated single-writer lab. Guest responsiveness alone cannot establish continuity of volatile memory. A timeout before the SDK returns or another interruption during recovery remains outside this test.

## One rejected restore before setup completion

[Driver 7e80ce7](https://github.com/connex123/Tomograph/commit/7e80ce7ec906c4d2045984b11fda97b4f3106fa3) · [Redacted records](rejection-021.json) · [Run the drill](../../../adapters/virtax/README.md#one-rejected-restore-before-setup-completion)

Virtax 0.1.21 returned a typed name limit error for one of two concurrent restore requests from a shared Point. The failing request used a 4096-byte name. The harness killed the driver with SIGKILL after 20 native events. Each individual response was durable, but the aggregate setup command still had no result.

| Rejected request | Guest that answered after the kill | Restore dispatches including recovery | Native events | Replay |
|---|---|---:|---:|---|
| A | B | 2 | 39 | Refused |
| B | A | 2 | 39 | Refused |

Each recovery checked two matching inventories, removed the parent and surviving machine, released all three writable disks and removed the Point. A separate CLI check confirmed an empty lab. The two protected-resource cases below also passed again on this binary. Across these four trials the offline ledger verifier counted 64 native operations and 166 events, excluding the CLI controls.

This tests an explicit validation error. A transport timeout or a crash before either response is recorded still requires reconciliation. The separate disk-full regression uses a local SQLite page limit. The lab storage remained healthy.

## Parallel restores with protected resources

[Driver fbecdbf](https://github.com/connex123/Tomograph/commit/fbecdbfa00926a10ab7ac9135da50e2cad089514) · [Redacted records](pair-021.json) · [Run the drill](../../../adapters/virtax/README.md#interrupted-parallel-restores-with-a-protected-vm-and-point)

The experiment dispatched both restores from one Point on Virtax 0.1.21. Both SDK requests succeeded. The driver deliberately omitted one receipt before sealing the checkpoint. The harness killed the driver after 19 events, then ran a command on the sibling whose receipt was saved. Each trial finished with two restore dispatches and 44 private native events. The CLI harness recorded its separate resource lifecycle outside those totals.

| Missing receipt | Sibling answered after SIGKILL | Reconciled operation | Protected VM retained memory | Retained Point restored a child | Replay |
|---|---|---|---|---|---|
| A | B | 17 | Yes | Yes | Refused |
| B | A | 18 | Yes | Yes | Refused |

After each crash, the CLI harness created a separate disposable VM and captured its Point. It recorded the machine, its boot disk, the Point and its frozen disk in a private file. The recovering driver checked two matching inventories, identified the missing sibling by the run, role, machine shape and assigned boot disk, and completed its original operation. Cleanup removed the experiment's resources, including both siblings. Two more driver observations confirmed that the four protected IDs remained.

The CLI independently checked the surviving inventory. The protected VM answered a fresh question with its original in-memory marker. A new child restored from its Point returned the same marker. Only then did the harness remove its own resources and check for an empty lab twice.

The same driver also passed the twelve earlier crash scenarios again. The fourteen runs together recorded 141 native operations and 371 events. Totals exclude CLI-created guard and verification resources. The final external check found zero machines, disks, Points and networks.

**Scope.** These trials cover a lost local receipt when both provider requests succeeded. A failed provider request, a crash before checkpoint sealing and an unrecognized third-party resource still require separate handling. The protected VM was an explicitly registered test workload created after the crash. The experiment never used an existing customer VM.

## Missing deletion receipts on Virtax 0.1.21

[Driver 653edb6](https://github.com/connex123/Tomograph/commit/653edb6f44a0f6f57f5602d04fcfc54f3bb89390) · [Redacted run records](removal-021.json) · [Reproduction guide](../../../adapters/virtax/README.md#fork-recovery-and-candidate-grading)

The expanded campaign ran ten fork drills and two parent controls sequentially on one dedicated nested Linux host. Each interrupted the driver with SIGKILL. The nine earlier scenarios were repeated in this campaign. All twelve recovered and refused replay. The twelve private journals contained 283 events and 107 completed resource operations covering 17 machines, 19 writable disks and nine Points. The final CLI inventory had no machines, disks, Points or networks.

| New interruption | Pending operation | Required survivors before cleanup | Receipt recorded on restart |
|---|---:|---|---:|
| Child machine removal | 19 | Parent, both writable disks, Point and frozen disk | 20 |
| Child disk removal | 21 | Parent, its writable disk, Point and frozen disk | 22 |
| Point removal before copying | 11 | Parent and its writable disk | 12 |

The test client received each successful deletion response and verified its target. It deliberately omitted the durable receipt, sealed the checkpoint and waited for SIGKILL. On restart, only the intent and dispatch remained for that command. The harness compared two CLI inventories. The driver separately required two matching SDK snapshots of all survivors, including the absence of the frozen disk after Point removal. Each new receipt completed the original operation. The harness compared the SQLite command and event history with the recorded requests and found one dispatch per operation.

Each of the three new trials, the lost restore and the running parent control added a foreign disk. Recovery refused while it was present. The harness confirmed unchanged ID lists, removed its own disk separately and verified the prior inventory before continuing. Those five disks are excluded from the driver totals.

**Limits.** This tests a missing durable acknowledgment at a sealed checkpoint. It does not simulate a network partition, an unavailable inventory service or an arbitrary process kill before sealing. The foreign disks were removed before cleanup. A foreign VM that stays operational through cleanup and a retained Point that can still fork remain separate tests.

## Seven fork interruptions and two parent controls

[Driver 8a482ee](https://github.com/connex123/Tomograph/commit/8a482eebecbb7db38dc14ed3680962e7ffebdf86) · [Redacted observations](fork-021.json) · [Drill guide](../../../adapters/virtax/README.md#fork-recovery-and-candidate-grading)

All nine SIGKILL trials ran sequentially on the isolated nested m7i.xlarge lab with Virtax 0.1.21, build `8c7846ee18fee6db`, rules 10. Across the nine private journals, 76 native resource operations completed and 202 events matched the JSONL files byte for byte. There were 12 machines, 14 writable disks and six Points. These counts exclude the two temporary foreign disks created by the harness.

| Last recorded action before interruption | Events before kill | Total events | Native operations | Marker to final log, ms |
|---|---:|---:|---:|---:|
| Parent disk ready | 4 | 7 | 2 | 224 |
| Point ready | 10 | 19 | 7 | 249 |
| Child disk ready | 13 | 24 | 9 | 244 |
| Restore submitted, receipt discarded | 14 | 31 | 12 | 487 |
| Child running | 16 | 31 | 12 | 362 |
| Child removal confirmed | 20 | 31 | 12 | 233 |
| Child disk removal confirmed | 22 | 31 | 12 | 240 |
| Parent running | 7 | 14 | 5 | 282 |
| Parent boot submitted, receipt discarded | 5 | 14 | 5 | 1,168 |

In the lost-restore case the arm process discarded the returned machine ID. A new process refused the unexpected inventory while a foreign disk was present. The harness compared all four resource ID lists, removed only its own sentinel and confirmed the prior inventory. The next process matched the existing child to the original run, role, Point context, shape and copied boot disk. It recorded the recovered receipt against operation 14 and observed readiness before cleanup. The parent-running control repeated the sentinel check. Both refused attempts advanced the journal generation without appending native events.

All seven fork trials rejected altered JSONL and altered SQLite records on isolated copies. They each recorded one setup dispatch and one cleanup dispatch. Independent CLI checks found empty inventories before and after every fork trial. All nine trials refused replay. The final CLI check found zero machines, disks, Points and networks.

The timing column uses the difference between the modification times of the kill marker and the final private log. It includes harness checks and any sentinel work. The JSON field `recovery_log_us` is the elapsed timestamp on the recovery driver's final inventory event, which excludes earlier inspection. These single observations cannot establish latency percentiles.

**Coverage limits.** The harness seals specific checkpoints before killing the driver. The removal drills interrupted after the service acknowledged removal and the receipt was durable. They do not establish recovery when that acknowledgment is lost. Other open cases include lost capture receipts, partial sibling operations, a retained Point and an unrelated live VM. Keep the lab exclusive and reconcile all unrecognized histories privately.

## Historical Virtax 0.1.20 campaign

The [driver build](https://github.com/connex123/Tomograph/commit/149f7bfdad3a995aee162fe5205f5f1e3e0b7224) ran on the isolated m7i.xlarge lab using nested KVM, a 64 GiB pool and Virtax 0.1.20. The Rust SDK was 0.1.15. The [drill guide](../../../adapters/virtax/README.md#recovery-drill-for-a-disposable-parent) explains the operator controls.

## Recovery after SIGKILL

Both [harness summaries](drills.json) record a single launch dispatch, reconciliation, empty inventory and refusal to replay. The first run recovered on generation 2. The second run used the sentinel option and recovered on generation 3.

1. The harness killed its own driver after the VM reached running state, before the SQLite launch was confirmed. The machine and disk receipts had reached the private log.
2. In the sentinel run, a separate disk was added. A recovery attempt refused the unexpected inventory. All three IDs were present and unchanged. The harness removed the extra disk separately by its returned ID.
3. The next recovery checked both provider snapshots and the receipts, reconciled SQLite and removed the parent and its disk. A repeated request was refused. The independent CLI check found no machines, disks, Points or networks.

The operator also exercised the foreign-disk sequence separately while developing the harness. No claim is made about automatic recovery with missing receipts, a crash during teardown or a half-created multi-branch run.

## Randomized batches

[Download the interactive campaign](campaign.html) and open it in a modern browser. [Sanitized inputs](samples.json) contain all twelve summaries and host measurements. The driver used the same fixed retry fixture as the [first six runs](../native/). Each batch size was drawn without replacement using Python's random.Random(149).sample(range(2, 10001), 12). Branch execution order was fixed. These runs were separate from the crash drills.

| Wall time in ms | Samples | Min | Median | Empirical p95 | Max |
|---|---:|---:|---:|---:|---:|
| Restore A, B or D | 36 | 40 | 45 | 53 | 58 |
| Cold boot | 12 | 1083 | 1086 | 1100 | 1100 |
| Capture | 12 | 212 | 248 | 416 | 416 |
| Cleanup | 12 | 479 | 502 | 567 | 567 |
| End to end | 12 | 6042 | 7088 | 7249 | 7249 |

Empirical p95 uses nearest rank. With twelve samples this selects the maximum. Child timing includes disk copy and waiting for the running phase. Guest requests count only in the total. Shared caches and same-host conditions limit comparisons.

Median host CPU busy time was 15.18% over the run intervals. The median drop from starting MemAvailable to the lowest sample was 203,742 KiB. CPU uses deltas of the first eight aggregate /proc/stat counters, excluding idle and iowait from busy time. Memory readings came from /proc/meminfo approximately every 100 ms. Both include unrelated host activity. These measurements cannot attribute memory or CPU to a specific guest.
