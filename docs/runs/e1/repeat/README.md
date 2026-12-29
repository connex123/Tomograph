# Three branch pairs from one prepared parent

On one dedicated Linux host, two batches using a shared parent took **30.46 seconds combined**. Preparing a new parent for each pair took **66.59 seconds combined**. Both paths ran the same 100,000-posting SQLite workload with paired restores. The measured difference was 54.3% in elapsed time and 49.3% in aggregate host CPU time.

![Elapsed time in each block grouped by phase](comparison.svg)

Each block ran both strategies once. The second block reversed the order. A batch always produced three pairs, with a fresh writable disk for every child. The shared parent lived only within a batch. No machine or Point carried over into the next batch.

| Block and evidence | Parents | Elapsed | Host CPU | RAM increase | Filesystem increase |
| --- | ---: | ---: | ---: | ---: | ---: |
| [1 · fresh](arm-1.json) | 3 | 33.483 s | 24.68 s | 288.4 MiB | 335.7 MiB |
| [1 · reuse](arm-2.json) | 1 | 15.233 s | 12.70 s | 207.4 MiB | 334.8 MiB |
| [2 · reuse](arm-3.json) | 1 | 15.230 s | 12.30 s | 174.3 MiB | 334.8 MiB |
| [2 · fresh](arm-4.json) | 3 | 33.104 s | 24.65 s | 244.2 MiB | 335.7 MiB |

## Where the difference came from

The time from driver initialization to first disk copy includes image import, boot, SQLite preparation and Point capture. Across the two blocks these intervals totaled 53.12 seconds with six fresh parents and 17.58 seconds with two shared parents. **35.54 of the 36.12 seconds saved** came from this phase.

The chart groups durations by phase. Green covers the first disk copy intent of each pair through the parent integrity check. Orange includes retirement, final cleanup, inventory checks outside the driver and operator overhead. The fresh path pays for three separate driver lifecycles per batch. This measures the cost of those workflows. It cannot tell us how much faster a single restore would be.

RAM and filesystem figures are peak increases above each batch's first host sample. They include shared services and can miss activity inside a preallocated pool. CPU covers all host activity. These two blocks on one m7i.xlarge with Virtax 0.1.21 support a workload-specific observation. They do not establish per-VM resource use, isolation against arbitrary code, a latency distribution or a general performance guarantee.

## What replay checks

The [plan](plan.json) pins the driver digest, image, order and expected logical database digests. Each A branch adds 700 cents to account 42 and each B branch subtracts 300 cents at the same next sequence. Every branch checks the initial state before writing. All 24 branch outcomes matched, and the parent retained its original digest after every pair. The driver checks ownership and inventory between pairs. The replay validates distinct child identities, Point lineage, receipts, intermediate removal order, parent checks and final inventory events.

The host compared 492 SQLite events byte for byte with JSONL exports and checked 176 completed commands across eight journals. Public records contain aliases. Replay verifies the recorded histories and recomputes sample arithmetic. It cannot authenticate the original provider.

From the repository root with Python 3.10 or newer on Linux, run

```sh
python3 scripts/e1_repeat.py replay docs/runs/e1/repeat 81ca5a8e33671a339d2c97547fe109de1e08e43abc8fafeff18e5d5a4c20a9c2
```

The [offline reviewer](../../../../scripts/review.py) includes these results. Regenerate the chart with `python3 scripts/e1_repeat_chart.py`. See the [live procedure](../../../implementation/performance.md#repeated-pair-qualification) and [driver revision](https://github.com/connex123/Tomograph/commit/e94b74ae36a7123e4313b527232f2e1b630f08bb).
