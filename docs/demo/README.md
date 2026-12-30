# Tomograph walkthrough

## Offline evidence lab

[Download lab.html](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/demo/lab.html) and open the saved file in a browser with JavaScript and Web Crypto enabled. If the browser shows source text, use **Save link as** on the download link. The lab works offline. Each experiment uses a separate recording. Your choices persist as you switch experiments and reset when you reload.

![The three experiments with a wrong-ledger balance selected](lab.png)

| Experiment | Try this | What to look for |
| --- | --- | --- |
| [Repairs](../runs/multifile/) | Turn on **Reader fix** while **Writer fix** is on. | The east balance changes from 400¢ to 700¢ as the query excludes a west debit. |
| [Inspection](../runs/multifile/twice/) | Compare **Writer only** with **Full repair** while **Both** scans are selected. | Both scans agree in either case. Only the approved file pair permits grading. |
| [Handoff](../runs/siblings/identity/) | Select **Duplicate wake** and inspect the rejected event. | The delayed owner attempts another wake after ownership has changed. |

The browser checks the [manifest](lab.manifest.json) and the length and SHA-256 of every embedded HTML page before opening any of them. **Manifest JSON** exports the same file for comparison. The checks catch changed bytes. They cannot authenticate a replacement verifier or prove what happened on the original host. The individual experiment links above include independent replay instructions. Browser challenges never start a VM.

From a trusted checkout, run `python3 scripts/package_lab.py --check` to regenerate the three pages in memory, compare them with the standalone copies, and check the complete bundle and manifest byte for byte. Run `python3 scripts/package_lab.py` to publish local changes after rebuilding any stale standalone pages. The bundle has no build timestamp or machine-specific paths.

With Playwright and Chromium installed, run `python3 scripts/check_lab_browser.py` to exercise the controls, preserve state across switches, compare the manifest download, and reject altered inputs. The browser test serves local bytes in an offline secure context. If local file navigation is disabled, serve the demo directory with `python3 -m http.server 8000 --bind 127.0.0.1 --directory docs/demo` and open [the local lab](http://127.0.0.1:8000/lab.html).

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
