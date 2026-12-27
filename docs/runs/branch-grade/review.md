# Verify both live forks with your own challenges

The review mode accepts exactly 64 bytes followed by EOF on standard input. Each half is an independent 32-byte challenge. The candidate fork uses the first half and the test-edit fork uses the second. Identical halves, truncation and trailing data are rejected before a lab job starts.

## Live result at `5648b67`

On the dedicated Virtax 0.1.21 host, an external test wrapper intercepted the collector’s call to publish `bundle.json` and exited immediately with code 86. The grade request and three complete journals survived. Neither the bundle nor a stdout result existed at the interruption point. After unsetting both Virtax environment variables, two separate recovery processes produced byte-identical output matching the stored bundle. Offline review verified all 16 replies. A separate inventory read returned zero machines, disks, Points and networks.

The [recovered recording](review.json) contains 306 events. Its exact SHA-256 is `c050ce5a59af768df8073a4e7e4304c27aed059ca0c2b0e790455f31f675c987`. The [public test inputs](challenges.hex) were generated outside the lab for this drill. The interruption occurred after all VM work and cleanup. Recovery during live effects remains untested for this workflow.

## Reproduce the recorded drill

Build the grader and verify from the repository root. The challenge pair in this example is public test data. Never reuse it for a new review.

```sh
cargo build --locked -p tomo
WORKER_SHA256=21607ea668593fed464d241f083b74b2d8289337707aadf30c9fdf839d7f9e38
SCANNER_SHA256=cf79cebd9d0f8cf9f60b15d0a31d3d9c9321c352cc3c78bd58512a911498c744
python3 -c 'import sys; sys.stdout.buffer.write(bytes.fromhex(open("docs/runs/branch-grade/challenges.hex").read()))' |
  python3 infra/test_branch_grade.py --review-stdin --grader target/debug/tomo \
    --worker-sha256 "$WORKER_SHA256" --scanner-sha256 "$SCANNER_SHA256" \
    --replay docs/runs/branch-grade/review.json
```

Look for `"challenge_replies_verified":16`. Each fork has eight ready responses and two empty cold observations, including the final cold check. The verifier recomputes each ready digest as SHA-256 over the concatenation of ASCII `tomograph/worker/v1`, the 32 raw challenge bytes, the decoded 32-byte nonce and the unsigned 8-byte big-endian sum. The lifecycle checker separately validates which machine answered, the nonce schedule, markers and sums.

## Run a fresh review on a trusted, exclusive lab

Use the [Virtax prerequisites](../../../adapters/virtax/PROOF.md). Pin your reviewed worker and scanner builds independently. Keep the private reviewer file outside the repository and the lab evidence directory. Generate it on the reviewer machine and supply only the binary stream to the collector. The commands below assume a trusted shell with the reviewer file available.

```sh
umask 077
CHALLENGES=$(mktemp)
python3 -c 'import os,sys; sys.stdout.buffer.write(os.urandom(64))' > "$CHALLENGES"
python3 infra/test_branch_grade.py --review-stdin --grader "$TOMO" \
  --worker-sha256 "$WORKER_SHA256" --scanner-sha256 "$SCANNER_SHA256" \
  --worker "$WORKER" --scanner "$SCANNER" --root "$LAB_ROOT" \
  --live-disposable "$LIVE" < "$CHALLENGES" > review.json
```

Keep the private job name printed on stderr. On the reviewer machine, repeat the offline command with your pins, `--replay review.json` and input redirected from `"$CHALLENGES"`. The bundle omits the raw challenges. Losing them prevents challenge-aware replay and recovery. Plain replay still checks consistency and grading.

## Recover an interrupted publication

Use this only when both fork jobs and the grade job have closed successfully. Preserve the original directory and specify the printed job name as a single path component. Independently inspect the live inventory before reusing the lab.

```sh
python3 infra/test_branch_grade.py --recover "$JOB" --root "$LAB_ROOT" \
  --review-stdin --grader "$TOMO" --worker-sha256 "$WORKER_SHA256" \
  --scanner-sha256 "$SCANNER_SHA256" < "$CHALLENGES" > recovered.json
```

Recovery takes the existing lab lock, verifies all three private logs against SQLite and the reports, checks both challenges and pins, reconstructs the grade request and requires the exact original read-only request. It reruns the offline grading checks. It can publish a missing bundle or confirm an identical publication. A conflicting bundle is preserved. No provider access is required. Recovery cannot close a partial journal, infer whether a VM operation completed or certify current inventory.

The host sees the challenge inputs. A matching replay shows consistency with the supplied bytes and recorded history. It cannot authenticate a malicious host. A public challenge pair provides a repeatable test vector only.
