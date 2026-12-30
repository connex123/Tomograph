# Does sharing a parent still help with equal grading?

Yes, in both blocks on this host. Reviewing the same two SQLite patches from one parent took **74.45 seconds combined** versus **108.42 seconds** for separate reviews. The shared workflow used **31.3% less elapsed time** and **30.6% less aggregate host CPU**. Each workflow ran four clean graders per block.

![The original passed six cases, the mask seven and the repair eight. Both shared reviews spent about as long grading as separate reviews.](comparison.svg)

## What stayed equal

Each candidate received an independent clean original grade and an independent clean candidate grade. Both workflows graded the exception mask first in block one and the full repair first in block two. The original scored 6/8 every time. The exception mask scored 7/8 because it still accepted a seven-byte index. The full repair passed 8/8.

| Block | Workflow and evidence | Elapsed | Host CPU | Clean grades | VM launches |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | [Separate](arm-1.json) | 54.345 s | 42.03 s | 4 | 16 |
| 1 | [Shared](arm-2.json) | 38.001 s | 29.21 s | 4 | 10 |
| 2 | [Shared](arm-3.json) | 36.448 s | 29.27 s | 4 | 10 |
| 2 | [Separate](arm-4.json) | 54.071 s | 42.26 s | 4 | 16 |

## What changed

Each separate review pairs the original with one candidate. Its two inspectors read both disks. The shared review puts one candidate on each disk and runs the two inspections once for the pair. Both workflows check the parent after branch execution and refuse an unapproved change on a late restore. Separate reviews repeat those controls. The shared workflow verifies the original on the parent and reconstructs it from the pinned fixture for clean grading. It has no independently inspected original child.

| Combined phase | Separate | Shared | Time saved |
| --- | ---: | ---: | ---: |
| Preparation through parent capture | 36.461 s | 17.329 s | 19.132 s |
| Remaining fork, inspection and cleanup | 31.503 s | 16.154 s | 15.349 s |
| Clean grading and teardown | 39.451 s | 40.317 s | −0.866 s |
| Operator and handoff outside drivers | 1.000 s | 0.649 s | 0.352 s |
| Total | 108.416 s | 74.449 s | 33.967 s |

Grading took slightly longer in the shared workflow. Most of the savings came from parent preparation. The earlier [50.2% result](../candidates/) compared workflows with different numbers of clean grades. The two experiments ran at different times. Subtracting their percentages cannot isolate the effect of grading.

## Verify it locally

The [plan](plan.json) pins the driver, scanner, source revisions, fork schedule and grade order. Each handoff binds one candidate to its side, the complete inspected journal, the requested order and the clean baseline. Replay checks 14 distinct journals, 920 events, 344 operations and 16 clean grades. It also checks each candidate against the local regression.

```sh
python3 scripts/e1_candidates.py replay --matched docs/runs/e1/matched eaedba6bf12bfa631c82495bc1649b670d048f46a0dec09ac764a11b96fad9d9
```

The [collector](https://github.com/connex123/Tomograph/commit/1a3e06620bdc8950cae405c81844ea4525935589) ran the [matched procedure](../../../implementation/performance.md#matching-the-clean-grades) with the previous single-file driver and scanner on one dedicated m7i.xlarge running Virtax 0.1.21. Two blocks cannot establish cross-host reproducibility, a latency distribution or AWS billing savings. Replay checks the recorded evidence without authenticating the host. The [local two-file fixture](../../../../fixtures/multifile-case/) is a separate experiment.

## Follow-up

The separate workflow ran first only when the mask was graded first. The [four-block follow-up](../balanced/) tested the two missing combinations. This recording remains the original two-block result.

## Independent Python check

From a clean checkout with Python 3.10 or newer, run the following command. It works offline without building Tomograph or importing any collector code.

```sh
python3 -I -S -B scripts/independent_review.py
```

The [second implementation](../../../../scripts/independent_review.py) needs just the script, `plan.json` and the four `arm-*.json` files. If you copy them to one directory, run `python3 -I -S -B independent_review.py .` there. The script contains the published digest. Use a trusted copy of the script.

Expect 14 distinct journals, 920 events and 16 clean grades. The verifier checks paired operations, disk copies, Point restores, inspection sources, candidate order, grade bindings, exact failed cases and cleanup. It recalculates elapsed time and aggregate host CPU from the sample series. The combined reductions round to 31.3% and 30.6% respectively.

This check uses fixed regression expectations. The main verifier additionally reruns the SQLite fixture and checks the full native protocol. Both rely on recorded observations and neither authenticates the original host.
