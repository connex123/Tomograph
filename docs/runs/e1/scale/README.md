# What changes when a batch doubles?

With a shared parent, increasing the batch from three to six pairs added about **6.2 seconds** on average. Preparing each pair separately added **33.7 seconds**. Both workflows produced the same branch results on a 100,000-posting SQLite database.

| Pairs | Session | Fresh parents | Shared parent | Elapsed saved | Fresh CPU | Shared CPU |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | 1 | [33.463 s](session-1-1.json) | [15.490 s](session-1-2.json) | 53.71% | 25.97 s | 12.73 s |
| 3 | 2 | [33.873 s](session-2-4.json) | [15.395 s](session-2-3.json) | 54.55% | 25.51 s | 12.94 s |
| 6 | 1 | [66.957 s](session-1-3.json) | [21.609 s](session-1-4.json) | 67.73% | 50.75 s | 19.77 s |
| 6 | 2 | [67.719 s](session-2-2.json) | [21.680 s](session-2-1.json) | 67.99% | 51.88 s | 18.99 s |

Summing each strategy across sessions before computing reductions gives **54.1% elapsed and 50.1% host CPU** for three pairs, **67.9% elapsed and 62.2% host CPU** for six. In the six-pair batches, initialization through first disk copy took 106.43 seconds combined with separate parents and 17.86 seconds with shared parents. That accounts for 88.58 of the 91.39 seconds saved. This comparison includes the additional driver lifecycles, inventory checks and cleanup required by the fresh workflow.

## How to check it

The [frozen plan](plan.json) fixes the image, driver, branch digests, order and sampling interval. Session two reversed session one. Each session started in a separate operator process on the same dedicated m7i.xlarge running Virtax 0.1.21. Every batch began and ended with an empty inventory. Each pair applied conflicting +700 and −300 cent adjustments to account 42 on separate writable disks. All 72 outcomes matched their expected digests and the parent passed all 36 integrity checks.

The [driver and collector revision](https://github.com/connex123/Tomograph/commit/b3ad0d15d55b7b828dcad2a52444891bce5706ae) verified 1,434 events and 514 operations across 22 journals. An earlier launch supplied a bare address and stopped before creating a VM. After confirming empty inventory, the operator started the entire frozen schedule in a new directory. No partial timings entered the comparison.

Replay the redacted journals and recompute the sample metrics from the repository root.

```sh
python3 scripts/e1_scale.py replay docs/runs/e1/scale fe275c237a4a13efe0013cd9851c4f14dce38d25136a04bdfceeb48f87336c84
```

The [live procedure](../../../implementation/performance.md#three-versus-six-pairs) describes the two sessions. Host CPU includes all activity on the machine. The sessions shared a boot and potentially warm caches. Two observations per size show the observed spread only. They cannot establish a latency distribution, independent host reproducibility or a reduction in the AWS bill. Replay checks recorded consistency and cannot authenticate the original host.
