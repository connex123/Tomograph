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
