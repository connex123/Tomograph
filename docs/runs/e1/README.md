# SQLite pilot on Virtax 0.1.21

All **18 trials** produced the same ordered pair of results. The left branch reproduced both original failures (6/8). The right branch applied the reviewed repair (8/8). Every trial ended with empty lab inventories. Five of six blocks had complete measurements.

Run `python3 scripts/e1_summary.py` from the repository root on Linux with Python 3.10+. The command checks the frozen plan and results digests, replays the redacted journals, recalculates metrics from raw samples and reports each paired time difference. The same evidence is checked by [the offline reviewer](../../../scripts/review.py).

## What took the time?

The first VM reached running state about 8.2 seconds into the driver journal. That setup cost dominated this short workload. The paired restore took less total time than sequential restore in four complete blocks and more time in one. Differences ranged from 101 ms faster to 101 ms slower. Five complete blocks on one host cannot establish a speed advantage.

| Strategy | Median elapsed | First VM ready | Host CPU | Peak RAM increase | Peak filesystem increase |
| --- | ---: | ---: | ---: | ---: | ---: |
| Boot twice and repeat setup | 11.219 s | 8.185 s | 8.60 s | 179.0 MiB | 334.8 MiB |
| Sequential Virtax restores | 10.972 s | 8.222 s | 8.38 s | 106.4 MiB | 334.8 MiB |
| Tomograph paired restores | 10.924 s | 8.190 s | 8.36 s | 140.7 MiB | 334.8 MiB |

Each cell is a median over blocks 1–4 and 6. In [trial 14](sqlite/trials/0014.json), host memory use never exceeded its initial sample. The frozen validity rule marked that sequential trial failed. A zero increase gives no estimate of actual guest usage. The archive retains all three trials from block 5. The filesystem counter measures allocated blocks on the host filesystem and cannot distinguish writes inside a preallocated pool.

## Reproduce and challenge

[Driver revision 9200304](https://github.com/connex123/Tomograph/commit/9200304b64e742809449a4c148f2f7c46f48711f) ran the [frozen plan](sqlite/plan.json) on a dedicated m7i.xlarge with a [pinned image and driver](sqlite/profile.json). Three unscored warmups preceded the six permutations. Each strategy used the same ownership checks, journal and cleanup protocol. The sequential and paired strategies differ in restore scheduling. This comparison cannot quantify the cost of the journal itself.

- [Expected results](sqlite/expected.json) · [All collected results](sqlite/results.json) · [Trial journals and host samples](sqlite/trials/)
- [Live procedure and metric definitions](../../implementation/performance.md#e1-sqlite-scheduling-pilot)

The next pilot should separate image import from boot time, check guest accounting against an independent source and exercise longer setup workloads. Keep the confirmation experiment separate.
