# G6–G7 | Resource accounting, containment and scheduling

**Goal.** Keep interactive work responsive while completing useful grading work under the same host limits. Give each budget decision a measurement source, a known uncertainty and a reversible deployment path.

**Ownership.** The host team owns the collector, optional Aya probes, policy library and E5–E7 workloads. The controller team owns all Virtax mutations, generation checks, journal writes and resource retention. The evidence team owns stable event schemas and independent report generation. Start recorded-trace tests once schemas agree. Real enforcement requires G0 host capabilities, G1 independent forks, G2 crash recovery and G3 command identity. Run E6 with the real G5 grading path.

## Integration contract

| Record | Required fields | Consumer behavior |
|---|---|---|
| Binding | worker, boot ID, machine ID, generation, cgroup ID, PID and start time, thread roles, validity interval | Invalidate on replacement, migration or membership drift |
| Sample | binding, monotonic interval, sequence, source, counter name, units, cumulative value, coverage, dropped count | A gap, reset or unknown source invalidates the affected delta |
| Decision | policy version, machine generation, triggering sample IDs, threshold, action, reason, deadline, request ID | Controller checks current ownership, state and generation under its writer lock |
| Outcome | request ID, acceptance, observed phase and time, error, evidence references | Complete only on observed phase. Reconcile uncertain outcomes through G2 |

Compare timestamps only within the same clock domain. Capture controller-side monotonic receipt times for remote observations. Store thresholds and configuration in the run manifest. Keep the privileged loader separate from policy evaluation. Expose a read-only stream to the CLI.

## G6 | Prove attribution before acting

**H61 — Build the host capability probe.** Extend the doctor report with cgroup v2 effective controllers, delegated scope, PSI, CPU topology, tracepoint formats, BTF, worker process membership and storage device mapping. Run two sibling VMs through quiet, A-only, B-only and simultaneous phases with bounded CPU and file workloads. Compare CPU deltas with independent process accounting over the same window. Require a stable exclusive boundary, correct active branch and quantified residuals. Predeclare tolerances from an idle calibration and independent timer resolution before scored runs. Shared backend writes stay host-level. No per-VM enforcement from unvalidated attribution.

The [initial sibling measurements](../runs/siblings/) passed workload classification and failed lifetime stability. The shared cgroup cannot supply per-VM charges. Validate an authoritative mapping from machine generation to holder before counting process CPU toward a budget.

**H62 — Ship counters first.** Export CPU time, memory, pressure and controller outcomes without BPF. Add KVM exit counts and scheduler latency separately behind capabilities. Track wakeups and runnable preemption across CPUs. Aggregate in bounded maps and emit transitions only. Inject PID reuse, out-of-order samples, dropped notifications, missing probes and counter resets. Verify no stale decision reaches a replacement VM. Recheck cumulative counters on a timer even when events disappear. Preserve wall deadlines during telemetry loss. Exclude TAP filters, scheduler replacement and external guest memory write protection.

