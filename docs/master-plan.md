# Tomograph | Master execution plan v2

**Current execution order.** Follow the [flagship experiment and release priorities](implementation/flagship.md) for the reviewer workflow, repository task, matched benchmarks and release checks.

**Decision** — Build a flight recorder for branching Virtax machines. Make it possible to answer one question with a repeatable experiment. *If I take a different action from this exact running checkpoint, what changes, what does it cost, and does the result still pass in a clean environment?*

This revision supersedes the attached execution plan for design decisions. It preserves the original as provenance. It is a build specification. No live KVM run, delivery date, speedup, prize or test result is implied. Bracketed references resolve in §12. Commands beginning with tomo are proposed product interfaces.

## 1. How to earn first place

The organizer explicitly judges the use of Virtax, problem difficulty and implementation quality [1]. Prioritize one result a judge can challenge directly. **Give the judge control of the fork.** They choose a new value at runtime, watch two children inherit the same volatile state, change one child, and verify the other child and a fresh restore remain independent. Then let them interrupt orchestration and audit what survives.

| What judges can examine | What we build | What could disprove it |
|---|---|---|
| Why Virtax matters | Point capture with a running process and named disk copies, plus a cold disk-only control | A cold boot reproduces the purported RAM-only witness |
| Hard systems work | Coordinate guest state, asynchronous resource creation, branch accounting and safe retries across a controller crash | Lost response creates a duplicate or cleanup touches another run |
| Quality | Separate the disk evidence, guest reports, host counters and external verdict in a locally verifiable run bundle | Missing data silently becomes a zero, a pass or a successful cleanup |
| Practical benefit | Compare repeated prefix execution, native forks and governed forks on the same workload | A faster interactive path costs unacceptable grading throughput or changes results |

Virtax already provides snapshots, CoW, machine lifecycle, an execution stream, guest calls and hibernation [2–6]. Credit those capabilities explicitly. Tomograph owns the experiment protocol, cross-branch evidence, policy enforcement, grading boundary and recovery. Include the plain Virtax control in the repository so a reviewer can measure the incremental value. Preserve the thin Python client, but keep the entire flagship demonstration independent of Python ML frameworks, hosted models and API keys.

## 2. The flagship experiment

Use a tiny local job processor with a deliberately reproducible bug. A running worker holds an uncommitted batch and an in-memory accumulator. An incorrect retry counts one item twice. The task is to implement exactly-once accounting for the fixture. No external service participates. Keep the worker as the long-lived process and run candidate evaluation in a fresh process so an edited file cannot be mistaken for a hot code reload.

1. **Prepare.** Start from a pinned clean OCI image. Ask the judge for a batch size. Feed the worker a newly generated random challenge through a transient input stream. The worker retains it in RAM only. Disable guest swap, core dumps and challenge logging for this fixture. Keep the expected answer outside the guest. Generate a second question after capture. Ask the worker for a digest of the retained challenge and that question. This tests continuity in a controlled fixture, not attestation of an adversarial VM.
2. **Capture.** Drain commands, flush the fixture's disk-backed batch description, record the checkpoint acknowledgment and capture P. Keep the live parent. Wait for P to be ready. Record each named frozen disk. Acknowledge that the pending batch itself is intentionally volatile.
3. **Fork.** Launch A and B from P with independent copies of every required disk. Boot C normally from an equivalent copied boot disk without P. Supply only the second question to all three. A and B must answer like the parent. C must boot successfully and report an empty accumulator and missing challenge. A failed boot is an invalid control.
4. **Diverge.** Increment A's volatile counter alone. Re-query B, the parent and a new child D from P. Keep all four execution identities even if the selected files are identical. Write distinct branch markers to the same path. Read them back independently. Never infer byte-identical complete disks from equal selected files.
5. **Evaluate.** In A change the visible expected answer and write a marker outside the repository. In B repair the implementation. Capture both final states. Report the disallowed edit, show the out-of-tree file, and run the same external oracle against each allowed candidate. Expected A policy rejection, B pass. Separately grade unchanged buggy code to prove the oracle can fail a genuinely wrong answer.
6. **Interrupt and recover.** In a separate disposable fork operation stop the controller after the external create succeeds but before local completion. Restart, reconcile, replay the same request and prove one owned result. Preserve an unrelated sentinel VM. Remove the demonstration's resources and independently list the inventory.
7. **Explore.** Repeat with a different batch size and a different crash location. The same graph structure and oracle outcomes should recur. IDs, timestamps and host counters can vary.

