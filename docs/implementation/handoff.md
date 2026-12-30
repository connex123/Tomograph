# Tomograph engineering handoff

**Verified code baseline** [1635700](https://github.com/connex123/Tomograph/commit/163570035080cd54a728960eac2b7892f723d53b) on [connex123/Tomograph](https://github.com/connex123/Tomograph). [Main CI](https://github.com/connex123/Tomograph/actions/runs/52395824718) passed for this adapter revision. Check for newer commits before using this snapshot. The previous cloud executor returned HTTP 502 before shell startup. Treat GitHub as the source for committed code. Local-only changes, cached tools, lab journals and credentials are outside this handoff.

## Mission and design

Build a flight recorder for branching running Virtax machines. A reviewer should be able to choose an input, fork a worker with unfinished work in RAM, change one child, check what survived, compare costs, interrupt orchestration and verify the outcome independently. Virtax supplies the VM primitives. Tomograph owns the protocol, evidence, recovery and grading. Optimize for a convincing, falsifiable demonstration and a dependable product. Prefer measured results and reproducible failures over expanding the feature list.

Read [master plan v2](../master-plan.md), [roadmap and gates](roadmap.md), [audit](audit.md), [plan review](plan-review.md), [ticket review](ticket-review.md) and [backlog](backlog.csv). The repo contains the revised plan. The older attachment is unnecessary for setup. Use the newest recorded evidence when older reviews describe gaps that have since narrowed.

## First session in the new environment

1. Find the connected checkout, inspect applicable AGENTS.md files and confirm the origin is connex123/Tomograph. Check the workspace for edits before switching branches. Keep the old environment intact until local-only files can be reconciled.
2. Inspect the latest main and its CI. On a clean main checkout, fast-forward with `git merge --ff-only origin/main` if behind. If the checkout is dirty or divergent, preserve it and use a separate worktree from origin/main. Never reset or overwrite local changes.
3. Use x86-64 Linux, rustup, Rust 1.88.0 with Clippy and rustfmt, a C compiler, Python 3.10+ including /usr/bin/python3, venv, e2fsprogs and writable temporary storage with Unix socket support. CI uses Ubuntu 24.04. Check that mkfs.ext4 is on PATH. Install missing dependencies through the environment. Avoid hardcoded paths from the old machine.

```sh
git remote get-url origin  # Inspect locally and redact credentials before sharing output.
git status --short --branch
git fetch origin main
git log -3 --oneline origin/main
git merge-base --is-ancestor e28d6a6597ffdc2f236b58aa05b5b880dd78cdb9 origin/main
```

After syncing, run from the repository root. These checks need no AWS access.

```sh
set -eu
rustup show active-toolchain
cargo fmt --all --check
cargo build --workspace --locked
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked
cargo test --locked -p tomo-journal --features fault-drills
python3 scripts/audit_recordings.py
python3 -m unittest discover -s scripts -p 'test_grade*.py'
python3 -m unittest discover -s scripts -p 'test_check_native_ledger.py'
python3 scripts/check_offline.py
python3 scripts/check_controller.py
python3 scripts/check_proof.py
(
  cd adapters/virtax
  cargo fmt --check
  cargo test --locked
  cargo test --locked --features virtax-021
  cargo test --locked --features virtax-021,fault-drills
  cargo build --locked --features virtax-021,fault-drills --bin live
  python3 ../../scripts/check_fork_preflight.py target/debug/live
)
```

The [CI workflow](../../.github/workflows/ci.yml) defines the full matrix, including adapter Clippy, wire checks in an isolated venv and musl worker and inspector builds. Run affected suites locally and verify both GitHub jobs on the submitted SHA. Record missing prerequisites separately from test failures.

## What works and how to show it

| Area | Verified scope | Evidence |
| --- | --- | --- |
| Worker continuity | Restored siblings retain pending state. A disk-only boot preserves the marker but loses the pending sum. A late restore and reset control test independence. | [Proof](../runs/proof/) |
| Inspection and grading | Frozen sibling disks feed independent inspectors. A clean grading VM tests the trusted retry fixture. Original 1/9, repair 9/9, protected test edit rejected before execution. | [Integrated run](../runs/branch-grade/) |
| Recovery | Publication reconstruction, retained graders, lost removal reply, both captures ready and first scan complete. Each scenario has a defined boundary. | [Review](../runs/branch-grade/review.md), [active](../runs/branch-grade/active.md), [removal](../runs/branch-grade/removal.md), [capture](../runs/branch-grade/capture.md), [inspection](../runs/branch-grade/inspection.md) |
| Operator and performance | Local controller, read-only viewers, resource admission pilots and scoped timing studies. | [Demo](../demo/), [operator](../runs/operator/), [admission](../runs/admission/), [native timing](../runs/native/) |

**Fastest review.** Run `python3 scripts/audit_recordings.py --json` after building. Expect sixteen challenge-backed recordings, 5,172 events and 256 verified replies. These repeat the same nine cases. Open [inspection.html](../demo/inspection.html) locally, compare events 69 and 70, then switch between repair and test edit at Grade. The page displays recorded results. Offline replay verifies consistency and grading. It cannot prove the original host, process kills or real-time inventory.

**Release remains blocked.** At the historical 379beae review the 35 tickets were 6 local, 3 scoped live, 21 partial and 5 open. Reassess before reporting current counts. No production or arbitrary untrusted-workload claim. Outstanding areas include the prepared checkpoint barrier, guest containment, host accounting and isolation, broader fault coverage, matched performance trials and second-host reproduction.

## Recovery state at handoff

- The original 306-event experiment has two 139-event fork journals and a 28-event grade journal. Events 56 and 69 are supported committed prefixes. The next writer starts at 57 or 70. The second independent file check is event 82.
- The post-recording fixes preserve retained resources when guest admission fails, check private report and lock identity, require complete reviewer inputs, and reject stale writer generations. A refused attempt can advance the SQLite generation without adding events. A subsequent successful retry must advance exactly one generation from the observed fence.
- [Check before retrying](../runs/branch-grade/inspection.md#check-before-retrying) documents `--resume-capture "$JOB" --check-only`. It compares private evidence and two inventory reads without launching a driver. It leaves resources running. Full graph and guest validation occur on live resume.
- The [live injected refusal at 6f661d7](../runs/branch-grade/inspection.md#refuse-admission-once-per-fork) resumed both forks at event 70 in generation 3. The original walkthrough still shows generation 2.

## Active priorities

Follow the [flagship plan](flagship.md). The [held grading run](../runs/branch-grade/held.md) recovered both parent captures through inspection and grading. Preserve the earlier 16 recordings with public challenges independently. Run `python3 scripts/review.py --case 3 --batch 17` after the local build. The [four-VM repository experiment](../runs/repository/) at `1635700` reproduced the historical SQLite failures on A and the parent after the repair on B. The [eight-VM run](../runs/repository/#independent-inspection-and-clean-grading) at `5bfa96a` verified both source digests twice from frozen copies and reproduced the results in clean graders. Keep the one-file allowlist explicit. The [four-machine controls](../runs/repository/#can-a-misleading-patch-pass) at `c9dbb6f` reproduced the incomplete repair (7/8) and detected an edited expectation before grading. Keep this trial separate from inspection and clean grading. [E1 pilot 1](../runs/e1/) at `9200304` matched all 18 outcomes. Retain block 5 as incomplete. First import took a median 7.072 s and first boot 1.118 s. Replay the [offline explorer](../runs/e1/explorer.html) and run `python3 scripts/e1_prefix.py` for local branch equivalence. The [prepared disk qualification](../runs/e1/prefix/) at `1583f5f` verified all six configurations. The [repeated pair experiment](../runs/e1/repeat/) at `e94b74a` verified 24 branch outcomes, 12 parent checks and eight closed journals. Preserve both blocks as pilot data. The [three and six pair comparison](../runs/e1/scale/) verified 72 branch outcomes and 36 parent checks across two operator processes on one host. The [two-boot follow-up](../runs/e1/boot/) reproduced the six-pair result and measured operator and waited child CPU. The [two-candidate comparison](../runs/e1/candidates/) verified separate clean grades for the exception mask and full repair. Shared review reduced elapsed time by 50.2% across two blocks, including savings from fewer baseline grades. With [equal clean grades](../runs/e1/matched/), sharing a parent saved 31.3% elapsed time. Inspection counts still differ. The [live two-file ledger](../runs/multifile/) bound both files on each child disk to two independent scans and reproduced all four revisions in clean graders. The [operator recovery drill](../runs/multifile/recovery/) reproduced every grade across four SIGKILL interruptions between jobs. The [active VM drill](../runs/multifile/active/) recovered four surviving drivers after operator loss during inspection and grading. The [driver loss drill](../runs/multifile/driver/) closed an outstanding grader removal using the original dispatch after two absence checks. The [two-loss drill](../runs/multifile/twice/) closed both original VM removals across three writers and matched the uninterrupted grades and operation count. The [receipt challenge](../runs/multifile/twice/#challenge-a-receipt) now separates event contradictions from changes to the published fingerprint. The [inspection challenge](../runs/multifile/twice/#challenge-the-disk-inspections) now checks one or both reports against the approved file pair, including local proposals. The [live grading gate](../runs/multifile/gate/) blocked nine altered reports before driver launch. The control booted two graders. An offline regression swaps valid requests between the two recorded forks with identical files. Both swaps stop before publication. The [live swap](../runs/multifile/swap/) blocked both directions and reproduced both matched grades. Linux process CPU calibration passed. The [sibling trials](../runs/siblings/) found distinct KVM holders but one shared cgroup and task changes outside the workload. Keep enforcement disabled. The [identity trials](../runs/siblings/identity/) found a new KVM holder after wake with unchanged guest identity. The advisory guard rejects retired epochs in replay. The [durable guard campaign](../runs/siblings/identity/#kill-the-controller-between-identities) recovered through six local SIGKILLs using synthetic counters and recorded observations. The [live lifecycle drill](../runs/siblings/identity/#two-controller-deaths-during-a-live-hibernation-cycle) recovered through two writer deaths after hibernate and wake dispatch. A [separate live drill](../runs/siblings/identity/#when-the-supervisor-dies-too) lost two supervisors after their writers exited. Both replacements reconciled the original VM before advancing under the surviving lab lock. The [surviving writer drill](../runs/siblings/identity/#when-the-writer-outlives-its-supervisor) blocked four cooperating takeovers across two supervisor deaths. The [surviving CLI drill](../runs/siblings/identity/#when-only-the-virtax-command-survives) blocked both takeover attempts after the supervisor and writer died. Both commands exited successfully before replacement and provider reconciliation. The [lost CLI result drill](../runs/siblings/identity/#when-the-writer-never-reads-the-result) observed both transitions before killing the writers with their results unread. Both replacements independently confirmed the expected state. Local controls counted one mutation per action. The [missing-read drill](../runs/siblings/identity/#when-the-replacement-cannot-confirm-the-vm) kept both intents pending across four withheld lookups. An independent CLI counter recorded one hibernate and one wake. Provider-internal counts remain unknown. The [witness loss trial](../runs/siblings/identity/#when-the-lab-lock-holder-dies) recovered after two lock holder deaths. Both replacements independently reopened the lab lock, checked the private receipts and confirmed provider state. Three contenders were refused while an owner was active. The [concurrent replacement trial](../runs/siblings/identity/#when-two-replacements-race) released two contenders after each of two deaths. Both races had one owner and zero CLI calls by the loser. The winner waited for the loser to exit. The [delayed replacement trial](../runs/siblings/identity/#when-the-first-process-to-start-acquires-the-lock-last) removed the winner gate. A process launched before the race acquired the lock after wake, confirmed B was running and issued no second wake. The [offline challenges](../runs/siblings/identity/#challenge-the-recording) reject three edited sequences. The main reviewer exposes the original and each contradiction through `--handoff`. The [offline viewer](../runs/siblings/identity/#inspect-the-handoff-visually) connects each contender to its calls and ownership interval. Reviewers can edit the trace and compare browser and CLI verdicts. The [offline repair comparison](../runs/multifile/#compare-the-repairs-offline) connects each of 32 outcomes to its SQL, source manifest and fork handoff. Reviewers can change a posting in a separate local simulation. Next package the repair comparison, inspection challenge and wake timeline together with a reproducible manifest so judges can download all three at once. Validate per-VM accounting and use a new [E1 manifest](performance.md#e1-comparison-manifest).

## Supporting recovery work

**First establish the baseline.** Report the checkout SHA, audit totals, toolchain and test results. Inspect the current implementation before editing. Use parallel agents with separate file ownership and an independent reviewer as requested by the owner.

1. **Driver and failure injection.** Read [platform.rs](../../adapters/virtax/src/bin/live/platform.rs), [file_probe.rs](../../adapters/virtax/src/bin/live/file_probe.rs), branch_recovery.rs, branch_inspect.rs and native.rs in the same directory. Use the completed refusal drill as a control. Design a separate test for loss of the guest probe before cleanup admission. Check that an uncertain outcome preserves evidence and blocks grading.
2. **Evidence and operator.** Review [branch_capture.py](../../infra/branch_capture.py), [test_branch_grade.py](../../infra/test_branch_grade.py), [check_native_ledger.py](../../scripts/check_native_ledger.py) and [test_grade_capture.py](../../scripts/test_grade_capture.py). Add negative cases for drift, stale evidence and unknown effects. Preserve compatibility with all sixteen pinned recordings.
3. **Repeated interruption.** The [two-crash drill](../runs/branch-grade/unfinished.md#two-crashes-per-fork) at `a1eed49` covers interruptions after events 68 and 73 on each fork. The [projection drill](../runs/branch-grade/inspection.md#live-projection-result) at `2ec104d` covers a missing or torn first scan after SQLite commit. The [repair retry drill](../runs/branch-grade/inspection.md#live-repair-retries) at `38f66ba` covers two more interruptions per fork. The [cleanup checks](../runs/branch-grade/removal.md#live-cleanup-checks) at `1148aec` cover a lost right grader deletion reply with stable live inventory. The [combined drill](../runs/branch-grade/removal.md#combined-live-result) at `393b863` killed both repairs after sync and blocked cleanup on a live extra disk at both grading boundaries. The [lost inspector reply drill](../runs/branch-grade/unfinished.md#live-inspector-removal-result) at `e28d6a6` reconciled operation 72 on both forks. The [right disk drill](../runs/branch-grade/unfinished.md#live-right-disk-result) at `f47aa5e` recovered both pending removals at 74. The [consecutive removal drill](../runs/branch-grade/unfinished.md#live-consecutive-removal-result) at `8de199c` recovered all four lost replies through 78 on both forks. The [five-reply drill](../runs/branch-grade/unfinished.md#live-stop-result) at `1afa402` also recovered operation 70 on both forks after two SDK checks of the stopped VM and its attachments. Require exact ownership of the surviving disks and proof of the pending operation before any further cleanup. Keep automated retries disabled on incomplete receipts or conflicting evidence.
4. **Integration.** Verify the complete matrix and a bounded dedicated-host drill before publishing new live claims. Then test repeated interruptions within one fork. Keep the longer-term goal of one reviewer-controlled, resource-accounted demonstration with an independently verifiable bundle.

## AWS and repository rules

Use the secure AWS Core integration. Recheck identity and the existing dedicated Tomograph stack in us-east-1. The last verified lab was stopped. Verify current state, project tags and stack HostId before any action. Follow [the lab runbook](../../infra/README.md) and [live review prerequisites](../runs/branch-grade/review.md). The lab used Virtax 0.1.21 build 8c7846ee18fee6db, rules 10. Check compatibility before reuse.

Keep costs minimal and leave all unrelated projects untouched. Reuse the dedicated host through Systems Manager. Avoid a second stack. Before a fresh run, confirm exclusive access, an automatic shutdown timer and empty inventories. For interrupted jobs, preserve the private directory and reconcile the exact retained inventory. Never delete by name alone. After completion verify zero machines, disks, Points and networks, stop the dedicated host and confirm stopped state. Report any unresolved inventory immediately.

Keep keys, account identifiers, provider IDs, private journals and fresh challenges out of the public repo and chat. Generate fresh private reviewer bytes for live work. Published hex files are disposable replay inputs only. Do not infer current credit balance or session validity from earlier screenshots or checks.

Use scoped commits, preserve user changes and maintain the repository as work progresses. The owner requested GitHub authorship under **connex123**. Verify GitHub attribution, diff and CI for each published revision. Use a normal fast-forward or reviewed merge. Never force-push. Report live evidence, simulated tests, outstanding risks and actual resource state separately.
