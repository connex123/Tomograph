# Disposable Inspector on Virtax 0.1.21

## Selected files on fresh copies

[Measurements](files-021.json) · [Driver 825ed27](https://github.com/connex123/Tomograph/commit/825ed273e23c3ca8aa4ab5372ca6f497ef23cbe3) · [Reproduction steps](../../../adapters/virtax/README.md#read-selected-checkpoint-files)

Two separate networkless Inspector VMs read three files each from independent copies of the same two frozen boot disks. Both rounds returned these results.

| Path | First checkpoint | Second checkpoint |
|---|---|---|
| `/tomo-fixture` | left | right |
| `/solution.py` | Sums every entry, including retries | Keeps the last value per key before summing |
| `/test_solution.py` | `assert retry_total == 50403` | Same bytes |

The scanner requested 135,680 bytes per 10 GiB copy, including filesystem metadata. Each copy had a clear ext4 recovery flag. Before and after each scan pair, the Inspector saw zero mounts, completed writes and sectors written on both copies. The private journal verifier checked 70 events covering 27 operations, three VMs, seven disks and two Points. Two independent CLI inventory reads found no resources remaining in the lab. CI checks the published measurements against the source fixtures using a synthetic lifecycle. The actual provider receipts remain private.

The first attempt at d8c5446 synced a writable root. The first copy needed recovery and the filesystem reader refused to load it. Teardown completed. For the successful trial the parent synced and remounted its own root read-only before each capture, returning to read-write mode between captures. Both verifiers reject a set recovery flag.

## Earlier attachment trial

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

The observations cover the sampled guest mount namespace. They cannot exclude transient mounts or establish device-enforced immutability. Repeatability covers three files on trusted, deliberately quiesced fixtures. Whole-tree comparison, complete source integrity, arbitrary live captures, verified candidate transfer and isolated grading remain open. No extracted code ran. Keep untrusted disks out of this experiment.
