# Grade two forks from held checkpoints

## Fresh-host results

On December 31, 2026 a new Ubuntu 26.04 m7i.xlarge ran [a0b7bad](https://github.com/connex123/Tomograph/commit/a0b7badac8e62b8286105c409416c14fcdce1e44) with the orchestration steps below. The host passed the KVM API 12 probe on kernel 7.0.0-1021-aws. A new Virtax 0.1.21 single-node cluster reported build `8c7846ee18fee6db` and rules 5–10. Both static guest programs matched their local builds. The existing lab stayed stopped.

| Separate live experiments | UTC interval | Events | Private replies checked | Observed outcome |
|---|---|---:|---:|---|
| [Two lost checkpoint replies](#review-both-recoveries-on-a-fresh-host) | 09:29:24–09:29:58 | 316 | 16 | Both captures recovered after event 10. The original passed 1/9 cases and the repair passed 9/9. |
| [Grader termination and a lost removal reply](removal.md#reproduce-on-an-exclusive-disposable-lab) | 09:30:34–09:31:07 | 306 | 16 | Recovery began at events 16 and 19. Read-only checks passed at both boundaries. The rewards remained 0 and 1. |

Each experiment included a protected-test edit. Both edits were rejected before execution. Each final inventory check found zero machines, disks, Points or networks. With the Virtax endpoint and API key unset, the operator reconstructed each result from closed journals and compared it byte for byte with the live output. These intervals cover the commands including verification, excluding installation and compilation. They are not benchmark samples.

SHA-256 of the exact output files including the trailing newline

- Checkpoint recovery — `6df7cf2dd42921242ea0aa2793b8e17a8760d31bab4278630bcb4f33e70303c2`
- Grading recovery — `9b4d73b522208b99688c4a9ad2bd8e7f74589d6d9bbaf7a1f4b9473a4f79d344`

The project team ran these experiments on a fresh host with external egress. Only aggregate results and digests are retained here. The private files stayed on the disposable host. The public recordings below and on the removal page are from earlier runs. Independent operator reproduction and an egress-blocked run remain open.

## Two lost replies in one grading run

On the dedicated Virtax 0.1.21 lab, [5c27a01](https://github.com/connex123/Tomograph/commit/5c27a01c60ff7b8662aef6fa94a11080545f6ad3) recovered a lost parent capture reply on both the repair and protected-test arms. The [redacted recording](held.json) contains 316 events. Replay from the repository root with no provider credentials.

```sh
cargo build --locked -p tomo
python3 infra/test_branch_grade.py --grader target/debug/tomo --replay docs/runs/branch-grade/held.json
```

| Evidence | Result |
| --- | --- |
| Each arm, events 9–12 | Held worker, capture intent, recovered receipt in generation 2, ready Point |
| Each arm, events 13, 20, 27, 47 | Separate sessions for parent, A, B and late restore D |
| Each arm, events 55 and 59 | Capture intents for the final A and B disks |
| Two inspectors per arm | Matching scoped reads from independent copies |
| Original and repair | 1/9 and 9/9 cases passed, rewards 0 and 1 |
| Protected test edit | Rejected before execution, no reward |

The live harness compared SQLite records byte for byte with the JSONL journal. In each arm the first ten records survived unchanged. The same command had one intent, one dispatch and one completion across two generations. Both wrong-challenge attempts failed, and a second resume after completion failed. The host verified 16 challenge replies offline and rejected a reversed challenge input. The lab ended with no machines, disks, Points or networks.

The [recording test](../../../scripts/test_held_branch_review.py) pins the bundle, worker and scanner digests and replays the grade. The challenge inputs stay private. Public replay verifies consistency and recomputes the expected answers for all nine cases per solution. It cannot authenticate the provider, reproduce the private challenge checks or inspect the original outbox. This run is separate from the 16 recordings with public challenges.

## Review both recoveries on a fresh host

Start with [an isolated Linux host](../../../infra/) running Virtax 0.1.21. Reserve it for a single operator with empty inventory. Use the [pinned toolchains](../../../adapters/virtax/PROOF.md#build) and set `PRIVATE_IP` to the control host's private IPv4 address. Run the builds as an ordinary user from the checkout root.

```bash
bash scripts/build_review_worker.sh --with-scanner
cargo +1.88.0 build --locked -p tomo
(cd adapters/virtax && TOMO_LAB_IPV4="$PRIVATE_IP" CARGO_PROFILE_DEV_DEBUG=0 \
  cargo +1.100.0 build --locked --features virtax-021,fault-drills --bin live)
```

The worker and scanner must match the reviewed hashes. The driver embeds the host address. Keep `vx` on PATH, disable swap, export `VIRTAX_API_KEY` privately and set `LAB_ROOT` to the lab's existing operator-owned mode 0700 directory. Use the same lock directory for all live commands. From the checkout root run

```bash
export VIRTAX_API="http://${PRIVATE_IP:?}:7400"
export LAB_ROOT
bash infra/review-held.sh --live-disposable
```

The [driver script](../../../infra/review-held.sh) generates two fresh private challenges. It deliberately loses both capture replies, checks both pending jobs before resuming and checks inventory before and after the experiment. It then unsets the Virtax credentials and reconstructs the bundle from the closed journals. The two files must match byte for byte. The final replay verifies the 16 replies and both restart positions before printing scores and a digest. New runs produce different digests.

Keep the review directory, job name and all raw evidence private. If the command stops, preserve the working directory and inspect the journal and inventory before doing anything else. Starting the script again creates a new job. Use the manual steps below to resume the original job with its original questions.

## Reproduce on a dedicated host

Use a private, empty Virtax 0.1.21 lab with one operator. Follow the [adapter setup](../../../adapters/virtax/) and build the live driver with `virtax-021,fault-drills`. Use the trusted worker and task scanner. Keep the lab root at mode 0700 and the two distinct 32-byte challenges outside the repository. The fixture uses batch 317 and seed 2185029208.

The following Bash commands interrupt both arms. To collect an uninterrupted pair, invoke the same command once without any disconnect or resume flags.

```bash
umask 077
python3 -c 'import secrets,sys; sys.stdout.buffer.write(secrets.token_bytes(64))' > "$LAB/questions.bin"
capture=(python3 infra/test_branch_grade.py --held-checkpoint --review-stdin
  --live-disposable "$LIVE" --grader "$TOMO" --root "$LAB"
  --worker "$WORKER" --worker-sha256 "$WORKER_SHA256"
  --scanner "$SCANNER" --scanner-sha256 "$SCANNER_SHA256")
"${capture[@]}" --disconnect-checkpoint < "$LAB/questions.bin" > "$LAB/pending.json"
job=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["job"])' < "$LAB/pending.json")
resume=("${capture[@]}" --resume-capture "$job")
"${resume[@]}" --check-only < "$LAB/questions.bin"
"${resume[@]}" --disconnect-checkpoint < "$LAB/questions.bin"
"${resume[@]}" --check-only < "$LAB/questions.bin"
"${resume[@]}" < "$LAB/questions.bin" > "$LAB/result.json"
python3 infra/test_branch_grade.py --grader "$TOMO" --replay "$LAB/result.json" \
  --review-stdin --worker-sha256 "$WORKER_SHA256" --scanner-sha256 "$SCANNER_SHA256" \
  < "$LAB/questions.bin"
```

The first interruption leaves the positive parent held at event 10. The next resume completes that arm before interrupting the negative parent. Read-only checks inspect the private journal and two CLI inventories. Only a resume checks the provider labels, storage relationships and a fresh worker response, then records the original operation's receipt at event 11. Preserve the lab and journal if reconciliation fails. Never rerun a capture against retained resources.

Each arm has 144 events, including the hold and four distinct worker sessions. The original parent Point carries the barrier. The two later sibling Points supply frozen disk copies to two inspectors. Both scans must agree before the 28-event seeded grade. The public history uses marker-scoped hashes for resource identities so replay can recompute the barrier and session IDs. Only the private journal contains raw provider identities. The trusted single-writer protocol does not freeze arbitrary guest processes. This mode does not combine capture recovery with later inspection or grader interruptions.
