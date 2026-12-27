# Tomograph walkthrough

## Two interrupted inspections

[Download the inspection replay](https://github.com/connex123/Tomograph/raw/refs/heads/main/docs/demo/inspection.html) and open it locally. Select each fork, compare the two scans, then switch to **Grade**. Use the journal controls to inspect any of the 306 events offline. The browser displays recorded results. To independently verify them, follow the [replay instructions](../runs/branch-grade/inspection.md#replay-the-result), then run `python3 scripts/inspection_replay.py` from the repository root to rebuild the page.

## Earlier experiments

[Download the self-contained HTML](https://github.com/connex123/Tomograph/raw/refs/heads/main/docs/demo/index.html) and open it in a modern browser. No sign-in, server, AWS account or network is needed after download. The walkthrough uses reviewed observations from completed experiments. Selecting a run does not launch a VM.

1. **Branch lab.** Start with batch 17. Compare B with C. The repaired worker kept 153 in memory. The cold boot kept its disk metadata but lost the pending sum. Select D to see the late restore. The display reconstructs C and D from the checked fixture contract and recorded pass flags.
2. **Grade a policy.** Select first event per value. Two distinct events worth seven each expose the error. Switch to first event per ID and inspect the score.
3. **Crash recovery.** Select missing machine receipt. The driver recovered by matching inventory to an unresolved launch. Inspect the JSON to check the single dispatch and replay refusal.
4. **Timing lab.** Move through the twelve randomized batches. The bars show medians across the campaign. The adjacent table shows one run.
5. **Scheduling.** Compare the parallel trial with the CPU-limited trial. Both earned the same grade.

These pages combine several separate runs. Earlier trials used a tagged image. The scheduling runs used the pinned amd64 manifest. The live control room is [a separate read-only viewer](../../scripts/control_room.md).

## Rebuild

From the repository root, run the commands below with Python 3.10 or later.

```sh
python3 scripts/verify_showcase.py
python3 scripts/showcase.py
python3 scripts/test_verify_showcase.py
```

The build checks the six inputs and canonical JSON hashes before rendering. CI tests known corruptions and exact reproduction of the checked-in HTML. The checks detect edits to reviewed evidence. They cannot establish authenticity of the original machine or guest.
