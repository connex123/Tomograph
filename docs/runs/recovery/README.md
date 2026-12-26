# Live recovery and randomized branch tests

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
