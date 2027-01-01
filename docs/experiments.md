# Experiment guide

[Tomograph](../README.md) / Experiments

Run commands from the repository root. A **recorded replay** checks existing evidence. A **local experiment** runs trusted fixtures on your Linux machine. **Live trials** require a dedicated Virtax lab. Each linked result describes its own workload and controls.

| Goal | Start here |
|---|---|
| Inspect a result in a browser | [Offline challenges](#offline-challenges) |
| Use the CLI on published evidence | [Case review](#try-the-experiment-offline) · [Recovery drills](#verify-sixteen-recorded-recovery-drills) · [Benchmark checks](#check-the-benchmark-without-a-build) |
| Compare live trials | [Forks](#fork-continuity) · [Grading](#grading-and-inspection) · [Wake recovery](#wake-recovery) · [CPU accounting](#cpu-accounting) · [Performance](#parent-reuse) |
| Run new tests | [Local experiment](#run-the-local-experiment) · [Synthetic controls](#replay-synthetic-controls) · [Development](#development) |
| Find a specific artifact | [Evidence index](#explore-the-evidence) · [Components and limits](#components-and-limits) |

## Offline challenges

**[Download the offline evidence lab](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/demo/lab.html)** · [Walkthrough and verification](demo/#offline-evidence-lab)

Open the saved HTML file locally. Follow **Next** through three Virtax recordings and one local ledger replay, then select **Review**. The individual challenges below also run without a server or cloud account.

| Download | What to try |
|---|---|
| [Ledger repairs](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/multifile/repairs.html) | Toggle **Reader fix**. Watch the east balance move from 400¢ to 700¢. [Compare the failing cases and SQL](runs/multifile/#compare-the-repairs-offline) |
| [Disk inspections](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/multifile/twice/inspect.html) | Select **Writer only** and **Both**. Two scans can agree while the reader still has a bug. [Run the grading check](runs/multifile/twice/#challenge-the-disk-inspections) |
| [Receipt challenge](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/multifile/twice/challenge.html) | Change both VM IDs on receipt 23, then reset its timestamp. The verifier rejects each edit for a different reason. [Run the checks yourself](runs/multifile/twice/#challenge-a-receipt) |
| [Wake handoff](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/siblings/identity/handoff.html) | Select **Duplicate wake**. The delayed owner calls wake a second time. [See the viewer and verification steps](runs/siblings/identity/#inspect-the-handoff-visually) |
| [One cent apart](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/siblings/ledger.html) | Compare three digests. The live guest recordings remain private. [The live placement demo](runs/siblings/#one-cent-apart) |

## Try the experiment offline

On Linux with Rust and Python 3.10+, build once and choose a case. The first build may download locked dependencies. Review runs locally without AWS credentials or a Virtax host.

```sh
cargo build --locked -p tomo
python3 scripts/review.py --case 2
```

**Why did a retry add one?** Case 2 has 318 deliveries for 317 distinct IDs. The original returned 50,404. The repair returned 50,403. Select case 3 to see why two different IDs with the same value must both count. Choose any case from 1 through 9. The command verifies all cases before displaying your selection.

The review replays the recorded run, the three standalone checkpoint recordings and all sixteen public-challenge drills. It also compares [three SQLite experiments](runs/repository/) with fresh local runs of two historical files and the current checkout. In the first, branch B passed all eight checks after the repair while A and the parent still reproduced both failures. In the second, two inspectors independently read frozen copies of A and B. Fresh graders reran the matching reviewed files and confirmed **6/8 before the repair and 8/8 after**. In the third, a patch that hid the exception passed **7/8** and still accepted an invalid index. Changing the protected assertion triggered rejection before execution. The controlled grading repair and the SQLite repair are different experiments.

Add `--batch 17` to execute a fresh local retry experiment and verify the temporary disk images and journal before removal. Choose 2–1,000 records and use the [local prerequisites](#run-the-local-experiment). The recorded VM input stays at 317. Add `--json` for machine-readable results. No new VMs start in either mode.

## Fork continuity

**What does a fork preserve?** In the [317-item experiment](runs/operator/), the parent, sibling and late restore kept a sum of 50,403 after one child advanced to 50,404. A cold boot lost the sum. Deliberately resetting the child made the verifier reject the run.

**Can a second host reproduce it?** [Two live controls on a fresh Ubuntu host](runs/proof/#second-host-review) verified 18 observations using a worker that built identically on both Linux systems. [Build and run the pair](../adapters/virtax/PROOF.md#build).

**Can a disconnected host recover a fork and grade its repair?** [Two live trials](runs/proof/pooled.md) started with two prepared disks each. With outbound traffic blocked, Tomograph recovered both checkpoints, inspected the files and graded the original and repair in both orders. The original scored 1/9 and the repair scored 9/9 on both seeds. The protected edit was rejected.

### Recover a checkpoint and grade both branches

[Replay the 316-event run](runs/branch-grade/held.md). Tomograph lost the parent capture reply twice, once on each fork. Both controllers recovered the existing Point. The original solution passed 1 of 9 cases, the repair passed all 9, and the grader refused a protected test edit before execution.

### Verify a held checkpoint

Run `python3 scripts/check_checkpoints.py` after `cargo build --locked -p tomo`. These [three Virtax runs](runs/proof/checkpoint.md) hold the worker through capture, bind the parent and three restores to distinct sessions, and check a disk-only boot twice. In the [interruption trial](runs/proof/checkpoint.md#live-recovery-result), the controller dies before recording the capture reply. Its replacement resumes from the same Point without sending another capture. The largest trial starts at 50,005,000. Only child A reaches 50,005,001. The late restore still answers with 50,005,000.

## Grading and inspection

**When two patches tie, what did each miss?** In the [two-file ledger experiment](runs/multifile/), fresh VM graders gave each partial repair 6/8. One still returned another ledger’s balance. The other dropped a valid debit. Fixing both files passed all eight cases. [See the case matrix](runs/multifile/grades.svg). The same grades held when we killed the operator [between jobs](runs/multifile/recovery/) and [while VMs were running](runs/multifile/active/). Even when [two successive drivers died during cleanup](runs/multifile/twice/), the third finished without repeating a grade or a VM removal.

**What actually launched?** In a [separate live Virtax run](runs/multifile/gate/), the operator blocked all nine substitutions before writing a grading request or launching a driver. The unchanged control booted two grading VMs and reproduced the original 4/8 and repaired 8/8.

**Can a valid request grade the wrong fork?** [Swap requests between two live forks](runs/multifile/swap/) with identical files. Both swaps stopped before launch. Both matching requests ran successfully.

**Can grading survive an interruption?** [Two fresh-host runs](runs/branch-grade/held.md#fresh-host-results) recovered lost checkpoints, a terminated grading process and a missing VM removal reply. Both rejected the protected-test edit. Rebuilding each result from its journals reproduced the original bytes.

## Verify sixteen recorded recovery drills

On Linux with Rust and Python 3.10+, run these commands from the repository root. Replay uses the public test challenges and needs no cloud credentials.

```sh
cargo build --locked -p tomo
python3 scripts/audit_recordings.py
```

Expect 5,172 events and 256 verified replies. Each drill uses the same nine cases. The original passes one and the repair passes all nine. A protected test edit is rejected before execution. Add `--json` for scores, recording hashes, restart events and writer generations.

[See the combined live drill](runs/branch-grade/removal.md#combined-live-result) · [Replay a lost stop and four lost deletion replies](runs/branch-grade/unfinished.md#live-stop-result) · [Recover a lost disk deletion reply](runs/branch-grade/unfinished.md#live-right-disk-result) · [Recover a lost inspector deletion reply](runs/branch-grade/unfinished.md#live-inspector-removal-result) · [Recover after repair itself crashes](runs/branch-grade/inspection.md#live-repair-retries). [What this verifies](implementation/audit.md#recording-audit)

## Wake recovery

**Can the same guest wake in a different host process?** [Follow B through pause, hibernation, restart and replacement](runs/siblings/identity/). Its boot ID and memory survived hibernation while the KVM process changed. A kept processing requests.

**Can recovery repeat a command?** Each row links to a separate live Virtax run. The last five trials track what happens after the writer loses the command result.

| Failure | Observed outcome |
| --- | --- |
| [Two supervisors died after their writers](runs/siblings/identity/#when-the-supervisor-dies-too) | Both replacements checked the VM before advancing. |
| [Two writers outlived their supervisors](runs/siblings/identity/#when-the-writer-outlives-its-supervisor) | Four takeover attempts were refused. |
| [Only the Virtax command survived](runs/siblings/identity/#when-only-the-virtax-command-survives) | Both commands finished before a new supervisor took over. |
| [Writers never read their results](runs/siblings/identity/#when-the-writer-never-reads-the-result) | Independent VM checks confirmed both transitions. |
| [Four recovery reads were withheld](runs/siblings/identity/#when-the-replacement-cannot-confirm-the-vm) | The counter recorded one hibernate and one wake. |
| [The lab lock holder died twice](runs/siblings/identity/#when-the-lab-lock-holder-dies) | Both replacements reopened the lock and reconstructed the next step from disk. |
| [Two replacements raced after each death](runs/siblings/identity/#when-two-replacements-race) | Each race had one owner. Neither loser called the Virtax CLI. |
| [A replacement started first but acquired the lock last](runs/siblings/identity/#when-the-first-process-to-start-acquires-the-lock-last) | Fresh reads confirmed B was running. The delayed owner never repeated wake. |

**Try a duplicate wake.** Run `python3 scripts/review.py --handoff duplicate-wake` to change an in-memory copy and see why the verifier rejects it (exit code 1). [Replay the timeline and two more challenges](runs/siblings/identity/#challenge-the-recording) offline.

Replay the two races offline with `python3 scripts/race_review.py --timeline`. The counter measures CLI invocations. Retries within Virtax are outside its view.

## CPU accounting

**Which sibling used the CPU?** [Replay two live trials](runs/siblings/). A quiet sibling used 30 ms while the shared cgroup accumulated 95 ms. The budget evaluator refused to charge the sibling for the group.

[Run the Linux budget drill](../crates/controller/#local-linux-budget-drill) to pause either of two owned processes while the other continues consuming CPU. The [deadline recovery tests](../crates/controller/#recover-a-wall-deadline) kill a writer on either side of a pause and check that it cannot dispatch twice. The [escalation drill](../crates/controller/#bounded-escalation) verifies target exit after a lost stop reply and reports gaps in diagnostic evidence.

In a [controlled Virtax trial](runs/siblings/identity/#can-a-complete-transactions-while-b-is-paused), A processed 128 transactions during B’s pause. The recording stayed on the lab host. Automatic VM enforcement remains disabled.

## Parent reuse

The matched reviews and the six-pair branch tests measure different workflows. Compare times within each experiment.

**Which patch fixed the bug?** One change caught an exception but still accepted a seven-byte SQLite index. The full repair passed all eight cases. In the [comparison with equal grading](runs/e1/matched/), each patch got its own fresh baseline and candidate graders. Sharing a prepared parent saved 31.3% elapsed time across two blocks on one host. Separate reviews also repeated inspections and controls. A [four-block follow-up](runs/e1/balanced/) observed 30.8% less elapsed time across all four order combinations. Only aggregate measurements are public for that run.

**What does reuse save?** In [two sessions on one host](runs/e1/scale/), six pairs of SQLite branches took 21.61 and 21.68 seconds with one shared parent. Preparing a new parent for each pair took 66.96 and 67.72 seconds. All 72 branch outcomes and 36 parent checks matched across both batch sizes. The three-pair comparison reproduced the [earlier result](runs/e1/repeat/).

**After a reboot** the [six-pair comparison](runs/e1/boot/) still favored reuse in both execution orders. Across two boots, elapsed time fell 67.3% and host CPU fell 62.5%. The same lab reproduced the repository repair on each boot. The timing breakdown separates parent setup from the rest of the repair.

[Flagship plan and open gates](implementation/flagship.md) · [Compare prepared disks and paired restores](runs/e1/prefix/) · [Download the offline benchmark explorer](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/e1/explorer.html) · [Replay the 18-trial SQLite pilot](runs/e1/) · [Plan a matched comparison](implementation/performance.md#e1-comparison-manifest)

## Check the benchmark without a build

Use Python 3.10 or newer. Both commands work offline with the standard library.

```sh
python3 -I -S -B scripts/independent_review.py
python3 -I -S -B scripts/e1_balanced_summary.py
```

The first command reconstructs [16 clean grades and the two-block comparison](runs/e1/matched/#independent-python-check) from public journals and host samples. The second checks the published [four-block summary](runs/e1/balanced/#verification-levels). Its underlying journals remain private.

## Run the local experiment

Use x86-64 Linux with rustup, a C compiler, Python 3.10+ including `/usr/bin/python3`, e2fsprogs (mkfs.ext4) and a writable temporary directory supporting Unix sockets. The first build downloads Rust 1.88 and locked dependencies. No cluster or API keys are needed.

```sh
cargo build --workspace --locked
cargo test --workspace --locked
target/debug/tomo doctor
target/debug/tomo self-test
target/debug/tomo experiment --local results-local 17
target/debug/tomo replay --evidence results-local
python3 scripts/check_controller.py
```

The experiment expects a new output directory and about 150 MiB of disk headroom. For batch size 17, the retry makes the original implementation return 154. The repair returns 153. A test-only change is rejected before Python starts. Only fixed, trusted fixtures run. The scheduler uses a simulated capacity limit. Execution happens on the local host and requires no VM. [Experiment details](../crates/controller/README.md) · [How a changed test hides a retry bug](runs/grading/)

## Replay synthetic controls

```sh
target/debug/tomo demo --offline results-demo
target/debug/tomo verify results-demo
target/debug/tomo grade crates/grader/fixtures/tamper.json
target/debug/tomo audit crates/audit/fixtures/example.json
python3 scripts/check_offline.py
target/debug/tomo events fixtures/contracts/v1/reconciled.json
target/debug/tomo verify crates/verify/fixtures/synthetic.json
```

The demo requires a fresh output directory. It writes a [synthetic evidence bundle](../crates/verify/README.md) and immediately verifies the lineage, event transitions, public witness values and repair verdict. No candidate code executes. The audit prints a proposed order and protected resources without changing anything. A successful command means a report was generated. Inspect its policy, reward or completeness fields before interpreting it.

The integration script builds real ext4 images from trusted fixture files, compares them without mounting, and checks the detected paths against the independent grade cases. The original bug scores zero, an edit to the tests is rejected without a reward, and the repair scores one. Answers are synthetic. For your own clean, controlled test images use `target/debug/tomo diff before.ext4 after.ext4`. Never pass an untrusted guest image to the local fixture scanner.

Try `target/debug/tomo events fixtures/contracts/v1/invalid.json` to see a duplicate completion rejected with nonzero status. A valid history can contain failures or unresolved operations. The verifier checks the internal consistency of one synthetic or recorded single-disk transcript. It cannot authenticate a recording, reproduce a secret-dependent digest offline or qualify a live platform.

## Explore the evidence

Tomograph tests what survives when a running machine branches on Virtax. The [native Rust experiment](../adapters/virtax/) compares restored workers against a disk-only boot, grades a retry bug and its repair, and checks a late restore. The local controller runs separately. It compares ext4 images, enforces file-change policy, executes fixed Python fixtures and records decisions in SQLite.

| Area | References |
|---|---|
| Forks and workers | [Rust worker results and reset control](runs/proof/) · [Reproduce on Virtax](../adapters/virtax/PROOF.md) · [Clean-client continuity and reset](runs/proof/#clean-client-review-on-virtax-0121) · [Six live runs and timing data](runs/native/) · [Native driver guide](../adapters/virtax/) |
| Platform | [Virtax 0.1.21 qualification and storage comparison](runs/virtax-021/) · [Live Inspector checkpoint comparison](runs/inspection/) · [Resource admission trials](runs/admission/) · [Paired submission results](runs/submissions/) · [Example policies](../adapters/virtax/examples/) |
| Grading | [Isolated grading and tamper controls](runs/grading/#isolated-grading-on-virtax-0121) · [Seeded benchmarks](runs/grading/#seeded-workloads-and-timing) · [Two-VM grading results](runs/grading/#two-vm-template-grading) · [Replay the live fork-to-grade experiment](runs/branch-grade/) · [Verify reviewer challenges](runs/branch-grade/review.md) |
| Inspection | [Download the offline inspection replay](https://github.com/connex123/Tomograph/raw/refs/heads/main/docs/demo/inspection.html) · [Verify the 306 events](runs/branch-grade/inspection.md) · [Resume inspection from captured siblings](runs/branch-grade/capture.md) |
| Driver failures | [Recover two live graders after SIGKILL](runs/branch-grade/active.md) · [Replay two crashes and a lost removal reply](runs/branch-grade/removal.md) · [Double-crash recovery](runs/grading/#interrupted-vm-stops) · [Lost removal replies](runs/grading/#lost-vm-removal-replies-and-torn-journals) |
| Recovery | [Verify nine recoveries offline](runs/recovery/#verify-nine-recoveries-offline) · [11 live ledger checks](runs/virtax-021/#native-ledger-and-crash-recovery) · [Timeout and storage recovery](runs/recovery/#controller-timeout-and-receipt-log-exhaustion) · [Recovery before a restore receipt](runs/recovery/#accepted-restore-before-receipt-and-checkpoint) |
| Concurrent operations | [Rejected parallel restores](runs/recovery/#one-rejected-restore-before-setup-completion) · [Protected VM and Point recovery](runs/recovery/#parallel-restores-with-protected-resources) · [Twelve live crash drills](runs/recovery/#missing-deletion-receipts-on-virtax-0121) · [Interactive campaign explorer](runs/recovery/campaign.html) |
| Operator tools | [Live operator console](../scripts/operator.md) · [Live Rust proof and reset via HTTP](runs/operator/) · [Earlier API experiments](runs/operator/#earlier-four-experiment-run) · [Control room](../scripts/control_room.md) |
| Earlier demos | [Open the offline judge walkthrough](demo/index.html) · [Demo guide](demo/) · [Replay a recorded run](runs/forks/replay.html) · [Fork recovery and candidate results](runs/forks/) |
| Release planning | [Engineering audit and release blockers](implementation/audit.md) · [Plan review](implementation/plan-review.md) · [35-ticket assessment](implementation/ticket-review.md) |

## Components and limits

| Component | What runs today |
|---|---|
| [Controller](../crates/controller/) | Local admission, journaled dispatch, fixed fixture execution, oracle and evidence replay |
| [Collector](../crates/collector/) | Read-only host and cgroup snapshot plus CPU budget evaluation on validated synthetic samples |
| [Inspector](../crates/inspector/) | Bounded userspace comparison of clean test images. Hard-link topology, ACLs, xattrs, timestamps and volatile state are excluded. |
| [Grader](../crates/grader/) | Fixed-path policy, independent numeric oracle, candidate digest and case binding for offline transcripts |
| [Inventory audit](../crates/audit/) | Compare inventory snapshots and ownership records, protect retained dependencies and suppress unsafe cleanup plans |
| [Batch worker](../fixtures/worker/README.md) | Long-running Rust process and Unix socket client, durable sequence and marker, transient challenge and accumulator. Restart and reset are negative controls. |
| [Fork verifier](../crates/verify/) | Five machine roles, independent sum, observed digest comparisons, disk lineage, two observation rounds and before/after inventory checks |
| [Operation evidence](../proto/v1/README.md) | Typed event validation, protobuf contract and independent Python wire check |
| [Command journal](../crates/journal/) | Single local SQLite writer, durable command intents, generation checks, idempotent request keys, ordered outbox and restart tests. Caller supplies the canonical request digest. Local recovery handles delayed provider listings, ambiguous ownership and retry budgets. The live drill uses the same SQLite journal. |
| [Virtax tools](../adapters/virtax/) | Read-only inventory plus an explicitly gated, disposable live experiment on a separate Rust toolchain |
| [Guest lifecycle](../crates/guest/) | Session fencing, bounded messages and trusted subprocess probes with deadlines and output caps |
| [Scheduler](../crates/scheduler/) | Deterministic replay with fair admission, memory reservations and delayed hibernation outcomes |

The live driver is a standalone experiment. Live recovery drills cover parent launch, missing restore and deletion receipts, protected resources and a rejected parallel restore before setup completion. Paired submissions record guest-wide counters. General crash recovery and host-side resource attribution remain open. Use the dedicated empty lab only for live runs.

## Development

Run `cargo fmt --all --check` and `cargo clippy --workspace --all-targets --locked -- -D warnings`. The [CI workflow](../.github/workflows/ci.yml) includes protobuf and static musl checks. See the [implementation roadmap](implementation/roadmap.md), [ticket graph](implementation/backlog.csv) and [master design](master-plan.md). The queue takes accepted IDs explicitly. It does not infer live qualification from a successful local test.

### Reproduce the crash boundary

Run `cargo test --locked -p tomo-journal --test process_crash` for the [four-scenario crash campaign](../crates/journal/README.md#process-crash-campaign). A disposable child creates a local provider receipt and pauses before returning. The parent kills only that child, reopens SQLite, verifies the uncertain outcome, reconciles the existing receipt, rejects another dispatch and checks an unrelated sentinel. This exercises a real process crash with a simulated provider. It does not certify live recovery.

For live qualification, retain the private operation ledger, independently repeat the experiment with a pinned guest digest and verify recovery on actual provider interruptions. Keep credentials and raw evidence outside the repository.
