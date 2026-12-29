# Does the six-pair result survive a reboot?

Yes, on this host. Across two Linux boots, sharing one prepared parent for six branch pairs took **44.69 seconds** in total. Preparing a parent per pair took **136.69 seconds**. The measured reductions were **67.3% elapsed** and **62.5% aggregate host CPU**. The [earlier single-boot measurement](../scale/) was 67.9% and 62.2%, respectively.

| Boot and order | Fresh parents | Shared parent | Elapsed saved | Fresh host CPU | Shared host CPU |
| --- | ---: | ---: | ---: | ---: | ---: |
| [1 · fresh first](boot-1.json) | 68.328 s | 22.060 s | 67.72% | 52.82 s | 19.55 s |
| [2 · shared first](boot-2.json) | 68.359 s | 22.628 s | 66.90% | 52.41 s | 19.94 s |

Both strategies used the same driver and 100,000-posting SQLite workload. All 48 branch outcomes and 24 parent checks matched. Time through first disk copy totaled 107.21 seconds across the 12 fresh parents and 18.44 seconds across the two shared parents. This phase accounts for 88.77 of the 92.00 seconds saved.

## What the CPU measurements cover

| Boot | Workload | Operator CPU | Waited child CPU | Host CPU |
| --- | --- | ---: | ---: | ---: |
| 1 | Six fresh parents | 361 ms | 717 ms | 52.82 s |
| 1 | One shared parent | 107 ms | 386 ms | 19.55 s |
| 1 | Repository fork | 70 ms | 143 ms | 8.85 s |
| 2 | One shared parent | 112 ms | 395 ms | 19.94 s |
| 2 | Six fresh parents | 346 ms | 705 ms | 52.41 s |
| 2 | Repository fork | 75 ms | 142 ms | 8.89 s |

The first two CPU columns measure the operator including sampling, and the subprocesses it waited for including the driver and inventory CLI. They overlap the host measurement. Other host activity includes independently running provider services. These counters cannot isolate VM CPU or establish AWS billing savings.

## Where can repository repair benefit?

Each boot ended with a separate four-machine repository fork. The original passed six of eight cases, the repair passed all eight and the protected-test change was rejected before execution. The sibling and parent retained the original failures.

| Boot | Elapsed | Driver clock | Driver start through parent capture |
| --- | ---: | ---: | ---: |
| 1 | 10.890 s | 10.784 s | 8.123 s |
| 2 | 11.794 s | 11.707 s | 9.031 s |

This measures the preparation cost that multiple candidates could share. Testing repeated repairs against the same parent is still pending. The [separately recorded inspection and clean grading](../../repository/) have their own costs and guarantees. They were outside these two fork measurements.

## Replay

The [plan](plan.json) fixes the driver, image, workload, repository revisions and execution order. The [collector](https://github.com/connex123/Tomograph/commit/a0d042aa735c184c86eb9cb5eef3f38d3633389b) used the same driver binary as the prior scale run. The dedicated m7i.xlarge was stopped and started between runs with Virtax 0.1.21. The first file was checked against its saved digest after restart. Each boot ended with empty machine, disk, Point and network inventories.

```sh
python3 scripts/e1_boot.py replay docs/runs/e1/boot c74c4316db2a7eec628debae11176da633f89c6553354014ca060e884e86ac18
```

Replay checks two distinct boot hashes, 16 unique journals, 1,062 events, 382 operations, the local regression and sample arithmetic. See the [live procedure](../../../implementation/performance.md#six-pairs-across-linux-boots). A boot hash cannot authenticate a host. Both boots used one instance and persistent storage. This experiment does not test different hosts or establish a latency distribution.
