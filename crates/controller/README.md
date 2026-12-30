# Local batch experiment

Run `tomo experiment --local results-local 17` on a trusted Linux host with mkfs.ext4 on PATH and /usr/bin/python3. The directory must be new. Sizes 2 through 1000 are accepted. Each experiment keeps four sparse 32 MiB ext4 images, their source trees, a SQLite journal, three individual grading records and report.json. Reserve at least 150 MiB. The output stays on the local host. The experiment creates no external resources.

1. Enqueue three grade jobs in a deterministic scheduler replay. A simulated 128 MiB workload ceiling permits one at a time. Advance on completion. The capacity input is synthetic and the reservation is logical.
2. Commit each intent and dispatch to SQLite. Populate a clean test filesystem from the fixed fixtures and compare it with the baseline using the userspace scanner. Check expected directory types, file content, mode and the source tree's link count. Link topology on arbitrary guest images remains unknown.
3. Run the grading policy before starting Python. With the changed visible test, require rejection and omit the trial. For the other two jobs execute the compiled-in fixture corresponding to the checked bytes under the trusted local subprocess harness. Only the batch size is configurable. The controller never passes image or report bytes as code.
4. Score all returned answers against the independent Rust oracle. Commit the response under the active generation and replay the same request key to check the stored reply. Failures interrupt the experiment. An incomplete directory is diagnostic evidence only. Start a new run in another directory.
5. Recheck the recorded claims before writing report.json. The original program must double-count the first ID on retry. The repair must keep the sum unchanged. A separate case checks distinct IDs with equal values.

## Check a closed experiment

Run `tomo replay --evidence results-local` after the writer exits. This reads the original v2 JSON files, checks a closed SQLite journal in immutable mode, rescans all four images and compares their full SHA-256 digests against the recorded jobs. The scanner checks both complete seven-path fixture trees, including unchanged files. Replay runs no candidate code and writes no results. Any mismatch exits with status 1 and no grade on stdout.

Keep the original JSON encoding and artifact names. Reformatting the files, adding duplicate keys or leaving SQLite sidecars prevents full replay. Preserve interrupted experiments for diagnosis. Do not delete sidecars to force acceptance. Source directories are staging inputs and are ignored during replay. Use a trusted directory with no concurrent writers. Consistency across local artifacts cannot establish authenticity against a coordinated rewrite.

See the [317-item comparison](../../docs/runs/grading/) for the original bug, changed test and repair.

Use `tomo replay results-local/report.json` to validate these specific controls, the simulated reservation sequence, the nine journal event records, reported change paths, changed file digests and recomputed grades. This report-only mode accepts v1 and v2 and reads only that JSON. It cannot authenticate origin or prove an arbitrary reported program ran. It does not reread disk images or SQLite. The independent Python integration test compares the actual SQLite replies and outbox to the exported report at both size boundaries.

The local process limits do not constitute a VM sandbox. Keep PATH, working directories and fixture sources trusted. This experiment has no live forks, CPU enforcement, hidden test guarantee, user-provided execution or automated resumption of interrupted trials. The journal crash tests exercise separate file-backed provider fixtures.

## Durable advisory identity

[DurableGuard](src/identity.rs) owns a dedicated single-writer SQLite journal and an in-memory shadow guard for one controller slot. The journal records the highest issued epoch, a fingerprint of each binding, a unique observation digest, and the writer generations that issued and retired it. It never restores CPU counters or pending advice.

1. Provision a new file once with `create` in a trusted private directory (0700). Use a stable nonzero 32-byte slot identifier. Store the slot identifier independently. After interruption call `recover` on that exact database. Recovery never creates a missing database.
2. Reconcile the provider and obtain a fresh authoritative observation. Supply its canonical digest and the corresponding binding to `bind`. The caller must verify freshness, identity and exclusivity. The library detects receipt reuse but cannot authenticate caller-supplied observations.
3. Tag samples with the returned epoch at collection. Use `observe` and consume a fresh advisory once via `take` under the controller lock. This library has no actuator.
4. Call `retire` before a provider transition or after the guard invalidates a faulty binding. Wait for success before continuing. On a storage failure stop, drop the writer and recover. A crash may consume an epoch without publishing it. Never reuse it.

