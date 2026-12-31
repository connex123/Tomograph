# Fresh-question continuity on Virtax

[Driver revision 7b17440](https://github.com/connex123/Tomograph/commit/7b174400b0b2d274843963a41afe46ec3d124063) · [Live reproduction](../../../adapters/virtax/PROOF.md) · [Independent replay checks](../../../scripts/check_proof.py)

The [operator pair on 0.1.21](../operator/#rust-proof-and-reset-on-virtax-0121) adds a batch of 317 through the loopback API, including a deliberate reset. Both transcripts are checked by the same replay command below.

## Second-host review

On December 31, 2026 we ran two new challenges on a disposable m7i.xlarge with Ubuntu 26.04, kernel 7.0.0-1021-aws, nested KVM API 12 and Virtax 0.1.21 build `8c7846ee18fee6db`. The earlier lab stayed stopped. The new host used a clean image, its own VPC, empty Cargo caches and a new single-node cluster. It had external egress for setup and image import.

| Batch 673 | Parent, B and late restore D | A final | Cold C | Events | Ordinary verifier | Reset verifier |
|---|---:|---:|---|---:|---|---|
| Continuity | 226,801 | 226,802 | Empty | 80 | Accept | Reject |
| Deliberate reset | 226,801 | Empty | Empty | 81 | Reject at A observation 45 | Accept |

The [review harness](../../../scripts/run_review.py) supplied independent challenges and checked each private event log, the nine public observations per trial and CLI inventories. A separate on-host check matched both transcript hashes, all 18 sums, both Rust verdicts on each transcript and empty machine, disk, Point and network lists. The pair ran from 08:59:07 to 08:59:21 UTC. This 14-second interval excludes setup, compilation and the separate Rust checks.

| Transcript | SHA-256 recorded by the harness |
|---|---|
| Continuity | `79dc34b0af7af25ad651606245a2a2231eb1c3b179e2fce7246855bcadcefeb1` |
| Reset | `f2587358d3504ff72196b43e122488b9713d769e9ffe1a4094acd96756427e37` |

Only the summary and digests were retained for these trials. They cannot be replayed from this page. Use the earlier public recordings below for offline replay. For a fresh pair follow the [host preflight](../../../infra/) and [review instructions](../../../adapters/virtax/PROOF.md#build). Choose an unseen batch and expect new transcript digests.

### What the clean install uncovered

- The Ubuntu build user lacked access to `/dev/kvm`. The administrator successfully created and closed an empty VM. Compilation remained unprivileged.
- We first built [2144ff4](https://github.com/connex123/Tomograph/commit/2144ff4f820388f83b3474cd52fa48ee831b0295). The direct reviewer still expected a historical worker. Even identical current sources produced different worker hashes on the two systems. Rust embedded absolute Cargo registry paths.
- We checked out [64163a1](https://github.com/connex123/Tomograph/commit/64163a1ed0bddc0438b7c9c2ea1960addc03beb6) on the same fresh host for the live runs. Remapping registry paths and using the bundled linker produced the same worker SHA-256 on both systems, `b74698cdea521ed7ef3495af0fdd779988a97d51897aa05f7025c8989e2162de`. The driver embeds a host-specific private address.

This establishes a second-host run of the trusted continuity fixture by the project team. [Inspection and grading](../branch-grade/held.md#fresh-host-results) subsequently ran on another fresh host. Independent operator reproduction and a run with external egress disabled remain open. The disposable instance and its encrypted root disk were removed.

## Original runs on Virtax 0.1.20

Three separate experiments ran on one dedicated nested m7i.xlarge Linux host. Each prepared a Rust worker once, captured one Point and launched three restores and one cold disk copy. A and B each wrote a different marker. Only A incremented its accumulator. D was restored after both writes. Each run used two distinct public questions and a new private challenge.

| Recording | Parent, B and D final sum | A final sum | C cold boot | Ordinary verifier | Reset verifier |
|---|---:|---:|---|---|---|
| [137 items](batch-137.json) | 9,453 | 9,454 | Empty | Accept | Reject |
| [4,093 items](batch-4093.json) | 8,378,371 | 8,378,372 | Empty | Accept | Reject |
| [137 items with A reset](reset-137.json) | 9,453 | Empty | Empty | Reject | Accept |

In each run C read the original durable sequence and marker. Its sum and digest were null. B retained the original marker between A's write and its own. Both positive runs returned the expected secret-dependent answers for each question. In the negative control the driver checked A's incremented answer before resetting A. Its final reply retained the A marker and lost the volatile state. Ordinary verification rejected observation 45 specifically.

## Clean-client review on Virtax 0.1.21

A separate review agent selected 6,841 after checking the previous recordings. The [review client](https://github.com/connex123/Tomograph/commit/615024c2a0f53cb64cb0621fbbbdabf42cfda782) was built from a fresh checkout and empty target directory on the existing dedicated Linux host. It used Rust 1.100.0, offline cached dependencies with the adapter lockfile, SDK 0.1.21 and cluster build `8c7846ee18fee6db` with rules 10. The worker and BusyBox digest were unchanged from the original runs. Driver SHA-256 was `eea8381f2088d721022ca2273f044ac955f71cba316352fb1e9e4e4295b1e9ca`.

| Recording | Parent, B and D final sum | A final sum | Cold C, both checks | Private events | Ordinary verifier | Reset verifier |
|---|---:|---:|---|---:|---|---|
| [6,841 items](batch-6841.json) | 23,403,061 | 23,403,062 | Empty | 80 | Accept | Reject |
| [6,841 items with A reset](reset-6841.json) | 23,403,061 | Empty | Empty | 81 | Reject at A observation 45 | Accept |

The [Python harness](../../../scripts/run_review.py) supplied a fresh random challenge over stdin for each trial. It recomputed all three expected answers using the sum of the sequence and checked a separate response from A immediately before reset. The [reviewer](../../../scripts/review_proof.py) reconstructed each public export from the private ledger, including aliases, copy ancestry and all nine public responses. An extra private check confirmed C still had the original durable input and empty accumulator after both writes. Separate CLI listings before and after each trial found no machines, disks, Points or networks.

A fresh local build of the Rust CLI replayed both exports. The published SHA-256 values in the replay script match those produced on the lab. The private challenges were discarded. The reset transcript on its own only demonstrates a response pattern. It cannot establish the prior state or validate the unused third answer independently. Those checks require the live harness.

This was an internal reproduction with a separate reviewing agent. It used the same lab and trusted operator. Independent external review and second-host release qualification remain open.

## Replay without a cluster

From the repository root on a prepared checkout run

```sh
cargo build --locked -p tomo
python3 scripts/check_proof.py
target/debug/tomo verify docs/runs/proof/batch-4093.json
target/debug/tomo verify-reset docs/runs/proof/reset-137.json
```

The Python check pins all seven transcript hashes and the [operator report](../operator/proof-021.json) hash, recomputes sums and expected markers, checks digest relationships and shared ancestry, checks for reuse across runs and requires all fourteen CLI outcomes. The private challenge is omitted. A reviewer cannot recompute the secret-dependent values offline.

## Original run provenance and scope

- Virtax build d9ad17fef3331ffd, SDK 0.1.15, BusyBox linux/amd64 manifest sha256:aa0fa572d0630601cc88d8f42cd617c4703cef2448bef4a1dbfdcd7c64c39e8a. No machine requested a NIC.
- Both lab binaries used Rust 1.100.0 with locked dependencies. The worker used the release x86_64-unknown-linux-musl target. The driver used the development profile with debug information disabled and a private address pin.
- Worker SHA-256 was `21607ea668593fed464d241f083b74b2d8289337707aadf30c9fdf839d7f9e38`. Driver SHA-256 was `e471c55823aaa9f3094cf814e63db1e1093224e1b724fe1d28244b7445e6b946`.
- Private journals contained 79, 79 and 80 entries respectively. A separate lab check matched machine and boot aliases, nine replies per experiment, matching create and removal receipts, and the extra reset acknowledgment in the negative run. Each exported file matched the SHA-256 of the corresponding lab output.
- CLI listings before the suite and after each run showed zero machines, disks, Points and networks. The three recordings are individual functional trials. They do not establish latency distributions, general recovery, independent reviewer reproduction or hostile guest attestation.
