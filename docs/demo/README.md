# Tomograph walkthrough

## Checkpoint replay

[Download timeline.html](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/demo/timeline.html) · [Original recording](../runs/proof/portable/recording.json) · [Experiment notes](../runs/proof/pooled.md#public-trial-and-offline-replay)

Save the HTML file and open it locally in a browser with JavaScript and Web Crypto. The file contains the complete public recording. No server, cloud account or network connection is required. If browser policy blocks local files, serve this directory on loopback with `python3 -m http.server 8000 --bind 127.0.0.1` and visit `http://127.0.0.1:8000/timeline.html`.

![Checkpoint replay with recovered capture, two fork paths and three editable faults](timeline.png)

### Watch the recorded walkthrough

[Introducing Tomograph (1:34, 1080p)](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/demo/replay.mp4)

The opening uses a duplicate payment to illustrate the retry bug in the seeded batch. The experiment uses integer entries and runs no payment service. The film combines animated explanations, screen captures of the offline viewer and actual verifier output. Sound generated the narration, effects and original music.

| Start | What to look for |
| --- | --- |
| 0:00 | One duplicate turns 317 distinct IDs into 318 deliveries. |
| 0:14 | Virtax captures a Point. The writer dies before recording the reply. |
| 0:30 | Tomograph recovers the pending operation from the journal and two inventory reads. |
| 0:41 | Two restores share a starting state. Each gets a separate writable disk. |
| 0:53 | A disk-only boot preserves the marker and loses the batch. |
| 0:58 | Deduplication fixes the retry. A separate change to the test is rejected. |
| 1:08 | Four fresh Virtax machines grade both versions in opposite orders. |
| 1:17 | Change one answer, check the refusal and compare two real trials. |

Run the final comparison from the repository root. The first command should pass. The second should exit with status 1 because it supplies the same history twice.

```sh
python3 -I -S scripts/compare_replays.py --summary
python3 -I -S scripts/compare_replays.py docs/runs/proof/portable/recording.json
```

### A one-minute walkthrough

Follow the green button above each event to move through six stops.

1. At **011**, step back to see the capture intent, then forward to see how the replacement writer confirmed the existing checkpoint after two inventory reads.
2. Jump to **Compare forks** at **049**. A advanced to 50,404. Step forward to see B and the late restore still at 50,403.
3. Jump to **Verify files** at **087**. Compare the original sum with the repair that deduplicates keys. At **231**, the second run shows a protected test changed to expect 50,404. That edit never reached grading.
4. At **306**, compare the nine cases. The reverse-order table combines the repair at **325** with the original at **332**. Two fresh VMs reproduced all 18 answers. Select **Change a passing answer**. The first answer now disagrees with the seeded result. Export the edited JSON, then reset to restore the recording.

The diagram summarizes the original outcomes. The event strip orders 144 repair events, 144 protected-edit events and 59 grading events. Its numbers span all three journals. The inspector also shows the local event number, which restarts in each journal. Playback uses presentation speed. The two runs are drawn side by side for comparison and do not share a wall clock.

### Verify the edits

The viewer compares the embedded recording with a pinned digest and checks recovery, inspection and grading consistency on a temporary copy. The digest can detect a changed recording only when you trust the viewer. Each fault changes one field. The original file stays available from **Download original**. **Export edit** saves the modified copy.

From a trusted repository checkout, save the exported file as `run.json` and run

```sh
python3 -I -S scripts/verify_portable.py run.json
```

The original returns the recorded summary. Each of the three edits should exit with status 1 without publishing a summary. The public verifier checks recorded consistency. Private challenge inputs and host network observations are outside its scope. The [verifier ZIP](../runs/proof/portable/) embeds this same recording. To check an export without cloning, extract the ZIP into an empty directory and run `python3 -I -S verify_portable.py run.json` there. The earlier [316-event viewer](https://github.com/connex123/Tomograph/tree/4a7d363730c3bc75b08a1d8e5ed4cb97a9464308/docs/demo) covers a separate experiment.

To reproduce the page, run `python3 scripts/package_timeline.py`. Add `--check` to compare the generated page byte for byte. For the browser test, first run `cargo build --locked -p tomo` to build the grader. With Python Playwright and Chromium installed, `python3 scripts/check_timeline_browser.py` checks the event data, downloads and command-line verdicts at four screen widths. It also tests that changing the embedded recording blocks replay.

## Offline evidence lab

[Download the Evidence Lab walkthrough (MP4, 1:40)](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/demo/Tomograph-Evidence-Lab.mp4)

[Download lab.html](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/demo/lab.html) and open the saved file in a browser with JavaScript and Web Crypto enabled. If the browser shows source text, use **Save link as** on the download link. The lab works offline. **Repairs**, **Inspection** and **Handoff** each use a separate Virtax recording. **Ledger** regenerates the public workload on your device. Your choices persist as you switch tabs and reset when you reload.

Follow the prompt above each experiment and select **Next** to advance. You can skip a challenge. In **Ledger**, select **Review** to see which of the four current selections meet their goals. Select any result to revisit it. Try switching from **Duplicate wake** to **Early release**. Both edits fail verification, but only the first solves the duplicate wake challenge. The count tracks your choices and says nothing about whether a new VM ran.

![Repairs showing a balance from the wrong ledger](lab.png)

| Experiment | Try this | What to look for |
| --- | --- | --- |
| [Repairs](../runs/multifile/) | Select **Shared account name** and turn on **Reader fix** while **Writer fix** is on. | The east balance changes from 400¢ to 700¢ as the query excludes a west debit. |
| [Inspection](../runs/multifile/twice/) | Compare **Writer only** with **Full repair** while **Both** scans are selected. | Both scans agree in either case. Only the approved file pair permits grading. |
| [Handoff](../runs/siblings/identity/) | Select **Duplicate wake** and inspect the rejected event. | The delayed owner attempts another wake after ownership has changed. |
| [Ledger · One cent apart](../runs/siblings/#one-cent-apart) | Select **Add 1¢ to B**, then **Copy A to parent**. | The first edit changes only B’s digest. The second changes only the parent’s. **Original entries** restores all three matches. |

### Verify the ledger locally

In **Ledger**, open **Compare full SHA-256 digests**. Each digest covers every posting in sequence order, even though the cards display balances for account 42. With **Original entries** selected, compare the browser’s results with a fresh SQLite calculation. From the repository root, run

```sh
python3 scripts/e1_prefix.py --rows 1000
```

The parent digest should equal `prefix_sha256`. The A and B digests should each match both the replay and backup values in `branches_sha256`. The edits are simulations. This check establishes agreement on the ledger contents. The private VM recordings and worker placement checks are outside its scope.

### Verify the bundle

The browser checks the [manifest](lab.manifest.json) and the length and SHA-256 of every embedded HTML page before opening any of them. The manifest download exports the same file for comparison. The checks catch changed bytes. They cannot authenticate a replacement verifier or prove what happened on the original host. The individual experiment links above include independent replay instructions. Browser challenges never start a VM.

From a trusted checkout, run `python3 scripts/package_lab.py --check` to check all four embedded pages against their standalone copies and verify the bundle and manifest byte for byte. Run `python3 scripts/package_lab.py` to publish local changes after rebuilding any stale standalone pages. The bundle has no build timestamp or machine-specific paths.

With Playwright and Chromium installed, run `python3 scripts/check_lab_browser.py` to exercise the controls, compare ledger digests with SQLite, check state across tab switches, verify the manifest download and reject altered inputs. The browser test serves local bytes in an offline secure context. If local file navigation is disabled, serve the demo directory with `python3 -m http.server 8000 --bind 127.0.0.1 --directory docs/demo` and open [the local lab](http://127.0.0.1:8000/lab.html).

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