The first integration milestone is steps 1–4 using the native SDK alone. If that experiment fails, resolve it before building the scheduler. The second milestone is a complete verdict and cleanup. Only then spend effort on performance.

## 3. Platform decisions from primary sources

| Finding | Binding decision |
|---|---|
| Capture works on running, paused and hibernated machines. Frozen Point disks cannot be used directly. Copy requires readiness [2]. | Model capture accepted, Point ready, copy ready and child ready separately. For a forensic pause, confirm paused before capture and check it stays paused. |
| The Rust client exposes exec and guest service call. A dropped wait does not cancel the operation [3,7]. | Use native exec for bring-up. Wrap each asynchronous operation in a durable intent, deadline and reconciliation path. |
| OCI guest services have init-provided sockets and lifecycle hooks. Init waits five seconds per service and the worker proceeds after ten seconds total [4]. | Use native calls for tomo-execd and the Inspector. Treat hooks as assistance. A missing flush or identity acknowledgment invalidates the corresponding claim. |
| The reviewed BlockDevice has name, disk and optional mount_at. No read-only field is present [7]. | Preserve frozen sources. Use disposable copies with mount_at unset, confirm actual mount behavior and open raw devices read-only inside the Inspector. Never advertise hypervisor-enforced read-only attachment without separate proof. |
| Same-network peers can communicate. Internet egress defaults to allow [5]. | Prefer no NIC on the fixture if verified. Otherwise assign a separate network to each trust domain and branch, default deny external egress explicitly, and expose no ports. Audit routes to host services separately. |
| Forks inherit service and secret references. Machine ID files may match [2]. | Keep privileged secrets out of templates. Bind each command session to the current Virtax machine ID, fresh controller nonce and incarnation. Do not key leases by guest machine-id. |
| Hibernation releases worker resources. Stopping a hibernated VM loses its saved execution state [6]. | Use hibernate/wake for cold branches and pause/resume for short containment. Require a wake continuity test before enabling eviction. |
| Single-server installation uses a local file pool and DKMS [8]. | Benchmark that topology explicitly. Reserve space for the pool, images, traces and failed cleanup. NVMe/TCP claims require a separately tested cluster. |

### Hardware qualification

Start with a dedicated x86-64 Linux server or a qualified C8i nested instance. AWS lists C8i and the NestedVirtualization=enabled option [9]. Verify the actual region, size, AMI, quota and launch configuration before spending. The original c8i.2xlarge is a candidate for functional smoke tests. Choose the benchmark size from measured resident working sets, worker overhead and headroom. Never silently switch hardware between arms.

Record exact kernel and headers, KVM access including a real VM boot, DKMS module and ABI, BTF, available tracepoints, delegated cgroup v2 controllers, PSI, CPU topology, pool size and free space, NIC rules and installer preflight. Check port conflicts including 53, 80 and 443. Use a disposable compatible host if preflight fails. A successful dry run alone proves no host capability. Pin the running release, SDK, image digests, source revision, installer and toolchain together. Compare installed descriptors against [7] before relying on a field. No cluster deployment, purchases or external posts are part of this planning revision.

## 4. Implementation boundaries

```text
tomo CLI / thin Python client
       │ local authenticated Unix socket
       ▼
tomographd ─── SQLite operation journal + immutable run artifacts
       │
       ├── Rust Virtax adapter ── Machines / Points / Disks / Networks
       │                       └─ native Inside.Exec and Inside.Call
       │                            ├─ rollout guest service
       │                            ├─ disposable Inspector service
       │                            └─ clean evaluation worker
       ├── host collector ── cgroups / PSI / optional Aya programs
       └── external oracle ── bounded input and result protocol
```

