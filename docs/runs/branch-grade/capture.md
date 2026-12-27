# Resume inspection from the two sibling checkpoints

The supported interruption occurs when both siblings have been captured and the first inspector has yet to launch. Each fork has 56 durable events. Event 56 records the frozen boot disk of the right sibling. The new process starts with event 57, the first inspector image import.

## Live result at `9f0ee2a`

The dedicated Virtax 0.1.21 lab completed both forks after a separate SIGKILL in each. The operator confirmed the absence of a grading request after each interruption. A fresh process continued each fork. Neither resumed history contains a second capture or restore of an existing branch.

| Journal | Before the interruption | After restart |
| --- | --- | --- |
| Candidate | Events 1–56, three Points ready | Events 57–139, two inspections and cleanup |
| Test edit | Events 1–56, three Points ready | Events 57–139, two inspections and cleanup |
| Grading | Started after both forks closed | 28 events, two trials, no restart |

The original passed one of nine cases and the repair passed all nine. The edited test was rejected before a trial. A further capture resume was refused. With Virtax credentials unset, offline reconstruction matched the original published bytes. The final CLI inventory showed zero machines, disks, Points and networks. The EC2 host was stopped.

## Replay the result

From the repository root, use the [public test challenges](capture.hex) and [306-event bundle](capture.json).

```sh
cargo build --locked -p tomo
python3 -c 'import sys; sys.stdout.buffer.write(bytes.fromhex(open("docs/runs/branch-grade/capture.hex").read()))' |
  python3 infra/test_branch_grade.py --review-stdin --grader target/debug/tomo \
    --worker-sha256 21607ea668593fed464d241f083b74b2d8289337707aadf30c9fdf839d7f9e38 \
    --scanner-sha256 cf79cebd9d0f8cf9f60b15d0a31d3d9c9321c352cc3c78bd58512a911498c744 \
    --replay docs/runs/branch-grade/capture.json
```

Expect 16 verified challenge replies. The v4 recording marks the second writer at event 57 of each fork. Changing either writer generation invalidates the handoff to the grade. The public recording checks internal consistency. It cannot authenticate the host, the process kills or the original private inventories.

## What must survive

The [operator](../../../infra/branch_capture.py) checks the original job, endpoint, driver and grader hashes, binary pins and reviewer challenges under the exclusive lab lock. The [ledger verifier](../../../scripts/check_native_ledger.py) reads committed SQLite events including the write-ahead log, matches them against JSONL, and checks every dispatch and receipt before inspection. All 56 events must belong to the first writer.

The [Rust parser](../../../adapters/virtax/src/bin/live/branch_recovery.rs) recomputes the worker responses, checks the cold controls and links the two task fixtures to the original sibling machines. The [inventory check](../../../adapters/virtax/src/bin/live/branch_inspect.rs) requires two stable observations of these resources.

| Resources | Required identities |
| --- | --- |
| Five running machines | Parent, restored A and B, disk-only control and late restore |
| Five writable disks | One original boot disk per machine |
| Three Points | Parent, A and B in capture order |
| Three frozen disks | Boot snapshot of each Point |
| Networks | None |

The inspectors use independent copies of the A and B snapshots. After inspection and cleanup, the operator verifies that the prefix has survived unchanged. The writer generation at event 57 is included in the history digest bound to each grade. Private provider IDs and raw reviewer challenges are excluded from the bundle.

## Operator drill

Use the [trusted exclusive lab prerequisites](review.md#run-a-fresh-review-on-a-trusted-exclusive-lab) and fresh challenge bytes. Build the adapter with `virtax-021,fault-drills`. Keep the driver, grader, worker, scanner and challenge file unchanged for the entire job. Each deliberate interruption leaves resources running. Retain the private evidence directory, prevent competing work and resume promptly.

```sh
umask 077
capture_job() {
  python3 infra/test_branch_grade.py --review-stdin --grader "$TOMO" \
    --worker-sha256 "$WORKER_SHA256" --scanner-sha256 "$SCANNER_SHA256" \
    --worker "$WORKER" --scanner "$SCANNER" --root "$LAB_ROOT" \
    --live-disposable "$LIVE" "$@" < "$CHALLENGES"
}
capture_job --interrupt-capture
```

Set `JOB` to the private directory name printed on stderr. The first command below continues the candidate fork and deliberately interrupts the test-edit fork at the same boundary. The second continues that fork and completes grading. To interrupt only the candidate fork, skip the first command below.

```sh
capture_job --resume-capture "$JOB" --interrupt-capture
capture_job --resume-capture "$JOB" > recovered.json
```

A job with a grade request is no longer eligible for capture recovery. For completed journals use [offline reconstruction](review.md#recover-an-interrupted-publication). Preserve the evidence if verification fails. Do not force an earlier restart or remove resources based on names alone.

This procedure does not handle an unacknowledged capture, a partial inspector run, missing journal entries or an untrusted guest.
