# Disposable Inspector on Virtax 0.1.21

[Recorded observations](attachment-021.json) · [Driver 1cc96c1](https://github.com/connex123/Tomograph/commit/1cc96c15d9b74c740eddf98a03db2252eb348b2d) · [Reproduce on a dedicated lab](../../../adapters/virtax/README.md#disposable-attachment-probe)

One live trial on the dedicated nested Linux host used a parent and a fresh Inspector VM. The parent wrote and synced a marker before each of two Point captures. The Inspector booted with no NICs, its own BusyBox disk and two writable copies of the frozen boot disks. Neither copy had a mount target.

| Serial | Linux device in this run | Capacity | Mounts | Completed writes | Sectors written | Raw ext4 signature |
|---|---|---:|---:|---:|---:|---|
| boot | vda | 10 GiB | 1 | Outside scope | Outside scope | Skipped |
| left | vdb | 10 GiB | 0 | 0 | 0 | 53 ef |
| right | vdc | 10 GiB | 0 | 0 | 0 | 53 ef |

Two observations one second apart agreed. The probe used guest block serials to identify disks and checked device numbers against mountinfo. It read two bytes at offset 1080 on each unmounted copy. The provider check matched both disk IDs to their respective frozen sources through the copy requests and receipts. Linux device names may differ on another boot.

The independent Python checker verified 47 ordered records and 18 commands against the private SQLite journal and JSONL projection. It matched the reported measurements to the recorded observations. Two final CLI reads found no remaining machines, disks, Points or networks. The public summary omits private identifiers and cannot authenticate the provider.

## What remains open

The samples cover the guest mount namespace at observation time. They cannot exclude a transient mount or prove device-enforced immutability. The raw signature identifies the expected filesystem format. It does not show which files survived. The next check must read the distinct markers on expendable copies, reject inconsistent or partial scans and re-copy the source for an integrity comparison. Keep untrusted disks out of this experiment.