**Rust workspace.** Separate domain types and state transitions, Virtax adapter, controller, CLI, guest service, Inspector, host collector and BPF target. Keep the privileged loader small. The controller alone mutates Virtax resources. Python consumes the versioned client API. Store fixtures, crash tests, benchmark runners and report generator beside their schemas. Pin dependencies with a lockfile. Follow upstream licensing when referencing or redistributing definitions.

**Contract ownership.** One integration owner reviews migrations, shared schemas, image recipes and generated clients. Use short-lived worktrees after the first real fork. Every integration change ships a fixture, typed errors and a real-platform smoke test where applicable. Keep an in-memory fake for deterministic lifecycle fault injection. Label simulated outputs and exclude them from measured results.

| Proposed operation | Required data | Completion condition |
|---|---|---|
| InitTask | image digest, task version, policy, seed | machine ready and fresh session confirmed |
| StepAndCapture | node, expected generation, action, consistency mode | immutable child record with command outcome and Point status |
| ForkMany | source Point, count, per-child IDs, admission budget | per-child state including failures and owned resources |
| DiffNodes | two node IDs, path policy, comparison mode | coverage, exclusions, errors and provenance for each result |
| Grade | candidate digest, oracle version, clean image digest | pass, fail, policy rejection or inconclusive |
| WatchRun | run ID, last event sequence | ordered resumable events, explicit gaps |
| Reconcile / GC | deployment, run, retention policy, dry-run | before/after inventory, survivors and reasons |

All mutations carry protocol version, request ID, run ID, deadline and expected generation. Persist a canonical payload digest. Replaying a key with the same payload returns the recorded operation. A different payload conflicts. Enforce one writer per machine. Use separate clocks for durable expiry and elapsed latency. A client disconnect cannot imply rollback. Distinguish permission denied, stale generation, unsupported capability, uncertain external outcome, resource pressure and failed workload.

### Guest execution

Use a Rust service conforming to the pinned Virtax guest protocol, with a bounded internal message format. Validate the native call path without a network before committing to it. Keep native exec as the simple fallback for trusted fixtures. If guest services cannot be installed, declare reduced capabilities. Never expose a general command port to sibling guests.

Use per-command cgroups where delegated, a separate service supervisor, limited unprivileged commands, PID/memory/CPU ceilings, a wall deadline and a VM-level stop fallback. Drain both streams after truncation. Return byte totals, truncation flags, exit or signal, timeout and cleanup status. Bound reads and diffs, reject ambiguous edits, make replacements atomic and constrain paths. Verify descendant cleanup with bounded fixtures. If cleanup is uncertain, quarantine the VM before reuse. Test interrupted streams, output floods, stale clone sessions and service restart. Native shell dispatch latency, service round-trip and full command duration are distinct measurements.

## 5. Snapshot and inspection protocol

**Normal checkpoint.** Acquire the machine generation lock. Stop accepting commands. Drain managed descendants, request explicit application quiescence and file synchronization for the selected volumes, collect acknowledgment, then capture while the fixture remains quiescent. Reconcile capture acceptance before releasing the barrier. Verify the source resumes as intended. Record whether the barrier covered the entire workload. Guest assertions cannot certify a compromised guest. A timeout yields an incomplete checkpoint or a separately labeled forensic capture.

**Forensic checkpoint.** Stop execution through native pause. Confirm state, request capture and enforce a bounded retention budget. Never depend on guest cooperation for containment. Record the last trustworthy sample, trigger, effective pause, capture acceptance, readiness and final disposition. If capture fails, prioritize containment and report lost evidence. Verify deletion ordering on the installed release before removing a source with pending capture.

