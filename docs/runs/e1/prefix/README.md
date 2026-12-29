# Rebuilding a database versus branching a prepared guest

[Driver 1583f5f](https://github.com/connex123/Tomograph/commit/1583f5fd5f48e4b3c7638ee133af014687afe751) ran six trials on one dedicated m7i.xlarge Linux host with Virtax 0.1.21. The [workload](../../../../scripts/e1_prefix.py) creates a SQLite database of indexed postings. On the next sequence number A adds 700 cents to account 42, while B subtracts 300 cents. Both ordered results matched the local reference in all six trials. The parent retained its original digest after both writes in all four reuse trials.

## Recorded observations

Each row is one trial, shown in execution order. The driver clock includes preparation, both branch writes, verification and teardown through final inventory. It excludes the outer CLI checks. The first preparation column is cumulative. Branch setup begins there and ends when the second database is prepared or both branches are running. The reuse paths also check the parent after both writes.

| Postings | Path and journal | First preparation | Branch setup | Cleanup | Total |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1,000 | [Rebuild twice](1000-cold-replay.json) | 8.011 s | 1.489 s | 0.326 s | 10.178 s |
| 1,000 | [Boot disk copies](1000-disk-copy.json) | 8.530 s | 3.052 s | 0.498 s | 12.977 s |
| 1,000 | [Restore pair](1000-paired-restore.json) | 7.754 s | 0.935 s | 0.486 s | 10.320 s |
| 100,000 | [Restore pair](100000-paired-restore.json) | 8.887 s | 0.658 s | 0.460 s | 11.934 s |
| 100,000 | [Boot disk copies](100000-disk-copy.json) | 8.992 s | 2.732 s | 0.484 s | 13.902 s |
| 100,000 | [Rebuild twice](100000-cold-replay.json) | 9.335 s | 1.848 s | 0.326 s | 12.483 s |

The 100,000-row paired trial finished about 0.55 seconds before rebuilding. Roughly 0.45 seconds of that difference had already accumulated by the first completed database, before branching began. At 1,000 rows the rebuild finished first. Booting disk copies took the longest at both sizes. One run per configuration cannot establish a speed advantage.

Each reuse trial captured a freshly prepared parent and created two separate writable copies. Disk copies booted fresh kernels. Paired restores used the captured VM state. The measurements cover reuse within a single trial. They do not establish the benefit of retaining a base between jobs.

## Verify offline

From the repository root on Linux, run the following with Python 3.10 or newer.

```sh
python3 scripts/e1_series.py docs/runs/e1/prefix --replay c855801a4154e83723fe7c30bb7ff73028b857f6fb4ea2ff54405ea0d57aa29a
```

The verifier checks the ordered file digests, distinct trial identities, image and Point lineage, boot versus restore operations, branch digests, ownership and cleanup. The series digest covers the concatenated binary SHA-256 digests of the six journal files in the order above. The host compared all 254 private SQLite records with their JSONL projections and verified 88 completed operations. Separate inventory reads showed no remaining machines, disks, Points or networks. Public files use aliases. Offline replay checks consistency and cannot authenticate the host.

[Live reproduction procedure](../../../implementation/performance.md#prepared-sqlite-disk-qualification) · [Earlier scheduling pilot](../)
