# Tomograph · Implementation plan

**First proof.** Let a reviewer choose the size of an unfinished batch. Fork the running machine, change one child, then ask a late restore what it remembers. A cold boot must read the same persistent batch while missing the volatile work. Interrupt a later fork and account for every resource after restart.

[connex123/Tomograph](https://github.com/connex123/Tomograph) was empty at planning time. This package is a proposed first branch. It contains a task planner and engineering specifications. The runtime, SDK qualification and benchmarks remain to be built. No performance result is assumed.

## Open first

| Work package | Read for |
|---|---|
| [35-ticket queue](docs/implementation/backlog.csv) | Owners, prerequisites, runner and required output |
| [Platform and live proof](docs/implementation/platform.md) | P01–P06, the five-machine matrix and independent negative control |
| [Durable control](docs/implementation/recovery.md) | R1–R4, database invariants and injected failure matrix |
| [Guest, inspection and grading](docs/implementation/trust.md) | G3–G5, transfer protocol and exact verdict table |
| [Host and scheduler](docs/implementation/performance.md) | H61–H73, accounting, containment and load experiments |
| [Master design and sources](docs/master-plan.md) | Architecture, eight experiments, competition requirements and prior research |

The CSV governs prerequisites. The work packages govern technical acceptance. This file governs integration. The master design supplies context and the initial targets. Local implementation or simulation may precede live integration. A gate closes only with the required live evidence. All runtime commands in the design are proposed interfaces.

## Decide what to build next

From the repository root run the following with Python 3.9 or newer. The first command shows the actual starting point. The second previews the queue after accepting both foundation tickets.

```sh
python3 docs/implementation/next_tasks.py
python3 docs/implementation/next_tasks.py F01 F02
```

Pass the entire set of accepted ticket IDs. The tool validates the graph and prerequisites without writing state or scheduling jobs. Eligible means dependency-ready. Runner capacity, review and platform qualification still apply.

## First two pull requests

**F01 · Build foundation.** Create a minimal Rust workspace with crates/domain and crates/cli. Pin a stable toolchain, commit Cargo.lock, set a declared minimum compiler version, add a version-only tomo command, exclude secrets and local evidence, and record third-party and prior-work provenance. On ordinary Linux CI run formatting, locked build, Clippy with warnings denied, tests, and the planning graph check. Prove a fresh checkout builds. Leave live credentials off untrusted PR runners. Add each subsequent crate only with its first working test.

**F02 · Shared contract.** Define v1 typed IDs, operation states, capability results and an event envelope in crates/domain. Store versioned wire definitions in proto/v1 and golden JSON examples in fixtures/contracts/v1. Use a local Unix socket with peer authorization for control, and the release-matched Virtax guest protocol for native calls. Document conversion between them. Include run, sequence, request, operation, actor, event kind, subject, generation, host boot ID, clock, elapsed time, source, evidence reference and schema version. Validate one positive and one failing fixture per event family. Reject unknown major versions, missing provenance, stale replies and duplicate terminal events. Separate accepted requests from observed completion. The controller and verifier owners must independently decode the fixture before merge.

## Parallel execution rules

Each ticket has one writer and a reviewer from a different lane. Branch as work/<ticket>-<topic> from the latest accepted integration revision in an isolated worktree. The integrator owns workspace membership, lockfile, shared schemas, migrations review and CI. Integrate a new crate registration before dependent work. Keep PRs small enough to revert independently. Include the failing fixture, passing test, evidence location, new capability assumptions and rollback behavior. Rebase and rerun affected integration tests after changes to shared contracts.

| Lane | Exclusive code paths | Independent review |
|---|---|---|
| Platform and fixture | crates/virtax, fixtures/worker, tests/native | Evidence reviews cold control and independent cleanup |
| Controller | crates/controller, crates/journal, migrations | Platform checks uncertain outcomes and resource identity |
| Guest | crates/execd, images/rollout | Controller checks stale requests and quiescence |
| Inspection | crates/inspector, images/inspector, fixtures/disks | Grading checks coverage and byte provenance |
| Grading | crates/grader, images/grader, fixtures/tasks | Evidence checks oracle independence |
| Host and scheduler | crates/collector, bpf, crates/scheduler | Controller checks target identity and reversibility |
| Evidence and research | crates/verify, benchmarks, python, tests/replay | Reviewer reruns from raw evidence and unseen inputs |

With four workers, keep one integration owner and three parallel builders. After F02, start P01, P02 and P03 together while integration works on R1. If no cluster is available, move P01's live checks to the qualified runner and pick up G3-01, G4-02 or H71 locally. Next prioritize P04–P06 and R2–R4 while free slots take independent fixtures. After R4, run the guest, inspection and host lanes concurrently against separate test deployments or serialize mutations on a shared host. Reserve exclusive host access for scored benchmark pairs. Keep an independent reviewer for P06 and V04.

**Live boundaries.** P01 is read-only. P04–P06 use the isolated probe ledger. R4 qualifies the production journal. All later mutations go through that controller. G3-01 through G3-03 finish locally with a socket harness. G3-04 must rerun the entire guest suite live. G4-02 uses synthetic images only until G4-01 qualifies safe attachment. H61 observes. H63 is the first enforcement ticket. No workflow may mark a missing KVM device as a passing live test.

## Integration and evidence tickets

**V01 · Verify independently.** Build a standalone read-only bundle parser using shared wire types and independent state checks. Validate schema, checksums, source, ordering, child disk ownership, generation, declared coverage, separate policy and functional decisions, before/after inventory and missing data. Mutate one artifact at a time, recompute the checksums, and require semantic inconsistencies to fail. Mark simulated evidence permanently. Explicitly distinguish recorded comparisons from fresh live verification of the volatile witness.

**V02 · Governed proof.** Repeat P05 through the controller with the exact P03 oracle. Keep the volatile worker independent of the candidate evaluator. For grading, batch entries have stable IDs and an identical retry repeats an ID. The known bug counts it twice. Compute the oracle from unique IDs and include a no-retry control. The branch marker lives in a declared fixture-only location outside protected test roots. Evaluate the unchanged bug, visible-test edit and allowed repair separately. Trigger a bounded budget breach in a different disposable branch. Interrupt one independent create between external success and journal acknowledgment, restart, reconcile and verify the sentinel. Emit one run bundle and one command to verify it. Preserve each failed attempt.

**V03 · Evaluate the release candidate.** Freeze a source revision and manifest after pilots. Rerun E1–E8 from the master design. E1 compares replay cost, native fork and governed fork across prefix length and fan-out. Plot the measured crossover or state that none was observed. E2 repeats the cold, live and reset controls. E3–E7 use the respective owner protocols. E8 reruns R4. Include failed trials, raw samples, environment, uncertainty and report generator. A skipped capability gets a visible unsupported status with no headline. Release scope changes require a revised manifest and repeat of affected comparisons.

**L01/L02 · Research expansion.** Keep this track independently releasable. L01 runs the client against synthetic monotonic, recovering, multiple-drop and history-only trajectories. Compare exhaustive and adaptive search by selected turn, regret and sample cost. L02 pairs real forks from one Point with independently assigned histories. Predeclare the outcome, matched analysis and holdout confirmation. Distinguish mock-agent controls from learned-agent findings. No research claim enters V05 without its own completed evidence.

**V04 · Reproduction.** A reviewer starts from a clean compatible host and the tagged candidate. Time setup separately, then block outside egress while retaining local control access. Run the documented demo with an unseen batch size, verify the bundle, regenerate tables and audit the inventory. Repeat an interrupted run. Record package digests, exact commands, environment differences and any manual interventions. Fix undocumented dependencies and rerun.

**V05 · Release review.** Prepare public README, license decision, attribution, dated work log, known limits, cleanup guide, redacted evidence, three-minute-or-shorter recording and a live fallback demonstration. Review the actual competition rules again. Verify every headline against an artifact and every link against the release revision. Keep public push, submission, spending and external messages separate from preparation.

## Engineering decisions that protect the product

Support one worker and a single controller writer first. Preserve portability through the narrow provider seam and versioned evidence format. Defer distributed takeover, multi-tenant billing and additional providers until one independent team can reproduce a useful experiment. For commercial evaluation, measure cost per correct branch including idle storage, recovery, collection and grading. Validate license obligations, tenant boundaries, data retention, upgrade recovery and audit access before promising a hosted service.

A release is blocked by cross-branch contamination, invented evidence, incorrect grades, lost acknowledged work, unrelated deletion or unsafe untrusted data handling. A missed speed target withdraws the corresponding claim. A judge should be able to disprove a claim by running the supplied control.
