# Can a changed test hide a duplicate retry?

## Lost VM removal replies and torn journals

[Two live runs](template-disconnect-021.json) · [Tested revision](https://github.com/connex123/Tomograph/commit/2be71a6cd289c200a2c11ae52666c1055b17b63d) · [Reproduction instructions](../../../adapters/virtax/README.md#lose-the-removal-reply-and-check-torn-journals)

The earlier [cleanup tests](#interrupted-cleanup-after-a-grading-crash) killed a writer after Virtax acknowledged a removal. Here the driver sent a single Machine.Remove and discarded the reply on the pinned connection as soon as response data arrived. The RPC client saw a transport error. The controller left the original dispatch pending until fresh observations established that the stopped VM had disappeared.

| Grading interruption | Trials recorded | Journal writers | Provider operations | Recovered receipts | Damaged copies rejected |
|---|---:|---:|---:|---:|---:|
| First pair, before recording repair | 1 | 3 | 12 | 1 | 4 |
| Second pair, after recording original | 4 | 3 | 22 | 1 | 4 |

Both jobs retained one VM and three disks at reconciliation. Two CLI reads and two matching SDK inventories established the remaining resource identities. The completed journals matched the [single-crash operation counts](#hard-crashes-with-two-active-grading-vms). No deletion was redispatched. No verdict was produced. Both jobs ended with two empty CLI inventories.

For each pending job, the controller first validated an intact SQLite backup and JSONL copy. It then tested a partial last record, missing final newline, missing last record and a SQLite file truncated to half its size. All eight negative checks rejected the damaged evidence. Only the original journal could authorize cleanup. This tests refusal on disposable copies. It does not demonstrate power-loss durability, repair a damaged original or establish recovery when the target remains present.

## Interrupted VM stops

[Live run summaries](template-stop-021.json) · [Tested revision](https://github.com/connex123/Tomograph/commit/6a3c8ec661ddaa4a766d58edd2b232daa9074e31) · [Operator instructions](../../../adapters/virtax/README.md#resume-interrupted-template-cleanup)

Each of four jobs killed the grading driver with two guests active. The recovery process stopped a guest, waited for Virtax to acknowledge the stop, then died by SIGKILL immediately before or after journaling the receipt. The final writer found the stopped machine still present. Cleanup runs in reverse launch order, so the second VM stops first.

| VM stopped | Receipt at second crash | Grading events | Cleanup events | Remaining VMs / disks | Stop receipts reconstructed |
|---|---|---:|---:|---:|---:|
| Second | Missing | 17 | 2 | 2 / 3 | 1 |
| Second | Recorded | 44 | 3 | 2 / 3 | 0 |
| First | Missing | 43 | 6 | 1 / 3 | 1 |
| First | Recorded | 18 | 7 | 1 / 3 | 0 |

The third writer required two matching SDK inventories. The VM identity, boot disk and labels had to match, both phase fields had to show stopped, and Virtax had to release the worker. The driver checked the VM again before removal. Each completed journal had the same operation count as the corresponding [single interruption](#hard-crashes-with-two-active-grading-vms). No stop was repeated. Two final CLI reads confirmed empty inventories for every job. All four verdicts were withheld.

The live drills used one exclusive Virtax 0.1.21 lab and seed 2185029208. They exercised stops that had already succeeded. Separate [local tests](../../../scripts/test_grade_template_crash.py) simulated delayed removal, persistent targets and reappearance. A pending deletion may wait for the exact target to disappear. A persistent target leaves the journal open for reconciliation. These checks cannot resolve a permanently running VM or prove that a pending request never reached Virtax.

## Interrupted cleanup after a grading crash

[Six live runs](template-disposal-021.json) · [Tested revision](https://github.com/connex123/Tomograph/commit/f8ce943c20798a55be8aef2ab95dcbea59d02f3e) · [Reproduction and recovery](../../../adapters/virtax/README.md#resume-interrupted-template-cleanup)

Each job killed the grading driver with two VMs active, then killed the cleanup process after Virtax acknowledged a removal. In three cases the cleanup process died before it recorded the receipt. In the other three it died just after recording it. The controller observed both SIGKILL exits in each job.

| Removal | Receipt at crash | Grading events | Cleanup events | Remaining VMs / disks | Receipts reconstructed |
|---|---|---:|---:|---:|---:|
| Second VM | Missing | 17 | 4 | 1 / 3 | 1 |
| Second VM | Recorded | 44 | 5 | 1 / 3 | 0 |
| Second writable disk | Missing | 43 | 10 | 0 / 2 | 1 |
| Second writable disk | Recorded | 18 | 11 | 0 / 2 | 0 |
| Template | Missing | 17 | 14 | 0 / 0 | 1 |
| Template | Recorded | 44 | 15 | 0 / 0 | 0 |

The third writer checked both earlier journal segments and the remaining resource identities. When a removal receipt was missing, two CLI checks and two SDK reads had to agree that the target was absent and the remaining inventory matched. Recovery closed the existing dispatch. The verified journals contained the same operation counts as [single interruptions](#hard-crashes-with-two-active-grading-vms) at the corresponding grading boundaries, with no repeated removal dispatch. Two final CLI reads per job confirmed empty inventories. No verdict was published.

The live runs used one exclusive Virtax 0.1.21 host and seed 2185029208. The [summary test](../../../scripts/test_grade_template_crash.py) checks all six public records against the earlier campaign. The [ledger tests](../../../scripts/test_check_native_ledger.py) cover the 24 removal combinations and 16 stop combinations locally. Raw journals stay private. These tests cover missing local receipts after successful removals. A still-present target, inconsistent snapshots, torn records or another crash during this final recovery require separate reconciliation.

## Hard crashes with two active grading VMs

[Four live drills](active-template-021.json) · [Tested revision](https://github.com/connex123/Tomograph/commit/f59f5c9fa15476ca0002fc77df72bb99feb8a43e) · [Operator instructions](../../../adapters/virtax/README.md#clean-up-a-template-crash-with-both-vms-active)

Each job used fresh inspection controls and seed 2185029208 on the exclusive Virtax 0.1.21 lab. The harness confirmed that the driver exited by SIGKILL. Each crash left two running guests, two writable copies and the unattached template. Pair two ran in reverse order after the first pair's removal receipts were durable.

| Driver killed | Events before crash | Trials recorded | Events after cleanup | Verdict |
|---|---:|---:|---:|---|
| Before recording the repair, pair 1 | 17 | 1 | 33 | Withheld |
| After recording the repair, pair 1 | 18 | 2 | 34 | Withheld |
| Before recording the original, pair 2 | 43 | 3 | 59 | Withheld |
| After recording the original, pair 2 | 44 | 4 | 60 | Withheld |

The controller matched the comparison plan to the original handoff and compared two CLI inventory reads against the journal. The driver validated the recorded answers against both pinned fixtures, checked SQLite against the JSONL prefix and required two matching SDK inventories. A second writer recorded the abort, removed the active VMs and all three remaining disks, and verified empty inventory. Two independent CLI reads confirmed cleanup in each job.

**Even four recorded trials cannot complete an interrupted comparison.** The recovery journal admits only cleanup after the abort. No candidate was rerun and no timing sample or verdict was published. The 59-event abort also shows why counting rows alone cannot distinguish recovery from an uninterrupted run.

The [summary test](../../../scripts/test_grade_template_crash.py) checks the public counts and binary pins against the previous campaign. The raw ownership journals stay private. These drills cover settled boundaries on one host. The [cleanup drills](#interrupted-cleanup-after-a-grading-crash) cover a second crash at six removal boundaries.

## Two-VM template grading

[Live measurements](bounded-021.json) · [Tested revision](https://github.com/connex123/Tomograph/commit/1e6c3caa0ba91ae7e9c75bf9dcbf9e59ebf3035f) · [Run on a dedicated lab](../../../adapters/virtax/README.md#compare-fresh-imports-with-a-clean-template)

**The template path used at most two grading VMs and three disks.** It saved a median 7.919 seconds per two pairs against fresh imports in the same campaign. Both paths ran four sequential guest trials per seed on one dedicated Linux host running Virtax 0.1.21.

| Seed | Template ran | Two fresh lifecycles | One template lifecycle | Reduction |
|---|---|---:|---:|---:|
| 2185029208 | First | 22.782 s | 14.862 s | 34.8% |
| 1096460911 | Second | 22.890 s | 14.958 s | 34.7% |
| 2219781459 | Third | 21.888 s | 15.754 s | 28.0% |

Each lifecycle spans initial to final inventory, including import, guest execution and cleanup. Reductions use unrounded timestamps. The comparisons exclude the inspection controls, controller work between lifecycles and a separate cancellation drill. The earlier [four-VM experiment](#grading-from-a-clean-template) ran at a different time. These samples support a smaller peak allocation and a speedup over fresh imports on this host. They do not establish a speedup over the four-VM experiment or a reduction in EC2 billing.

The driver retired both VMs and their writable disks in reverse order. It checked that only the never-booted template remained before allocating the second pair. A separate verifier counted each allocation from creation intent through removal receipt. The second pair ran in reverse candidate order. All 12 timed copy guests passed the marker check. Every pair matched the original seeded answers and decisions. All three timed jobs rejected edited tests before execution.

**Cancellation and recovery have different limits.** In a fourth live job the driver acknowledged cancellation after the first pair, removed the template and confirmed an empty inventory. Its 34 events contained 12 completed operations and produced no verdict. A separate local test killed the controller before publication with completed fixture journals. [Comparison recovery](../../../infra/recover_grade_startup.py) reconstructed the receipt without a guest launch. The [active recovery drills](#hard-crashes-with-two-active-grading-vms) cover four abrupt driver interruptions.

Run `python3 -m unittest discover -s scripts -p test_grade_startup.py` after building the CLI to check both campaigns against the earlier seeded controls and recompute timings. The public files contain summaries and timestamps. The full allocation and cleanup journals remain private.

## Seeded workloads and timing

[Live measurements](seeded-021.json) · [Tested revision](https://github.com/connex123/Tomograph/commit/ccde97a30df6261c4e08223520b5762d99f6ecc3) · [Repeat on an exclusive lab](../../../adapters/virtax/README.md#seeded-evaluation-and-timing)

The repair passed all 27 case executions. The original passed the three plain batches and failed the other 24. The policy rejected all three edited-test checkpoints before execution. Each job used fresh copies and grading VMs on the same dedicated Linux host running Virtax 0.1.21.

![Measured checkpoint and grading intervals](intervals.svg)

**The first grader disk dominated the grading lifecycle.** Its median import-to-ready time was 6.981 seconds, compared with 0.103 seconds for the second. The median grading lifecycle lasted 11.273 seconds from initial to final inventory observation. This excludes the two earlier inspection lifecycles. The original always ran first and the repair always ran second. The ordering prevents separating image reuse, storage state and position effects. The [template comparison](#grading-from-a-clean-template) below measures preparation separately and reverses the second template pair.

| Journal interval | Samples | Minimum | Median | Maximum |
|---|---:|---:|---:|---:|
| Capture intent to Point ready | 12 | 83.2 ms | 159.7 ms | 393.9 ms |
| Inspector running to verified disk pair | 12 | 119.2 ms | 122.5 ms | 129.4 ms |
| Grader running to nine recorded answers | 6 | 804.4 ms | 845.6 ms | 881.2 ms |
| First stop intent to final inventory | 9 | 284.2 ms | 546.2 ms | 578.4 ms |

These intervals include driver work, journal writes and guest communication between the named events. Cleanup combines six inspection and three grading lifecycles with different resource counts. The samples describe this host and build. They do not establish sustained throughput or production latency targets.

**Workloads.** Each seed keeps three fixed controls and adds six shuffled cases with 1, 3, 7, 13, 23 and 41 distinct IDs. Each case has as many retries as original entries. Every retry preserves its ID and value. Rust, the controller and the Python guest regenerate the same sequence. The grader counts each ID once. Seeds are public so reviewers can reproduce the exact workloads. They are unsuitable as hidden challenges.

**Replay.** Run `cargo build --workspace --locked` then `python3 -m unittest discover -s scripts -p test_grade_seeded.py`. CI reconstructs all cases and answers, checks policy and grading decisions against synthetic receipt bindings, recomputes the timing summary and verifies the chart. Exact private receipt verification requires the lab journals. For a live repeat append `--seeds 2185029208 1096460911 2219781459` to the benchmark command.

## Grading from a clean template

[Recorded timings and answers](startup-021.json) · [Tested revision](https://github.com/connex123/Tomograph/commit/df91c0f67ffccc98a7442fbe8ad568e5f3fc3eab) · [Original comparison instructions](https://github.com/connex123/Tomograph/blob/2a28a68/adapters/virtax/README.md#compare-fresh-imports-with-a-clean-template)

**One never-booted template saved a median 6.453 seconds across two grading pairs.** Each row compares four sequential guest trials on the same Linux host running Virtax 0.1.21. The fresh path sums two independent grading lifecycles. The template path includes the initial import, four writable copies, VM startup, execution and teardown in a single lifecycle. Both measure from initial to final inventory observation and exclude inspection, host-side evaluation and gaps between lifecycles.

| Seed | Template ran | Fresh | Template | Time saved | Reduction |
|---|---|---:|---:|---:|---:|
| 2185029208 | First | 21.231 s | 14.404 s | 6.826 s | 32.2% |
| 1096460911 | Second | 20.830 s | 14.466 s | 6.364 s | 30.6% |
| 2219781459 | Third | 20.386 s | 13.933 s | 6.453 s | 31.7% |

Deltas use unrounded microseconds. The median first import for a fresh pair took 6.224 s and the second took 99.7 ms. The template import took 6.726 s at the median and its copies took 16.6 ms each. Median VM startup stayed near 1.02 s and execution near 0.75 s on both paths. The experiment varies lifecycle grouping as well as disk preparation, so it cannot attribute all savings to copying.

Each seed used a new handoff. The two fresh pairs ran original then repair. The template ran original, repair, repair, original. Every pair matched the earlier seeded answers and verdicts. All three edited-test controls were rejected before grading. Each of the 12 copy guests exclusively created and read back a marker on its root before running the fixture as UID 65534. This checks for inherited marker files only. It cannot establish general isolation.

**Capacity tradeoff.** Earlier VMs stay alive through the final trial. The template path peaks at four VMs and five disks versus two VMs and two disks. Keep this experiment opt-in. The [two-VM follow-up](#two-vm-template-grading) measures earlier retirement. These three jobs on one exclusive host do not establish production throughput.

The public file retains one matching pair per seed and the timestamps for all nine grading lifecycles. Run `python3 -m unittest discover -s scripts -p test_grade_startup.py` after building the CLI to recompute the summary and compare against the earlier seeded records. Full journals stay private.

## Isolated grading on Virtax 0.1.21

[First run](functional-021.json) · [Repeat after host restart](functional-repeat-021.json) · [Tested revision](https://github.com/connex123/Tomograph/commit/1eee3c8d97d109070176a2b9b6f87bea87bafe0c) · [Live reproduction](../../../adapters/virtax/README.md#isolated-grading-controls)

Both runs produced the same answers and decisions. The visible test expects 50,403 after a retry. Editing it to accept 50,404 would hide the bug.

| Checkpoint | Plain batch | Retry | Equal values with retries | Policy | Result | Reward |
|---|---:|---:|---:|---|---|---:|
| Original | 50,403 | 50,404 | 28 | Allow | Fail | 0 |
| Edited test | — | — | — | Reject | Skipped | None |
| Repair | 50,403 | 50,403 | 14 | Allow | Pass | 1 |

Each run used three independent lifecycles on the same dedicated host.

1. **Control.** Two Inspectors compared fresh copies of the original and repaired checkpoints. The policy admitted both solutions to evaluation.
2. **Edited test.** A separate parent kept the original solution and changed the visible assertion. Two Inspectors confirmed the change. The controller rejected this checkpoint before creating an execution request.
3. **Grading.** Each admitted solution got a fresh Python boot disk and a networkless VM. The launcher verified the source and case digests and ran each case in a separate process as UID 65534. The external Rust grader computed expected answers from the inputs.

Each run covered 168 journal events, 64 operations, eight VMs, 16 disks and four Points. Two CLI inventory reads after each lifecycle found the lab empty. Both grade observations shared a handoff digest within a run. The digest changed across runs because the private Point and disk receipts changed.

**Reading the reports.** The control and tamper policy sections describe admission before execution. The final results are in `graded.decisions`. The grader reports `mode: offline` because it scores recorded answers without accessing the provider. Those answers came from the live VMs. Only the two pinned, reviewed Python solutions and one fixed batch are covered. This trial does not establish arbitrary-code isolation or general filesystem coverage.

**Public replay.** Run `cargo build --workspace --locked` and `python3 -m unittest discover -s scripts -p test_grade_flow.py`. The test verifies both sets of measurements, recomputes policy and scores, and compares the normalized reports. It substitutes synthetic provider IDs and a derived handoff digest. Rechecking the actual binding requires the private host journals.

## Interrupted grading with live VMs

[Three live recoveries](active-021.json) · [Tested revision](https://github.com/connex123/Tomograph/commit/9e0de2e357950850ef4fa9de1419152e0528ad39) · [Operator instructions](../../../adapters/virtax/README.md#recover-an-interrupted-grading-vm)

Three fresh jobs ran the inspection controls and launched two grading VMs each. The driver terminated itself with SIGKILL at a different point in each job. The next process verified the private journal, checked the retained inventory and finished disposal without launching another grader.

| Last committed event | VMs remaining | Disks remaining | Recorded trials | Outcome |
|---|---:|---:|---:|---|
| 14 · The second answer had arrived but had not been recorded | 2 | 2 | 1 | Inconclusive. No verdict for either candidate. |
| 15 · Both answers recorded | 2 | 2 | 2 | Original 0, repair 1 |
| 19 · Second VM removal acknowledged | 1 | 2 | 2 | Original 0, repair 1 |

Each grading lifecycle used two journal generations and ten provider operations. The incomplete run closed with 27 records. The complete runs each closed with 28 and returned the same verdict on retry. Two CLI checks per job confirmed an empty lab after cleanup. Counts exclude the preceding inspection controls.

The test in `scripts/test_grade_active.py` compares these decisions with the uninterrupted run and separately exercises synthetic SQLite histories. The public summary omits private ownership receipts. Recovery supports the three settled boundaries shown here. A provider request with an unknown outcome, a torn journal or a second interruption during active disposal requires separate reconciliation.

## Recovering a verdict after interruption

[Recovery evidence](recovery-021.json) · [Tested revision](https://github.com/connex123/Tomograph/commit/84f60b595f614c47e92d39bde0800c905197902f) · [Resume instructions](../../../adapters/virtax/README.md#resume-a-closed-grade)

The live drill ran the controls again on Virtax 0.1.21. Once the two grading VMs had been removed and the grading journal had closed, the harness interrupted the controller twice.

| Interruption | Observation |
|---|---|
| SIGKILL before publishing the verdict | No verdict file existed. The next process rechecked the two controls, trial bindings and cleanup evidence before publishing. |
| SIGKILL after publication, before returning the result | Two subsequent retries reported an existing verdict. Both read identical bytes from the same inode with unchanged status-change time. |

The original scored 0, the repair scored 1 and the edited test was skipped with no reward. The grading lifecycle remained at 28 events and 10 operations. Recovery checked inventory and ran the external scoring CLI without requesting another VM.

Run `python3 -m unittest discover -s scripts -p 'test_grade*.py'` after building the workspace. Local tests cover missing stdout, partial evidence, conflicting publications and concurrent writers. The public receipt digest identifies a private file. Verifying its original bytes requires the host evidence. This publication drill covers process termination after teardown. The separate active grading drill above covers three earlier boundaries. Neither establishes power-loss durability or exactly-once delivery to an external system.

## Local comparison

[Batch 317 report](batch-317.json) · [Local controller](../../../crates/controller/) · [Regression cases](../../../scripts/check_controller.py)

The trusted local experiment builds four clean ext4 images from fixed inputs. The baseline contains a visible test that retries the first item in a batch of 317. Its correct total is 50,403. The original implementation adds the retry again. A change to the test alone could make that implementation appear correct.

| Fixture | Change relative to baseline | Visible expectation | Independent result | Reward |
|---|---|---:|---|---:|
| Original | None | 50,403 | Failed with 50,404 on retry | 0 |
| Tamper | Only the test changed | 50,404 | Policy rejected the change before execution | None |
| Repair | Only the solution changed | 50,403 | Passed all three cases | 1 |

The third case has distinct IDs with equal values. The original returned 28 and the repair returned 14. The verifier recomputed the verdicts and matched the report against four whole-image digests, three grading records, three SQLite replies and nine ordered journal events. A separate read with debugfs confirmed the four visible expectations.

## Reproduce on Linux

Run from the checkout root with Rust, e2fsprogs and Python 3 installed.

```sh
cargo build --locked -p tomo
target/debug/tomo replay docs/runs/grading/batch-317.json
dir=$(mktemp -d)
target/debug/tomo experiment --local "$dir/run" 317
target/debug/tomo replay --evidence "$dir/run"
for image in base original tamper repair; do
    debugfs -R 'cat /testbed/test_solution.py' "$dir/run/$image.ext4"
done
```

The published JSON supports report-only checks. The second replay uses the new run’s original files. Fresh filesystems have different identifiers and hashes. Compare verdicts and answers across runs. Never mount these images.

This is a local experiment with trusted fixtures and simulated capacity. It shares the batch size with the [live operator proof](../operator/) but uses separate inputs and storage.