The [lifecycle trial](../runs/siblings/identity/) observed a new holder after both wake and restart. The [durable issuer](../../crates/controller/#durable-advisory-identity) survived local writer crashes with recorded observations. The [live lifecycle writer](../runs/siblings/identity/#two-controller-deaths-during-a-live-hibernation-cycle) rejected an old sample after two SIGKILLs in shadow mode. The [supervisor-loss drill](../runs/siblings/identity/#when-the-supervisor-dies-too) also confirmed provider state before launching each replacement writer. The [surviving writer drill](../runs/siblings/identity/#when-the-writer-outlives-its-supervisor) blocked four cooperating takeovers across two supervisor deaths. The [surviving CLI drill](../runs/siblings/identity/#when-only-the-virtax-command-survives) blocked both takeover attempts after the supervisor and writer died. Both commands exited successfully before replacement and provider reconciliation. The [lost CLI result drill](../runs/siblings/identity/#when-the-writer-never-reads-the-result) observed both transitions before killing the writers with their results unread. Both replacements independently confirmed the expected state. Local controls counted one mutation per action. The [missing-read drill](../runs/siblings/identity/#when-the-replacement-cannot-confirm-the-vm) kept both intents pending across four withheld lookups. An independent CLI counter recorded one hibernate and one wake. Provider-internal counts remain unknown. The [witness loss trial](../runs/siblings/identity/#when-the-lab-lock-holder-dies) recovered after two lock holder deaths. Both replacements independently reopened the lab lock, checked the private receipts and confirmed provider state. Three contenders were refused while an owner was active. The [concurrent replacement trial](../runs/siblings/identity/#when-two-replacements-race) released two contenders after each of two deaths. Both races had one owner and zero CLI calls by the loser. The winner waited for the loser to exit. The [delayed replacement trial](../runs/siblings/identity/#when-the-first-process-to-start-acquires-the-lock-last) removed the winner gate. A process launched before the race acquired the lock after wake, confirmed B was running and issued no second wake. The [offline challenges](../runs/siblings/identity/#challenge-the-recording) reject three edited sequences. The main reviewer exposes the original and each contradiction through `--handoff`. The [offline viewer](../runs/siblings/identity/#inspect-the-handoff-visually) connects each contender to its calls and ownership interval. Reviewers can edit the trace and compare browser and CLI verdicts. The [offline repair comparison](../runs/multifile/#compare-the-repairs-offline) connects each of 32 outcomes to its SQL, source manifest and fork handoff. Reviewers can change a posting in a separate local simulation. The [offline lab](../demo/#offline-evidence-lab) now verifies and opens all three recordings from one file with a reproducible manifest. The downloaded lab passed the offline walkthrough and CLI cross-checks. The [balanced matched pilot](../runs/e1/balanced/) crossed workflow order with clean grade order. A [second implementation](../runs/e1/balanced/#in-place-replay-result) matched the private recording to the published totals after a restart. Public checks cover the aggregate arithmetic. Fresh reproduction on a separate host remains open. Enforcement still requires an authoritative binding source and exclusive counters. Cross-worker migration remains unverified.

**H63 — Implement the budget circuit breaker.** Start with explicit CPU-time and elapsed-time budgets on finite workloads. Shadow mode records decisions without acting. Enforced mode sends one durable pause intent per machine generation and breach, confirms pause, requests a bounded forensic capture, then stops under the retention policy. A failed pause triggers bounded stop. A failed capture leaves an evidence gap. Neither case may claim a completed capture. Test duplicate notifications, a controller restart during pause, an unavailable collector and an under-budget sibling. Require confirmed containment, zero wrong-target actions, independent sibling progress and no duplicate captures. A stalled guest response alone cannot confirm a pause.

**Local H63 result.** The [Linux process drill](../../crates/controller/#local-linux-budget-drill) exercises both target orders and both CPU and wall triggers. Ten local repetitions completed all 40 trials with the selected process stopped and at least three CPU ticks of sibling progress. In a separate interruption check both workers exited when the supervisor died during a pause. These results cover direct children only. The [deadline journal](../../crates/controller/#recover-a-wall-deadline) now persists a single pause intent and reconciles uncertain dispatches. A second 40-trial Linux run included 20 lost replies after real child pauses. Separate writer-death tests used a simulated provider. A [controlled Virtax trial](../runs/siblings/identity/#can-a-complete-transactions-while-b-is-paused) verified sampled application work on A during a manual pause of B. Both deadline controllers now [retire a changed identity](../../crates/controller/#retire-a-changed-target) across recovery. Automatic enforcement still requires authoritative attribution, lifecycle fencing through dispatch and independent pause verification. In Virtax 0.1.21 the control API's PauseRequest and StopRequest name a machine without a required process generation. The returned desired state cannot verify the effect. A final placement read before the call leaves a race with migration or restart.

The [SDK placement check](../../adapters/virtax/#check-worker-placement) brackets a worker health sample with two full inventory reads. It rejects observed migration, ambiguous worker names and incompatible worker builds. Even matching samples cannot prove process continuity or exclusive accounting. The disposable driver also rechecks the resource after recording stop and removal intents.

The [shared provider slot](../../crates/controller/#protect-the-last-provider-call) covers this race when a single owner controls the resource and all replacements. In 20 local Linux trials, the old plan recovered retired after the handle changed, both children continued running and a fresh plan paused only the successor. The two original Linux drills also refused 28 stale or expired calls across ten trials. These checks use owned pidfds. Virtax does not expose equivalent ownership through its 0.1.21 control API.

Five repetitions of the [escalation drill](../../crates/controller/#bounded-escalation) covered 30 owned Linux child exits. In every trial the first controller lost the stop reply and could not observe exit. Recovery confirmed exit via pidfd with one stop call and at least three sibling CPU ticks after exit. Ten trials recorded paused CPU samples. Ten simulated pause failures and ten simulated capture failures left no sample. These checks do not establish VM exit, application progress or full forensic capture.

**E5 — Measure each cost.** Pair native Virtax, Tomograph without collection, counters, incremental probe sets and full policy on identical work. Measure monitoring overhead against Tomograph without collection using host CPU seconds per fixed completed job. Publish the native comparison separately. For polling, bracket threshold crossing between the last below-budget and first over-budget sample. Report the conservative upper bound from the earlier sample to confirmed pause, CPU overshoot, misses, false stops, capture readiness and cleanup separately. Engineering targets are below 100 ms p99 containment and below 2% monitoring CPU overhead. Suppress either headline when sample support or uncertainty is inadequate.

## G7 | Improve admission and residency

**H71 — Implement a deterministic policy simulator.** Replay timestamped arrivals, completions, memory observations and delayed lifecycle outcomes. Begin with bounded admission, a fair grading queue and reserved capacity for the controller and Inspector. Record the exact policy version and every decision. With incomplete memory data, reduce admission. Test that a busy, pinned, capturing or grading machine is never evicted, simultaneous admission cannot double-spend a reservation, and grading progresses under sustained interactive load.

**H72 — Add reversible hibernation.** Compare idle LRU against predicted reclaimed bytes per wake cost. Estimate savings from measured host memory change after stabilization during isolated trials. Treat private dirty pages as a predictor. Require sustained pressure, separate recovery threshold, cooldown, pool-space reserve and bounded in-flight operations. Reserve capacity before wake and verify the G1 volatile witness plus G3 fresh session before dispatch. Exercise failed wake, insufficient pool space, oscillating pressure and cancellation. Reject any policy that loses a branch or repeatedly cycles a machine during cooldown.

**H73 — Test isolation incrementally.** Compare default scheduling, bounded grading alone, then supported CPU partitioning. Confirm effective masks, sibling-core placement and worker responsiveness. Add I/O throttling only where a controlled test demonstrates the intended tier alone is constrained. Keep shared storage helpers untouched. Restore prior settings on teardown and verify effective state after interruption.

**E6 — Interactive load.** Replay identical scheduled arrivals, including overload and recovery. Time from intended arrival through completion. Keep failures, queue depths, unfinished work and grading throughput visible. Require lower interactive p99 with at least 95% of baseline grading throughput and no increased failure rate for a performance claim. A growing backlog invalidates a sustainable-throughput claim.

**E7 — Memory pressure.** Compare resident-only admission, LRU and measured-reclaim policies at identical RAM and pool limits. Sweep branch counts until the declared safe admission limit. Report correct completed turns/minute, retained versus runnable counts, wake latency, queue delay, PSI, memory and pool use. Do not count suspended state as running capacity. Retain the simpler policy if improvements are inconclusive.

## Review package and release decision

Freeze workload seeds, offered load, host fingerprint, warmup, sample size, thresholds and analysis after a separate pilot. Pair randomized arms within host runs. Aim for at least 10,000 turns per arm for E6 tail estimates, with multiple independent runs. Bootstrap paired differences across independent runs. Publish individual observations for sparse lifecycle operations. Include raw samples, missing-data reasons, policy traces, independent inventory deltas, generated tables and a deterministic replay test.

Release only validated capabilities. Any branch corruption, stale action, unrelated cleanup or fabricated attribution blocks the affected path. A missed speed target removes that claim. Default to the simplest verified configuration, with one switch per optional feature and a tested return to baseline.

## E1 comparison manifest

Use [branch_comparison.py](../../scripts/branch_comparison.py) to freeze the order **before** collecting data. Archive a profile covering host, CPU allocation, image, dependencies, workload, offered load, warmup, timeout and the definition of a prefix step. Archive the expected ordered branch states and verdicts separately. Supply the SHA-256 of each exact file. Keep an independent copy of the manifest and its digest.

```sh
python3 scripts/branch_comparison.py plan --seed 42 --branches 2 --prefix-steps 100 \
  --start cold --profile-sha256 "$PROFILE" --expected-sha256 "$EXPECTED" > plan.json
python3 scripts/branch_comparison.py check plan.json results.json
```

One cycle schedules 18 observations. Each block runs all three strategies once. The six blocks cover every possible order in a seeded sequence. Use separate plans for different start conditions, branch counts and workloads. The cold-replay strategy boots and repeats the prefix. The start setting describes the host cache condition shared by all three strategies.

The collector must write a JSON object containing `plan_sha256` and `trials`. Copy each scheduled trial in order and append these fields.

| Field | Meaning |
| --- | --- |
| `status`, `completed`, `clean` | One of `ok`, `failed`, `partial`, `timeout`, the completed branch count and a cleanup boolean |
| `outcome_sha256` | Digest of the ordered branch results, required to match the expectation for success |
| `evidence_sha256` | Digest of a distinct raw trial log, including unsuccessful runs |
| `metrics` | Integer `elapsed_us`, `cpu_us`, `setup_us`, `cleanup_us`, `peak_memory_bytes`, `peak_storage_bytes`. Use null for missing measurements on unsuccessful runs |

Elapsed time and CPU include setup through cleanup. Preserve raw phase measurements, clock sources and attribution limits in the evidence log. A valid coverage report can include incomplete blocks and unclean trials. Check both lists and counts before analysis. The checker verifies structure and consistency. It cannot verify external log contents, launch a workload or establish a speedup.

## E1 SQLite scheduling pilot

This pilot tests one short prefix on a warm host. The driver builds a pinned SQLite fixture and runs all eight baseline checks. Each strategy must then produce the original's six passes and two specific failures on the left and eight repair passes on the right. All arms use the same durable journal, ownership checks, guest image, CLI inventory checks and teardown.

- `cold-replay` boots two fresh guests and repeats preparation on each.
- `direct-virtax` captures one prepared guest and calls the Virtax SDK for each copy and restore in sequence. This is a journaled sequential baseline.
- `tomograph` captures the same prefix and prepares both copies in sequence. It records both restore intents before submitting the pair concurrently. The verifier accepts either receipt order and checks reverse-order cleanup.

Run once on a dedicated [Virtax 0.1.21 lab](../../fixtures/repo-case/#run-the-same-cases-on-virtax) with the adapter and environment described there. Use a new private directory for every attempt. Keep the plan digest outside the lab before dispatch.

```sh
DRIVER=adapters/virtax/target/debug/live
OUT=$LAB/pilot-01
PIN=$(python3 scripts/e1_repo.py freeze "$OUT" --binary "$DRIVER")
python3 scripts/e1_repo.py live-disposable "$OUT" "$PIN" --root "$LAB" --binary "$DRIVER"
python3 scripts/e1_repo.py replay "$OUT" "$PIN"
```

The collector warms each strategy once, then runs one seeded cycle of 18 trials. Replaying the archive verifies every public journal, recomputes the ordered outcome and derives measurements from samples. Private dispatch intents and provider journals stay in the lab. An interrupted dispatch leaves the plan incomplete. Retain the attempt, reconcile the lab and report the interruption before starting another plan. Zero CPU or incremental memory produces a failed measurement even if both outputs matched.

The outer clock includes CLI inventory reads, driver startup, VM work and cleanup. Setup spans the driver's initial inventory event through first running VM readiness. Cleanup spans the last guest verdict through final inventory. The Linux sampler measures aggregate busy CPU and incremental peaks in host memory use and allocated blocks on the lab filesystem at roughly 100 ms intervals. Page reclaim, filesystem preallocation and unrelated host activity can distort those values. They cannot measure per-VM consumption or thin-pool usage. This pilot does not isolate journal overhead, grade untrusted patches or establish a general speedup.

## Prepared SQLite disk qualification

This separate experiment measures a fixed six-trial sequence. The first three trials use 1,000 indexed postings and the last three use 100,000. Within the smaller workload the order is cold replay, disk copy and paired restore. The larger workload reverses the order. This is a correctness gate with individual timings. One observation per configuration cannot establish a speedup.

- Cold replay imports two fresh images and constructs the database independently on each guest.
- Disk copy prepares one parent, captures it and boots two new kernels on distinct writable copies of its frozen disk. The cold boots inherit no saved process state.
- Paired restore prepares one parent, captures it and submits both restores from the same Point on separate disk copies.

Each branch checks the schema, index integrity, ordered postings and expected starting digest before committing its adjustment. A adds 700 cents and B subtracts 300 cents at the same next sequence number. Each result must match a different pinned digest. Both reuse paths verify the unchanged parent after both writes. This checks logical state in controlled guests. The experiment creates a new parent per trial and keeps no cross-run disk cache.

Use the [dedicated lab prerequisites](../../fixtures/repo-case/#run-the-same-cases-on-virtax). Build the 0.1.21 adapter with the private endpoint set. Use a fresh output directory and retain the printed series digest independently.

```sh
python3 scripts/e1_prefix.py
python3 scripts/e1_series.py "$LAB/prefix-results" --root "$LAB" \
  --live-disposable adapters/virtax/target/debug/live
python3 scripts/e1_series.py "$LAB/prefix-results" --replay "$SERIES_SHA256"
```

The driver clock begins after the initial exclusive inventory checks and includes import, boot, preparation, branch work, cleanup and final inventory verification. It excludes the outer CLI checks and offline replay. Branch setup runs from the first completed preparation through the second preparation or both child readiness observations. These boundaries differ from the earlier E1 pilot. An interruption leaves a partial series. Preserve private journals and reconcile inventory before a new attempt. Never combine a partial series with another attempt.

## Repeated pair qualification

Hold the guest work fixed at 100,000 indexed SQLite postings. One measured batch produces three pairs of conflicting adjustments. Each branch validates its starting digest before committing, each pair must yield the pinned A and B digests, and the parent must still match the original after every pair.

- **Fresh parent per pair** runs the prior paired-restore driver three times, including full preparation, capture, cleanup, CLI checks and journal verification each time.
- **One parent for three pairs** prepares and captures once. The first two pairs are stopped and removed before the next restores. The driver checks Point, machine, disk and network inventory between rounds. The third pair and the parent are cleaned up together.

Use the same [dedicated lab](../../fixtures/repo-case/#run-the-same-cases-on-virtax) and build as the prefix qualification. Keep an independent copy of the printed plan digest before dispatch. The order is fresh then reuse, followed by reuse then fresh. Each batch starts from an empty lab. Only one operator may use this lab.

```sh
DRIVER=adapters/virtax/target/debug/live
OUT=$LAB/repeat-01
PLAN=$(python3 scripts/e1_repeat.py freeze "$OUT" --binary "$DRIVER")
python3 scripts/e1_repeat.py live-disposable "$OUT" "$PLAN" --binary "$DRIVER" --root "$LAB"
python3 scripts/e1_repeat.py replay "$OUT" "$RECORDING_SHA256"
```

Use the returned sha256 for RECORDING_SHA256. A started directory cannot be reused. Preserve private journals if an attempt fails and reconcile the inventory before trying again. The public replay needs plan.json and arm-1.json through arm-4.json only.

Each batch has a continuous host sampling window covering all three pairs, including setup and cleanup. Driver time sums each journal's own elapsed duration. The copy-to-check intervals run from the first disk copy intent for each pair through its parent check. They exclude retirement. CPU measures aggregate host busy time. Memory and filesystem peaks are increases over the starting sample. A zero increase gives no positive usage estimate. Two blocks on one host are descriptive and do not establish general throughput or per-VM cost.

## Three versus six pairs

Use the same dedicated lab and driver as above. Set `VIRTAX_API` to the full `http://<private IPv4>:7400` URL pinned at build time. The CLI accepts a bare address, but the driver requires the URL. Keep the dedicated key in the private lab environment. Freeze the schedule before execution.

```sh
OUT=$LAB/scale-01
PLAN=$(python3 scripts/e1_scale.py freeze "$OUT" --binary "$DRIVER")
python3 scripts/e1_scale.py live-disposable "$OUT" "$PLAN" --binary "$DRIVER" --root "$LAB"
python3 scripts/e1_scale.py replay "$OUT" "$RECORDING_SHA256"
```

Two sequential Python processes each run four batches. The first runs three fresh pairs, three shared pairs, six fresh pairs and six shared pairs. The second reverses the entire sequence. All 22 driver invocations require empty starting and ending inventories. The sessions share one host and may share warm caches. Preserve any interrupted directory and inspect inventory before starting a new experiment.

Keep plan.json and all eight session-N-M.json files for offline replay. The recording digest binds them in schedule order. Replay checks journal uniqueness across both sessions and reports both individual percentage changes and the reduction calculated from summed measurements at each size. Compare elapsed time and aggregate host CPU separately. Two observations per size cannot establish tail latency or cloud billing savings.

## Six pairs across Linux boots

Use the same dedicated disposable lab and pinned driver on both boots. Keep the plan digest outside the lab. Each boot has one six-pair fresh batch, one six-pair shared batch and a separate repository repair fork with protected-test rejection. The order of the first two batches reverses. The repair fork runs last both times. It has no inspection or clean grading phase.

```sh
OUT=$LAB/boot-01
PLAN=$(python3 scripts/e1_boot.py freeze "$OUT" --binary "$DRIVER")
python3 scripts/e1_boot.py live-disposable "$OUT" "$PLAN" --binary "$DRIVER" --root "$LAB" --boot 1
# Verify empty inventory, retain the first digest, stop and start the lab.
# Restore the same OUT, PLAN, DRIVER, LAB and private endpoint environment.
python3 scripts/e1_boot.py live-disposable "$OUT" "$PLAN" --binary "$DRIVER" --root "$LAB" --boot 2
python3 scripts/e1_boot.py replay "$OUT" "$RECORDING_SHA256"
```

Check the first boot file against its saved SHA-256 before launching the second. Use the second output digest for replay with plan.json and both boot files. Each attempt consumes its own slot. Preserve partial runs separately. A changed hash of the kernel boot UUID distinguishes boots without publishing the UUID. Replay verifies distinct recorded hashes and journal identities. It cannot attest to the host.

Linux getrusage samples bracket each metered batch. SELF covers the Python operator including the host sampler. CHILDREN covers waited subprocesses including inventory CLI calls and driver processes. These counters overlap aggregate host CPU and exclude independently managed provider services. They do not attribute VM cost. Persistent disks and provider caches can survive reboot.

## Comparing two repository candidates

Use the [inspected lab procedure](../../fixtures/repo-case/) with a reviewed static scanner and a new private results directory. Save the plan digest before dispatch.

```sh
OUT=$LAB/candidates-01
PLAN=$(python3 scripts/e1_candidates.py freeze "$OUT" --binary "$DRIVER" --scanner-pin "$SCANNER_SHA256")
python3 scripts/e1_candidates.py live-disposable "$OUT" "$PLAN" --binary "$DRIVER" --root "$LAB" --scanner "$SCANNER"
python3 scripts/e1_candidates.py replay "$OUT" "$RECORDING_SHA256"
```

Each block compares the same two fixed changes. The exception mask still accepts a seven-byte index. The repair passes all eight cases. Two fresh reviews pair each change with the original. A shared review restores the mask and repair from one Point, then checks that the parent retains both original failures. Every review includes an unapproved source control, two separate inspections of both captured disks and two clean VM grades. Graders reconstruct the pinned revisions and require their hashes to match the inspected bytes. Neither candidate supplies executable code to a clean grader.

The first block runs fresh then shared. The second reverses the workflows and the order of fresh submissions. A shared review performs fewer baseline checks, inspection rounds and clean baseline grades. Compare complete workflow costs and report driver phases separately. Do not attribute the entire difference to the parent capture. Keep interrupted runs separate. Offline review requires plan.json, four arm files and the final recording digest.

### Matching the clean grades

Keep the driver and scanner fixed. Use a new results directory for the matched protocol. The original recording and matched recording use distinct plans and cannot substitute for each other.

```sh
OUT=$LAB/matched-01
PLAN=$(python3 scripts/e1_candidates.py freeze --matched "$OUT" --binary "$DRIVER" --scanner-pin "$SCANNER_SHA256")
python3 scripts/e1_candidates.py live-disposable --matched "$OUT" "$PLAN" --binary "$DRIVER" --root "$LAB" --scanner "$SCANNER"
python3 scripts/e1_candidates.py replay --matched "$OUT" "$RECORDING_SHA256"
```

Each candidate gets a freshly booted baseline grader and a freshly booted candidate grader. Both workflows grade the mask before the repair in block one, then reverse grade order in block two. The shared fork still executes B before A. Every handoff binds the full inspected journal digest, mode, order, candidate side and both pinned sources. Each grade must match the corresponding handoff. The shared fork verifies the original on the parent and reconstructs it from the pinned fixture for grading. Its two inspectors read the two candidate disks. Separate reviews additionally inspect the baseline child twice per candidate. These differing inspection and control costs limit claims about parent preparation alone.

### Balanced matched pilot

The [two-block comparison](../runs/e1/matched/) exercised only the first two rows below. Workflow order and clean grade order changed together. Use `--balanced` to exercise all four combinations on one dedicated host. This is a fixed-order qualification pilot. It has one observation per combination, no randomized repeats and no warmup phase.

| Block | First workflow | Second workflow | Clean grade order in each workflow |
| --- | --- | --- | --- |
| 1 | Separate | Shared | Mask, repair |
| 2 | Shared | Separate | Repair, mask |
| 3 | Separate | Shared | Repair, mask |
| 4 | Shared | Separate | Mask, repair |

Both workflows launch four clean graders per block. A complete run should contain 12 inspected forks, 16 grading jobs, 32 clean grades and 104 VM launches. The shared fork still executes the repair branch before the mask branch. Separate reviews repeat parent controls and inspect the original child. The comparison measures whole workflows.

Follow the [dedicated lab setup](../../fixtures/repo-case/) first. Keep unrelated activity off the host. Freeze outside the measurement window, retain the plan digest separately and write the command output outside the evidence directory.

```sh
OUT=$LAB/balanced-01
PLAN=$(python3 scripts/e1_candidates.py freeze --balanced "$OUT" --binary "$DRIVER" --scanner-pin "$SCANNER_SHA256")
python3 scripts/e1_candidates.py live-disposable --balanced "$OUT" "$PLAN" --binary "$DRIVER" --root "$LAB" --scanner "$SCANNER" > "$OUT.report.json"
RECORDING_SHA256=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["sha256"])' < "$OUT.report.json")
python3 scripts/e1_candidates.py replay --balanced "$OUT" "$RECORDING_SHA256"
```

The frozen plan includes the driver and scanner hashes, kernel release, CPU count, architecture and CPU tick rate. The collector checks the driver and profile around each arm. These checks can miss changes inside an arm. Each arm has a pre-dispatch intent. Preserve failed attempts and private journals separately, reconcile the inventory and use a new directory for any new attempt. Never fill missing arms from another attempt. Replay requires the plan, start receipt, eight intents and eight arm files. Store any additional files elsewhere.

Report all four paired elapsed differences in microseconds, including losses. Positive means the shared workflow took less time. Aggregate host CPU is secondary. The combined percentage uses the sum of separate times as denominator. A stopped or incomplete run yields no comparison. Keep it in the count of attempted runs. No cross-host, latency-tail or billing inference follows from these four blocks.
