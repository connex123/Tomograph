# Which patch fixed the SQLite bug?

The original verifier crashed on an orphan index and accepted a seven-byte index. One change caught the exception. The other repaired the size check. Tomograph restored both candidates from the same running parent, inspected their final disks twice and tested each revision in a separate clean VM.

![Original 6/8, exception mask 7/8, full repair 8/8. Shared reviews took about 26 seconds and separate reviews about 53 seconds.](comparison.svg)

| Revision | Clean results | Remaining failures |
| --- | ---: | --- |
| Original | 6/8 | Accepted a partial index and threw an exception on an orphan index |
| Exception mask | 7/8 | Accepted a partial index |
| Full repair | 8/8 | None in these eight cases |

Each review checked the parent again after both candidates ran. The parent reproduced both original failures. A late restore received an unapproved source change and refused to run it. Two separate inspectors read copies of both final disks and agreed on each source digest and length. Clean graders reconstructed the allowlisted revisions from trusted fixtures, checked their hashes against the inspection handoff and reproduced the results. This experiment covers pinned changes to one file. It cannot assess arbitrary submitted patches.

## Cost of reviewing both changes

A separate review pairs one candidate with the original. Running two such reviews gives both candidates a clean grade and runs the original grade twice. A shared review uses the two child slots for the candidates and checks the baseline on the parent. Both candidates still receive separate clean grades. This changes the amount of baseline evidence collected.

| Block | Workflow | Elapsed | Host CPU | VM launches |
| --- | --- | ---: | ---: | ---: |
| 1 | [Separate, mask first](arm-1.json) | 53.252 s | 39.39 s | 16 |
| 1 | [Shared](arm-2.json) | 26.397 s | 19.87 s | 8 |
| 2 | [Shared](arm-3.json) | 26.490 s | 20.01 s | 8 |
| 2 | [Separate, repair first](arm-4.json) | 53.046 s | 39.82 s | 16 |

Across both blocks the shared workflow reduced elapsed time by **50.2%** and aggregate host CPU by **49.7%**. These are ratios of summed measurements on one dedicated m7i.xlarge with Virtax 0.1.21. Two blocks do not establish a latency distribution, per-VM usage or a billing reduction.

| Phase across both blocks | Separate | Shared | Difference |
| --- | ---: | ---: | ---: |
| Driver start through parent capture | 35.511 s | 17.656 s | 17.855 s |
| Remaining fork, inspection and teardown | 30.327 s | 15.004 s | 15.324 s |
| Clean grading and teardown | 39.514 s | 19.734 s | 19.780 s |
| Operator, inventory checks and handoff outside drivers | 0.946 s | 0.493 s | 0.453 s |
| Total | 106.298 s | 52.887 s | 53.411 s |

The phase totals explain why a claim about parent reuse alone would overstate the result. About one third of the elapsed difference came from preparation through parent capture. The largest difference came from clean grading, where the shared workflow avoided repeating the original grade.

## Check the evidence

The [frozen plan](plan.json) binds the driver, scanner, revisions and execution order. The [implementation](https://github.com/connex123/Tomograph/commit/150fc2a732d70a7c7c11d3efa1ada28c2b351932) checked private SQLite journals against their event exports. Public files contain aliases. Replay validates 12 distinct journals, 864 events, 324 operations, six inspection handoffs and 12 clean grades. It repeats the local regression and recomputes host metrics. Replay cannot authenticate the host.

```sh
python3 scripts/e1_candidates.py replay docs/runs/e1/candidates 1f14c6321594abfac82eb180421110e7a86bbfe8a85e5c5e41510ee180e5132a
```

Run `python3 scripts/e1_candidate_chart.py` to regenerate the figure. See the [live procedure](../../../implementation/performance.md#comparing-two-repository-candidates) and [original regression](../../repository/).