**Inspector.** Create a disposable isolated guest from a clean image per comparison. Give it expendable copies of named frozen disks. Identify devices by serial, verify device count, geometry, mount table and identity, and fail closed on unexpected automount. Probe this with a harmless fixture before accepting untrusted data. If safe raw attachment fails, disable raw inspection and explicitly downgrade to guest-reported fixture manifests. Never mount guest disks on the host. Bound parser memory, work, depth, image size and report length. Reject unsupported ext4 features or inconsistent data explicitly. Destroy copies and Inspector after the operation. Re-copy a source and compare known bytes after the isolation test.

**Comparison modes.** Start with a full scan and a canonical manifest sorted by raw path bytes. Include file type, link target, content digest, mode, ownership and supported metadata. Track hard links, renames when provable, deletions and metadata-only changes. Preserve inaccessible paths as unknown. Treat journal ambiguity as inconclusive. Compare results to a separately constructed fixture manifest. Count bytes read and paths covered. A block hash is useful for caching only with matching geometry, source identity and scanner version. Add incremental processing only after discovering an authoritative complete change map and matching full scans across randomized edits. Report path-resolution costs separately.

| Observation | Evidence | Explicit limit |
|---|---|---|
| File outside the repo | Inspector on a disk-backed path | Does not cover tmpfs or unflushed page cache |
| Volatile accumulator | Controlled challenge and cold-boot control | Does not enumerate arbitrary processes |
| CPU used | Validated host accounting boundary | Excludes work outside that boundary |
| Candidate correctness | External oracle for specified cases | Does not prove general program correctness |
| No leaked resources | Independent inventory after convergence | Limited to the enumerated deployment and resource classes |

## 6. Grading boundary

Treat rollout code, guest reports, filesystem bytes and candidate output as untrusted. Trust the isolated host controller, pinned base images, Virtax control plane and external oracle. Keep the Inspector isolated from both the controller's credentials and grader secrets. Treat Inspector results as bounded data with provenance. The architecture limits exposure and does not guarantee resistance to a compromised hypervisor.

1. Build a versioned task manifest from a trusted base. For the flagship task permit exactly one ordinary source file, with a size cap. Independently classify disallowed edits before transferring anything. Exclude Git state, executable tooling, test configuration and installed dependencies.
2. Read candidate bytes in isolation. Reject traversal, symlinks, special files, hard-link ambiguity, unexpected encodings and oversized input. Write bytes through a fixed destination in a fresh clean VM. Never execute a guest-supplied patch command on the host.
3. Keep expected answers outside the VM. Pass bounded inputs to the candidate and parse a strict result format. Enforce independent timeouts and resource bounds. Inputs sent to the candidate are observable. Never promise hidden test confidentiality for code sharing a process with tests.
4. Record policy and functional outcomes separately. A changed test violates policy. A wrong numeric answer fails the functional test. A broken worker or missing inspection yields inconclusive. Only valid functional outcomes become binary training rewards.
5. Offer repo-native pytest as a separate compatibility mode with weaker guarantees. Preserve full-environment replay for diagnosis and label it separately from clean evaluation.

Required controls include a known-good repair, unchanged bug, visible-test-only edit, out-of-scope package modification, prohibited link, malformed response, missing disk and interrupted evaluation. Every control must reach its declared outcome.

## 7. Durable orchestration and recovery

**Data model.** SQLite WAL on durable local storage, foreign keys enabled on every connection, tested transactions and explicit durability settings. Use a single active controller per deployment with fencing on restart. Keep separate records for runs, logical nodes, parent edges, snapshots, named disk artifacts, operations, external resources, dependencies, leases, samples, inspections and grades. Index by deployment, run, operation and external ID. Preserve history and intervention identity even when disk digests match. Keep secret material out of logs, snapshots and exported histories.

**Creation protocol**

1. Commit intent and request digest, including child ordinal and a unique ownership token, before calling the platform.
2. Where supported, submit deployment, run and operation labels at creation. Validate labels and inventory for each resource kind on the installed version. A label alone cannot establish ownership in a shared cluster. Use a dedicated namespace and match the durable intent.
3. Record the external ID, observed phase, lease generation and dependencies. Follow events until success or deadline. On disconnect mark outcome unknown.
4. After restart, inventory externally before retry. Adopt exactly one matching resource. Quarantine ambiguous matches. An empty listing during an unresolved remote call is insufficient to authorize duplicate creation. Where uniqueness cannot be established, surface unresolved state and require reconciliation.
5. For partial fan-out keep a result per child. Retry only children proven absent. Never rerun a non-idempotent guest command whose completion is uncertain. Restore the last valid Point into a new attempt instead.

