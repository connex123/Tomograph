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

## One cent apart

[Save the offline challenge](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/siblings/ledger.html) as `ledger.html` and open it in a modern browser with Web Crypto support. Try **Add 1¢ to B**, then **Copy A to parent**. The first edit breaks only B's digest. The second breaks only the parent check. **Original entries** restores all three matches.

The page regenerates a deterministic workload locally. These are the expected totals for account 42, calculated from the public posting formula.

| Ledger | Posting 1,001 | Balance | Expected digest prefix |
| --- | ---: | ---: | --- |
| Parent | None | $76.29 | `1fb2e76a80e3` |
| A | +$7.00 | $83.29 | `dad2041024d4` |
| B | −$3.00 | $73.29 | `18adad90599a` |

For a second calculation run `python3 scripts/e1_prefix.py --rows 1000` from the repository root. This creates temporary SQLite databases and compares replay with backups. The browser hashes the ordered rows directly. Run `python3 scripts/check_ledger_browser.py` with Chromium and Playwright installed to compare both calculations and test the edits.

### Reported live result

Three version 1 runs of [the pinned lab driver](../../../adapters/virtax/#placement-demo) at revision [4762613](https://github.com/connex123/Tomograph/commit/4762613) passed on one dedicated Virtax 0.1.21 host. Each run prepared a 1,000-row parent, restored two guests from its Point and checked the parent again after the two writes. The driver compared four machine inventories and checked the assigned worker twice. The on-host [verifier](../../../scripts/placement_review.py) recomputed all four digests for each run. Separate CLI inventory checks found zero machines, disks, networks and Points after teardown.

The recordings remain private on the lab volume. The browser demonstrates the workload and deliberate edits. It cannot prove where the workload ran. Matching placement samples do not prove continuous placement, host process identity or exclusive CPU attribution.

### Why the final reads matter

Version 1 recorded A's ledger before B wrote. A delayed overwrite of A could leave both initial write receipts and the final parent check correct. Version 2 opens both guest ledgers read-only after B commits. It checks each branch against its original expected rows and digest, then checks the parent. The [one-cent regression](../../../scripts/test_e1_guest_review.py) reproduces this failure locally. The [private journal verifier](../../../scripts/check_native_ledger.py) checks that each read used the correct machine. Historical v1 recordings cannot demonstrate these final reads.
