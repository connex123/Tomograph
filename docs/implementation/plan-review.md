# Tomograph release review against both execution plans

**Decision at `379beae` — keep release blocked.** Demonstrate the live fork, inspection, grading and recovery experiments as separate results on trusted fixtures. The most important missing result is a single, independently checkable chain from a reviewer’s fork to the exact candidate that earned a verdict.

The [revised design](../master-plan.md) supersedes the uploaded *Tomograph Master Execution Plan.md* for engineering decisions. The [roadmap](roadmap.md) and [work queue](backlog.csv) define acceptance. This review checks source and available reports through the stated revision. The [audit history](audit.md) records earlier findings and subsequent experiments. A result at an older revision needs replay on the release candidate.

Original attachment SHA-256 `da943139b9f6de39fe55ed9e13004b43f033fe3ab93c166fc2875a053d7e1e43`.

## What a reviewer can challenge today

The [operator experiment](../runs/operator/) and [isolated grading experiment](../runs/grading/#isolated-grading-on-virtax-0121) both use 317 items. In one, a branch increments 50,403 to 50,404. In the other, a retry causes the same numerical error. **The matching numbers do not establish that the graded code came from that branch.**

| Question | Evidence and boundary |
|---|---|
| Did the worker survive capture? | [proof.rs](../../adapters/virtax/src/bin/live/proof.rs) captures a prepared worker, creates two restores and a cold boot, changes A, then adds a late restore. [Positive and reset transcripts](../runs/proof/) exercise volatile state and persistent markers. The private challenge is unavailable to a public replay. |
| Which bytes did the Inspector read? | [attachment.rs](../../adapters/virtax/src/bin/live/attachment.rs) starts a separate sleeping parent and writes two successive states. [file_probe.rs](../../adapters/virtax/src/bin/live/file_probe.rs) checks copy lineage and compares repeat scans. Its left and right labels refer to those checkpoints. They do not identify the worker’s two children. |
| Does the repair work and can a test edit hide the bug? | [grade.rs](../../adapters/virtax/src/bin/live/grade.rs) pins two exact source strings and verifies case and candidate digests. The [seeded trials](../runs/grading/#seeded-workloads-and-timing) report 27 correct repair answers, 24 original failures and three edited-test rejections. Rejected tests receive no reward. |
| Can an observer verify the whole story with one command? | The [walkthrough](../demo/) combines separate recordings. The [CLI](../../crates/cli/src/main.rs) builds a synthetic offline demo, while [local evidence replay](../../crates/controller/) checks real local images and SQLite. Neither verifies one live fork through its grade. |

## Original specification cross-check

The original sections 1 and 4–6 proposed a daemon spanning four workstreams. Section 3 supplied six invariants. These are the remaining obligations after applying the design changes in v2.

| Original commitment | Assessment |
|---|---|
| SDK fidelity and hardware preflight, sections 3 and 7 | [Lab setup](../../infra/) and [migration evidence](../runs/virtax-021/) cover nested Linux on one m7i.xlarge with a local pool. The live profile requires the matched runtime feature. A successful build cannot establish installed descriptor parity or qualify the proposed C8i and shared storage configurations. |
| Host isolation and metering, WS-1 | [Collector](../../crates/collector/) reads Linux counters and evaluates a shadow budget. Source review found no competing TAP filter, global scheduler or external guest-memory protection. Per-VM attribution, an active forensic pause and the proposed kernel probes lack live qualification. Avoid enforcement until sibling accounting is measured. |
| Guest commands without SSH, WS-2 | The [worker](../../fixtures/worker/) uses native execution and a guest-local socket. The [guest harness](../../crates/guest/) tests local fencing and trusted process bounds. v2 prefers native calls over an extra network listener. A static fixture worker does not supply the proposed general execution service. |
| Mount-free inspection and grading, WS-3 | [Live Inspectors](../runs/inspection/) examine expendable writable copies without a mount target. The source guest remounts its own root before capture. No host mount of guest filesystems was found in this path. Observed zero writes cannot prove device-enforced immutability. Protected roots and a marker are a narrower scope than a full OS. A disk scanner cannot establish RAM-only process state. |
| Resource ownership, orchestration and research, WS-4 | [Journal](../../crates/journal/) and [inventory audit](../../crates/audit/) support specific recovery paths and dry-run planning. No universal lease reaper, live pressure eviction or RL client is established. Preserve distinct branch identities even when inspected bytes agree. The [event contract](../../proto/v1/) describes a future stream. The loopback operator API is a separate interface. |
| Offline execution, sections 3 and 9–11 | Prepared local controls and recorded replays need no model keys. Live experiments require a prepared Virtax host and operator credentials. The proposed end-to-end sub-minute demo, bisection and full benchmark CLI remain unqualified. The [demo guide](../demo/) identifies which displays reconstruct observations. |
| Eligibility, release and presentation, sections 2, 10 and 11 | Use evidence gates over the original daily schedule. The external deadline still matters. Check current organizer rules, eligibility, registration, member Discord and star requirements and submission confirmation separately. Repository evidence cannot establish these actions. Resolve licensing and attribution, prepare a dated work log, tag the reviewed revision and record the short demonstration. |

## Revised gates and benchmark claims

| Gate | Strongest result | Remaining acceptance test |
|---|---|---|
| G0 platform | [0.1.21 qualification](../runs/virtax-021/) shows a version mismatch refused and rules 10 exercised. | Bind the installed capability report, ownership readbacks, exact binaries and free capacity to a single candidate manifest. |
| G1 native fork | [Internal clean-client review](../runs/proof/#clean-client-review-on-virtax-0121) checked batch 6,841 and a deliberate reset on the existing lab. | Preserve that independent oracle in a governed rerun. Obtain separate reviewer sign-off and distinguish this same-host test from G8. |
| G2 recovery | [Protected restores](../runs/recovery/#parallel-restores-with-protected-resources) preserve a test VM and Point. [Interrupted stops](../runs/grading/#interrupted-vm-stops) withhold verdicts. | Exercise the [R4 matrix](recovery.md) from the production control path, including pre-dispatch interruption, partial copy, unresolved external outcomes and inventory outages. Report convergence and quarantine separately. |
| G3 guest | [Local lifecycle tests](../../crates/guest/tests/lifecycle.rs) cover session state. | Exercise native Configure, Hook and Call, fork and wake fencing, stale replies, a generation-bound capture barrier and independent descendant cleanup on live guests. |
| G4 inspection | [Task inspection](../runs/inspection/#protected-task-trees-and-grading-policy) checks protected trees and exact candidate bytes twice. | Complete matched-scope mutation tests, unsupported metadata and hard-link handling, and binding to the actual diverged children. |
| G5 grading | [Clean runs](../runs/grading/#isolated-grading-on-virtax-0121) distinguish the bug, edit and repair. [Oracle tests](../../crates/grader/src/tests.rs) distinguish malformed output and missing evidence. | Repeat the full [verdict table](trust.md) in clean VMs with more than one batch size. Include malformed output, prohibited links, missing scans, dependency edits and digest mismatches. |
| G6 enforcement | [Shadow decisions](../../crates/collector/src/shadow.rs) run against supplied samples. | Establish independent host identity and attribution, then prove under-budget sibling progress, pause, capture and fallback stop with measured overshoot. |
| G7 scheduling | [Admission trials](../runs/admission/) exercise one or two children. [Scheduler replay](../../crates/scheduler/) models delayed actions. | Demonstrate verified wake, cooldown, fairness and matched-load throughput under memory pressure. Driver affinity alone cannot establish workload isolation. |
| G8 reproduction | [Public recovery exports](../runs/recovery/) and [CI](../../.github/workflows/ci.yml) support component replay. | Freeze one candidate and reproduce on a second clean host with external egress disabled. Verify an unseen input, a failure and independent cleanup. Record setup separately. |
| G9 submission | [README provenance](../../README.md#provenance) and the offline walkthrough support review. | Complete the release and eligibility review above. Check every headline against the tagged artifacts and save submission confirmation privately. |

The original section 8 benchmark suite maps to the [v2 experiment plan](../master-plan.md#9-benchmark-and-evidence-design).

- **E1 and E2.** The native fidelity controls are useful. Measure replay, direct Point forks and governed forks on identical workloads across prefix costs and fan-out. The crossover remains unknown.
- **E3 and E4.** Protected-file observations and the retry controls support scoped claims. No matched archive comparison, comprehensive filesystem parity or complete live confusion matrix follows from them.
- **E5 through E7.** Withhold the proposed containment latency, monitoring overhead, interactive p99 and density multiplier. The [two-VM timing pilot](../runs/grading/#two-vm-template-grading) measured a median 7.919 seconds saved per two pairs in three matched jobs. It excludes inspection and cannot establish throughput, a tail percentile or lower cloud charges.
- **E8.** Distinguish lost receipts, definitive failures and unresolved requests. The nine exported trials have replayable event histories. Other studies publish summaries backed by private journals. Record failures, durations, authorized survivors and unresolved outcomes alongside successful cleanup.

The v2 research track remains separate. Require a deterministic exhaustive reference, recovering and history-only cases, then a matched live intervention with independent confirmation before claiming causal search, logarithmic sample complexity or learning benefit.

## Recommended integration order

1. **Make mixed evidence fail.** Define one versioned run manifest and a verifier that rejects a valid grade imported from another run, swapped branch IDs, a stale generation, a missing cold control or a fabricated cleanup even after file checksums are recomputed. Keep this local until G0–G2 review.
2. **Capture actual branch edits.** Under the [guest and inspection contracts](trust.md), use the reviewer’s batch and preserve the original control. Capture the test edit on A and repair on B as separate final Points. Carry the worker identity, barrier, named copies, scan and candidate digests through independent grading. Preserve cold C and late D. Recheck containment and inventory before publishing.
3. **Qualify the governed run.** Close the host and recovery prerequisites before claiming V02. Add a separate bounded budget breach and a protected recovery. Export a redacted bundle with one verification command. Retain private provenance without exporting secrets. Then freeze the benchmarks and reproduce through V04–V05.

## Replay performed for this review

On the prepared checkout, the existing CLI and the following read-only checks matched seven continuity and reset transcripts against both verifier modes and nine recovery trials with 279 events. These checks establish consistency of recorded artifacts. They cannot establish the private challenge, reproduce a live run or authenticate the original host.

```sh
python3 scripts/check_proof.py
for file in docs/runs/recovery/replay*021.json
do
    python3 scripts/check_recovery.py "$file"
done
```