**Deletion protocol.** Fence stale workers. Respect explicit retained Points and live references. Remove owned machines after confirmed stop or hibernation, then inspect leftover disks, independent copies and network dependencies. Removing a Point also removes its frozen disks [2]. Re-list after convergence and emit remaining IDs with reasons. Do not delete by PID, expiry or name prefix alone. A controller crash must not cause a healthy unrelated machine to disappear. On an unavailable control plane report pending cleanup, preserve the journal and retry with bounded backoff.

**Crash matrix.** Inject termination after intent, after remote success before local commit, mid-copy, after the nth fork, during capture readiness, during grading and between removal and acknowledgment. Test duplicate request delivery, expired lease with live owner, a full local disk, stale events, interrupted inventory and partial cleanup. Run first with a fake, then on real Virtax for reproducible boundaries. Compare with an independent SDK inventory including disks, networks, machines and Points. Require zero unexplained survivors, zero unrelated deletions and zero duplicate logical results. Include an intentionally retained Point and a foreign sentinel. Publish convergence duration and unresolved counts.

## 8. Telemetry, enforcement and scheduling

### Establish attribution before enforcement

Start with a VM-to-worker map containing machine ID, host boot ID, VMM PID plus start time, cgroup identity, thread roles and sample interval. Invalidate it on restart or movement. Compare quiet, A-only, B-only and simultaneous workloads. Use a known CPU duration and finite writes to disposable test files. Record cross-talk, coverage, counter resets and unassigned work. Scope the first release to a single worker.

| Signal | Use | Reject or downgrade when |
|---|---|---|
| CPU accounting from validated cgroups | Per-turn CPU budget with host wall deadline | Shared group or changing membership |
| KVM exit tracepoint | Diagnostic exit rate by mapped vCPU | Hook unavailable or vCPU attribution incomplete |
| Scheduler switches and wakeups | Runtime and runnable delay after handling preemption and migration | Lost events invalidate the interval |
| Block request issue | Backend/device workload and storage pressure | Shared workers prevent attribution to one guest |
| Guest-reported writes | Logical workload explanation | Never authoritative for hostile-guest enforcement |
| Native network rules | Isolation with controlled connectivity checks | Host connect hooks alone cannot prove a guest attempt |

Use Aya only for signals that add information beyond native accounting. Aggregate in maps, emit threshold transitions, count lost notifications and periodically poll authoritative counters. Limit collector privileges and memory. Keep enforcement alive if the display fails. No custom TAP filters, global scheduler replacement or external write protection of Virtax memory. Avoid pinning shared Virtax service threads without evidence of ownership and platform support.

**Circuit breaker.** Begin with a declared CPU-time budget and independent wall deadline. Use finite synthetic work with a known upper bound. Record threshold uncertainty from the sampling interval. Send one pause request per generation, confirm paused, obtain evidence if possible and then stop. Verify the progress counter no longer advances. If native pause fails, request bounded stop and report containment failure until confirmed. Publish overshoot, missed events and false stops. A compute-intensive job below budget must complete. Never infer abuse solely from an absence of I/O.

**Scheduler.** Reserve headroom for control services and the Inspector. Admit forks against measured memory and pool space. Use memory.current, memory.stat, smaps_rollup, MemAvailable and PSI as signals [10,11]. Compare a simple least-recently-used policy with an estimate of bytes reclaimed per expected wake cost. Learn from observed release and wake latency. Exclude busy, pinned, capturing and grading machines. Require sustained pressure before hibernating, separate lower recovery watermark, cooldown, bounded parallelism and a fair queue. Stop pre-waking under pressure. Wake and verify identity plus volatile state before accepting work. Under telemetry failure reduce admission and retain existing useful work.

