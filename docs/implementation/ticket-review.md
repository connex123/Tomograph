# Engineering ticket review

Baseline `379beae` · [35-ticket queue](backlog.csv) · [Acceptance rules](roadmap.md) · [Experiment definitions](../master-plan.md)

**Release remains blocked.** This review compares the code and recorded evidence with each ticket's own deliverable. It does not certify dependencies, authenticate private provider receipts or substitute for an independent rerun. A later ticket may have useful evidence even when a prerequisite is open.

- **Local** means the scoped local deliverable has code and targeted checks.
- **Live** means the requested behavior was recorded on the dedicated lab within the limits shown.
- **Partial** means some implementation or evidence exists but at least one material acceptance check is missing.
- **Open** means no qualifying implementation or result was located for the main deliverable.

## Foundation and [platform](platform.md)

| Ticket | Status | Evidence | Remaining work or scope limit |
|---|---|---|---|
| F01 | Local | [Workspace](../../Cargo.toml), [CLI](../../crates/cli/src/main.rs), [CI](../../.github/workflows/ci.yml), [provenance](../../README.md#provenance) | Separate adapter toolchain. Keep both locked builds in CI. |
| F02 | Partial | [Event schema](../../proto/v1/), [wire checks](../../scripts/check_wire.py), [fixtures](../../fixtures/contracts/v1/) | Add positive and negative cases for every event family, authorized local RPC and full outbox provenance. |
| P01 | Partial | [SDK pin](../../adapters/virtax/Cargo.toml), [inventory](../../adapters/virtax/), [upgrade checks](../runs/virtax-021/) | Publish the release capability matrix with cluster identity, permissions, visibility and label readbacks. |
| P02 | Local | [Worker and transient client](../../fixtures/worker/), [process restart](../../fixtures/worker/tests/process.rs) | Cold process restart covers the fixture. VM continuity is measured separately. |
| P03 | Local | [Verifier](../../crates/verify/src/lib.rs), [corruption tests](../../crates/verify/tests/continuity.rs) | Secret-dependent recomputation requires a new challenge during a live run. |
| P04 | Partial | [KVM probe](../../infra/host-check.py), [binary echo and cleanup](../../infra/), [storage pilot](../runs/virtax-021/) | Consolidate host capabilities, ownership and free capacity with a release-matched bounded probe. |
| P05 | Live | [Five-machine proof](../runs/proof/) at batches 137 and 4,093, [0.1.21 regression](../runs/virtax-021/proof.json) | The first two positive recordings used 0.1.20. Preserve runtime labels when comparing results. |
| P06 | Live | [Fresh-client positive and reset](../runs/proof/#clean-client-review-on-virtax-0121), [independent decoder](../../scripts/review_proof.py) | A separate internal reviewer selected 6,841. This used the same host and operator. V04 remains open. |

## [Recovery](recovery.md)

| Ticket | Status | Evidence | Remaining work or scope limit |
|---|---|---|---|
| R1 | Partial | [SQLite schema](../../crates/journal/src/schema.sql), [writer, replay and disk-full tests](../../crates/journal/src/tests.rs) | Command durability has coverage. Complete the persistent resource, lease, dependency and immutable lineage records. |
| R2 | Local | [Fake provider cases](../../crates/journal/src/tests/recovery_cases.rs), [reconciliation](../../crates/journal/src/recovery.rs) | Scope is managed creation effects with delayed, duplicated and conflicting observations. |
| R3 | Partial | [Dry-run audit](../../crates/audit/), [inventory checks](../../crates/audit/tests/audit.rs) | Bind fresh enumeration to authoritative ownership and holds. Require generation and consumer checks before any apply. |
| R4 | Partial | [Protected restores and crash replays](../runs/recovery/), [active grading recovery](../runs/grading/) | Repeat the complete fault matrix with sentinel and retained Point checks, convergence times and explicit resolution of uncertain operations. |

## [Guest, inspection and grading](trust.md)

| Ticket | Status | Evidence | Remaining work or scope limit |
|---|---|---|---|
| G3-01 | Partial | [Local Unix harness](../../crates/guest/) | Replace the private test codec on the native path with release-matched Configure, Hook and Inside.Call. |
| G3-02 | Partial | [Lifecycle tests](../../crates/guest/tests/lifecycle.rs) | Persist the controller lease across restart, route by VM identity and reject inherited requests even when a hook is missed. |
| G3-03 | Partial | [Execution supervisor](../../crates/guest/src/execution.rs) | Test delegated cgroups, caller disconnect and quarantine on uncertain descendant cleanup. Current jobs are trusted. |
| G3-04 | Open | [Checkpoint contract](trust.md), [current capture path](../../adapters/virtax/src/bin/live/file_probe.rs) | Bind a prepared barrier to a Point, invalidate stale barriers and demonstrate parent release and fresh child and wake sessions. |
| G4-01 | Partial | [Named copies and guest devices](../runs/inspection/attachment-021.json), [observations](../runs/inspection/) | Two samples cannot rule out transient early mounts or writes. Restrict the path to harmless fixtures. |
| G4-02 | Partial | [Bounded scanner](../../crates/inspector/), [image tests](../../crates/inspector/tests/images.rs) | Cover hard-link groups and explicit disk versus memory exclusions in the independent manifest suite. |
| G4-03 | Partial | [Two scans per Point](../runs/inspection/task-021.json), [handoff](../../infra/test_attachment_live.py) | Complete E3 with matched archive and full-scan controls, declared mutation classes and frozen-source integrity checks. |
| G5-01 | Local | [Policy and oracle](../../crates/grader/), [negative and seeded vectors](../../crates/grader/src/tests.rs) | Applies to the declared batch fixture and its covered roots. |
| G5-02 | Live | [Clean VM trials](../runs/grading/#isolated-grading-on-virtax-0121), [guest launcher](../../adapters/virtax/src/bin/live/grade_guest.py) | Two pinned sources only. General candidate execution is outside this proof. |
| G5-03 | Partial | [Seeded comparison](../runs/grading/#seeded-workloads-and-timing), [interruption tests](../../scripts/test_grade_template_crash.py) | Reproduce the entire E4 verdict table live, including malformed answers and digest mismatch, and regrade the same bytes at a different batch size. |

## [Host and scheduler](performance.md)

| Ticket | Status | Evidence | Remaining work or scope limit |
|---|---|---|---|
| H61 | Partial | [Host snapshot](../../crates/collector/), [guest meter](../../adapters/virtax/src/bin/live/meter.rs) | [Two trials](../runs/siblings/) identified sibling activity. Shared cgroup and task drift block exclusive attribution. |
| H62 | Partial | [Collector](../../crates/collector/src/lib.rs), [shadow tests](../../crates/collector/tests/shadow.rs) | Bind samples to live VMM lifetimes and verify replacement, loss, reset and timer behavior on the host. |
| H63 | Partial | [Shadow policy](../../crates/collector/src/shadow.rs) | Demonstrate durable pause, capture and fallback stop with a progressing sibling. Measure E5 latency, misses and CPU overhead. |
| H71 | Local | [Scheduler](../../crates/scheduler/), [trace tests](../../crates/scheduler/tests/replay.rs) | Simulated arrivals, reservations and fairness only. |
| H72 | Partial | [Idle eviction model](../../crates/scheduler/src/lib.rs) | Add measured reclaim, pressure hysteresis, cooldown, verified wake and E7 comparisons at matched RAM and storage limits. |
| H73 | Open | [Related admission pilot](../runs/admission/) | Driver affinity does not qualify worker isolation. Test reversible placement and E6 tail latency with grading throughput and failure controls. |

## [Evidence, research and release](roadmap.md)

| Ticket | Status | Evidence | Remaining work or scope limit |
|---|---|---|---|
| V01 | Partial | [Synthetic bundle](../../crates/verify/src/bundle.rs), [recovery verifier](../../scripts/check_recovery.py), [local replay](../../crates/controller/src/evidence.rs) | Extend semantic mutation tests to a single live bundle spanning ownership, lineage, coverage and grades. |
| V02 | Partial | [Live operator proof](../runs/operator/), [grading](../runs/grading/), [recovery](../runs/recovery/) | Connect these paths with a real budget breach and sentinel in one governed run. Measure replay versus native and governed forks for E1 and E2. |
| V03 | Partial | [Runtime pilot](../runs/virtax-021/), [admission pilot](../runs/admission/) | Freeze one candidate and analysis manifest, rerun E1–E8, retain failed trials and publish samples, uncertainty and regeneration commands. |
| L01 | Open | [Research design](../master-plan.md) | Implement synthetic trajectory controls and compare adaptive and exhaustive search by regret and sample cost. |
| L02 | Open | [Paired intervention requirement](roadmap.md) | Predeclare the outcome and holdout, assign histories to matched live forks and confirm the result. |
| V04 | Open | [Same-host review](../runs/proof/#clean-client-review-on-virtax-0121) | Reproduce on a second clean host with outside egress blocked, an unseen batch, interrupted run, regenerated tables and inventory audit. |
| V05 | Partial | [Public guide](../../README.md), [offline walkthrough](../demo/), [cleanup instructions](../../infra/) | Obtain the license decision, review dependencies and current rules, document dated work, tag a reviewed build and record the short demonstration. |

**Dependency decision.** Close the shared event contract and consolidate host qualification before accepting downstream live work. The largest missing link in the demonstration is a single governed path from a guest action through a bound checkpoint to inspected bytes and an independent verdict. Keep the research track optional. No performance or general isolation claim follows from this table.
