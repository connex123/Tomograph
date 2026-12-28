# A SQLite regression on four Virtax machines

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

## Limits

The test used a trusted subset of Tomograph with pinned historical verifier bytes and the driver revision's helpers. The cases ran inside the same guests that held the candidate files. The results do not establish independent disk inspection, separate clean grading, arbitrary code safety, process memory continuity or a speed advantage. The [held grading run](../branch-grade/held.md) tests separate properties on another workload. [Live reproduction instructions](../../../fixtures/repo-case/#run-the-same-cases-on-virtax) describe the required private lab.