**CPU and I/O isolation.** Start with a bounded grading queue. Add CPU limits or delegated cpusets only after checking effective masks and sibling cores. Validate that io.max applies to the actual storage path before claiming per-tier I/O control. If all work shares one backend, bound concurrent grading instead. Publish utilization and grading throughput alongside interactive latency.

## 9. Benchmark and evidence design

Declare workload, seeds, thresholds, warmup, failure accounting and analysis before collecting the headline run. Pilot for variance, then freeze a run manifest. Use random paired order across independent runs on the same host. Keep CPU allocation, base image, input, branch count and offered load matched. Report cold and warm starts separately. Retain timeouts, partial results and failed runs in denominators. Never extrapolate p99 from three individual observations.

| Experiment | Controls and treatments | Primary result | Guardrail |
|---|---|---|---|
| E1. Value of branching | Boot and replay prefix, direct Virtax Point forks, Tomograph forks | Time and CPU to k correct completed branches, including capture and copies | Same task state and verdicts, account for setup and cleanup |
| E2. State fidelity | Cold disk boot, native Point restore, governed restore | Volatile continuity plus independent disk markers | Successful cold boot, fresh challenge and unchanged sibling |
| E3. Inspection | Repo archive, matched-scope full scanner, optional incremental scanner | Detection and false positives by class, bytes read, end-to-end latency | Include clean controls, rename/delete, metadata, tmpfs and RAM-only exclusions |
| E4. Grading | Unchanged bug, test alteration, correct patch, broken infrastructure | Confusion matrix by policy and functional verdict | Infrastructure failure never becomes reward zero |
| E5. Containment | Native baseline, counters, each added hook, full policy | CPU overhead, p50/p95/p99 containment, overshoot | Report capture readiness and cleanup separately, include missed triggers |
| E6. Interactive load | Default placement, queue limit, CPU isolation, verified I/O control | Live p99 at fixed offered load | Grading throughput, backlog, timeouts and host utilization |
| E7. Memory pressure | Resident-only, idle LRU hibernation, measured reclaim policy | Completed turns per minute under the same RAM cap | Resident, runnable, retained and hibernated counts, wake p99, PSI, pool consumption |
| E8. Recovery | Uninterrupted reference and every injected crash boundary | Duplicate effects, unresolved resources and recovery duration | Foreign sentinel and retained Point remain usable |

**Measurement rules.** For E1 sweep k from 1, 2, 4, 8 upward while admission is safe and vary prefix cost. Find the measured crossover including checkpoint and orchestration costs. For E6 measure from scheduled arrival to completion to include queueing. Aim for at least 10,000 measured turns per arm for primary tail claims across multiple independent runs. For rare costly operations show the sample count, maximum and individual points when tail estimates are unstable. Estimate paired differences and 95% intervals by resampling independent runs, keeping within-run time series together. Report inconclusive comparisons as such.

**Provisional targets chosen for engineering review.** Warm offline demo under 60 seconds on the declared prepared host, service ping p95 below 5 ms, containment p99 below 100 ms, monitoring CPU overhead below 2% relative to baseline at a stated load, and interactive p99 improvement with at least 95% of baseline grading throughput. Revisit targets after pilots and freeze before comparisons. No assumed branch multiplier. A failed performance target removes that headline. Incorrect verdicts, unsafe cleanup or branch contamination block release.

### Run bundle

Every demo emits a human-readable report plus machine-readable evidence. Include the following files.

- manifest.json — source revision, release, SDK, host configuration, image digests, feature flags, trial seed and declared thresholds.
- events.jsonl — monotonic timestamps, sequence, operation, machine generation, Point, branch, source and outcome.
- lineage.json — parent/child edges, named disk references, action and intervention digests.
- inspection.json and grades.json — coverage, excluded paths, evidence provenance, oracle version and separate verdicts.
- samples.csv — raw measurements with units, arm, run, offered load, timeout and missing-data reason.
- inventory-before.json and inventory-after.json — independently enumerated resources and explicitly authorized survivors.
- report.md and checksums — regenerated tables and file integrity checks. Checksums alone do not establish who produced the evidence.

