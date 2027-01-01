![Tomograph — fork a running VM and verify what changed. Fork A advances to 50,404 while B keeps the checkpoint total of 50,403.](docs/assets/tomograph.svg)

[![Tomograph CI](https://github.com/connex123/Tomograph/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/connex123/Tomograph/actions/workflows/ci.yml)
**[Watch the walkthrough (1:46)](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/demo/replay.mp4)** · [Interactive replay](#try-the-replay) · [Architecture](#how-it-works) · [Benchmarks](#what-does-reuse-save) · [Experiment guide](docs/experiments.md) · [Release checks](docs/release/)

# Tomograph

Tomograph uses [Virtax](https://virtax.dev/) to fork a running Linux VM, inspect changes on each branch and grade a repair in fresh VMs. It records the steps so a reviewer can check the verdict offline.

**Can a patch fix a double charge without changing the test?** One grading case supplied 318 deliveries for 317 distinct IDs. The original code counted a retry twice and returned **50,404**. The repair counted each ID once and returned **50,403**. In a separate control, the patch changed the protected test to expect 50,404. Tomograph rejected that patch before either grading round.

| Candidate | Original graded first | Repair graded first |
| --- | ---: | ---: |
| Original implementation | 1/9 | 1/9 |
| Deduplicate by ID | **9/9** | **9/9** |

[Inspect the recorded trial](docs/runs/proof/pooled.md#public-trial-and-offline-replay) · [Read the nine case definitions](scripts/verify_portable.py) · [View the public JSON](docs/runs/proof/portable/recording.json)

## Try the replay

**In a browser** · [Download timeline.html](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/demo/timeline.html) and open the saved file. Follow **Compare forks** through **Reverse order**. Select **Change a passing answer** to see which two records now disagree. [Export and check the edited result](docs/demo/#verify-the-edits).

[![Interactive replay showing the recovered checkpoint, two forks, independent disk scans and controls for changing a recorded answer](docs/demo/timeline.png)](docs/demo/#checkpoint-replay)

**In a terminal** · Use Python 3.10+ from the repository root. The ZIP contains the same 347 events and a standard-library verifier. It reads candidate code as text. No VM, cloud account or package installation is required.

```sh
python3 -I -S docs/runs/proof/portable/tomograph.zip
```

Expect **347 recorded events**, the scores above, three rejected edits and a final `PASS`. The verifier changes a recovery receipt, duplicates an inspection round and replaces all nine reverse-order repair answers with zeros in memory.

[Download the ZIP](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/proof/portable/tomograph.zip) · [Check its SHA-256](docs/runs/proof/portable/tomograph.zip.sha256) · [Read the verifier](scripts/verify_portable.py)

<details>
<summary><strong>Cross-check the recording with the Rust grader</strong></summary>

On Linux with rustup, a C compiler and Python 3.10+, run these commands from the repository root. The first build may download the pinned toolchain and dependencies.

```sh
cargo build --locked -p tomo
python3 infra/public_pool.py docs/runs/proof/portable/recording.json
python3 -I -S scripts/verify_portable.py docs/runs/proof/portable/recording.json
```

Compare `history_sha256` and `handoff_sha256` in both outputs. They identify the branch histories and the grading request. To run a new local workload, see [the Linux fixture guide](docs/experiments.md#run-the-local-experiment).

</details>

### Did the result repeat?

A [fresh Ubuntu host](docs/runs/proof/rehearsal/) reproduced all 36 answers and all four disk inspections. Both runs used the same seed. Their checkpoint identities and grading handoffs differ. Compare the two public recordings with Python 3.10+.

```sh
python3 -I -S scripts/compare_replays.py --summary
```

## How it works

```mermaid
flowchart TD
    C["Checkpoint the running worker"]
    C --> A["Fork A"]
    C --> B["Fork B"]
    A --> I["Inspect frozen copies twice"]
    B --> I
    I -->|Test intact| G["Grade in fresh VMs"]
    I -->|Test changed| R["Reject patch"]
    G --> E["Export evidence for offline replay"]
    R --> E
```

1. **Recover the checkpoint.** The writer records its intent before requesting a snapshot. If the reply is lost, a replacement writer checks inventory twice and matches the existing snapshot to the parent. [Recovery journal](crates/journal/)
2. **Check fork independence.** After a write to A, the parent, B and a later restore retain the original sum. A disk-only boot loses the in-memory batch. [Worker and cold-boot control](docs/runs/operator/)
3. **Inspect the files.** Two inspectors read separate disk copies. The grading request binds the reviewed files to their branch histories. Changing the protected assertion disqualifies the patch. [Inspection controls](docs/runs/multifile/gate/)
4. **Repeat the grade.** Four fresh VMs run the original and repair in both orders. The verifier regenerates the expected answers from the seed and checks all 36 responses. [Event-by-event guide](docs/runs/proof/portable/#follow-the-evidence)

## What does reuse save?

In a separate [four-block pilot](docs/runs/e1/balanced/), sharing a prepared parent reduced total elapsed time **30.8%** and aggregate host CPU **33.4%**. Both workflows used 16 clean grading VMs on the same dedicated m7i.xlarge host.

![Elapsed time for four paired blocks on one host. Separate parents took 210.750 seconds and a shared parent took 145.854 seconds.](docs/assets/parent-reuse.svg)

Run `python3 -I -S -B scripts/e1_balanced_summary.py` to check the [published arithmetic](docs/runs/e1/balanced/summary.json). The raw samples for this pilot remain private. The [earlier two-block experiment](docs/runs/e1/matched/#independent-python-check) includes public journals. These measurements cover one workload and one host.

## Components and limits

| Goal | Starting point |
| --- | --- |
| Run a fresh experiment | [Local Linux fixtures](docs/experiments.md#run-the-local-experiment) · [Full Virtax trial](docs/runs/proof/pooled.md#reproduction) · [Worker proof](adapters/virtax/PROOF.md) |
| Investigate failures | [16 recovery drills](docs/experiments.md#verify-sixteen-recorded-recovery-drills) · [Competing writers](docs/experiments.md#wake-recovery) |
| Explore other workloads | [SQLite repair](docs/runs/repository/) · [Multi-file ledger](docs/runs/multifile/) · [Offline challenges](docs/experiments.md#offline-challenges) |
| Work on the code | [Component map](docs/experiments.md#components-and-limits) · [Development](docs/experiments.md#development) · [CI](.github/workflows/ci.yml) |

**Verification boundary.** Public replay checks consistency. It cannot independently prove who produced the recording, host network isolation, private challenge responses or cloud cleanup. The [operator report](docs/runs/proof/pooled.md) documents the private reply checks, host connectivity tests and workload inventory.

**Execution boundary.** Use trusted fixtures for local runs and a dedicated disposable lab for live trials. The project covers specific recovery scenarios. General crash recovery, enforcement against untrusted workloads and reliable per-VM host accounting remain open. [Engineering audit](docs/implementation/audit.md)

## Provenance

[Repository history](https://github.com/connex123/Tomograph/commits/main/) begins on December 25, 2026. The project concept and planning documents predate the implementation. During the hackathon we built the Rust worker and controller, recovery journal, inspection and grading checks, protocol, offline replay tools and CI with AI assistance. The repository includes synthetic fixtures alongside recorded VM trials.

Virtax supplies checkpoints, disk copies and machine lifecycle operations. Its runtime is external. The [workspace lockfile](Cargo.lock) and [adapter lockfile](adapters/virtax/Cargo.lock) pin dependencies. The project owner has not selected a distribution license.
