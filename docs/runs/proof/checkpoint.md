# Held checkpoint review

This opt-in experiment covers a single serial batch writer on the parent boot disk. It leaves the existing continuity, reset and branch grading protocols available. The barrier does not cover other guest processes or provide protection against a malicious guest.

## Replay the recordings

```sh
cargo build --locked -p tomo
python3 scripts/check_checkpoints.py
```

The first two trials ran on one dedicated Virtax 0.1.21 host at [63ed338](https://github.com/connex123/Tomograph/commit/63ed338af7b0add69743c6d2e5c2381b18bd5bb1). Each private journal had 85 events. The public bundles contain the continuity transcript, hold acknowledgment, four bindings and final cold observation. The trial challenges remain private. Public replay checks the pinned files, continuity relationships, cold controls and session bindings. Only the private review recomputed the answers from the original challenges.

| Batch and recording | Parent, B and late D | A after increment | Cold C |
| --- | ---: | ---: | --- |
| [4,093](held-4093.json) | 8,378,371 | 8,378,372 | Empty twice |
| [10,000](held-10000.json) | 50,005,000 | 50,005,001 | Empty twice |

Those two private replays rejected a substituted challenge. The lab listed no remaining machines, disks, Points or networks. These trials are separate from the sixteen grading recovery recordings. They exercise the initial parent capture only. A [later grading run](../branch-grade/held.md) uses held checkpoints on both forks.

The lab compiled the worker with Rust 1.100.0 for x86_64-unknown-linux-musl. The [replay script](../../../scripts/check_checkpoints.py) pins SHA-256 `18718a6a44124810a2fdcbad0839f505046635825cdf633ff024b8f15da71681`. The local Rust 1.88.0 build produced `54f56e2b2e74f4926634ff4478d1ed7f70050b39159d6ebdf11470ebb86321b1`. Use the digest of your own reviewed binary for a new live run.

## Live recovery result

At [cfb24cd](https://github.com/connex123/Tomograph/commit/cfb24cda79ec8bd6607ea2c6f0c0a8744c39a478), the [4,093-item interruption trial](recovered-4093.json) dropped the first response data from the capture RPC before the driver could record a receipt. The wrapper observed SIGKILL and an empty transcript. The private journal stopped at event 10. A substituted challenge failed. Read-only inspection preserved the original events, command history and writer generation.

The replacement controller adopted the existing Point. The original command had one intent and one dispatch in generation 1 and one completion in generation 2. The first ten SQLite records remained byte-identical through event 85. JSONL matched the database. A repeated resume failed without changing the journal. The worker SHA-256 was `bc6510a6bae11315bb4f2c503e50bd1dc8df6e77d4a783fb53ee360142cbe23e`.

Only A reached 8,378,372. The parent, B and the late restore D reported 8,378,371. The disk-only control reported empty twice. Offline replay on the lab host verified eight answers and rejected a different challenge. Final inventories were empty for all four resource types. The public checker pins the redacted result and checks its consistency. It cannot independently replay private commands or verify the original challenge.

## What to inspect

| Private event | Required evidence |
| --- | --- |
| 8 | The parent prepared the requested batch and marker |
| 9 | The worker checked the exact durable batch bytes, synced the file and directory, and acknowledged a hold |
| 10–12 | Capture intent, receipt and ready Point with one frozen boot disk |
| 13 | The parent opened its own session after the Point was verified |
| 20, 27, 47 | A, B and the late restore D opened separate sessions inherited from the same hold |
| 33, 37, 52 | C booted from a copy without restoring memory and reported empty volatile state twice |

The barrier ID covers the marker, batch size, parent and boot aliases, writer generation, capture operation and worker digest. The driver sets a Point label with this ID and checks it at readiness and in a separate inventory listing. A second Point, an uncertain capture or a changed parent blocks the fork. Leave an unresolved job intact for manual reconciliation. Only the explicit interruption drill below supports a lost capture reply.

The current worker blocks mutations and ordinary queries while held. A read-only confirm command accepts a fresh nonce for the active barrier. Binding requires the same barrier and unchanged batch bytes. Once bound, the worker accepts batch operations only in its session. Each session ID includes the barrier, Point, frozen disk, role and machine aliases. These public identifiers detect accidental cross-run or cross-child reuse. They are unsuitable for authentication.

## Live reproduction

Use an exclusive empty Virtax 0.1.21 lab with the [live adapter setup](../../../adapters/virtax/). Set `TOMO_LAB_IPV4` at adapter build time, configure the private endpoint and supply the key through the environment. Use a private lab root with mode 0700. Keep the challenge private. Generate a fresh 32-byte challenge for every trial.

```sh
umask 077
cargo build --locked -p tomo
cargo build --locked --release -p tomo-worker --target x86_64-unknown-linux-musl
(cd adapters/virtax && cargo build --locked --features virtax-021 --bin live)
WORKER=target/x86_64-unknown-linux-musl/release/tomo-worker
PIN=$(sha256sum "$WORKER" | cut -d' ' -f1)
python3 -c 'import secrets,sys; sys.stdout.buffer.write(secrets.token_bytes(32))' > question.bin
python3 scripts/checkpoint_review.py --root "$LAB" --batch 4093 \
  --live-disposable adapters/virtax/target/debug/live --worker "$WORKER" \
  --worker-sha256 "$PIN" --tomo target/debug/tomo < question.bin > proof.json
```

Run the following offline after a successful capture. Use the worker digest from the trusted build. Supplying a changed challenge or digest must fail.

```sh
python3 scripts/checkpoint_review.py --replay proof.json --worker-sha256 "$PIN" \
  --tomo target/debug/tomo < question.bin
```

Private review compares the SQLite journal, JSONL records and continuity export. Replay with your original challenge checks the transcript with the Rust verifier, recomputes the eight nonempty challenge replies, tests both cold observations and derives the expected barrier and sessions. A public file alone cannot prove that the host actually flushed a disk, observed the labels or performed cleanup.

## Lose the capture reply

Build the adapter with `--features virtax-021,fault-drills`. Use a fresh private challenge and the same live arguments as above. Keep the lab exclusive between invocations.

1. Add `--disconnect-capture`. The driver drops the capture reply and dies by SIGKILL. Save the pending job name from the wrapper. The transcript must be empty and the journal must end at dispatch of operation 10. The parent stays held.
2. Replace that flag with `--resume-capture JOB --check-only`. This checks private inputs, the original dispatch and stable CLI inventory without taking a new writer generation. It does not confirm the worker.
3. Remove `--check-only` to resume. The driver fences the old writer, compares two provider inventories including labels and frozen storage, and verifies a fresh challenge response before recording receipt 11. It never sends another capture. Replay the resulting v2 file as above.

The recovery fields describe what the private journal reported. Only the private journal can establish the actual writer transition. If inspection fails, preserve the job for investigation. This path cannot resume from a partial receipt, a released hold or a later branch operation.
