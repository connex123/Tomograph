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
