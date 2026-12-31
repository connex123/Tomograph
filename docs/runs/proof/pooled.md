# Recover, inspect and grade from two prepared disks

[Operator](../../../infra/review_pooled.py) · [Driver](../../../adapters/virtax/src/bin/live/disk_pool.rs) · [Copy verifier](../../../infra/pool_receipts.py)

## Public trial and offline replay

[Download and inspect the recording](portable/) from a separate December 31, 2026 run with seed `1327046951`. The operator ran [ab59838](https://github.com/connex123/Tomograph/commit/ab59838451b173f1ad1f1059ec5f297668a0f332) with Rust binaries built from [8c24a5f](https://github.com/connex123/Tomograph/commit/8c24a5f5ef4fbae70ae5428531d5e35fb99fad25). The Rust sources were unchanged between these commits.

Two earlier attempts stopped before the grading VMs booted. The external HTTPS probe returned curl code 7 instead of the required timeout (28). Both attempts were excluded. The revised guard drops outbound host IP traffic on the selected uplink before neighbor resolution and retains the device-level drop rule. The completed trial passed the timeout, counter, restored connectivity and empty inventory checks.

The operator verified 16 private replies and seven disk copies. Each 144-event branch recovered one lost checkpoint reply. The 59-event grading journal includes four fresh VMs. Both execution orders gave 1/9 for the original and 9/9 for the repair. The protected-test edit never entered grading.

The first export command failed for an undetermined reason. Repeating the export on the same closed records succeeded. Private replay and both public verifiers passed in an isolated network namespace. Only the redacted recording is published. Its consistency can be checked offline. The host isolation and cleanup claims rely on operator checks.

To reproduce the workflow, use the exclusive lab instructions below with seed `1327046951`. Select the matching private directories as described under [Replay without provider access](#replay-without-provider-access). Export to a new `public.json` inside the job directory and compare the verifiers.

```bash
python3 infra/export_pool.py "${JOB:?}" "${SOURCES:?}" --seed 1327046951
python3 infra/public_pool.py "$JOB/public.json"
python3 -I -S scripts/verify_portable.py "$JOB/public.json"
```

A new run has its own identities and timings. To check the published bytes instead, run `python3 scripts/package_portable.py --check` from the repository root.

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

Follow the [exclusive lab setup](grading-offline.md#reproduce-on-an-exclusive-lab) including the worker, scanner and grader builds. The host must be disposable with a single physical uplink. Blocking egress interrupts remote management. Use a detached session with out-of-band recovery. The six-minute systemd timer is a fallback. The operator cannot confirm success if the guard expires before the final checks.

Build the dedicated driver as an ordinary user.

```bash
(cd adapters/virtax && TOMO_LAB_IPV4="${PRIVATE_IP:?}" CARGO_PROFILE_DEV_DEBUG=0 \
  cargo +1.100.0 build --locked --features virtax-021,fault-drills,disk-pool --bin live)
```

Use the private lab environment and matching CLI as the lab administrator. The operator creates and supplies the source IDs itself. Rebuild without `disk-pool` before running other driver modes.

```bash
ulimit -c 0
python3 infra/review_pooled.py --live-disposable "${UPLINK:?}" --seed 270516823
```

Keep the source receipts, journals, challenge material and provider identifiers private. Only a final `tomo.pooled.v1` result confirms that the operator verified the copies, removed both sources and observed restored connectivity. If the command fails, inspect inventory and the private receipts before any further action. A new invocation starts a new job.

## Replay without provider access

The [replay command](../../../infra/replay_pool.py) at [278c122](https://github.com/connex123/Tomograph/commit/278c12276886b82f42384ca2c046a845ce1f1a8f) ran in a new Linux network namespace with an empty environment except for PATH. Both matching jobs replayed successfully. For each trial, substituting the other trial's source directory failed. Increasing the expected seed by one also failed for each trial.

Before disposing of your lab, select the private `branch-*` directory and the `sources-*` directory whose `sources.json` matches it. Use the seed from that invocation and the same compiled grader. For example, for the first seed run

```bash
unshare --net env -i PATH=/usr/bin:/bin python3 infra/replay_pool.py \
  "${JOB:?}" "${SOURCES:?}" --seed 270516823
```

Replay verifies the original provider receipts, all seven source copies, the three journals, the private challenge answers and the exact grade request. It recomputes the scores in both execution orders. The input directories are private and are not included in the public repository.
