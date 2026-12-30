# Same guest, different host process

After B woke from hibernation, Virtax reported the same machine on the same worker. The guest returned the same boot ID and the same value from memory. **The original KVM process had disappeared.** A new process was holding the VM. Reusing the previous CPU sample would mix two process lifetimes.

The [first recording](restart.json) covers pause, restart and replacement. The [second recording](wake.json) repeats the trial with a hibernation cycle. These are live Virtax 0.1.21 observations on one dedicated host. The table uses aliases from the second run only.

| B after operation | Machine | Guest boot | Memory value | KVM holder | Disk marker |
| --- | ---: | ---: | ---: | ---: | --- |
| Initial | 1 | 1 | 0 | 2 | B |
| Pause and resume | 1 | 1 | 0 | 2 | B |
| Hibernate and wake | 1 | 1 | 0 | 4 | B |
| Stop and start | 1 | 2 | 1 | 5 | B |
| Remove and recreate on retained disk | 2 | 3 | 2 | 6 | B |

A completed seven ordered memory updates in the first run and nine in the second. These include updates while B was paused, stopped and absent, plus one during hibernation in the second run. The probe read A's previous value, wrote the next marker and read it back. A retained its boot, machine, KVM holder and disk marker. These are discrete checks and cannot establish continuous availability.

## Can A complete transactions while B is paused?

