# Testing offline disk preparation

[Operator](../../../infra/review_disconnected.py) · [Loopback registry](../../../infra/review_registry.py) · [Driver](../../../adapters/virtax/src/bin/live/platform.rs)

## Prepared disk copies passed

On December 31, 2026 the project ran [86e09f2](https://github.com/connex123/Tomograph/commit/86e09f26ffdce8d10c2c051942497c39860c86d5) on a disposable Ubuntu 26.04 m7i.xlarge with nested KVM and Virtax 0.1.21. The [disk experiment](../../../infra/review_disk_pool.py) imported pinned BusyBox and Python disks online. Neither source disk booted. The host blocked outbound traffic on its physical uplink before the first copy.

| Boot order | Source | Guest check |
|---|---|---|
| 1 | BusyBox | Fresh marker path, write and read back 297031187 |
| 2 | Python | Fresh marker path, write and read back 297031188, Python 3 |
| 3 | Python | Fresh marker path, write and read back 297031189, Python 3 |
| 4 | BusyBox | Fresh marker path, write and read back 297031190 |

All four guest boot IDs differed. Each VM and its disk were removed before the next copy. Both source disks were removed under the guard. The host verified the inventory, a blocked HTTPS probe and rising drop counts before and after the boots. Connectivity returned and a separate inventory check found no machines, disks, Points or networks. Systems Manager reported success for the on-host assertions. The private records stayed on that host.

This is a storage and boot experiment. The [347-event fork pipeline](grading-offline.md) still performs inspection online. Integrating the two requires the recovery verifier to account for both retained sources, identify each copy by its source receipt and refuse any unrecognized extra disk. The copy test does not establish full filesystem independence beyond the tested markers.

To reproduce, use the [exclusive lab setup and network precautions](grading-offline.md#reproduce-on-an-exclusive-lab) and the same private CLI environment. From a detached administrator session run

```bash
ulimit -c 0
python3 infra/review_disk_pool.py --live-disposable "${UPLINK:?}" --seed 297031187
```

On failure, preserve the private receipts and inspect the inventory before any cleanup. This experiment has no automatic crash recovery.

## Loopback import failed

The project tested [02884cc](https://github.com/connex123/Tomograph/commit/02884cc6a7f5000fcc92c2b85a2b29aafb0bc8df) on an exclusive Ubuntu 26.04 m7i.xlarge with nested KVM and Virtax 0.1.21. The registry staged both pinned images. The first BusyBox disk import produced a receipt but never reached readiness. **No checkpoint, inspection or grade was established in this trial.**

A separate import on the same host with outbound traffic available also failed. The loopback listener observed neither an HTTP request nor a TLS handshake. Inventory was empty after cleanup. These observations do not identify the provider's underlying failure. The operator below remains experimental.

## Loopback design

The [earlier grading test](grading-offline.md) needed online inspection and a prepared Python disk. The [cache-only experiment](offline.md) stalled waiting for a new disk. This version stages the compressed image bytes in RAM before disconnecting. Virtax still has to create each boot disk.

1. Before isolation, the operator fetches the pinned BusyBox and Python manifests from Docker Hub. It verifies the manifest digests, platform, layer sizes and layer digests before starting the listener.
2. Only the selected manifests, configuration and blobs are available over loopback. The server has no upstream fallback. The dedicated driver uses `127.0.0.1:5199` for imports and preserves the upstream repository and digest in the journal.
3. Before capture, the operator checks the egress rule and requires a failed external HTTPS probe with a rising drop counter. One guard spans both lost checkpoint replies, both recoveries, file inspection, grading, replay and inventory checks.
4. The operator requires both local manifest requests, checks the drop counter again, removes the guard and shuts down the registry. It only publishes `pipeline.json` after a successful external probe. Intermediate files alone cannot establish success.

## Reproducing the loopback experiment

Follow the [exclusive lab precautions and build instructions](grading-offline.md#reproduce-on-an-exclusive-lab). Use a disposable single-uplink host with out-of-band recovery. The egress rule also disrupts remote management. Its six-minute cleanup timer is a fallback. Expiry during the run invalidates the final checks.

Build the dedicated driver as the ordinary build user. Rebuild without `local-registry` before using the standalone online commands again.

```bash
(cd adapters/virtax && TOMO_LAB_IPV4="${PRIVATE_IP:?}" CARGO_PROFILE_DEV_DEBUG=0 \
  cargo +1.100.0 build --locked --features virtax-021,fault-drills,local-registry --bin live)
```

With the matching CLI, private lab environment and empty inventory, use a detached administrator session.

```bash
ulimit -c 0
python3 infra/review_disconnected.py --live-disposable "${UPLINK:?}" --seed 297031187
```

Keep all private records on the lab host. If the command fails, check the actual inventory, journals and network rules before deciding whether to recover or discard the lab. A new invocation starts another job.