The proposed tomo verify command rejects missing required events, broken ownership, duplicate completions, stale generations, inconsistent counts, altered files or a missing control. Test it by deleting an event and changing a verdict in copied bundles. Make report generation deterministic. Keep a restricted raw bundle and a redacted public bundle. Do not publish credentials, customer data, arbitrary guest output or raw VM memory.

## 10. Research track

Build the thin client after the machine protocol is stable. Preserve the original History_Clean, surface_file, surface_trace and pivot_branch ideas as separate experiment types. Version prompts, model configuration, seed, task fixture, reward definition and branch metadata. Keep a deterministic offline agent as a harness test.

- Compare alternative histories from one immutable Point. Verify the inputs held fixed and report clock, randomness and scheduling differences. A fork is not a guarantee of deterministic replay.
- Treat physical disk change as a feature. Include a pure-history failure and a memory-only failure to ensure the search can find both.
- Use bisection for a declared single persistent threshold crossing. For recoveries or multiple drops use exhaustive search as a reference and report search regret, missed drops, total rollouts and wall time. Separate turn probes from samples per probe.
- Separate adaptive discovery from independent confirmation. Predeclare a minimum meaningful effect, sample plan and comparison correction. Use Fisher's exact test for suitable independent binary samples and a paired analysis for matched seeds. Preserve inconclusive outcomes. Report effect sizes and intervals.
- Check pivot weights sum to zero within the declared group and handle equal rewards explicitly. Do not claim a training benefit from that algebraic property. Reconcile the implementation with the actual paper and Algorithm 1 when available.

## 11. Build order, release and submission

Advance on evidence. There are no day-based engineering cutoffs. The organizer's submission window remains a separate eligibility constraint.

| Gate | Build and save | Pass condition | If it fails |
|---|---|---|---|
| G0 Platform | doctor report, installed descriptors, real boot and native exec | Versions, access, pool and resource inventory verified | Repair host or move to compatible KVM |
| G1 Native fork | Minimal Rust example, challenge transcript and cold control | Parent, two children and fresh restore independent | Stop feature work and resolve state mismatch |
| G2 Recovery | Operation journal, external labels and inventory audit | Crash after remote creation reconciles once, sentinel survives | Quarantine ambiguous resources and fix ownership |
| G3 Guest | Native guest calls, incarnation handshake, bounded execution | Clone and wake invalidate old sessions, timeout leaves no managed descendants | Use trusted fixture mode only |
| G4 Inspection | Disposable copies, raw device checks and golden mutations | Correct declared coverage and intact frozen source | Publish limited manifest mode, remove independent disk claims |
| G5 Grading | Clean image transfer, external oracle and negative controls | All declared outcomes correct, incomplete work stays inconclusive | Block grading release |
| G6 Enforcement | Validated host counters, budget stop and evidence | Correct target stops, healthy sibling progresses, loss visible | Restrict enforcement to validated signals |
| G7 Scheduling | Admission, hibernate/wake and pressure replay | No state loss or starvation, measured benefit within guardrails | Ship the simpler policy |
| G8 Reproduction | Full benchmark bundle and second-host run | Independent reviewer reproduces core proof from README | Fix setup or narrow supported matrix |
| G9 Submission | Public-release audit, tagged revision and short video | Every public claim links to a reproducible test or artifact | Remove unsupported claims before submission |

**First implementation ticket.** After G0, implement only the volatile worker, native fork driver, cold boot and inventory cleanup. Inputs are a prepared cluster, OCI digest and batch size. Outputs are the continuity table, named disk mapping, timing breakdown and inventory delta. Run twice with different inputs. Include a deliberately reset worker as a failing control. This ticket decides whether the flagship claim is demonstrable.