Keep the file and SQLite sidecars together on a durable local filesystem with working advisory locks. After loss or rollback of that state, quarantine the slot. An independent monotonic witness would be required to detect rollback to a consistent older snapshot. Receipt history grows with each issuance. The controller currently retains it to reject replay.

[Run the SIGKILL campaign](../../docs/runs/siblings/identity/#kill-the-controller-between-identities)

## Local Linux budget drill

Run on Linux with procfs and pidfd support from the repository root.

```sh
cargo run --locked -p tomo-controller --example budget_drill
cargo test --locked -p tomo-collector --test budget
```

The [drill](examples/budget_drill.rs) starts two finite CPU workers and reverses their roles. It never accepts an external PID or workload. In one trial the target has an 80 ms process CPU budget. In another, no target CPU samples enter the policy and the 250 ms wall deadline applies. Both trials run with each target. A missing CPU charge appears as JSON null. Readings of the target after intervention are used to check containment.

The example uses Linux process user and system ticks, a process start time check and a pidfd opened for each owned child. The remaining binding fields are local labels. Only the target receives SIGSTOP. The supervisor verifies the stopped state and a stable CPU counter while the sibling advances by at least three ticks. It checks that polling cannot deliver a second breach, then terminates and reaps both workers. A parent-death signal protects against leaving a stopped worker behind if the supervising thread dies.

This exercises the [cumulative policy](../collector/#cumulative-budgets) on processes. CPU ticks measure scheduling progress, not useful guest work. The [live Virtax trials](../../docs/runs/siblings/) still lack exclusive per-VM attribution. Do not signal KVM holders based on this example. The following drills cover durable wall deadlines and a limited CPU sample. CPU-triggered recovery and full forensic capture remain open.

## Recover a wall deadline

[DeadlineGuard](src/deadline.rs) records one wall-clock pause request per dedicated journal. The owner must serialize the target's lifecycle, use a stable private directory, retain the original schedule outside the journal and use a single path per target generation. The request digest covers the machine, worker, generation, host boot and absolute monotonic deadline. Reopening the journal with any of these changed fails.

1. Create the journal once. A pending request survives a writer restart. Poll with fresh provider observations even when CPU samples are unavailable.
2. At the deadline, require the expected running incarnation. Commit the dispatch marker, then check again before making a single pause call. A changed precondition after the commit consumes the opportunity to dispatch.
3. If the reply is lost, reopen with `recover` and inspect the target. The controller never repeats a marked pause. A still-running machine remains uncertain. A crash between commit and the call can leave the operation unperformed.
4. Only a paused observation for the scheduled incarnation completes the journal. The receipt contains the observation time and a provider-supplied digest. Confirmation describes that observation. It cannot prove that the machine stayed paused or which actor paused it.

Run `cargo test --locked -p tomo-controller --test deadline_crash` for writer deaths before and after a simulated provider effect. Run the [local Linux drill](#local-linux-budget-drill) for actual child processes. In the wall-clock trials the drill signals an owned pidfd, discards the successful reply, reopens the journal and checks the stopped state. Its temporary journal is deleted after the trial. CPU-triggered trials still exercise the in-memory policy.

The provider must supply a fresh identity, reject moving targets and bind the action to that incarnation. The journal lock protects one file. It cannot exclude unrelated lifecycle writers, authenticate receipts or detect rollback of an entire database. Virtax 0.1.21 exposes placement but no authoritative machine-to-host-PID binding in its public machine record. Its pause request lacks an incarnation precondition. This implementation does not connect the deadline guard to Virtax.

## Retire a changed target

Both deadline controllers compare machine, worker, generation and host boot on every observation. A mismatch retires the plan even if the provider subsequently reports the original identity. This includes a capture returned after its cutoff. The controller checks the capture identity before considering escalation. A previously committed sample remains available through `snapshot()`.

The [identity check](src/deadline/fence.rs) disables the current writer immediately. Before reporting a mismatch it commits a terminal `target-retired` intent to the existing journal. Recovery verifies the marker against the plan digest and final event. A retired guard reports `is_retired()` and refuses further steps without calling the provider. Do not submit the marker to a provider. A timeout alone cannot establish a replacement. A dispatch marker still consumes its attempt if a later read times out.

The provider must return the actual observed identity and issue a new generation for each new process lifetime. It must enforce that identity when acting. A change between observations can be invisible. A crash before the retirement commit can also lose the observation. On a journal write failure, quarantine the plan and reconcile externally before recovery. Never rearm a retired plan by recreating its database.

The [deadline tests](tests/deadline_crash.rs) exercise 12 identity changes and kill a writer after retirement. The [containment tests](tests/containment_windows.rs) inject 59 changes during pause, capture and stop. These use simulated providers.

## Bounded escalation

Use [Containment](src/deadline/containment.rs) only when the owner explicitly authorizes termination. Create a separate journal with a fixed target and three increasing absolute times on the same host boot's monotonic clock. Keep the original plan for recovery. Poll `step` on a timer even after a paused or uncertain result.

| Window | Controller action |
| --- | --- |
| Before the deadline | Observe the scheduled incarnation. |
| Deadline to `stop_us` | Attempt pause once. Accept a diagnostic sample only between two matching paused observations before the cutoff. |
| `stop_us` to `expires_us` | Skip unfinished stages and attempt stop once, even if pause or capture failed. Verify exit by fresh observation. |
| From `expires_us` | Never dispatch a new action. A previously marked stop can still be confirmed by observation. Treat unresolved expiry as requiring operator review. |

Each action gets a durable dispatch marker before the provider call. A crash can consume that opportunity before the call starts. Recovery never retries a marked action. Check `snapshot()` separately from the final outcome. Only a committed 48-byte sample (observation time, receipt digest and CPU ticks) counts. A missing sample means there is a gap in the evidence.

The calls are synchronous. The adapter must bound call duration, enforce cutoffs, serialize lifecycle changes and keep the same target identity observable through exit. A blocked adapter can delay escalation. The journal cannot interrupt a call in flight.

```sh
cargo test --locked -p tomo-controller --test containment_crash --test containment_windows
cargo run --locked -p tomo-controller --example budget_drill -- --containment
```

The crash tests kill the controller against a simulated provider. The Linux drill alternates two owned children as targets and exercises normal capture, failed pause and failed capture. It withholds the stop reply and exit observation from the first writer, then reopens the temporary journal. The replacement checks pidfd readiness before reaping the target and verifies sibling CPU progress. The drill checks SIGKILL exit status and removes its temporary journal. It never signals a Virtax worker.

## Protect the last provider call

A VM can restart between a successful inspection and a pause. The [provider slot](src/deadline/slot.rs) serializes calls and replacement when a single process owns all lifecycle changes for one logical machine. Give each controller a shared reference to the same slot. Bind the provider to an immutable resource handle and retain the current generation outside this process. To replace the provider, supply the expected current target, the same machine with a strictly higher generation, and its new provider.

* If replacement wins, the slot rejects the old target before calling the new provider. The controller records retirement, even when the provider cannot return an observation.
* If an action wins, replacement waits for the call to return. The provider must enforce the cutoff after acquiring the lock and keep the effect bound to the original resource through completion. Never queue an action that will resolve the machine name again later.
* The slot rejects calls after a panic poisons its lock. Calls are synchronous. Bound provider work and avoid re-entering the slot. A permanently blocked call also blocks replacement.

Provider implementations now return `ProviderResult`. Use `IdentityChanged` for a definite conflict and `Io` for transport errors. Only the latter can be treated as a lost reply. A containment pause receives the exclusive stop cutoff. A wall-only pause receives `None`.

```sh
cargo test --locked -p tomo-controller --test provider_race
cargo run --locked -p tomo-controller --example budget_drill -- --replacement
```

The [concurrency tests](tests/provider_race.rs) place a second writer at six request boundaries. The [Linux drill](examples/budget_drill/replacement.rs) switches a logical machine between two owned child processes after the original plan's final inspection. Both children must advance by at least three CPU ticks after the rejection. The old journal must recover retired. A new plan must pause only the successor, confirmed after a lost reply.

This guarantee ends at the process boundary. It cannot cover external lifecycle writers, an unobserved scheduler migration or a remote API that only accepts a machine ID. Automatic Virtax actions remain disabled.
