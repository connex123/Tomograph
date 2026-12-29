# A SQLite regression on Virtax

## Can a misleading patch pass?

[Driver c9dbb6f](https://github.com/connex123/Tomograph/commit/c9dbb6f80aea50eaab87a3fe46a3708ab88e604b) ran [two controls](controls.json) on four Virtax 0.1.21 machines. Replay with `python3 scripts/review_repo_fork.py --replay docs/runs/repository/controls.json` or use the unified reviewer below to check the pinned recording digest as well.

| Fork event | Observation |
| --- | --- |
| 8 | The parent passed 6/8. It accepted a seven-byte index and threw an exception on an orphan index. |
| 24 | B converted the exception into a normal rejection. The score rose to 7/8. The seven-byte index was still accepted. |
| 25–26 | A and the parent reproduced both original failures after B finished. |
| 33 | On late restore D the bootstrap changed the protected seven-byte expectation to acceptance. The bundle digest changed. The bootstrap stopped before importing the tests and returned no grade. |
| 60 | Inventory was empty after cleanup. |

The driver checked the exact source and edited test digests. All 22 commands completed and all 60 SQLite events matched the private JSONL export byte for byte. The public recording has SHA-256 `9c2eae988d19a3e8fdf67d5b0f6aa5b49ee1a58c3e009a8a68d33aa2c4b3b518`.

The [controls procedure](../../../fixtures/repo-case/#challenge-the-verdict-with-two-negative-controls) uses a trusted bootstrap to inject a specific edit. This tests detection of that edit. It does not measure isolation against hostile code. The independent scans and fresh graders below belong to a separate run.

## Independent inspection and clean grading

[Driver 5bfa96a](https://github.com/connex123/Tomograph/commit/5bfa96a6b776d865488679770b85fde2cb8245e0) ran the [144-event experiment](inspected.json) on Virtax 0.1.21. Run `python3 scripts/review.py --case 3` after the [local build](../../../README.md). The reviewer checks the pinned recording and scanner digests, reconstructs both histories and compares the recorded results with a fresh local run.

| Where to look | What happened |
| --- | --- |
| Fork events 1–33 | Parent, A and B reproduced the results below. Late restore D rejected a replacement before compilation. |
| Fork events 36 and 39 | The driver captured A and B separately after remounting each guest root read-only. |
| Fork events 52 and 65 | Two inspector VMs read different copies of the same pair of frozen disks without mounting them. Both found the original on A (5,234 bytes) and repair on B (5,052 bytes). Neither filesystem required journal recovery. |
| Fork event 116 and grade event 1 | The first lab inventory was empty after cleanup. The operator checked again before creating either grader. |
| Grade events 8 and 15 | Fresh VMs reproduced both original failures (6/8) and all repair passes (8/8). Each result includes the digest of the same public fork history. |
| Grade event 28 | The lab was empty. Separate CLI reads confirmed zero machines, disks, Points and networks. |

Across both journals the operator verified 54 completed commands and compared all 116 + 28 SQLite records byte for byte against their JSONL exports. The recording uses aliases. The host and offline copy agreed on SHA-256 `8b577e01675ee9eb63b1c74f31a5cded52e643dc535b3e7ba982f6e3eb20738f`.

The inspectors check one source file and its directory. The graders use the two matching, reviewed revisions supplied by the driver. An unknown digest blocks grading. This is a controlled historical repair. The recording cannot authenticate the host, certify arbitrary patches or establish a performance advantage. See the [live procedure](../../../fixtures/repo-case/#inspect-frozen-copies-and-grade-in-fresh-vms).

## Earlier four-machine experiment

[Driver revision 1635700](https://github.com/connex123/Tomograph/commit/163570035080cd54a728960eac2b7892f723d53b) ran this [60-event recording](sqlite.json) on the dedicated Linux lab with Virtax 0.1.21. Run the following in the repository root to replay the journal and compare it with fresh local SQLite checks. Python 3.10 or newer on Linux is sufficient for this command.

```sh
python3 scripts/review_repo_fork.py --replay docs/runs/repository/sqlite.json
```

## What changed?

The old verifier checked SQLite's shared memory index using a previous file's size. It accepted a seven-byte index next to an empty write-ahead log and raised an unexpected exception for an orphan index. The [historical fix](../../../fixtures/repo-case/) reads the size of each file separately.

Only the parent received the reviewed files. The driver captured the parent after the initial test run ended. Each restored VM checked the digest of the inherited files before dropping privileges to UID 65534. The driver sent the requested action and expected digest to each restore. B applied the historical edit to its own copy. A and the parent were tested again **after** B finished.

| Journal event | Machine | Recorded result |
| --- | --- | --- |
| 8 | Parent | 6 of 8 passed, both original failures reproduced |
| 9–11 | Parent | One Point with one frozen boot disk |
| 12–23 | A and B | Independent copies and restores |
| 24 | B | 8 of 8 passed with the pinned repair |
| 25–26 | A and parent | 6 of 8 passed on each, original source digest unchanged |
| 27–33 | Late restore D | Inherited the original, then rejected an unapproved replacement before compilation |
| 34–60 | Lab | Stopped and removed the four machines, deleted owned disks and Point, and verified empty inventories |

The operator checked all 22 completed commands and compared the private SQLite records byte for byte with JSONL. The public recording replaces resource IDs with aliases. The host and local replay agreed on SHA-256 `3daaca401c9dd70a96cc044f070487239b989155b66ace80cffd2c408954d86d`. The unified [review](../../../scripts/review.py) checks this digest before replay. Independent CLI inventory reads showed no machines, disks, Points or networks after the run.

### Limits of the four-machine run

The test used a trusted subset of Tomograph with pinned historical verifier bytes and the driver revision's helpers. The cases ran inside the same guests that held the candidate files. The results do not establish independent disk inspection, separate clean grading, arbitrary code safety, process memory continuity or a speed advantage. The [held grading run](../branch-grade/held.md) tests separate properties on another workload. [Live reproduction instructions](../../../fixtures/repo-case/#run-the-same-cases-on-virtax) describe the required private lab.

## Where did the inspected run spend time?

Run `python3 scripts/repo_phases.py` to check the pinned [inspection and grading journals](inspected.json) and split their two driver clocks into phases. Preparation through parent capture took 9.424 seconds. Restoring the first pair took 0.134 seconds. The full fork driver recorded 16.907 seconds and the separate grading driver recorded 10.375 seconds. Their sum excludes handoff and external checks.

Image imports took 16.088 seconds within those phases, including 7.069 seconds for the parent and 7.159 seconds for the first clean grader. These intervals overlap the phase totals. Reusing a prepared parent could avoid part of the setup cost across repeated candidates. Clean grading still needs an independent environment. This single recording cannot quantify the savings.
