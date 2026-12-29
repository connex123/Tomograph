# The VM was gone, but its removal receipt was missing

On a dedicated Linux m7i.xlarge with Virtax 0.1.21, the original Rust driver graded both revisions, stopped the right VM and submitted its removal. The SDK returned success. The supervisor then killed the driver with SIGKILL before the driver could commit the receipt. The new driver finished cleanup with the original grades intact.

| Grading events | What the journal shows |
| --- | --- |
| 1–15 | Two fresh boots and two grades. The original passed 4/8 and the full repair passed 8/8. |
| 16–17 | The first writer stopped the right grader, public alias `r04`. |
| 18 | The first writer committed a removal intent for `r04`. Its command was still marked dispatching at interruption. |
| 19 | The second writer recorded two absence checks and closed operation 18. There is one removal intent for `r04`. |
| 20–28 | The second writer stopped and removed the left grader, removed both disks and verified empty inventory. |

The [recording](driver.json) contains 116 inspection events and 28 grading events. Its 54 operations match the [uninterrupted comparison](../). The run covered the original and complete fix only. All machine, disk, Point and network inventories were empty after cleanup.

## What authorized cleanup

The [collector](https://github.com/connex123/Tomograph/commit/51d1332) pinned the [plan](plan.json), both inspected file manifests, the grading request and the interrupted journal. It checked the original endpoint, SQLite command records and JSONL projection. It required the exact surviving left VM and both disks, with no other resources. The SDK checked two consistent inventories, including run labels, resource IDs, VM configuration, boot disk and phase. The replacement could record a recovered receipt only against the original pending command.

If the right VM remained present, reappeared or an unrelated disk appeared, the local rejection tests blocked cleanup. A second failure after reserving cleanup requires investigation. The drill assumes a trusted host and intact private storage. It does not establish recovery from a lost boot response, an interrupted grade, or a second crash during cleanup.

## Replay from the repository root

```sh
python3 scripts/multifile_driver.py replay docs/runs/multifile/driver c562b554eecd4275d0f30dcb23632e2f92559ba6f930cf1af03d65eb07f374bf
```

Public replay checks the two scans, case results, grading handoff, event order, target aliases and recovered receipt. The [standard reviewer](../../../../scripts/review.py) also compares grades and operation counts across independent forks. The signal and inventory observations rely on the collector. The private provider identities and SQLite files remain on the lab. See the [dedicated lab instructions](../../../../fixtures/multifile-case/#driver-loss-during-cleanup).
