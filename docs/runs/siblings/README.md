# Which sibling used the CPU?

Two runs on the dedicated Virtax 0.1.21 lab found one Linux process holding a KVM VM descriptor and a vCPU descriptor per machine. **All four processes shared one cgroup with three additional processes.** Charging the group's usage to either sibling would assign it work from other machines.

## Confirmation trial

One tick is 10 ms of process CPU. These are CPU deltas over the entire observation window, including guest background work and exec overhead. They are neither percentages nor application-only timings.

| Workload | Parent | A | B | Cold control | Above threshold |
| --- | ---: | ---: | ---: | ---: | --- |
| Idle calibration | 3 | 3 | 2 | 2 | — |
| Quiet | 2 | 2 | 3 | 2 | Neither |
| A only | 3 | 14 | 1 | 1 | A |
| B only | 1 | 1 | 13 | 1 | B |
| Both | 0 | 11 | 12 | 0 | A and B |

After the pilot we chose a threshold of the largest idle delta plus three ticks, and a two-tick bound on disagreement between procfs and the POSIX process CPU clock. In the confirmation run the threshold was six ticks. The largest absolute disagreement across 20 comparisons was 14.6782 ms. Both counters rely on Linux accounting. The overlap check concerns host CLI calls. It cannot establish how much guest work ran simultaneously.

A simulated 60 ms CPU budget illustrates the risk. Even in the quiet phase, the group accumulated about 95 ms while each sibling used at most 30 ms by procfs. The [Rust regression](../../../crates/collector/tests/shadow.rs) feeds these group counters into the policy with synthetic identities. It requires an unattributed result in every phase. No live limits, pause requests or cgroup changes were applied.

## Limits of the measurement

The smoke test restored A and B from one Point and booted a disk-only control. It checked independent guest state before the paired workloads. Each active guest hashed a 96 MiB zero stream and wrote, hashed and removed a 1 MiB file. Inactive guests slept. File activity is part of the workload. We did not attribute backend I/O.

The collector inferred roles from one-at-a-time creation and reverse removal under a lab lock. Process aliases represent PID and start time within one host boot. Scope aliases represent cgroup directory inodes. Task aliases represent sets of thread IDs and start times. The public samples omit raw identities. They rely on the trusted collector and cannot prove continuous membership or an authoritative machine binding.

The confirmation trial **failed the full-lifetime stability condition**. The parent's task set changed between parent and A observations despite an unchanged thread count. The parent and B changed again by the first removal observation. No change appeared at workload sample boundaries. The pilot had thread counts only. Neither recording qualifies for enforcement.

## Replay

Run from the repository root with Python 3.10 or later.

```sh
python3 scripts/sibling_review.py
```

Replay checks pinned [pilot](pilot.json) and [confirmation](confirmation.json) bytes, lifecycle order, holder counts, counter continuity, sampled task changes, workload classification and clock differences. The checker describes these recordings and their specific shared scope. A different environment requires fresh qualification.

[Live procedure](../../../infra/#sibling-accounting) · [Performance plan](../../implementation/performance.md)