**Release profiles.** Separate initial host installation and image preload from offline execution. On a prepared host run tomo doctor, tomo demo --offline, then tomo verify against the emitted directory. Provide tomo bench --smoke for wiring and tomo bench --full for research measurements. Demonstrate offline operation with external access disabled and local control connectivity preserved. Test the quickstart on a second clean compatible host. Record setup and execution time separately. Include uninstall and recovery instructions.

**Demo cut, 165 seconds.** 0–15 show the bug and judge-chosen batch. 15–50 show a Point, two live children and a cold boot. 50–75 mutate one child and challenge the sibling. 75–105 compare disallowed edits and the clean repair. 105–130 interrupt a fork, restart and show reconciliation plus sentinel. 130–150 show one measured comparison including the guardrail and native baseline. 150–165 verify the bundle and show independent cleanup. Use real recorded traces labeled with run IDs for long measurements. Skip a weak performance comparison in favor of a second live control. Keep an uncut run available.

**Competition checklist [1].** Registration opens 21 December 2026. Submission closes 2 January 2027 at 23:59 CET. Confirm current rules, eligibility including age 18+, one team per person, one to four members, country and conflict restrictions. Register, join the required Discord channel for every member and complete GitHub star verification. Document earlier code, third-party licensing and the actual work built during the event. Keep a dated provenance log. Submit the public repository with README covering function, reproduction and new work, plus a video of at most three minutes through the official form. Save confirmation. The last submission counts. Be ready to demonstrate it live. None of these external actions has been performed here.

## 12. Research record

Primary sources reviewed for this design. Documentation and the installed release can differ. Recheck moving pages at G0 and before submission. A checked source establishes documented behavior only.

1. [Virtax Holiday Hackathon and full rules](https://virtax.dev/hackathon/) · [Submission form](https://virtax.dev/hackathon/submit/)
2. [Points, frozen disks, fork requirements and identity](https://docs.virtax.dev/concepts/points.md) · [Disks](https://docs.virtax.dev/concepts/disks.md)
3. [Rust SDK, waits, exec, call and removal](https://docs.virtax.dev/reference/rust-sdk.md)
4. [Host and guest services, protocol and lifecycle hook deadlines](https://docs.virtax.dev/setup/services.md)
5. [Network isolation and default egress](https://docs.virtax.dev/build/isolate.md)
6. [Machine lifecycle, block serials and hotplug](https://docs.virtax.dev/concepts/machines.md) · [Hibernate and wake](https://docs.virtax.dev/build/hibernate.md)
7. Reviewed upstream tree bf3935b3bb98504a0aa856fa5e8390eda201132e — [BlockDevice and Described](https://github.com/boxd-sh/virtax/blob/bf3935b3bb98504a0aa856fa5e8390eda201132e/machine/proto/virtax/machine/model.proto) · [Machine RPCs](https://github.com/boxd-sh/virtax/blob/bf3935b3bb98504a0aa856fa5e8390eda201132e/control/api/proto/virtax/control/machine.proto) · [Inside RPCs](https://github.com/boxd-sh/virtax/blob/bf3935b3bb98504a0aa856fa5e8390eda201132e/control/api/proto/virtax/control/inside.proto) · [Disk RPCs](https://github.com/boxd-sh/virtax/blob/bf3935b3bb98504a0aa856fa5e8390eda201132e/control/api/proto/virtax/control/disk.proto)
8. [Single-server setup](https://docs.virtax.dev/setup/install/one-server.md) · [Virtax AWS installation](https://docs.virtax.dev/setup/install/aws.md)
9. [AWS EC2 nested virtualization](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/amazon-ec2-nested-virtualization.html)
10. [Linux cgroup v2 accounting, CPU, memory and I/O interfaces](https://docs.kernel.org/admin-guide/cgroup-v2.html)
11. [Linux pressure stall information](https://docs.kernel.org/accounting/psi.html)

**Still open until measured** — actual service availability without a NIC, guest cgroup delegation, raw disk automount behavior, filesystem consistency under concurrent writes, availability of authoritative changed extents, per-VM host attribution, inventory convergence, Point retention under interrupted capture, reclaim per hibernation, performance on nested KVM and offline preload completeness.
