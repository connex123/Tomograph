# Grade fresh disk copies with egress blocked

[Operator](../../../infra/review_grade.py) · [Guest driver](../../../adapters/virtax/src/bin/live/grade.rs) · [Isolation guard](../../../infra/review_offline.py)

## Live results

On December 31, 2026 the project team ran [c8998ff](https://github.com/connex123/Tomograph/commit/c8998ff93c19c9ce77ba0b6f9fc50d9c8f47eb5c) on a new Ubuntu 26.04 m7i.xlarge with nested KVM and Virtax 0.1.21. Each run prepared an approved source pair and an unbooted Python disk with network access. Egress was blocked before the first disk copy and stayed blocked through execution, teardown and verification.

| Seed | Fresh VMs | Original | Repair | Grade journal | Peak allocation |
|---|---:|---:|---:|---:|---|
| 338470221 | 4 | 1/9 | 9/9 | 59 events | 2 VMs and 3 disks |
| 2906417859 | 4 | 1/9 | 9/9 | 59 events | 2 VMs and 3 disks |

Each score was reproduced twice per seed. The first pair ran original then repair. The second pair ran repair then original. All four isolation checks passed in each run. The protected edit was refused during online admission. A separate host check verified two distinct run tokens, the four trial positions, 22 operations per journal and empty inventory. Both commands required a successful HTTPS probe after the outbound block was removed.

The evidence here is an operator report. The host verified the results locally and Systems Manager reported successful command completion. The private journals were not exported. This exercise covers fresh grading from a prepared disk. The [earlier failed import](offline.md#what-ran) still matters for a host that needs a new registry image after disconnecting. A continuous offline run starting before the source inspections and an independent operator's reproduction remain open.

## Reproduce on an exclusive lab

Use the [single-host setup](../../../infra/) on a disposable x86-64 Linux host running Virtax 0.1.21. This test temporarily drops outbound packets on the only physical uplink, including remote management. Use a local or detached session with out-of-band recovery. Keep other workloads off this host. Read the [network precautions](offline.md#reproduction). Install nftables, iproute2, systemd, curl and Python 3.10+. Disable swap and core dumps.

Build as an ordinary user from a trusted checkout. Follow the [toolchain setup](../../../adapters/virtax/PROOF.md#build) and set `PRIVATE_IP` to the host's private IPv4 address.

```bash
bash scripts/build_review_worker.sh --with-scanner
cargo +1.88.0 build --locked -p tomo
(cd adapters/virtax && TOMO_LAB_IPV4="$PRIVATE_IP" CARGO_PROFILE_DEV_DEBUG=0 \
  cargo +1.100.0 build --locked --features virtax-021,fault-drills --bin live)
```

Use the lab administrator for the network test. Put the matching `vx` on PATH, export `VIRTAX_API_KEY` privately and set `LAB_ROOT` to the shared private mode 0700 lab directory. Set `UPLINK` to the host's single physical default-route interface. Choose a seed from 1 through 4294967295.

```bash
ulimit -c 0
export LAB_ROOT
export VIRTAX_API="http://${PRIVATE_IP:?}:7400"
python3 infra/review_grade.py --live-disposable "${UPLINK:?}" --seed 338470221
```

## Where the network boundary falls

1. **Online preparation.** The operator collects fresh control and protected-edit inspections. It checks the approved sources, rejects the protected edit and reserves a grade request. The driver imports one pinned Python image into a disk that has never booted.
2. **Before boot.** The driver waits on a private Unix socket. The operator checks its process ID and user, compares SQLite with the journal and verifies that the only resource is the prepared disk. It installs the egress guard, requires an external HTTPS timeout and increasing drop counts, then checks the inventory again.
3. **Offline execution.** The driver creates two boot disks from the template and runs the original and repaired candidates in separate VMs. After removing the first pair and their disks it repeats the comparison in reverse order. It checks ownership before using the template and removes it last.
4. **Verification.** The operator checks all answers against the seeded cases, compares both rounds, verifies the inspection handoff again and checks for empty inventory twice. A second blocked HTTPS check must pass before the guard is removed. The operator requires restored external connectivity before publishing a result.

The firewall applies to the whole host. Drop counts include unrelated host traffic. Only the aggregate result belongs in a report. Keep the job tree, logs, API key and resource identifiers private. If a run fails, inspect the journal, inventory and guard state before taking further action. Running the command again starts a new job.
