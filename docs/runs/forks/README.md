# Fork interruption and candidate experiments

[Download the offline replay](replay.html) and open the file in a modern browser. Play, pause or drag through 67 redacted events from a live 37-item continuity run. The slider advances by event, while each timestamp retains its original elapsed time. The viewer recorded 27 receipts with zero unmatched intents and a successful driver exit. This run is distinct from the crash and candidate tests below.

[Sanitized records](observations.json) · [Driver revision](https://github.com/connex123/Tomograph/commit/d3a64ed441d71e28dabdef93db1d04cbc87f6690) · [Local live viewer](../../../scripts/control_room.md)

## Interrupted forks

| Driver killed after | Resources still present at restart | Result |
|---|---|---|
| Child disk ready | Parent, Point, frozen disk, two writable disks | Cleaned up |
| Child running | Same resources plus the restored child | Cleaned up |
| Child removal receipt | Parent, Point, frozen disk, two writable disks | Cleaned up |

At each boundary the harness stopped the process with SIGKILL. A separate test copy of SQLite with a truncated receipt log was refused. For the intact run, recovery compared the durable checkpoint to two live inventory snapshots before issuing cleanup. Each setup and cleanup was dispatched once. The harness checked the creation and removal ID pairs and verified refusal of a second cleanup attempt.

These are controlled checkpoints after acknowledged operations. The driver does not automatically recover if an API request was in flight, the checkpoint was incomplete or the resumed cleanup itself failed. It disposes the remaining resources rather than resuming computation. All mutations require exclusive operation on an empty disposable lab.

## Candidate execution

Two reviewed shell programs using BusyBox awk ran in separate guests restored from a shared Point. Both received the same event streams. The host independently summed first occurrences using a Rust map. Candidate A sums every event. B deduplicates by event ID. The driver compared the installed bytes before and after execution, checked the parent had no candidate file and verified that writing B did not change A.

| Batch | Case | A | B | Host reference |
|---:|---|---:|---:|---:|
| 17 | Unique events | 153 | 153 | 153 |
| 17 | First event retried | 154 | 153 | 153 |
| 17 | Repeated IDs and equal values | 28 | 14 | 14 |
| 17 | Reversed subset repeated | 162 | 81 | 81 |
| 10,000 | Unique events | 50,005,000 | 50,005,000 | 50,005,000 |
| 10,000 | First event retried | 50,005,001 | 50,005,000 | 50,005,000 |
| 10,000 | Repeated IDs and equal values | 28 | 14 | 14 |
| 10,000 | Reversed subset repeated | 50,010,000 | 25,005,000 | 25,005,000 |

Both runs awarded A zero and B one. The aggregate records include source and case hashes. The driver accepts only the fixed programs and verifies their expected behavior. This does not qualify the system to execute untrusted submissions or prove general guest isolation.
