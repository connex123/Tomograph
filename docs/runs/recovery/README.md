# Live parent recovery and randomized branch tests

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
