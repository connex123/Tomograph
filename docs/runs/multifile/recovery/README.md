# Four operator deaths, four matching grades

On a dedicated Linux m7i.xlarge running Virtax 0.1.21, the [supervisor](../../../../scripts/multifile_drill.py) observed four operators terminate by SIGKILL. Each had already checked the private journal and empty inventory and sent its receipt through a pipe. The supervisor retained the receipt outside the worker and launched the next process with it.

| Last closed job | Action on restart |
| --- | --- |
| Original and full repair inspected | Grade both revisions |
| Original and full repair graded | Inspect the partial repairs |
| Partial repairs inspected | Grade both partial repairs |
| Partial repairs graded | Verify and seal the run without another VM job |

The [original and full repair](complete.json) scored 4/8 and 8/8. [Both partials](partials.json) scored 6/8 with the same distinct failures as the [uninterrupted experiment](../). The recorded workload again contained 288 events and 108 operations. All four lab inventories were empty after the run.

## Check the recording

From the repository root, run

```sh
python3 scripts/multifile_drill.py replay docs/runs/multifile/recovery 9a8c9ead220a2600ac5daf63d07b0082f846a0fc3381c36a1dcd05e82c92b90e
```

Replay derives each grading request from both scans and rebuilds the [receipt chain](drill.json) from its public starting digest and the two recordings. The standard reviewer also compares the complete grade results to the uninterrupted run and checks that the fork handoffs differ. The [collector revision](https://github.com/connex123/Tomograph/commit/b0d0d1e) used the same pinned binaries and plan as the first run. Signal observations rely on the supervisor. Public replay cannot independently authenticate the host or prove a process died.

## When recovery must stop

The [operator](../../../../fixtures/multifile-case/#recovering-the-operator) reserves each dispatch on disk. A missing result after reservation requires manual reconciliation. [Local tests](../../../../scripts/test_multifile_recovery_review.py) cover lost replies, swapped manifests, stale receipts, copied runs and private report changes. These rejection cases use simulated dispatch with real journal files.

This drill covers process deaths **between** VM jobs. It assumes intact private storage, a trusted supervisor and the latest receipt. Rolling back the entire directory can remove an intent. Killing a driver while a VM is active, losing the host and restoring from backup remain unqualified.
