# Engineering audit · release blocked

**Egress test.** [The prepared-disk test](../runs/proof/offline.md) passed live branching and closed-journal replay under an outbound block. A new import with cached image layers failed to reach disk readiness. The [next two trials](../runs/proof/grading-offline.md) ran fresh grading offline using an unbooted disk prepared online. V04 still needs a continuous offline run including inspection and an independent operator.

**Fresh-host evidence.** The [continuity controls](../runs/proof/#second-host-review) and [two recovery experiments](../runs/branch-grade/held.md#fresh-host-results) reproduced on new Linux hosts. The latter verified the scanner and worker builds, independent inspection, protected-test refusal, grading and cleanup. The project team ran them with external egress available. Independent reproduction remains open.

**Current decision.** Keep the live lab limited to trusted fixtures. The [integrated recording](../runs/branch-grade/) now connects the restored siblings to the inspected bytes and grades. Reviewers can supply both challenges. Recovery covers the transition from completed captures to inspection, the interval between completed file checks, two retained graders after both answers are durable, and five consecutive lost replies during inspector retirement. Lost checkpoint acknowledgments remain open.

[Original and revised plan review](plan-review.md) · [Ticket-by-ticket findings](ticket-review.md) · [Release gates](roadmap.md)

The review at `379beae` found 6 local deliverables, 3 scoped live demonstrations, 21 partial implementations and 5 open tickets. These labels describe component evidence. Each release gate retains its dependencies.

## Evidence review after `9ec0a9c`

| Gate | Evidence and remaining work |
| --- | --- |
| G1–G2 | The [wake handoff](../runs/siblings/identity/) records one wake and independent ownership checks. The offline edit tests a contradiction. It does not demonstrate a new live fault. |
| G3–G5 | [The two-file experiment](../runs/multifile/) binds inspected files to four clean grades on a trusted fixture. The eight cases cover the ledger contract. General workload isolation remains open. |
| G6–G7 | The [matched pilot](../runs/e1/matched/) compares equivalent clean grading work. Workflow order and clean grade order moved together. The [four-block pilot](../runs/e1/balanced/) crossed both factors. A [standalone verifier](../runs/e1/balanced/#in-place-replay-result) checked those journals in place. They remain private. Host CPU observations do not justify per-VM enforcement. |
| G8–G9 | The [lab](../demo/#offline-evidence-lab) passed a fresh-download walkthrough and offline CLI cross-checks. Independent clean-host reproduction, release review, a tagged revision and the submission video remain separate gates. |

## Checkpoint consistency

The [held checkpoint trials](../runs/proof/checkpoint.md) at `63ed338` establish partial G3-04 coverage for the trusted worker. A fresh generation holds the batch writer, verifies the ready Point against its barrier and boot lineage, and opens distinct sessions for the parent and each restore. The worker rejects a stale session and changed batch bytes in process tests. A [third live trial](../runs/proof/checkpoint.md#live-recovery-result) at `cfb24cd` recovered the initial capture after a lost reply. The [held grading run](../runs/branch-grade/held.md) at `5c27a01` recovered that reply on both arms and completed inspection and grading. The held mode still excludes later inspector and grader interruptions. General guest freeze, independent host reproduction and adversarial guest protection remain open.

## Recording audit

[The offline audit](../../scripts/audit_recordings.py) checks the sixteen challenge-backed recordings from publication recovery through the lost inspector stop and removal replies. The earlier `run.json` lacks public challenges and stays outside this count. Each replay checks the pinned recording, worker and scanner hashes, the challenge responses, the journal order and the Rust grading decisions. The audit rejects repeated run tokens, markers, reviewer inputs and cross-fork nonce reuse. The protocol deliberately repeats a question across machines within a fork.

Restart numbers identify the first event in each new writer generation. One recording reconstructs publication, three restart only grading, eleven restart only the forks and one restarts both. The fork-only recordings cover one capture, four inspection and six retirement scenarios. In the [stop drill](../runs/branch-grade/unfinished.md#live-stop-result) generation 3 records the stopped inspector before generations 4 through 7 reconcile four deletions. These are repeated trials of one trusted fixture. The recordings cannot establish independent host identity, real-time inventory or behavior on new workloads.

### Recovery review after `c047345`

- A guest sampling failure during resume could trigger cleanup of retained resources. [The driver](../../adapters/virtax/src/bin/live/platform.rs) now checks the retained inspector before admitting the lab to cleanup. Failed admission can leave resources running. Preserve the job and reconcile ownership before manual intervention.
- [The operator](../../infra/branch_capture.py) checks the open lock and report descriptors. It refuses to recreate a deleted report or append to a changed report after inventory checks.
- [Python replay](../../infra/test_branch_grade.py) previously ignored artifact pins if challenges were omitted. Supplying either now requires both. The CLI limits replay input to 2 MiB.

These changes have regression coverage using recorded and simulated inputs. A new live guest failure drill remains outstanding.

## Retrying refused inspection admission

The [operator check](../runs/branch-grade/inspection.md#check-before-retrying) reads the pending writer generation from the same SQLite snapshot as the events. The completed journal must advance exactly one generation from that observation. This catches a stale but internally consistent journal before grading. Tests cover the 56- and 69-event boundaries on both forks, including a refused writer that emits no events. They use the native SQLite journal and a simulated provider. The live run at `6f661d7` injected a refusal after a successful guest check on each fork. Both resumed at event 70 under generation 3. See the separate unfinished-scan result below.

### Recovery boundaries after the handoff

At `381923f` the integrated recordings supersede the older plan review's gap between sibling edits and grading for the pinned fixture. They still lack a generation-bound guest barrier, calibrated containment with sibling progress, a protected failure in the same governed run and independent clean-host reproduction. Keep R4, G3-04, H63, V02 and V04 unaccepted. The ticket totals above are historical.

The [refusal drill](../runs/branch-grade/inspection.md#refuse-admission-once-per-fork) exercises a writer that takes the fence without publishing an event. A confirmed refusal is private evidence. Public replay checks the resulting history.

| Last durable evidence | Decision and missing evidence |
| --- | --- |
| Capture dispatch without receipt | Do not redispatch on absence. Bind future captures to a unique operation, source and prepared lease. Reconcile one matching Point and frozen boot before releasing the barrier. |
| Capture receipt without verified readiness | Retain the source and earlier Points. A completed command can precede readiness and disk checks. The cleanup planner now refuses an unmatched Point and frozen boot. |
| Inspector running at 68 | Installation, scanning and result collection can all leave this prefix. No listing proves the scanner stopped. Keep automatic resume disabled. |
| SQLite file check at 69, missing or torn JSONL projection | Ordinary resume refuses. [Explicit repair](../runs/branch-grade/inspection.md#repair-a-committed-first-scan) requires generation 1 and an exact byte prefix. Quarantine any conflict. |
| Matching event 69 and retained state | Recheck identity, device geometry and source lineage. Resume only the second scan. Require independent agreement before grading. |

At `36aff9a`, [explicit retirement](../runs/branch-grade/unfinished.md) succeeded on both forks. The operator required a new writer, confirmed removal of the old inspector and its disks, rechecked the original graph and required two fresh inspections. The 352-event history includes the abandoned attempts.

At `a1eed49`, the [second interruption](../runs/branch-grade/unfinished.md#two-crashes-per-fork) followed the machine removal receipt on each fork. Recovery required matching private dispatches, receipts and inventory. The third writer began disk cleanup at event 74. The offline audit now reports both writer transitions per fork. This path requires the original removal receipt and no disk operation.

At `2ec104d`, [two interrupted writes](../runs/branch-grade/inspection.md#live-projection-result) recovered the first scan from the committed native event. The second writer continued at event 70. This covers controller death during one observation. Power loss, missing SQLite rows and lost provider receipts require separate evidence.

At `38f66ba`, [four repair-process kills](../runs/branch-grade/inspection.md#live-repair-retries) left exact prefixes of the committed histories. Repair now checks inventory twice before and twice after the append and sync. When the CLI exposes machine phases they must be consistently running. The native adapter verifies and syncs event 69 before acquiring the next generation. A local process test covers death immediately after sync. The live trial covered partial writes and death immediately before sync.

At `1148aec`, [read-only cleanup checks](../runs/branch-grade/removal.md#live-cleanup-checks) preserved the 15- and 18-event prefixes. The private dispatch history showed exactly one dispatch for the right grader removal. The remaining grader and both disks had to match the saved inventory. Tests cover conflicting inventory, missing dispatch records and unexpected writer changes. Live testing used a stable lab and a deliberately dropped reply.

At `393b863`, [the combined live drill](../runs/branch-grade/removal.md#combined-live-result) killed both repairs after sync. The retries appended zero bytes. An extra disk blocked both checks and cleanup at grading events 15 and 18. The outbox still showed one dispatch for the lost removal reply. This tests an unexpected disk. Machine reappearance and phase changes still rely on simulated observations.

At `e28d6a6`, [both inspector deletions](../runs/branch-grade/unfinished.md#live-inspector-removal-result) lost their replies. The driver recovered operation 72 only after two full inventory checks. Each private outbox showed one dispatch under generation 2 and one completion under generation 3. The two replacement inspectors agreed on each fork. This path requires all three inspector disks to survive.

At `f47aa5e`, [the right disk drill](../runs/branch-grade/unfinished.md#live-right-disk-result) interrupted each fork after the VM removal receipt. The original dispatch for operation 74 was completed by the next writer after two matching SDK inventories. The [consecutive removal drill](../runs/branch-grade/unfinished.md#live-consecutive-removal-result) at `8de199c` subsequently covered the VM, right copy, left copy and boot disk on each fork. A separate [five-reply drill](../runs/branch-grade/unfinished.md#live-stop-result) at `1afa402` also dropped the initial stop response on both forks.

## Engineering evidence by revision

**Independent inspections at `6e25b80`.** Both forks [resumed after event 69](../runs/branch-grade/inspection.md). Each second writer imported only the second inspector. Both pairs of scans agreed, and the test edit was rejected before trial. That revision covered only a completed first scan.

**Captured siblings at `9f0ee2a`.** In the [dual interruption run](../runs/branch-grade/capture.md), each fork stopped after the third Point became ready. The next process verified the five retained machines, their disks and the three Points before continuing at the first inspector import. Both original histories remained intact. Interruptions during checkpoint creation and partial inspection remain open.

**Two crashes and one dropped reply at `9f83299`.** The [recovery recording](../runs/branch-grade/removal.md) shows three writers. Event 19 completes the outstanding removal from event 18 after two absence checks. Repeating the fault was refused. The original grades and offline replay matched. This covers the first grader removal only, with both disks intact and the left grader still running.

**Retained grading VMs at `59bc533`.** The [integrated SIGKILL drill](../runs/branch-grade/active.md) interrupted the grading driver after event 15. Generation 2 recorded only cleanup and final inventory. Offline reconstruction matched the recovered bundle. This result covers the settled two-trial boundary. It does not cover an interruption during a trial, a lost provider reply or a second crash during cleanup.

**Reviewer challenges and publication recovery at `5648b67`.** The [second integrated run](../runs/branch-grade/review.md) verified 16 replies against externally supplied inputs. After an injected process exit before bundle publication, two offline reconstructions produced identical bytes. This requires three closed journals and the original challenges. It gives no authority to retry an uncertain VM operation.

**Integrated fixture at `35e9737`.** Two independent live forks and an isolated grading job produced 306 events. Offline replay validates both histories against the handoff and checks 18 answers. The original passed one case, the repair passed nine and the test edit was denied a trial. The experiment uses one fixed task and seed. Earlier findings below describe their named revisions.

**G5 removal transport loss at 2be71a6.** [Two dropped replies](../runs/grading/#lost-vm-removal-replies-and-torn-journals) left outstanding VM removals. Recovery used observed absence to complete each original dispatch. All eight damaged journal copies were rejected. Neither job produced a verdict. This narrows the recovery gap for one operation on the exclusive lab. Other ambiguous outcomes and damaged original journals still require separate reconciliation.

**G5 interrupted stops at 6a3c8ec.** [Four double interruptions](../runs/grading/#interrupted-vm-stops) recovered two missing stop receipts without repeating the stop or issuing a verdict. Both VM positions were exercised. Local tests cover delayed removals and reject persistent or reappearing targets. A running VM with a pending stop, a permanently present removal target, torn journals and a fourth writer remain outside the supported recovery paths.

**G5 interrupted disposal at f8ce943.** [Six double interruptions](../runs/grading/#interrupted-cleanup-after-a-grading-crash) recovered three missing receipts after confirmed removals. No job repeated a removal dispatch or produced a verdict. The verifier checks three writers, the exact remaining inventory and final cleanup. The later stop drills cover interruptions around the two VM stop receipts.

**G5 active template recovery at f59f5c9.** [Four live SIGKILL drills](../runs/grading/#hard-crashes-with-two-active-grading-vms) left both guests active at the final answer of either pair. Each recovery verified the retained resources, recorded an abort and completed cleanup without replay or a verdict. The first pair stayed retired in both second-pair drills. The later disposal campaign extends this coverage to selected removal boundaries.

**G5 pair retirement at 1e6c3ca.** [Three timed comparisons and one cancellation](../runs/grading/#two-vm-template-grading) kept grading within two VMs and three disks. Time savings versus fresh imports ranged from 28.0% to 34.8%. Live cancellation ended with an empty inventory and no verdict. A local SIGKILL test covers controller recovery after all journals close. Fresh grading remains the default.

**G5 template comparison at df91c0f.** [Three paired jobs](../runs/grading/#grading-from-a-clean-template) saved 30.6–32.2% of measured grading time across two pairs. All answers matched and 12 marker checks passed. Peak allocation doubled to four VMs plus a fifth disk for the template. Keep fresh grading as the default while testing earlier cleanup. Template trials require uninterrupted journals.

**G5 seeded trials at ccde97a.** [Three fresh jobs](../runs/grading/#seeded-workloads-and-timing) exercised two pinned solutions on 27 case executions each. The repair passed all 27. The original failed 24. Test edits were rejected before execution. The first grader disk took a median 6.981 seconds to prepare. This experiment used fixed ordering on one host. Seeded grading currently requires uninterrupted journals. The recovery results below apply to the fixed profile.

**G5 active recovery at 9e0de2e.** [Three live SIGKILL trials](../runs/grading/#interrupted-grading-with-live-vms) recovered ownership and completed cleanup after events 14, 15 and 19. Missing trial evidence withheld both rewards. The other two trials matched uninterrupted scores. This covers settled grading boundaries. Unknown provider outcomes, repeated interruptions during disposal and external reward delivery remain open.

**G5 verdict recovery at 84f60b5.** [A live double interruption](../runs/grading/#recovering-a-verdict-after-interruption) left one verified local verdict after two retries. Recovery uses the original closed grading journal and both inspection controls. The boundary is after teardown. Recovery during active grading, incomplete cleanup and downstream reward deduplication remain open.

**G5 fixed controls at 1eee3c8.** [Two live runs separated by a host restart](../runs/grading/) scored the original 0 and the repair 1. The edited test was rejected before execution and received no reward. Both admitted candidates ran in fresh networkless VMs as UID 65534. These results cover reviewed fixtures on one host. Broader case selection, arbitrary candidate isolation, interruption handling and independent reproduction remain open.

**G4 and G5 policy handoff at 5641a5f.** [Two live scans per checkpoint](../runs/inspection/#protected-task-trees-and-grading-policy) matched the protected task trees. The harness verified Point and copy provenance and passed the original and repair to the offline grading policy. Both cases remained inconclusive without a trial. This covers the fixed task-v1 fixture and its supported ext4 layouts. General scans, transfer into a fresh grader VM, live tamper controls and functional scoring remain open.

**G4 selected files at 825ed27.** [Two live Inspectors](../runs/inspection/#selected-files-on-fresh-copies) independently recovered the expected marker, solution and unchanged assertion from fresh copies of two quiesced Points. The verifier requires clean ext4 copies after a writable-root trial failed during filesystem loading. This establishes repeatable selected reads on trusted fixtures. Full source integrity, metadata coverage, arbitrary captures, verified transfer and live grading remain open.

**G4 attachment trial at 1cc96c1.** The [live Inspector](../runs/inspection/) matched two named copies to guest block devices. Both showed ext4 signatures with zero observed mounts and completed writes. The launch, observations and teardown passed private journal checks. G4 remains open for early boot behavior beyond the sampled namespace, filesystem contents, source integrity and bounded extraction. Live grading remains open.

**Local inspection and grading.** The [batch 317 controls](../runs/grading/) distinguish a changed expected answer from a genuine repair. Strict replay checks the complete fixture trees, full image hashes, SQLite records and grade inputs together. G4 and G5 still require verified candidate transfer and a clean isolated grader. The local tests do not establish those properties.

**Operator integration at fcea14a.** The [fresh-question proof and reset](../runs/operator/) ran through the private HTTP API on Virtax 0.1.21. Both transcripts passed their expected verifier checks after the manager reopened. This addresses the old console limitation for explicitly configured proof jobs. The BusyBox experiment remains a separate control. External reproduction, recovery of an interrupted operator proof, independent inspection and external grading remain open. The acceptance table below records the earlier baseline.

**R4 follow-up at 77a1f54.** [Two live double interruptions](../runs/recovery/#recovery-between-writes-and-during-disposal) passed at events 15 and 20. The new recovery process verified the same child before recording a missing running observation or continued the original disposal after the child was removed. All nine recordings are available offline. G2 remains open for unacknowledged removal during recovery, partial journal writes and arbitrary interruptions.

**R4 follow-up at f80d600.** [Two repeated recoveries](../runs/recovery/#recovery-after-an-incomplete-listing-or-a-second-crash) passed on the dedicated lab. One trial omitted the accepted child from the first recovery listing. The other killed the recovering process after the receipt and running observation were durable. Both finished with one restore dispatch and an empty lab. G2 remains open for interrupted cleanup, gaps between receipt writes and other uncertain outcomes. Never infer that a request failed from the absence of a child.

**R4 follow-up at eac3944.** [SQLite rollback and transport disconnect](../runs/recovery/#sqlite-rollback-and-transport-disconnect) passed in the dedicated lab. The journal retained the pending restore after SQLITE_FULL. A separate trial dropped the reply on a dedicated TCP socket. Both recoveries matched the child independently observed by the CLI and recorded a single dispatch. All five unsealed trials now have offline replays. G2 remains open for other mutation boundaries, particularly interruption during reconciliation and uncertain requests with no visible child.

**R4 recovery export.** The [offline reviewer kit](../runs/recovery/#verify-nine-recoveries-offline) replays the three 418fd39 trials from their redacted private journals. Reviewers can check lineage, generation boundaries, single dispatch, inventory agreement and cleanup without lab access. This covers consistency for those three histories. It does not authenticate provider provenance or prove the cause of an interruption. Transport uncertainty and live SQLite failure remain open under G2.

**R4 follow-up at 418fd39.** [Three live trials](../runs/recovery/#controller-timeout-and-receipt-log-exhaustion) covered a withheld successful SDK reply, ENOSPC while projecting a committed running observation, and SIGKILL before the receipt. All three kept one restore dispatch. G2 remains open for transport-level uncertainty, live SQLite failure, arbitrary interruption and independently verifiable recovered export.

**R4 follow-up at 3af3b81.** [Accepted restore before receipt and checkpoint](../runs/recovery/#accepted-restore-before-receipt-and-checkpoint) passed on the dedicated lab. The child answered a CLI command and recovery identified it with one restore dispatch. This covers the exact 14-event boundary after SDK success. G2 remains open for other interruption points, unknown outcomes, live storage failure and recovered export.

**R4 follow-up at 7e80ce7.** [Two live rejections](../runs/recovery/#one-rejected-restore-before-setup-completion) cover one typed name limit failure before the aggregate setup checkpoint. Both individual outcomes were already durable. The local SQLite page-limit test also covers completion failure after dispatch. G2 remains open for unknown provider outcomes, interruption between remote effects and receipts, live storage failure and recovered export.

**R4 follow-up at fbecdbf.** [Two protected pair trials](../runs/recovery/#parallel-restores-with-protected-resources) recovered a missing A or B receipt after concurrent restores. A separately created VM remained responsive through experiment cleanup and its retained Point launched a child with the same volatile marker. This covers partial receipt loss at a sealed boundary. At that revision provider-side sibling failure, arbitrary interruption and storage failure remained open under G2.

**R4 follow-up at 653edb6.** [Twelve live interruptions](../runs/recovery/#missing-deletion-receipts-on-virtax-0121) include three lost removal receipts. The driver reconciled each original operation from the exact surviving inventory. At that revision R4 still needed partial sibling failure, arbitrary pre-checkpoint interruption, retained Point and live VM controls. G2 remains open.

**R4 follow-up at 8a482ee.** [Nine live crash trials](../runs/recovery/#seven-fork-interruptions-and-two-parent-controls) cover lost restore and boot receipts, confirmed child and disk removals, three storage readiness boundaries and two running machines. Foreign disks caused refusal in two trials. At that revision G2 remained open for unacknowledged deletion, arbitrary interruption, partial siblings and the full VM and retained-Point controls.

**P06 internal reproduction at 615024c.** The [clean-client review](../runs/proof/#clean-client-review-on-virtax-0121) ran both controls on a reviewer-selected batch with an independent in-memory oracle, private observation checks and separate CLI inventories. The review used the same dedicated lab and an internal review agent. Keep external sign-off open. G2 still requires recovery across additional mutation boundaries.

**Native journal follow-up.** The [driver](../../adapters/virtax/src/bin/live/native.rs) now journals individual Virtax resource mutations. The [offline verifier](../../scripts/check_native_ledger.py) checks closed lifecycles on new operator jobs. Unknown outcomes outside the documented drill boundaries still require manual reconciliation. The journal cannot atomically commit a remote mutation or prove guest execution.

**Follow-up at 7b17440.** The [dedicated Rust proof](../runs/proof/) now answers fresh questions on two live batches and detects an intentional reset on a third run. This addresses the protocol defect identified below. The older console remains on its original fixture. At that revision P06 still needed independent clean-client reproduction. G2 and the release hold remain open. The findings below describe the audited baseline.

### Historical audit at bb67517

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

The [current ticket review](ticket-review.md) supersedes the original baseline matrix. The live worker now answers fresh questions and the isolated Inspector reads disposable copies. Both remain separate from the end-to-end release demonstration. See the [integration order](plan-review.md#recommended-integration-order) for the tests and evidence required next.

## Historical verification record

Tested implementation [1d2b049](https://github.com/connex123/Tomograph/commit/1d2b0497e3c7b7ac7d5bfca7b30877d585831191). The [redacted live output](../runs/audit/results.json) contains the two operator suites and five recovery records. The older reports in other directories describe their original revisions.

- Local checks passed across both workspaces with 98 Rust tests, 42 Python script tests, two host tests, formatting, Clippy with warnings denied, offline CLI and controller checks, protobuf decoding and the static musl build. See the [CI commands](../../.github/workflows/ci.yml). The CLI smoke script received a shell syntax check only.
- Chromium at 390 and 1440 pixels exercised authentication, launch and result downloads with a fixture driver for continuity and all three policy grades. Browser automation ran separately from the live API.
- On the isolated nested host the driver was rebuilt from the locked revision. Deployed console and harness files matched local SHA-256 checks. The [operator harness](../../infra/test_operator_live.py) ran at the default cap and again with TOMO_MAX_PARALLEL=1. Both suites completed batch 17 continuity and batch 10000 policy grades of 4/4, 1/4 and 3/4. Unauthorized calls returned 401. Overlapping and replayed submissions returned 409. A fresh manager refused replay. A configured cap is an upper bound. Aggregate output does not record actual concurrency.
- The [fork harness](../../infra/test_fork_crash.py) interrupted after copy, running and removal. Each recorded one setup and one cleanup dispatch, matched removals and refused replay and altered logs. The [parent harness](../../infra/test_live_crash.py) exercised foreign disk refusal and lost receipt recovery in separate runs. Both reconciled one launch and refused replay.
- Independent CLI listings were empty before and after the suite for machines, disks, Points and networks. This observation covers these thirteen runs on one lab only. Aggregate summaries cannot authenticate their producer or substitute for raw event bundles.
