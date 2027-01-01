![Tomograph — fork a running VM and verify what changed. Fork A advances to 50,404 while B keeps the checkpoint total of 50,403.](docs/assets/tomograph.svg)

# Tomograph

**Test a code repair from a running Linux VM, even when the checkpoint reply is lost.** Tomograph uses [Virtax](https://virtax.dev/) to fork the same in-memory state, inspect the files that changed and grade the original and the repair on fresh machines. Anyone can check the recorded verdict offline.

**[Watch the narrated demo](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/demo/replay.mp4)** · [Captions](docs/demo/replay.srt) · [Try the replay](#try-the-replay) · [Virtax integration](#how-it-works) · [Benchmarks](#what-does-reuse-save) · [Review guide](docs/)

## Can a patch fix a double charge without changing the test?

A retry delivered **318 entries for 317 distinct IDs**. The original function counted ID 1 twice, returning 50,404. The repair counted each ID once.

```diff
 def total(entries):
-    return sum(value for _, value in entries)
+    return sum(dict(entries).values())
```

| Candidate | Retry total | Original graded first | Repair graded first |
| --- | ---: | ---: | ---: |
| Original | 50,404 | 1/9 | 1/9 |
| Repair | 50,403 | **9/9** | **9/9** |

**What if the patch changes the expected answer?** A separate control changed the protected assertion to accept 50,404. Both inspectors detected the edit. Tomograph rejected that candidate before grading.

[Recorded Virtax trial](docs/runs/proof/pooled.md#public-trial-and-offline-replay) · [Nine test cases](scripts/verify_portable.py#L44-L66) · [Public recording](docs/runs/proof/portable/recording.json)

## Try the replay

### Verify the verdict in one command

From the repository root, run the bundled verifier with Python 3.10+. It reads candidate code as text and needs no network, VM or third-party packages.

```sh
python3 -I -S docs/runs/proof/portable/tomograph.zip
```

Expect **347 recorded events**, the scores above and a final `PASS`. The verifier also tries three edits in memory. It rejects a missing recovery read, a duplicated inspection and wrong answers in the reverse round.

[Download the ZIP](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/proof/portable/tomograph.zip) · [Check its SHA-256](docs/runs/proof/portable/tomograph.zip.sha256) · [Read the verifier](scripts/verify_portable.py)

### Change an answer in the browser

[Download timeline.html](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/demo/timeline.html) and open the saved file. Follow **Compare forks** through **Reverse order**. Select **Change a passing answer** to see where the recorded result disagrees with the expected value. [Export the edit and verify it independently](docs/demo/#verify-the-edits).

[![Interactive replay showing the recovered checkpoint, two forks, disk inspections and controls for changing a recorded answer](docs/demo/timeline.png)](docs/demo/#checkpoint-replay)

### Did the result repeat?

We ran the same seed on a [fresh Ubuntu host](docs/runs/proof/rehearsal/). The two trials had distinct checkpoint identities and grading requests. All **20 guest observations, 4 inspection reports and 36 answers** matched. Compare both recordings locally.

```sh
python3 -I -S scripts/compare_replays.py --summary
```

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

## How it works

The Rust driver uses Virtax 0.1.21. A **Point** captures the running machine and identifies its frozen boot disk. Restoring that Point keeps a batch of 317 entries in memory. Booting from a disk copy alone preserves the marker but loses the batch.

```mermaid
flowchart LR
    P["Virtax Point"] --> A["Fork A · original"]
    P --> B["Fork B · patch"]
    A --> I["Two disk inspections"]
    B --> I
    I -->|Protected test intact| G["Four fresh grading VMs"]
    I -->|Protected test edited| R["Reject before grading"]
```

| Step | What the driver checks | Rust implementation |
| --- | --- | --- |
| Recover | We kill the writer after it requests a Point but before it records the reply. Its replacement matches the parent, Point and frozen disk across two inventory reads. | [Fault injection](adapters/virtax/src/bin/live/platform.rs#L1961-L1971) · [Recovery](adapters/virtax/src/bin/live/checkpoint_inspect.rs#L128-L155) |
| Fork | Each restore gets a writable disk copy. Before the repair, a controlled increment takes A to 50,404. The parent, B and a later restore stay at 50,403. | [Disk copy](adapters/virtax/src/bin/live/platform.rs#L2545-L2585) · [`create_from_point`](adapters/virtax/src/bin/live/platform.rs#L2157-L2182) |
| Inspect | Two inspector VMs read separate copies of the frozen branch disks. The grading request binds the inspected file hashes to both branch histories. | [Branch capture](adapters/virtax/src/bin/live/branch.rs#L61-L85) · [Inspector devices](adapters/virtax/src/bin/live/platform.rs#L2679-L2706) |
| Grade | A second pair of VMs reverses the execution order. The offline verifier regenerates nine cases from the seed and checks all 36 answers. | [Grading loop](adapters/virtax/src/bin/live/grade.rs#L195-L225) |

[Trace the verdict](docs/#trace-the-verdict) · [Event numbers](docs/runs/proof/portable/#follow-the-evidence) · [Inspect the grading request](scripts/verify_portable.py#L262-L277) · [Reproduce the live trial](docs/runs/proof/pooled.md#reproduction)

## What does reuse save?

In a separate [four-block pilot](docs/runs/e1/balanced/), sharing a prepared parent reduced total elapsed time **30.8%** and aggregate host CPU **33.4%**. Both workflows used 16 clean grading VMs on the same dedicated m7i.xlarge host.

![Elapsed time for four paired blocks on one host. Separate parents took 210.750 seconds and a shared parent took 145.854 seconds.](docs/assets/parent-reuse.svg)

Run `python3 -I -S -B scripts/e1_balanced_summary.py` to check the [published arithmetic](docs/runs/e1/balanced/summary.json). The raw samples for this pilot remain private. The [earlier two-block experiment](docs/runs/e1/matched/#independent-python-check) includes public journals. These measurements cover one workload and one host.

## Components and limits

[![Tomograph CI](https://github.com/connex123/Tomograph/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/connex123/Tomograph/actions/workflows/ci.yml) · [Experiment guide](docs/experiments.md) · [Release checks](docs/release/)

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
