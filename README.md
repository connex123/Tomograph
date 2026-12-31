# Tomograph

Tomograph records what changes when you fork a running Virtax machine. Follow a retry bug from memory through two independent disk inspections to a clean grading VM.

**[Take the one-minute guided replay](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/demo/timeline.html)** · [Preview and verification](docs/demo/#checkpoint-replay)

Save the page as `timeline.html` and open it locally. Start with **Compare forks** and follow the green buttons to see why only one fork changed, which patch reached grading and what happened when four fresh VMs tested both execution orders. Select **Change a passing answer** and export the rejected edit.

**[Download the matching verifier ZIP](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/proof/portable/tomograph.zip)** · [Checksum](docs/runs/proof/portable/tomograph.zip.sha256) · [Follow the evidence](docs/runs/proof/portable/)

Run `python3 -I -S tomograph.zip` with Python 3.10+ to verify the same 347 events offline. The original scored **1/9**, the repair scored **9/9** and the protected-test edit was rejected. [Check your exported edit](docs/demo/#verify-the-edits) with the standalone verifier.

**[Download the offline evidence lab](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/demo/lab.html)** · [Walkthrough and verification](docs/demo/#offline-evidence-lab)

Save the file as `lab.html` and open it in a browser. Can you fix the balance, prove the right files reached inspection, catch a duplicate wake and spot a one-cent error? Follow **Next** through three separate Virtax recordings and a local ledger replay. Select **Review** to check your answers. No server or cloud account is needed.

**Can a disconnected host recover a fork and grade its repair?** [Two live trials](docs/runs/proof/pooled.md) started with two prepared disks each. With outbound traffic blocked, Tomograph recovered both checkpoints, inspected the files and graded the original and repair in both orders. The original scored 1/9 and the repair scored 9/9 on both seeds. The protected edit was rejected.

**Can a second host reproduce it?** [Two live controls on a fresh Ubuntu host](docs/runs/proof/#second-host-review) verified 18 observations using a worker that built identically on both Linux systems. [Build and run the pair](adapters/virtax/PROOF.md#build).

**Can grading survive an interruption?** [Two fresh-host runs](docs/runs/branch-grade/held.md#fresh-host-results) recovered lost checkpoints, a terminated grading process and a missing VM removal reply. Both rejected the protected-test edit. Rebuilding each result from its journals reproduced the original bytes.

**What does a fork preserve?** In the [317-item experiment](docs/runs/operator/), the parent, sibling and late restore kept a sum of 50,403 after one child advanced to 50,404. A cold boot lost the sum. Deliberately resetting the child made the verifier reject the run.

**Why did two different patches score 6/8?** [Save the offline comparison](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/multifile/repairs.html) and open the HTML file. Turn on **Reader fix** to see the east balance change from 400¢ to 700¢. [Compare the failing cases and SQL](docs/runs/multifile/#compare-the-repairs-offline) across all four revisions.

**Who woke machine B?** [Download the offline viewer](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/siblings/identity/handoff.html) and open the saved HTML file. Select **Duplicate wake** to see the delayed owner's last lookup turn into a second wake. Reset to inspect the recorded calls. [See the viewer and verification steps](docs/runs/siblings/identity/#inspect-the-handoff-visually).

**Can both inspectors agree on the wrong patch?** [Download the inspection challenge](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/multifile/twice/inspect.html) and open the saved file. Select **Writer only** and **Both**. The scans agree, but the reader still has the original bug. [Run the grading check](docs/runs/multifile/twice/#challenge-the-disk-inspections) on the recording or your own two files.

**What actually launched?** In a [separate live Virtax run](docs/runs/multifile/gate/), the operator blocked all nine substitutions before writing a grading request or launching a driver. The unchanged control booted two grading VMs and reproduced the original 4/8 and repaired 8/8.

**Can a valid request grade the wrong fork?** [Swap requests between two live forks](docs/runs/multifile/swap/) with identical files. Both swaps stopped before launch. Both matching requests ran successfully.

**Can the same guest wake in a different host process?** [Follow B through pause, hibernation, restart and replacement](docs/runs/siblings/identity/). Its boot ID and memory survived hibernation while the KVM process changed. A kept processing requests.

**Can recovery repeat a command?** Each row links to a separate live Virtax run. The last five trials track what happens after the writer loses the command result.

| Failure | Observed outcome |
| --- | --- |
| [Two supervisors died after their writers](docs/runs/siblings/identity/#when-the-supervisor-dies-too) | Both replacements checked the VM before advancing. |
| [Two writers outlived their supervisors](docs/runs/siblings/identity/#when-the-writer-outlives-its-supervisor) | Four takeover attempts were refused. |
| [Only the Virtax command survived](docs/runs/siblings/identity/#when-only-the-virtax-command-survives) | Both commands finished before a new supervisor took over. |
| [Writers never read their results](docs/runs/siblings/identity/#when-the-writer-never-reads-the-result) | Independent VM checks confirmed both transitions. |
| [Four recovery reads were withheld](docs/runs/siblings/identity/#when-the-replacement-cannot-confirm-the-vm) | The counter recorded one hibernate and one wake. |
| [The lab lock holder died twice](docs/runs/siblings/identity/#when-the-lab-lock-holder-dies) | Both replacements reopened the lock and reconstructed the next step from disk. |
| [Two replacements raced after each death](docs/runs/siblings/identity/#when-two-replacements-race) | Each race had one owner. Neither loser called the Virtax CLI. |
| [A replacement started first but acquired the lock last](docs/runs/siblings/identity/#when-the-first-process-to-start-acquires-the-lock-last) | Fresh reads confirmed B was running. The delayed owner never repeated wake. |

**Try a duplicate wake.** Run `python3 scripts/review.py --handoff duplicate-wake` to change an in-memory copy and see why the verifier rejects it (exit code 1). [Replay the timeline and two more challenges](docs/runs/siblings/identity/#challenge-the-recording) offline.

Replay the two races offline with `python3 scripts/race_review.py --timeline`. The counter measures CLI invocations. Retries within Virtax are outside its view.

**What if one guest is off by a cent?** [Download One cent apart](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/siblings/ledger.html), save it as HTML and open it offline. This standalone copy of the **Ledger** tab lets you compare all three digests. [The live placement demo](docs/runs/siblings/#one-cent-apart) uses the same workload. Its guest recordings stay private.

**Which sibling used the CPU?** [Replay two live trials](docs/runs/siblings/). A quiet sibling used 30 ms while the shared cgroup accumulated 95 ms. The budget evaluator refused to charge the sibling for the group. [Run the Linux budget drill](crates/controller/#local-linux-budget-drill) to pause either of two owned processes while the other continues consuming CPU. The [deadline recovery tests](crates/controller/#recover-a-wall-deadline) kill a writer on either side of a pause and check that it cannot dispatch twice. The [escalation drill](crates/controller/#bounded-escalation) verifies target exit after a lost stop reply and reports gaps in diagnostic evidence. In a [controlled Virtax trial](docs/runs/siblings/identity/#can-a-complete-transactions-while-b-is-paused), A processed 128 transactions during B’s pause. The recording stayed on the lab host. Automatic VM enforcement remains disabled.

**Try to fool the verifier.** [Download the offline receipt challenge](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/multifile/twice/challenge.html) and open it in a browser. Change both VM IDs on receipt 23, then reset the timestamp. Both edits fail for different reasons. [Run the checks yourself](docs/runs/multifile/twice/#challenge-a-receipt) with Python and the recorded evidence.

**Which patch fixed the bug?** One change caught an exception but still accepted a seven-byte SQLite index. The full repair passed all eight cases. In the [comparison with equal grading](docs/runs/e1/matched/), each patch got its own fresh baseline and candidate graders. Sharing a prepared parent saved 31.3% elapsed time across two blocks on one host. Separate reviews also repeated inspections and controls. A [four-block follow-up](docs/runs/e1/balanced/) observed 30.8% less elapsed time across all four order combinations. Only aggregate measurements are public for that run.

**When two patches tie, what did each miss?** In the [two-file ledger experiment](docs/runs/multifile/), fresh VM graders gave each partial repair 6/8. One still returned another ledger’s balance. The other dropped a valid debit. Fixing both files passed all eight cases. [See the case matrix](docs/runs/multifile/grades.svg). The same grades held when we killed the operator [between jobs](docs/runs/multifile/recovery/) and [while VMs were running](docs/runs/multifile/active/). Even when [two successive drivers died during cleanup](docs/runs/multifile/twice/), the third finished without repeating a grade or a VM removal.

**What does reuse save?** In [two sessions on one host](docs/runs/e1/scale/), six pairs of SQLite branches took 21.61 and 21.68 seconds with one shared parent. Preparing a new parent for each pair took 66.96 and 67.72 seconds. All 72 branch outcomes and 36 parent checks matched across both batch sizes. The three-pair comparison reproduced the [earlier result](docs/runs/e1/repeat/).

**After a reboot** the [six-pair comparison](docs/runs/e1/boot/) still favored reuse in both execution orders. Across two boots, elapsed time fell 67.3% and host CPU fell 62.5%. The same lab reproduced the repository repair on each boot. The timing breakdown separates parent setup from the rest of the repair.

## Check the benchmark without a build

Use Python 3.10 or newer. Both commands work offline with the standard library.

```sh
python3 -I -S -B scripts/independent_review.py
python3 -I -S -B scripts/e1_balanced_summary.py
```

The first command reconstructs [16 clean grades and the two-block comparison](docs/runs/e1/matched/#independent-python-check) from public journals and host samples. The second checks the published [four-block summary](docs/runs/e1/balanced/#verification-levels). Its underlying journals remain private.

## Try the experiment offline

On Linux with Rust and Python 3.10+, build once and choose a case. The first build may download locked dependencies. Review runs locally without AWS credentials or a Virtax host.

```sh
cargo build --locked -p tomo
python3 scripts/review.py --case 2
```

**Why did a retry add one?** Case 2 has 318 deliveries for 317 distinct IDs. The original returned 50,404. The repair returned 50,403. Select case 3 to see why two different IDs with the same value must both count. Choose any case from 1 through 9. The command verifies all cases before displaying your selection.

The review replays the recorded run, the three standalone checkpoint recordings and all sixteen public-challenge drills. It also compares [three SQLite experiments](docs/runs/repository/) with fresh local runs of two historical files and the current checkout. In the first, branch B passed all eight checks after the repair while A and the parent still reproduced both failures. In the second, two inspectors independently read frozen copies of A and B. Fresh graders reran the matching reviewed files and confirmed **6/8 before the repair and 8/8 after**. In the third, a patch that hid the exception passed **7/8** and still accepted an invalid index. Changing the protected assertion triggered rejection before execution. The controlled grading repair and the SQLite repair are different experiments.

Add `--batch 17` to execute a fresh local retry experiment and verify the temporary disk images and journal before removal. Choose 2–1,000 records and use the [local prerequisites](#run-the-local-experiment). The recorded VM input stays at 317. Add `--json` for machine-readable results. No new VMs start in either mode.

[Flagship plan and open gates](docs/implementation/flagship.md) · [Compare prepared disks and paired restores](docs/runs/e1/prefix/) · [Download the offline benchmark explorer](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/e1/explorer.html) · [Replay the 18-trial SQLite pilot](docs/runs/e1/) · [Plan a matched comparison](docs/implementation/performance.md#e1-comparison-manifest)

## Verify sixteen recorded recovery drills

On Linux with Rust and Python 3.10+, run these commands from the repository root. Replay uses the public test challenges and needs no cloud credentials.

```sh
cargo build --locked -p tomo
python3 scripts/audit_recordings.py
```

Expect 5,172 events and 256 verified replies. Each drill uses the same nine cases. The original passes one and the repair passes all nine. A protected test edit is rejected before execution. Add `--json` for scores, recording hashes, restart events and writer generations. [See the combined live drill](docs/runs/branch-grade/removal.md#combined-live-result) · [Replay a lost stop and four lost deletion replies](docs/runs/branch-grade/unfinished.md#live-stop-result) · [Recover a lost disk deletion reply](docs/runs/branch-grade/unfinished.md#live-right-disk-result) · [Recover a lost inspector deletion reply](docs/runs/branch-grade/unfinished.md#live-inspector-removal-result) · [Recover after repair itself crashes](docs/runs/branch-grade/inspection.md#live-repair-retries). [What this verifies](docs/implementation/audit.md#recording-audit)

## Recover a checkpoint and grade both branches

[Replay the 316-event run](docs/runs/branch-grade/held.md). Tomograph lost the parent capture reply twice, once on each fork. Both controllers recovered the existing Point. The original solution passed 1 of 9 cases, the repair passed all 9, and the grader refused a protected test edit before execution.

## Verify a held checkpoint

Run `python3 scripts/check_checkpoints.py` after the build above. These [three Virtax runs](docs/runs/proof/checkpoint.md) hold the worker through capture, bind the parent and three restores to distinct sessions, and check a disk-only boot twice. In the [interruption trial](docs/runs/proof/checkpoint.md#live-recovery-result), the controller dies before recording the capture reply. Its replacement resumes from the same Point without sending another capture. The largest trial starts at 50,005,000. Only child A reaches 50,005,001. The late restore still answers with 50,005,000.

## Explore the evidence

**[Download the offline inspection replay](https://github.com/connex123/Tomograph/raw/refs/heads/main/docs/demo/inspection.html)** · [Verify the 306 events](docs/runs/branch-grade/inspection.md)

**[Replay the live fork-to-grade experiment](docs/runs/branch-grade/)** · [Verify reviewer challenges](docs/runs/branch-grade/review.md) · [Recover two live graders after SIGKILL](docs/runs/branch-grade/active.md)

[Resume inspection from captured siblings](docs/runs/branch-grade/capture.md). [Replay two crashes and a lost removal reply](docs/runs/branch-grade/removal.md).

**[Open the offline judge walkthrough](docs/demo/index.html)** · [Demo guide](docs/demo/) · [Resource admission trials](docs/runs/admission/)

[Virtax 0.1.21 qualification and storage comparison](docs/runs/virtax-021/) · [Live Inspector checkpoint comparison](docs/runs/inspection/) · [Isolated grading and tamper controls](docs/runs/grading/#isolated-grading-on-virtax-0121) · [Seeded benchmarks](docs/runs/grading/#seeded-workloads-and-timing) · [Two-VM grading results](docs/runs/grading/#two-vm-template-grading) · [Double-crash recovery](docs/runs/grading/#interrupted-vm-stops) · [Lost removal replies](docs/runs/grading/#lost-vm-removal-replies-and-torn-journals)

[Rust worker results and reset control](docs/runs/proof/) · [Reproduce on Virtax](adapters/virtax/PROOF.md)

**[Engineering audit and release blockers](docs/implementation/audit.md)** · [Plan review](docs/implementation/plan-review.md) · [35-ticket assessment](docs/implementation/ticket-review.md)

[Live operator console](scripts/operator.md) · [Live Rust proof and reset via HTTP](docs/runs/operator/) · [Earlier API experiments](docs/runs/operator/#earlier-four-experiment-run)

Tomograph tests what survives when a running machine branches on Virtax. The [native Rust experiment](adapters/virtax/) compares restored workers against a disk-only boot, grades a retry bug and its repair, and checks a late restore. The local controller runs separately. It compares ext4 images, enforces file-change policy, executes fixed Python fixtures and records decisions in SQLite.

[Verify nine recoveries offline](docs/runs/recovery/#verify-nine-recoveries-offline) · [Paired submission results](docs/runs/submissions/) · [Example policies](adapters/virtax/examples/)

[Replay a recorded run](docs/runs/forks/replay.html) · [Fork recovery and candidate results](docs/runs/forks/) · [Control room](scripts/control_room.md)

[Clean-client continuity and reset](docs/runs/proof/#clean-client-review-on-virtax-0121) · [11 live ledger checks](docs/runs/virtax-021/#native-ledger-and-crash-recovery) · [Timeout and storage recovery](docs/runs/recovery/#controller-timeout-and-receipt-log-exhaustion) · [Recovery before a restore receipt](docs/runs/recovery/#accepted-restore-before-receipt-and-checkpoint) · [Rejected parallel restores](docs/runs/recovery/#one-rejected-restore-before-setup-completion) · [Protected VM and Point recovery](docs/runs/recovery/#parallel-restores-with-protected-resources) · [Twelve live crash drills](docs/runs/recovery/#missing-deletion-receipts-on-virtax-0121) · [Interactive campaign explorer](docs/runs/recovery/campaign.html) · [Six live runs and timing data](docs/runs/native/) · [Native driver guide](adapters/virtax/)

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

The experiment expects a new output directory and about 150 MiB of disk headroom. For batch size 17, the retry makes the original implementation return 154. The repair returns 153. A test-only change is rejected before Python starts. Only fixed, trusted fixtures run. The scheduler uses a simulated capacity limit. Execution happens on the local host and requires no VM. [Experiment details](crates/controller/README.md) · [How a changed test hides a retry bug](docs/runs/grading/)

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

The demo requires a fresh output directory. It writes a [synthetic evidence bundle](crates/verify/README.md) and immediately verifies the lineage, event transitions, public witness values and repair verdict. No candidate code executes. The audit prints a proposed order and protected resources without changing anything. A successful command means a report was generated. Inspect its policy, reward or completeness fields before interpreting it.

The integration script builds real ext4 images from trusted fixture files, compares them without mounting, and checks the detected paths against the independent grade cases. The original bug scores zero, an edit to the tests is rejected without a reward, and the repair scores one. Answers are synthetic. For your own clean, controlled test images use `target/debug/tomo diff before.ext4 after.ext4`. Never pass an untrusted guest image to the local fixture scanner.

Try `target/debug/tomo events fixtures/contracts/v1/invalid.json` to see a duplicate completion rejected with nonzero status. A valid history can contain failures or unresolved operations. The verifier checks the internal consistency of one synthetic or recorded single-disk transcript. It cannot authenticate a recording, reproduce a secret-dependent digest offline or qualify a live platform.

## Components and limits

| Component | What runs today |
|---|---|
| [Controller](crates/controller/) | Local admission, journaled dispatch, fixed fixture execution, oracle and evidence replay |
| [Collector](crates/collector/) | Read-only host and cgroup snapshot plus CPU budget evaluation on validated synthetic samples |
| [Inspector](crates/inspector/) | Bounded userspace comparison of clean test images. Hard-link topology, ACLs, xattrs, timestamps and volatile state are excluded. |
| [Grader](crates/grader/) | Fixed-path policy, independent numeric oracle, candidate digest and case binding for offline transcripts |
| [Inventory audit](crates/audit/) | Compare inventory snapshots and ownership records, protect retained dependencies and suppress unsafe cleanup plans |
| [Batch worker](fixtures/worker/README.md) | Long-running Rust process and Unix socket client, durable sequence and marker, transient challenge and accumulator. Restart and reset are negative controls. |
| [Fork verifier](crates/verify/) | Five machine roles, independent sum, observed digest comparisons, disk lineage, two observation rounds and before/after inventory checks |
| [Operation evidence](proto/v1/README.md) | Typed event validation, protobuf contract and independent Python wire check |
| [Command journal](crates/journal/) | Single local SQLite writer, durable command intents, generation checks, idempotent request keys, ordered outbox and restart tests. Caller supplies the canonical request digest. Local recovery handles delayed provider listings, ambiguous ownership and retry budgets. The live drill uses the same SQLite journal. |
| [Virtax tools](adapters/virtax/) | Read-only inventory plus an explicitly gated, disposable live experiment on a separate Rust toolchain |
| [Guest lifecycle](crates/guest/) | Session fencing, bounded messages and trusted subprocess probes with deadlines and output caps |
| [Scheduler](crates/scheduler/) | Deterministic replay with fair admission, memory reservations and delayed hibernation outcomes |

The live driver is a standalone experiment. Live recovery drills cover parent launch, missing restore and deletion receipts, protected resources and a rejected parallel restore before setup completion. Paired submissions record guest-wide counters. General crash recovery and host-side resource attribution remain open. Use the dedicated empty lab only for live runs.

## Development

Run `cargo fmt --all --check` and `cargo clippy --workspace --all-targets --locked -- -D warnings`. The [CI workflow](.github/workflows/ci.yml) includes protobuf and static musl checks. See the [implementation roadmap](docs/implementation/roadmap.md), [ticket graph](docs/implementation/backlog.csv) and [master design](docs/master-plan.md). The queue takes accepted IDs explicitly. It does not infer live qualification from a successful local test.

### Reproduce the crash boundary

Run `cargo test --locked -p tomo-journal --test process_crash` for the [four-scenario crash campaign](crates/journal/README.md#process-crash-campaign). A disposable child creates a local provider receipt and pauses before returning. The parent kills only that child, reopens SQLite, verifies the uncertain outcome, reconciles the existing receipt, rejects another dispatch and checks an unrelated sentinel. This exercises a real process crash with a simulated provider. It does not certify live recovery.

For live qualification, retain the private operation ledger, independently repeat the experiment with a pinned guest digest and verify recovery on actual provider interruptions. Keep credentials and raw evidence outside the repository.

## Provenance

**What we built during the hackathon.** [Repository history](https://github.com/connex123/Tomograph/commits/main/) begins on December 25, 2026. Virtax provides Points, disk copies and machine lifecycle operations. Our work includes the [fork experiment](docs/runs/operator/), [independent disk inspection and grading gate](docs/runs/multifile/gate/), [recovery checks](docs/runs/siblings/identity/) and [offline review tools](docs/demo/).

The supplied project concept and planning documents predate this implementation. The Rust workspace, worker, journal, offline checks, protocol and CI were authored for this repository with AI assistance. The transcript fixture is synthetic. Virtax and its SDK are external projects. No upstream runtime is bundled. Cargo.lock records exact dependencies including serde, serde_json, ext4-view, sha2, fs2 and rusqlite with bundled SQLite. Review dependency licenses and the dated contribution history before release. The owner has not selected a distribution license.

See the [isolated Linux lab](infra/) for the AWS host template and KVM preflight.
