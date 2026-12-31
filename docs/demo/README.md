# Tomograph walkthrough

## Offline evidence lab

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
