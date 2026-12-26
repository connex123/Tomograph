# Engineering audit · release blocked

**R4 follow-up at 653edb6.** [Twelve live interruptions](../runs/recovery/#missing-deletion-receipts-on-virtax-0121) include three lost removal receipts. The driver reconciled each original operation from the exact surviving inventory. R4 still needs partial sibling failure, arbitrary pre-checkpoint interruption, retained Point and live VM controls. G2 remains open.

**R4 follow-up at 8a482ee.** [Nine live crash trials](../runs/recovery/#seven-fork-interruptions-and-two-parent-controls) cover lost restore and boot receipts, confirmed child and disk removals, three storage readiness boundaries and two running machines. Foreign disks caused refusal in two trials. At that revision G2 remained open for unacknowledged deletion, arbitrary interruption, partial siblings and the full VM and retained-Point controls.

**P06 internal reproduction at 615024c.** The [clean-client review](../runs/proof/#clean-client-review-on-virtax-0121) ran both controls on a reviewer-selected batch with an independent in-memory oracle, private observation checks and separate CLI inventories. The review used the same dedicated lab and an internal review agent. Keep external sign-off open. G2 still requires recovery across additional mutation boundaries.

**Native journal follow-up.** The [driver](../../adapters/virtax/src/bin/live/native.rs) now journals individual Virtax resource mutations. The [offline verifier](../../scripts/check_native_ledger.py) checks closed lifecycles on new operator jobs. Unknown outcomes outside the documented drill boundaries still require manual reconciliation. The journal cannot atomically commit a remote mutation or prove guest execution.

**Follow-up at 7b17440.** The [dedicated Rust proof](../runs/proof/) now answers fresh questions on two live batches and detects an intentional reset on a third run. This addresses the protocol defect identified below. The older console remains on its original fixture. At that revision P06 still needed independent clean-client reproduction. G2 and the release hold remain open. The findings below describe the audited baseline.

Reviewed baseline `bb67517` against the [master design](../master-plan.md), [integration roadmap](roadmap.md), four work packages and [35-ticket backlog](backlog.csv). The uploaded first plan is provenance. Revision 2 supersedes its design choices. This audit covers both Rust workspaces, the worker, protocol and fixtures, Python tools, operator, infrastructure, CI, reports and public claims. It combines source review, regression tests, recorded evidence and live probes. It is an internal review. It provides no independent release sign-off, exhaustive proof or third-party dependency assessment.

**Decision.** Keep the dedicated lab restricted to trusted workloads. The native fork proof is useful. The first missing link is an independent test of the actual live witness. The second is durable ownership of each remote effect. Do not expand the scheduler or public interface while these gaps remain.

## What broke and what changed

| Risk | Baseline failure | Repair and regression coverage |
|---|---|---|
| Resource deletion | Cleanup accepted a sibling's disk as long as the disk belonged to the run. A failed machine removal could be followed by storage deletion. | [Driver](../../adapters/virtax/src/bin/live/platform.rs) keeps exact machine and boot pairs through parallel completion and resume, checks the stop response and halts on the first uncertain step. Tests exercise a swapped pair and each failing removal position. A blocked run may retain resources. |
| Recovery input | Parent recovery read the entire journal before enforcing its limit. Recovery could inspect one file and reopen another for appending. | [Receipt reader](../../adapters/virtax/src/bin/live/receipts.rs) bounds reads, checks file identity and rereads the same descriptor. Tests exercise links, replacement and same-size changes. Private directories and a single writer remain prerequisites. |
| Cleanup planning | Invalid rules, unexpected network fields or a dependency supplied only by a later snapshot could pass the offline planner. | [Inventory tests](../../crates/audit/tests/audit.rs) require strict metadata and a resolved baseline. This dry run cannot authorize live deletion. |
| Incorrect grade | Substituting a function returning zero, retaining the repair outputs and recomputing every reference could pass the fixed synthetic profile. | [Bundle verifier](../../crates/verify/src/bundle.rs) pins the repair bytes independently of the bundle. This binds a known fixture. It cannot prove arbitrary code ran. |
| Incomplete inspection | Removing both UID fields could satisfy equality checks. Coverage and exclusions could change during replay. | [Controller](../../crates/controller/src/lib.rs) checks required fields, types, declared coverage, exclusions and file metadata. The scanner still excludes hard-link topology, ACLs and volatile state. |
| Stale generation | An old session handle could export events created under its successor. | [Journal](../../crates/journal/src/lib.rs) reads generation and events in one transaction. A stale handle must fail even in the same writer session. |
| False console success | Removing readiness observations, substituting boot for restore, duplicating readiness or changing the removal kind still displayed a clean lifecycle. | [Lifecycle checks](../../scripts/control_room.py) validate ordered transitions, types, role ownership, disk ancestry, Point reference and stable build/rules. The [manager](../../scripts/operator_console.py) cross-checks the reported schedule. Tests include both parallel completion orders and early serial retirement. |
| Reporting and operations | Standalone reports could promote simulated data or impossible timing. The replay renderer checked the final row without validating the intervening trace. The older CLI smoke script bypassed the lab lock and used a mutable tag. | [Campaign](../../scripts/campaign.py) rejects marked fixtures and inconsistent elapsed times. [Replay](../../scripts/replay_room.py) checks the recorded transitions. The [smoke script](../../infra/live-smoke.sh) requires the common lock, pins the image and bounds CLI calls. |

## Acceptance ledger

Each row states the strongest evidence found and the remaining acceptance work. Local checks, live probes and release qualification are separate. No gate is closed solely by a green build.

| Gate and tickets | Evidence | What prevents acceptance |
|---|---|---|
| Foundation · F01 F02 | Pinned workspaces, CI, Rust event validation, protobuf decoding and positive/negative fixtures | Complete per-family cases, authenticated Unix RPC and durable event provenance. WatchRun is a declaration. |
| G0 · P01 P04 | Dedicated nested Linux host, pinned SDK and OCI image, real boot, binary echo, inventory and native exec | Publish a release-matched capability matrix, ownership readbacks and pool headroom. The local doctor does not test the remote service. |
| G1 · P02 P03 P05 P06 | [Native runs](../runs/native/), local Rust worker and independent synthetic transcript checker | [Live witness](../../adapters/virtax/src/bin/live/witness.rs) is a BusyBox loop hashing the same challenge. It never receives a fresh post-capture question. The separate Rust worker supports that stronger protocol. Connect it to the live matrix, export raw observations, independently replay and deliberately reset one live worker. |
| G2 · R1 R2 R3 R4 | SQLite WAL, single writer, disk-full rollback test, local crash campaign, dry-run audit, bounded parent and fork recovery drills | General experiments still use a standalone JSONL ledger. The operator database reserves requests and blocks after failure. It cannot resume arbitrary effects. Cover every remote boundary, recovered export, live storage failure, retained Point and a usable foreign VM throughout cleanup. The disk sentinel exercises refusal and is removed before recovery proceeds. |
| G3 · G3-01 G3-02 G3-03 G3-04 | Local socket, generation fencing and trusted process bounds | Native Configure/Hook/Call, guest cgroups, descendant verification, Prepared barrier, wake and fork rebind with stale-message tests. |
| G4 · G4-01 G4-02 G4-03 | Bounded userspace ext4 comparison of trusted local fixtures | Disposable Inspector VM, attachment behavior, frozen-source integrity, metadata coverage, exact candidate transfer and E3 controls. |
| G5 · G5-01 G5-02 G5-03 | Offline policy and numeric oracle, live comparisons of three fixed retry policies | Clean external grading with verified bytes, separated policy and infrastructure verdicts, tamper controls and E4 repeatability. A policy score is not a general code grade. |
| G6 · H61 H62 H63 | Host snapshot, synthetic shadow policy and guest-wide counters | Map each VMM and prove sibling isolation, counter-loss handling, bounded pause/stop and E5 overshoot. No sub-100 ms containment claim. |
| G7 · H71 H72 H73 | Trace simulator and [local capacity policy](../runs/admission/) for one or two children | Sustained pressure, cooldown, reversible wake, continuity and fair reentry. Measure E6 and E7 with matched load, throughput and failures. |
| Evidence · V01 V02 | Synthetic bundle, local report replay, public summaries and pinned showcase | One governed live run with independent input, event, lineage, inspection, grading, inventory and sample checks. E1 crossover is unmeasured. E2 has a native control only. |
| Research · L01 L02 | Design only | Exhaustive and adaptive reference harness, non-monotonic controls, paired live histories and independent confirmation. No bisection or learning claim. |
| G8 · V03 V04 | Selected pilots and offline reproduction of recorded outputs | Freeze manifest, retain failures, rerun E1–E8 including the full E8 crash matrix, independently reproduce on a clean second host with outside egress blocked. |
| G9 · V05 | Public source, provenance notes, demo and component limits | Owner license decision, dependency review, dated work record, rules and eligibility check, release tag, short recording and submission evidence. |

## Original plan cross-check

The first plan's six invariants remain useful review questions. The adapter compiles against a pinned SDK. Full installed descriptor parity is unproven. No competing TAP filters, global scheduler replacement, external memory write protection, host mount of guest disks or SSH command path was found. The live fixture uses native exec. It does not deploy the proposed static guest daemon or isolated Inspector. Universal lease-backed garbage collection and the complete offline demo, bisect and bench command suite are absent. The actual lab is a single m7i.xlarge. No C8i performance result follows from it.

## Exit criteria for this hold

1. Close the live witness gap with a new question after capture. Show a valid cold boot, an unchanged sibling, a fresh late restore and a reset that fails the independent verifier. Preserve private raw evidence and export a redacted bundle.
2. Put normal creates, copies, captures and removals through the durable controller. Interrupt each boundary. Prove no duplicate effects, safe quarantine under uncertainty, a surviving foreign VM and retained Point, then independently compare inventories.
3. Review those artifacts against P06 and R4 before enabling dependent live work. Continue to mark G3–G9 open until their own tests pass.

## Verification record

Tested implementation [1d2b049](https://github.com/connex123/Tomograph/commit/1d2b0497e3c7b7ac7d5bfca7b30877d585831191). The [redacted live output](../runs/audit/results.json) contains the two operator suites and five recovery records. The older reports in other directories describe their original revisions.

- Local checks passed across both workspaces with 98 Rust tests, 42 Python script tests, two host tests, formatting, Clippy with warnings denied, offline CLI and controller checks, protobuf decoding and the static musl build. See the [CI commands](../../.github/workflows/ci.yml). The CLI smoke script received a shell syntax check only.
- Chromium at 390 and 1440 pixels exercised authentication, launch and result downloads with a fixture driver for continuity and all three policy grades. Browser automation ran separately from the live API.
- On the isolated nested host the driver was rebuilt from the locked revision. Deployed console and harness files matched local SHA-256 checks. The [operator harness](../../infra/test_operator_live.py) ran at the default cap and again with TOMO_MAX_PARALLEL=1. Both suites completed batch 17 continuity and batch 10000 policy grades of 4/4, 1/4 and 3/4. Unauthorized calls returned 401. Overlapping and replayed submissions returned 409. A fresh manager refused replay. A configured cap is an upper bound. Aggregate output does not record actual concurrency.
- The [fork harness](../../infra/test_fork_crash.py) interrupted after copy, running and removal. Each recorded one setup and one cleanup dispatch, matched removals and refused replay and altered logs. The [parent harness](../../infra/test_live_crash.py) exercised foreign disk refusal and lost receipt recovery in separate runs. Both reconciled one launch and refused replay.
- Independent CLI listings were empty before and after the suite for machines, disks, Points and networks. This observation covers these thirteen runs on one lab only. Aggregate summaries cannot authenticate their producer or substitute for raw event bundles.
