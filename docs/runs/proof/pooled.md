# Recover, inspect and grade from two prepared disks

[Operator](../../../infra/review_pooled.py) · [Driver](../../../adapters/virtax/src/bin/live/disk_pool.rs) · [Copy verifier](../../../infra/pool_receipts.py)

## Public trial and offline replay

[Download and inspect the recording](portable/) from a separate December 31, 2026 run with seed `1327046951`. The operator ran [ab59838](https://github.com/connex123/Tomograph/commit/ab59838451b173f1ad1f1059ec5f297668a0f332) with Rust binaries built from [8c24a5f](https://github.com/connex123/Tomograph/commit/8c24a5f5ef4fbae70ae5428531d5e35fb99fad25). The Rust sources were unchanged between these commits.

Two earlier attempts stopped before the grading VMs booted. The external HTTPS probe returned curl code 7 instead of the required timeout (28). Both attempts were excluded. The revised guard drops outbound host IP traffic on the selected uplink before neighbor resolution and retains the device-level drop rule. The completed trial passed the timeout, counter, restored connectivity and empty inventory checks.

The operator verified 16 private replies and seven disk copies. Each 144-event branch recovered one lost checkpoint reply. The 59-event grading journal includes four fresh VMs. Both execution orders gave 1/9 for the original and 9/9 for the repair. The protected-test edit never entered grading.

The first export command failed for an undetermined reason. Repeating the export on the same closed records succeeded. Private replay and both public verifiers passed in an isolated network namespace. Only the redacted recording is published. Its consistency can be checked offline. The host isolation and cleanup claims rely on operator checks.

[Build and check the lab](#reproduction) before a new trial. A new run has its own identities and timings. To check the published bytes instead, run `python3 scripts/package_portable.py --check` from the repository root.

## Two earlier live trials

On December 31, 2026 the project ran [808b2d6](https://github.com/connex123/Tomograph/commit/808b2d612b3b2be9d37cfdc7506c25fd9cd98f25) twice on one disposable Ubuntu 26.04 m7i.xlarge with nested KVM and Virtax 0.1.21. Each trial prepared two source disks online. The physical uplink blocked outbound traffic before the first workload disk copy and remained blocked through checkpoint recovery, inspection, grading, verification and removal of the sources.

| Seed | Recovered checkpoints | Verified replies | Original | Repair | Protected edit |
|---|---|---|---|---|---|
| 270516823 | 2 | 16 | 1/9 | 9/9 | Rejected |
| 3918049721 | 2 | 16 | 1/9 | 9/9 | Rejected |

Each trial ran the original then the repair and repeated the comparison in reverse order. Four fresh grading VMs passed the isolation checks per trial. The host detected blocked external HTTPS probes and rising drop counters, then verified restored connectivity and empty inventory. A separate process checked that the two runs had different source, copy, history and handoff digests.

The first external verification command reported failure. The completed operator receipt, inventory and replay checks were present when inspected. Repeating the same verification against the closed records succeeded. The cause of the initial command failure is unknown. The second trial passed its first verification.

These are project-operated runs on one host. Systems Manager reported the outcomes of on-host assertions. The private evidence stayed on the host. Replaying the records can check consistency but cannot independently prove egress isolation or cleanup.

## What the host checks

The [four-boot experiment](disconnected.md) showed that Virtax can make writable copies after external access is blocked. This workflow keeps two source disks available through the [held checkpoint recovery](../branch-grade/held.md) and [grading](grading-offline.md) phases.

| Phase | Physical disks | Evidence |
|---|---|---|
| Online preparation | One BusyBox and one Python source | Pinned image references, disk creation receipts and inventory checks |
| Repair branch | One parent and two inspectors copied from BusyBox | Three copy receipts matched to a 144-event journal |
| Protected-edit branch | A separate parent and two inspectors copied from BusyBox | Three more receipts matched to a separate 144-event journal |
| Grading | One Python template copied from the source, then four fresh boots copied from that template | One source receipt and the existing 59-event grading journal |
| Cleanup | Both sources remain until the workload has been removed | Exact source-only inventory before removal, empty inventory afterward |

The 347 events describe the workload. Setup, source removal and the seven source-copy receipts are separate. In this build, `import_image` records the logical image pin. The driver actually calls the Virtax disk copy API and records the parent disk ID, new disk ID and role in `pool.jsonl`. The private verifier compares these records with SQLite and the JSONL journals. It rejects an unexpected source, missing copy, reused identity or mismatched role. A standalone workload replay cannot establish the physical source.

The driver checks that neither retained disk is attached to a VM. It checks each source by ID, name, label and readiness. Only these two disks are excluded from workload inventory. The reported peak and elapsed seconds cover grading and exclude source provisioning. The two retained sources add two disks to the grading peak.

## Reproduction

### Build and test without a cloud account

On x86-64 Linux with rustup, a C compiler and Python 3.10+, set `PRIVATE_IP` to the lab host's private IPv4 address. For a local build rehearsal only, use `PRIVATE_IP=10.22.0.10`. Run from the checkout root as an ordinary user. Do not supply an API key for this step.

```bash
rustup toolchain install 1.88.0 --profile minimal --target x86_64-unknown-linux-musl
rustup toolchain install 1.100.0 --profile minimal
bash scripts/build_pool.sh "${PRIVATE_IP:?}"
```

The [build script](../../../scripts/build_pool.sh) builds the pinned worker, scanner, grader and dedicated driver. The [local check](../../../infra/check_pool.py) confirms the compiled endpoint, exercises a protected-test rejection, checks both artifact hashes and tests the grading socket, write-once publication and SQLite WAL in a temporary directory. It makes no provider calls. Rebuild with the actual host address before a live trial. Rebuild without `disk-pool` before using the driver for other experiments.

### Prepare the live lab

Use the [disposable single-host setup](../../../infra/) with Virtax 0.1.21, nested KVM and empty inventory. Install the matching `vx`, nftables, iproute2, systemd, curl, util-linux and Python 3.10+. Disable swap and core dumps. Check direct HTTPS access to github.com. The host must have a single physical uplink and no other workloads.

**Blocking egress interrupts remote management.** Use a detached session with out-of-band recovery. Each of the two firewall tables has a separate six-minute systemd removal timer. If either guard expires before the final checks, the trial cannot confirm isolation.

As the lab administrator, use a trusted checkout and build. Set `PRIVATE_IP` again in this shell. Use the shared root-owned mode 0700 lab directory on a local filesystem supporting O_TMPFILE, procfs links, directory fsync and Unix sockets. Keep its resolved path short, for example `/var/lib/tomo`. All operators must use the same lock directory. Test it before supplying credentials.

```bash
umask 077
ulimit -c 0
export LAB_ROOT="${LAB_ROOT:?}"
export VIRTAX_API="http://${PRIVATE_IP:?}:7400"
env -i PATH="$PATH" python3 infra/check_pool.py "$LAB_ROOT" --endpoint "$VIRTAX_API"
```

### Run the trial

Provide `VIRTAX_API_KEY` through the private lab environment. Set `UPLINK` to the physical default-route interface. The operator repeats the local check under the lab lock before importing either source disk. The operator creates and supplies the source IDs itself.

```bash
SEED=1327046951
python3 infra/review_pooled.py --live-disposable "${UPLINK:?}" --seed "$SEED"
```

Keep stderr private. Save the directory names reported after **Private pool sources** and **Private branch job** for this invocation. Only a final `tomo.pooled.v1` result confirms that the operator verified the copies, removed both sources and observed restored connectivity. If the command fails, inspect inventory, firewall state and private receipts before any further action. A new invocation starts a new job.

## Replay without provider access

Before disposing of the lab, set `JOB` and `SOURCES` to the absolute paths of the recorded `branch-*` and `sources-*` directories under `LAB_ROOT`. Keep the same `SEED` and compiled grader. Run the following in the same administrative shell.

```bash
(
  set -eu
  cmp "${JOB:?}/sources.json" "${SOURCES:?}/sources.json"
  unshare --net env -i PATH=/usr/bin:/bin python3 infra/replay_pool.py "$JOB" "$SOURCES" --seed "${SEED:?}"
  unshare --net env -i PATH=/usr/bin:/bin python3 infra/export_pool.py "$JOB" "$SOURCES" --seed "$SEED"
  unshare --net env -i PATH=/usr/bin:/bin python3 infra/public_pool.py "$JOB/public.json"
  unshare --net env -i PATH=/usr/bin:/bin python3 -I -S scripts/verify_portable.py "$JOB/public.json"
)
```

Compare the history and handoff digests from all three replay results. Expect 347 events, 1/9 for the original, 9/9 for the repair and rejection of the protected edit. Only `public.json` is intended for public review. Keep the source receipts, journals, challenge material and provider identifiers private.

The [replay command](../../../infra/replay_pool.py) at [278c122](https://github.com/connex123/Tomograph/commit/278c12276886b82f42384ca2c046a845ce1f1a8f) ran in a new Linux network namespace with an empty environment except for PATH. Both matching jobs replayed successfully. For each trial, substituting the other trial's source directory failed. Increasing the expected seed by one also failed for each trial.

Replay verifies the original provider receipts, all seven source copies, the three journals, the private challenge answers and the exact grade request. It recomputes the scores in both execution orders. The input directories are private and are not included in the public repository.
