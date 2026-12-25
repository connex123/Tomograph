# Native Virtax experiment

All six runs passed on one isolated m7i.xlarge with nested KVM, Ubuntu 26.04, Virtax 0.1.20 build d9ad17fef3331ffd, and Rust SDK 0.1.15. The driver was compiled from [a5cd10e](https://github.com/connex123/Tomograph/commit/a5cd10e3982c7897e7990276aafb92cdd9e001c6) with the locked dependencies in the dev profile. Each run started from empty inventory. There were five guests per run, each with one virtual CPU, 512 MiB of memory and no requested network interface.

[Interactive campaign explorer](campaign.html) · [Six sanitized reports](reports.json) · [Downloadable first-run dashboard](batch-17.html) · [Reproduction instructions](../../../adapters/virtax/)

## What the driver observed

On a 17-item batch the parent accumulated 153. After the capture the parent advanced to 155. The A branch double-counted the first event and returned 154. The B branch suppressed the duplicate and returned 153. Only B earned a reward. Both began with the parent's original process commitment, pending sum and disk marker. A fresh boot from a copy of the frozen disk retained the batch metadata but returned zero and a different commitment. A late restore D recovered the original state and advanced to 156. Final reads checked the parent and both earlier branches for interference.

All six private journals had 67 records and 27 intent/receipt pairs apiece. A separate host-side check matched created machine IDs to stopped and removed IDs, writable disk IDs to removals and Point IDs to removals. A final CLI inventory found no machines, disks, Points or networks. The public summaries omit the IDs and commitments.

## Wall-clock timings

Times are milliseconds. Child phases include copying a frozen boot disk, waiting for it, creating the machine and observing the running state. Guest responses are checked separately and count toward total elapsed time.

| Batch in run order | Capture | A | B | Cold | D | Total |
|---:|---:|---:|---:|---:|---:|---:|
| 17 | 242 | 48 | 47 | 1232 | 50 | 7700 |
| 2 | 274 | 50 | 48 | 1228 | 57 | 7482 |
| 1000 | 257 | 47 | 43 | 1229 | 47 | 7462 |
| 10000 | 227 | 55 | 46 | 1250 | 50 | 6442 |
| 17 | 327 | 44 | 45 | 1228 | 46 | 7610 |
| 73 | 387 | 51 | 49 | 1221 | 48 | 7571 |

Median time to running was 48 ms across 18 restores and 1,228.5 ms across six cold boots. Median capture was 265.5 ms and median total was 7,526.5 ms. Total includes initial image import, API connection, guest interactions, verification and cleanup.

This is a same-host observation with fixed ordering, shared caches and a mutable BusyBox 1.37 tag. The repeated runs are correlated. No production latency, throughput or independent security guarantee follows from these results. A and B use two fixed code paths in the worker. The trial does not execute arbitrary submissions or prove recovery after a live provider crash.