One additional [controlled lab trial](../../../../infra/#sibling-transactions-during-a-controlled-pause) passed. A processed 128 signed transactions before B paused, 128 during the pause and 128 after resume. A carried four balances across the three batches. The [collector](../../../../infra/sibling_work.py) checked each guest result and a separate file read. The [offline verifier](../../../../scripts/work_review.py) recomputed every cumulative balance on the lab host. All four resource inventories were empty after teardown.

The recording remains private on the lab volume. This is a reported lab result. The two public recordings below cover marker updates only. The [public tests](../../../../scripts/test_work_review.py) use synthetic batches over the recorded wake lifecycle. They demonstrate replay checks independently of the private trial.

The pause came from the lab driver using a creation receipt. The trial establishes sampled sibling progress. It does not establish a safe CPU-triggered intervention, continuous service or an authoritative process binding.

## Replay the evidence

From the repository root on Linux with Python 3.10 or later, run

```sh
python3 scripts/identity_review.py
cargo test --locked -p tomo-collector --test guard
```

Python checks both file digests, ordered observations, expected transitions, counter continuity within holder lifetimes, sibling progress and empty final holder sets. The [Rust test](../../../../crates/collector/tests/guard.rs) uses the recorded holder aliases and controller epochs assigned in the test. A sample from before hibernation arrives after the new binding. The guard rejects it as stale. It also rejects the current shared cgroup as unattributed. Separate synthetic cases exercise delayed pairs, recovery, migration, sample loss and expired advice.

## Scope

The [live probe](../../../../infra/identity_probe.py) read control-plane identity and placement on either side of guest checks. It inferred holder identity by observing one-at-a-time starts and removals under an exclusive lock. Raw machine IDs, worker names, boot IDs, memory values and PID/start-time pairs remain private. The recordings depend on that collector. They cannot establish an authoritative mapping between a machine and a host process.

The lab script issued the pause using the exact B creation receipt. CPU measurements never triggered an action. Automatic enforcement remains disabled. Cross-worker migration has only synthetic coverage. See the [live procedure](../../../../infra/#machine-identity) and [shared cgroup results](../).

## Kill the controller between identities

Run from the repository root on Linux. The test starts and kills only disposable local child processes. No cloud credentials are needed.

```sh
cargo test --locked -p tomo-controller --test epoch_crash
cargo test --locked -p tomo-journal --features fault-drills
```

The [crash harness](../../../../crates/controller/tests/epoch_crash.rs) waits for an explicit signal from each writer, checks that another writer cannot open the same slot, then sends SIGKILL and verifies the exit signal. Each writer holds a real SQLite journal. An epoch is the increasing number the controller assigns to one validated machine binding.

| Interruption | Expected after recovery |
| --- | --- |
| A CPU advisory is waiting to be read | No advisory survives. A delayed sample pair is refused. |
| The old epoch is retired, before replacement | Recovery stays unbound. The old observation receipt cannot issue another epoch. |
| A replacement already has pending advice | Recovery retires the replacement as well. A fresh receipt is required even for the same machine. |
| Three successive deaths using the recorded resume, wake and restart | The fourth writer reaches replacement at epoch 4. Each earlier receipt and sample is refused. |

The first three cases use synthetic exclusive counters so the test can verify that one fresh advisory still works exactly once. The fourth derives receipts from the recorded observations in wake.json. It keeps the shared group unattributed throughout. Together these cases exercise six real writer deaths per run. The Virtax observations were collected earlier. No VM was interrupted by these tests.

The journal tests additionally force SQLite commit failures during issuance, retirement and recovery. They check missing history, generation exhaustion and an incomplete database. This covers controller process loss on a stable local filesystem. It does not establish safety after restoring an older database snapshot or losing the database and its WAL. See the [storage contract](../../../../crates/controller/#durable-advisory-identity).

## Two controller deaths during a live hibernation cycle

In a separate [Virtax 0.1.21 recording](epoch.json), B woke with its original guest boot ID and memory value. Its KVM holder changed from alias 2 to 4. Two controllers died before checking the outcome of their commands. **The third writer rejected B's old CPU sample and issued no pause advice.**

| Writer | What it observed and did | Outcome |
| --- | --- | --- |
| 1 | Verified B was running, issued and retired epoch 1, then requested hibernation | SIGKILL after CLI success |
| 2 | Reopened the journal, confirmed B was hibernated with no worker, then requested wake | SIGKILL after CLI success |
| 3 | Reopened the journal, confirmed B was running and checked guest and host state | Rejected the old receipt, issued and retired epoch 2, exited successfully |

A completed all nine progress checks in the surrounding lifecycle test. Its in-memory counter advanced from 3 to 4 during the hibernated observation and to 5 after wake. The new CPU sample still described shared cgroup usage. The guard refused to assign that usage to B.

### Replay locally

From the repository root, run the offline verifier with Python 3.10 or later.

```sh
python3 scripts/epoch_review.py
```

The [verifier](../../../../scripts/epoch_review.py) checks the pinned bytes, observation order, host monotonic timestamps, process exit statuses, journal generations, epoch retirements and recorded guard verdict. The [exporter](../../../../infra/epoch_export.py) checked the private SQLite database against the two observation digests and B's creation receipt before publishing the summary. The raw database and provider IDs stay private.

The [supervisor](../../../../infra/epoch_supervisor.py) killed each of the first two [writers](../../../../crates/controller/examples/epoch_worker.rs) after the CLI returned success and before that writer queried the resulting phase. The provider may already have completed the operation. The supervisor survived and retained the lab lock. This test covers those two interruption points on one host. It cannot establish when the provider completed the operations, authenticate the collector independently or prove recovery from loss of the supervisor. No CPU threshold controlled a VM.

[Live procedure](../../../../infra/#live-controller-recovery)

## When the supervisor dies too

What if the process responsible for recovery also dies before it can save the outcome? In [a separate live run](supervisor.json), Tomograph lost two supervisors and two Rust writers during one hibernate and wake cycle. The third supervisor verified that B was already running before launching the final writer.

| Elapsed from first supervisor launch | Observation |
| ---: | --- |
| 81.846 ms | The first writer reported CLI success for hibernate. |
| 84.377 ms | Both the first writer and its supervisor had died by SIGKILL. |
| 227.426 ms | The replacement supervisor confirmed B was hibernated. |
| 250.919 ms | The second writer launched and independently checked B before requesting wake. |
| 627.582 ms | Both the second writer and its supervisor had died by SIGKILL. |
| 686.258 ms | The third supervisor confirmed B was running on the expected worker. |
| 711.774 ms | The final writer launched. |
| 1272.442 ms | The final writer reported recovery after rejecting the stale sample and the reused receipt. |

A completed nine ordered updates across the surrounding lifecycle drill. The new CPU sample still represented a shared cgroup, so the controller withheld pause advice. Times come from one Linux host's monotonic clock. They describe when the harness observed events in this run, without establishing typical recovery latency.

### Verify the sequence

From the repository root on Linux with Python 3.10 or later, run

```sh
python3 scripts/supervisor_review.py --timeline
```

The [verifier](../../../../scripts/supervisor_review.py) checks the pinned recording, each supervisor's lifetime, the order of provider checks and writer launches, the nested VM evidence and the two retired epochs. The private export also checked the slot and observation digests against SQLite.

The [outer harness](../../../../infra/supervisor_loss.py) kept the lab lock and measured exits. It killed each supervisor after that supervisor had killed and reaped its writer, before the supervisor persisted a completion. Replacement supervisors chose the next operation using durable reservations and intents. They checked the pinned machine receipts and executable, waited for B's expected phase, then read its identity and placement. The measurement pipe supplied no recovery decisions.

The CLI returned success before each cut. A provider transition may already have finished. This drill does not cover host failure, loss of the outer lock or an orphaned writer still capable of dispatch. The [local tests](../../../../infra/test_sibling_epoch.py) check CLI call counts with a simulated provider and stop on changed targets, missing intents, placement drift or unknown state. Independent provider-side request counts were unavailable in the live run.

[Run the disposable supervisor drill](../../../../infra/#supervisor-loss-after-dispatch)

## When the writer outlives its supervisor

A dead supervisor can leave a writer capable of changing a VM. In this [separate Virtax 0.1.21 run](orphan.json), the witness killed each supervisor after the writer saved its intent and before it issued the command. The writer inherited an exclusive Linux file lock on the run directory. A competing supervisor opened the same directory independently and had to return busy before reading the recovery state.

The witness then released the original writer. It checked B's placement again and successfully issued the command. A second contender still had to return busy. The witness used a pidfd to kill the adopted writer and waited for its exit. Only then did a replacement acquire the lock and check B before starting another writer.

| Operation | First refusal | CLI success observed | Second refusal | Writer reaped | Replacement confirmed |
| --- | ---: | ---: | ---: | ---: | --- |
| Hibernate | 31.103 ms | 44.205 ms | 85.604 ms | 85.842 ms | Hibernated |
| Wake | 29.398 ms | 42.169 ms | 86.184 ms | 86.549 ms | Running |

Each row starts at the observed death of its own supervisor. These are observations from one host, not latency estimates. A completed nine ordered updates over the full lifecycle. The final writer rejected the stale sample and the reused receipt. CPU attribution remained shared and automatic enforcement stayed disabled.

Run `python3 scripts/orphan_review.py` to check the recording digest, both orderings, replacement checks and nested lifecycle evidence. The [local tests](../../../../infra/test_sibling_epoch.py) also change placement between intent and release and verify that no mutation follows.

The [drill](../../../../infra/#supervisor-loss-before-dispatch) requires cooperating supervisors using the same directory and a surviving witness holding the lab lock. It does not establish provider-side request counts, recovery during an in-flight CLI call, or safety across hosts.

## When only the Virtax command survives

Killing a writer does not cancel its child process. In a [separate Virtax 0.1.21 recording](cli.json), the writer launched the real `vx` command for B. The witness stopped the CLI with SIGSTOP and verified its stopped state and parent. It then killed and reaped both the supervisor and the writer. The CLI was still alive, adopted by the witness.

A new supervisor tried to acquire the run directory lock. It returned busy both times. The witness resumed each surviving CLI and waited for a successful exit. Only then did the next supervisor acquire the lock and check the original machine's identity, phase and placement.

| Event after the observed CLI stop | Hibernate | Wake |
| --- | ---: | ---: |
| Supervisor reaped | 1.110 ms | 3.167 ms |
| Writer reaped | 1.256 ms | 3.396 ms |
| Takeover refused | 30.282 ms | 33.874 ms |
| Resume requested | 30.283 ms | 33.875 ms |
| CLI exited successfully | 34.991 ms | 38.887 ms |
| Replacement confirmed B | 185.908 ms | 103.994 ms |

Each column uses its own monotonic clock origin. In this profile the first two writer markers mean the witness observed a stopped CLI. The final marker still means recovery completed. These timings describe one run. A made nine ordered updates over the surrounding lifecycle. CPU enforcement remained disabled.

Run `python3 scripts/cli_review.py` to verify the pinned recording, event order, fresh provider checks and nested lifecycle. The [local fixture](../../../../infra/test_sibling_epoch.py) also checks that a CLI error after mutation and a placement change after success both stop advancement without a retry.

The [live drill](../../../../infra/#when-the-virtax-command-survives-both-parents) exercises cooperating processes on one Linux host with the outer lab lock intact. The CLI inherits the run directory lock across exec. The stop occurs after process launch, with no observation of when the provider accepted the request. This leaves request counts, lost replies after acceptance and host failure unverified.

## When the writer never reads the result

What should a replacement do if the VM changed but the previous writer never learned whether its command succeeded? In this [Virtax 0.1.21 recording](reply.json), the replacement read the original intent and checked the same machine again before advancing.

Replay the verified timeline from the repository root with no AWS access.

```sh
python3 scripts/reply_review.py --timeline
```

| Event | Hibernate | Wake |
| --- | ---: | ---: |
| Witness observed CLI exit with status unread | 73.987 ms | 704.494 ms |
| Separate provider reads confirmed the new phase | 214.765 ms | 748.008 ms |
| Writer died after its supervisor | 216.103 ms | 751.459 ms |
| Witness collected CLI exit status 0 | 216.114 ms | 751.473 ms |
| Replacement independently confirmed the phase | 268.026 ms | 805.816 ms |

Both columns measure elapsed time from the first supervisor launch on one Linux host. The final writer reported recovery at 1276.147 ms. It rejected the stale sample and duplicate receipt. A completed nine ordered updates across the lifecycle. Automatic CPU enforcement remained disabled.

### How the result stayed unread

The writer saved an intent, launched the real CLI with its output discarded and parked before waiting. The witness used a Linux process handle to detect termination and checked that the exited child still belonged to the writer. It verified B's identity, placement and phase with separate Virtax commands. It then killed the supervisor and writer, adopted the exited CLI and collected its status. The replacement received neither the witness observation nor the exit status. It had to confirm the expected state from Virtax before reserving the next step.

The [local controls](../../../../infra/test_sibling_epoch.py) count CLI calls. A simulated exit code of 42 after mutation allowed recovery with one hibernate and one wake. A successful exit without a state change stopped the run. A migration between the witness check and the replacement check also stopped it.

The [live drill](../../../../infra/#lost-command-results) withheld the CLI result from the controller. It did not drop network packets or independently count provider requests. The outer witness and lab lock survived. This experiment cannot establish exactly-once execution by the provider.

## When the replacement cannot confirm the VM

The [previous experiment](#when-the-writer-never-reads-the-result) withheld each mutating command's exit status. This drill also withholds the machine lookup from two successive recovery supervisors after each writer dies. A successful wait alone cannot establish the machine's identity and placement.

The [completed Virtax 0.1.21 run](pending.json) recorded one hibernate and one wake across four failed recovery checks. Each replacement waited for fresh state before advancing. A completed nine ordered updates over the surrounding lifecycle.

| Pending action | CLI attempt | First refusal | Second refusal | Fresh confirmation |
| --- | ---: | ---: | ---: | ---: |
| Hibernate | 125.235 ms | 443.739 ms | 585.430 ms | 711.788 ms |
| Wake | 1381.060 ms | 1620.316 ms | 1751.544 ms | 1881.107 ms |

Times are offsets from the first supervisor launch on one host. Replay the pinned evidence offline from the repository root.

```sh
python3 scripts/pending_review.py --timeline
```

### What counts as an attempt

A [private CLI wrapper](../../../../infra/count_vx.py) records each hibernate or wake invocation for B before executing Virtax. The counter runs independently of the writer's intent files. The witness checks that failed recovery leaves the counter unchanged, the original intent intact and the next step unreserved. The [offline verifier](../../../../scripts/pending_review.py) checks both attempts against the writer lifetimes and all four recovery intervals against the nested VM observations.

The wrapper forwards the real read, checks the returned machine ID, discards the response and signals failure. The witness requires a fresh fault marker as well as the expected supervisor exit and an empty launch channel. A real provider failure or a changed placement on the final check stops the run. The [local tests](../../../../infra/test_sibling_epoch.py) exercise both cases.

### Interrupted trial

The first live attempt stopped after one hibernate invocation. The harness had mistaken routine progress output from `vx machine wait` on stderr for a failed protocol check. The VM was hibernated and the wake step remained unreserved. The operator matched the lab resources to the creation receipts and removed them. The revised harness keeps stderr in private logs and checks stdout for a writer launch. The interrupted trial contributes no counts to the completed run.

The [drill](../../../../infra/#missing-vm-reads-after-a-lost-result) counts invocations in the supervised process tree. It cannot see retries inside the CLI or establish exactly-once processing by Virtax. The missing reads are injected and the lab lock stays held.

## When the lab lock holder dies

The earlier experiments kept an outer witness alive. In this [separate Virtax 0.1.21 run](witness.json), that process died twice. Each new witness opened the original lab lock file independently and reconstructed the next action from private files. The CLI counter recorded one hibernate and one wake.

Replay the verified timeline offline from the repository root.

```sh
python3 scripts/witness_review.py --timeline
```

| Witness | Lock verified | What the replacement confirmed | Contender refused | Witness exit |
| --- | ---: | --- | ---: | ---: |
| First | 31.631 ms, inherited | Initial operation | 432.003 ms | SIGKILL at 434.796 ms |
| Second | 466.930 ms, reopened | B was hibernated at 599.790 ms | 1445.345 ms | SIGKILL at 1448.196 ms |
| Third | 1479.484 ms, reopened | B was running at 1617.725 ms | 2482.341 ms | Normal at 2488.947 ms |

Times are offsets from the first witness launch. Each contender tried an independent open after the supervisor, writer and command had exited. This isolated the lock held by the witness. During the surrounding lifecycle A completed nine ordered updates. The final writer rejected the stale sample and duplicate receipt. Automatic CPU enforcement stayed disabled.

### What survived

The [measurement process](../../../../infra/witness_loss.py) and [shell](../../../../infra/witness-lock.sh) stayed alive but closed their copies of the lab lock. The measurement process recorded exit statuses and started each replacement with the same executable path and working directory. It supplied no operation, provider observation, fingerprint or previous command result.

Each replacement checked the lock device and inode, Linux boot ID, original machine receipts, worker binding and binary fingerprint. The reservations and matching intents identified the next step. The attempt log had to agree. A replacement supervisor then checked B through Virtax before starting another writer. The [local controls](../../../../infra/test_sibling_epoch.py) also replaced the lock file during a command and between owners. Both cases stopped before wake.

This [disposable drill](../../../../infra/#losing-the-lab-lock-holder) used one trusted host and a private directory. The witnesses died after their descendants exited. The replacement processes ran sequentially. Simultaneous restarts, a host reboot and provider-internal retry counts remain untested.

## When two replacements race

The [sequential trial](#when-the-lab-lock-holder-dies) started one replacement at a time. In this [live Virtax recording](race.json), two fresh processes competed after each of the two witness deaths. **One acquired the lock in each race. Neither loser issued a Virtax CLI call.**

| Pending operation | Winner | Gap between attempt markers | Winner CLI calls | Loser CLI calls | Fresh VM observation |
| --- | ---: | ---: | ---: | ---: | --- |
| Hibernate | 2 | 2.725 µs | 16 | 0 | Hibernated |
| Wake | 1 | 5.232 µs | 15 | 0 | Running |

The per-contender logs include reads and guest probes. The independent mutation counter across the whole lifecycle recorded one hibernate and one wake. A completed nine ordered updates. Times come from the same host's monotonic clock immediately before each process tried to acquire the lock. They measure scheduling in this run, not lock latency.

Replay the pinned timeline from the repository root without AWS access.

```sh
python3 scripts/race_review.py --timeline
```

### How the race worked

1. The [driver](../../../../infra/race_loss.py) started both contenders without an inherited lock. Each ran a local control through its [own logger](../../../../infra/audit_vx.py) before announcing readiness. That control never contacted Virtax.
2. One write released both contenders through a shared pipe. Each attempted to open and lock the existing file independently. The kernel decided ownership.
3. The winner held the lock until the driver observed the other process exit busy with an empty call log after its control. Only then could the winner start recovery. The driver supplied no VM phase or operation.
4. The winner reconstructed the pending operation from disk, checked B's identity and placement through Virtax and advanced. The [verifier](../../../../scripts/race_review.py) checks the timing, winner identity, loser exit, fresh reads and agreement with the separate wake counter.

The [local tests](../../../../infra/test_sibling_epoch.py) compare logged calls with the simulated provider and stop on placement drift. Ten additional local repetitions exercised 20 races. The first contender won eight and the second won twelve. These are separate from the two live races.

The [disposable drill](../../../../infra/#concurrent-replacement-witnesses) tests cooperating processes on a single Linux host. The winner waits for the loser to exit, so this run does not exercise an unrestricted winner proceeding while a delayed contender is still alive. CLI logs cannot count retries internal to Virtax.

## When the first process to start acquires the lock last

A replacement started while B was hibernated. By the time it acquired the lock, another process had already woken B and died. In this [live Virtax recording](delayed.json), the delayed process confirmed B was running and finished recovery **without a second wake**.

| Elapsed time | Event |
| ---: | --- |
| 388.837 ms | The delayed process launched and paused before trying the lock. |
| 571.774 ms | The other two contenders were released together. |
| 572.003 ms | One verified ownership and could proceed immediately. |
| 577.225 ms | The other exited busy without calling Virtax. |
| 725.194 ms | The winner confirmed B was hibernated. |
| 1494.325 ms | The counter recorded the only wake attempt. |
| 1647.275 ms | The witness observed B running. |
| 1686.847 ms | The wake owner died. |
| 1687.295 ms | The delayed process verified ownership. |
| 1841.032 ms | A fresh wait and lookup confirmed B was running. |
| 2828.665 ms | Recovery finished. |

Times are offsets from the first witness launch. The mutation counter recorded one hibernate and one wake across the full run. The delayed process made 15 CLI calls, including guest probes, with no hibernate or wake. A completed nine ordered updates.

### Inspect the handoff visually

[Download handoff.html](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/siblings/identity/handoff.html) and open the saved file in a modern browser with JavaScript and Web Crypto enabled. If the link displays source, save it with the `.html` extension. Everything runs locally. No account, server or VM is needed.

[![Tomograph timeline with the single wake highlighted, four process lanes, command log and event inspector](handoff.png)](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/siblings/identity/handoff.html)

1. Select the **Busy process** lane. It exited without calling Virtax.
2. Select **Delayed owner** and inspect the wait and lookup after takeover. Use the arrow buttons to step through events or drag the time slider. The wake marker uses the per-process CLI timestamp. The table above uses the earlier mutation counter timestamp for the same command.
3. Try **Duplicate wake**, **Busy process read** and **Early release**. Each highlights the edited event and explains the violated rule. **Reset** restores the original view. **Original JSON** always downloads the unmodified recording.

The [packager](../../../../scripts/package_handoff.py) runs the complete Python verifier before embedding the recording. The browser checks the embedded bytes against the pinned SHA-256 digest and runs the [handoff checks](../../../../scripts/handoff_engine.js) on each scenario. An embedded digest cannot independently authenticate the page itself or the original host.

From the repository root, rebuild with `python3 scripts/package_handoff.py` or check byte-for-byte freshness with `python3 scripts/package_handoff.py --check`. The Python and JavaScript parity tests use Node.js. The optional `python3 scripts/check_handoff_browser.py` requires Playwright and Chromium. It runs with network access disabled.

### Challenge the recording

Run from the repository root with Python 3.10 or later. No AWS access is needed.

```sh
python3 scripts/review.py --handoff original
python3 scripts/review.py --handoff duplicate-wake
python3 scripts/review.py --handoff busy-read
python3 scripts/review.py --handoff early-release
```

The original returns exit code 0. Each rejected edit returns 1. Add `--json` to get the verified baseline and verdict together.

The [reviewer](../../../../scripts/delayed_review.py) verifies the original digest and event sequence first. It then edits a copy in memory and checks the event sequence again. The duplicate wake replaces the delayed owner's last lookup with a wake at the same time. The other challenges add a lookup by the losing contender or release the delayed process before the previous owner exits. Each rejection gives a reason. These are offline edits, separate from the recorded events.

### Limits of the run

The [driver](../../../../infra/delayed_loss.py) controlled when the delayed process could try the lock. The competing winner could proceed without waiting for confirmation of the busy exit. In this run the busy exit still occurred before the winner finished its first VM check. The [local placement control](../../../../infra/test_sibling_epoch.py) simulated migration after wake and stopped the delayed process before a recovery reservation. Ten additional local repetitions passed, with the two competing positions winning four and six times respectively.

The [lab drill](../../../../infra/#delayed-replacement-after-wake) uses cooperating processes on one Linux host. CLI counts do not reveal internal provider retries. The run tests a delay before lock acquisition. It does not exercise a process suspended while holding the lock or a host reboot.
