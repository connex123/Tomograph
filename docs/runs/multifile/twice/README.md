# When the replacement driver also dies

Both graders had finished when cleanup began. On a dedicated Linux m7i.xlarge running Virtax 0.1.21, the supervisor killed two successive Rust drivers. Each time, the SDK had returned success for a VM removal and the driver had yet to record the receipt. A third driver completed cleanup.

| Writer | Grading events | Last action |
| --- | --- | --- |
| First | 1–18 | Ran both grades, stopped the right VM and dispatched removal 18. |
| Second | 19–22 | Confirmed the right VM was absent, closed request 18, stopped the left VM and dispatched removal 22. |
| Third | 23–28 | Confirmed both VMs were absent, closed request 22, removed the two disks and verified empty inventory. |

The [recording](driver.json) has two VM boots, two grades and one removal intent per grading VM. The original passed 4/8 and the full repair passed 8/8. Including the inspection fork, the workload recorded 144 events and 54 operations, the same counts as the [uninterrupted comparison](../). The [single interruption](../driver/) remains independently replayable.

## What the third driver checked

The second checkpoint binds the first checkpoint and the longer journal. The collector checked the original 18 events again, including their exact bytes. The third writer required the first two generations in order, the recovered right receipt at event 19 and the outstanding left removal at event 22. It checked two matching inventories with only the two original disks present. Each disk had to match its ID, role, run label and expected state before deletion. An empty machine list alone could never authorize cleanup.

## Replay

From the repository root on Linux with Python 3.10 or newer, run

```sh
python3 scripts/multifile_driver.py replay docs/runs/multifile/twice 54eec1059d6ceb28623070de89196da0371a636e343a6e3b4af33fe40758cc86
```

Replay checks the [plan](plan.json), public journal prefixes, receipt targets, grading handoff, exact failed cases and cleanup order. The [collector](https://github.com/connex123/Tomograph/commit/b4320bf) checked the private SQLite command history and live inventories. The recorded SIGKILL and inventory observations rely on that collector. Public replay cannot authenticate the host.

The [lab instructions](../../../../fixtures/multifile-case/#driver-loss-during-cleanup) require an isolated host with intact private storage. These two cuts cover lost receipts after successful VM removals. An unknown launch outcome, host failure or interrupted disk removal requires separate reconciliation.
