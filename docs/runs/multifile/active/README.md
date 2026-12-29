# The operator died while the VM was running

Four times on a dedicated Linux m7i.xlarge with Virtax 0.1.21, a supervisor killed the Python operator after the first inspector or grader reported running. Each original Rust driver kept the lab lock and completed its work. The replacement accepted the closed journals without repeating a VM job. Both comparisons used the [same plan](plan.json) as the [uninterrupted workload](../).

| Comparison | Last recorded event at operator death | Next recorded event | Driver exit |
| --- | --- | --- | ---: |
| Original and full repair | 51 · inspector running | First file check | 0 |
| Original and full repair | 7 · left grader running | Original grade | 0 |
| Partial repairs | 51 · inspector running | First file check | 0 |
| Partial repairs | 7 · left grader running | Writer-only grade | 0 |

The [original and full repair](complete.json) again scored 4/8 and 8/8. The [partial repairs](partials.json) each scored 6/8 and failed different cases. Together the journals contain 288 events and 108 operations. Machine, disk, Point and network inventories were empty at shutdown.

## How the supervisor checked recovery

1. The operator reserved the job on disk and sent the reservation digest to the supervisor before dispatch.
2. The supervisor observed the running event and identified the driver's PID by its parent and private working directory. It sent SIGKILL to the operator alone and verified the journal still ended at that event after the operator exited.
3. A new attempt to acquire the lab lock failed. The supervisor adopted the surviving driver as a Linux child subreaper and waited for a successful exit from that exact PID.
4. Under the reacquired lock, reconciliation checked the reservation and journal prefix, read all four inventories twice, and verified the private SQLite ledger, JSONL projection and driver report. Grading also required the exact request derived from both inspectors. Only then could a new operator advance to the next job.

## Replay

From the repository root with Python 3.10 or newer on Linux, run

```sh
python3 scripts/multifile_active.py replay docs/runs/multifile/active 3ac7e9e876951d0e86c46b649c4bd3e9ec36b0ee067015c8ed8516e0d60e25d9
```

The replay verifies the [transcript](active.json) against the public journal prefixes, handoffs and complete recording. The standard reviewer also compares the results to the uninterrupted experiment. Signal, lock and exit observations rely on the [supervisor](https://github.com/connex123/Tomograph/blob/c59d6e5/scripts/multifile_active.py). Public logs cannot independently authenticate the host or pinpoint the guest instruction in progress.

This qualifies operator loss with a surviving supervisor, driver and intact private storage. Driver death, uncertain remote mutations and host loss still require separate reconciliation. See the [lab instructions](../../../../fixtures/multifile-case/#recovering-the-operator) and the [earlier drill between jobs](../recovery/).
