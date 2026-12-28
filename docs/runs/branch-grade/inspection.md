# Recover between independent file checks

[Download the offline replay](https://github.com/connex123/Tomograph/raw/refs/heads/main/docs/demo/inspection.html) and open it locally. Start at **Resume** and compare events 69 and 70. Switch to the test edit and select **Grade** to see why it never ran.

## Live result at `6e25b80`

On the dedicated Virtax 0.1.21 lab, we killed the driver after the first completed inspection on each fork. We checked that neither interrupted job had produced a grading request. A fresh process continued each time. The original passed 1 of 9 cases, the repair passed all 9 and the edited test failed policy before execution.

| Event on each fork | What to check |
| --- | --- |
| 69 | The first inspector recorded both file manifests. |
| 70 | Writer generation 2 starts the second inspector import. Neither sibling is restored or captured again. |
| 82 | The independent scan must match the first before grading can proceed. |
| 139 | Cleanup ends with an empty inventory. |

The 28 grading events bring the total to 306. Another resume attempt after completion failed. With provider credentials unset, offline recovery reproduced the published bytes. The final provider inventory was empty and the EC2 host was stopped.

## Replay the result

From the repository root, use the [public test challenges](inspection.hex) and [306-event bundle](inspection.json).

```sh
cargo build --locked -p tomo
python3 -c 'import sys; sys.stdout.buffer.write(bytes.fromhex(open("docs/runs/branch-grade/inspection.hex").read()))' |
  python3 infra/test_branch_grade.py --review-stdin --grader target/debug/tomo \
    --worker-sha256 21607ea668593fed464d241f083b74b2d8289337707aadf30c9fdf839d7f9e38 \
    --scanner-sha256 cf79cebd9d0f8cf9f60b15d0a31d3d9c9321c352cc3c78bd58512a911498c744 \
    --replay docs/runs/branch-grade/inspection.json
```

Expect 16 verified challenge replies. The v5 recording binds the restart to the grade through the fork history digest. Replay checks internal consistency. The public data alone cannot authenticate the host, the SIGKILL signals or the private inventory.

## How recovery works

The [operator](../../../infra/branch_capture.py) recognizes the committed prefix under the lab lock. As in [recovery before inspection](capture.md), SQLite and JSONL must agree, and the binaries, endpoint and challenges must match. The six running machines include the first inspector. Its boot disk and two snapshot copies bring the total to eleven disks. Two inventory reads must also confirm three Points and no networks.

The [driver](../../../adapters/virtax/src/bin/live/branch_inspect.rs) rechecks the retained inspector's device mapping and write counters. It keeps the first result and gives the second inspector fresh copies. A mismatch blocks the handoff.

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
capture_job --interrupt-inspection
```

Set `JOB` to the private directory name printed on stderr. The first command below continues the candidate fork and deliberately interrupts the test-edit fork at the same boundary. The second continues that fork and completes grading. To interrupt only the candidate fork, skip the first command below.

```sh
capture_job --resume-capture "$JOB" --interrupt-inspection
capture_job --resume-capture "$JOB" > recovered.json
```

## Check before retrying

After either deliberate interruption or a refused admission, use the same shell function and private inputs.

```sh
capture_job --resume-capture "$JOB" --check-only
```

This command holds the lab lock, checks the job identity, verifies the private journal and eight challenge replies on the pending fork, checks the empty report and compares two CLI inventory reads. It reads the committed journal and writer generation again after inventory. It never launches the driver, acquires a writer generation or requests a grade.

The result identifies the pending arm and the count of committed events. Expect 56 before inspection or 69 after the first completed scan. If the first restart acquired generation 2 and failed before writing, the next successful writer must use generation 3. The operator checks that exact transition before handing the result to grading.

A successful check is a snapshot. Only the live driver checks the full provider graph and retained guest devices. Keep the lock discipline and resolve any guest failure before retrying. The check leaves retained resources running and billable.

A job with a grade request is no longer eligible for capture recovery. For completed journals use [offline reconstruction](review.md#recover-an-interrupted-publication). Preserve the evidence if verification fails. Do not force an earlier restart or remove resources based on names alone.

The resume command detects the boundary automatically. Recovery here covers one interruption per fork between completed scans. For event 68 use the separate [unfinished scan procedure](unfinished.md). Lost capture receipts, repeated interruptions of the same fork and untrusted workloads remain outside this drill.

## Refuse admission once per fork

Revision `6f661d7` completed this drill on the dedicated Virtax 0.1.21 host. Compare [the new recording](refusal.json) and its [public test inputs](refusal.hex) with the earlier inspection run. Run `python3 scripts/audit_recordings.py` after building the grader. The two rows have the same restart event but different writer generations.

| Recording | First scan | First restart attempt | First event after restart |
| --- | --- | --- | --- |
| inspection | 69 | Admitted | 70, generation 2 |
| refusal | 69 | Deliberately refused after guest checks | 70, generation 3 |

On both forks, the operator confirmed the injected refusal, rechecked the pending job with `--check-only` and observed no grading request. We compared the private JSONL prefix byte for byte after refusal and again after completion. Both pairs of file observations matched. The grader returned 1/9 for the original and 9/9 for the repair. Policy rejected the test edit before execution. Another resume was refused after completion. With provider credentials unset, reconstruction reproduced the published bytes and replay verified 16 replies. The final CLI inventory was empty and EC2 confirmed the host stopped.

The test deliberately returned an error after a successful guest probe. Actual guest failure, a scanner still running and lost capture receipts remain separate cases. The published history binds the generation gap to the grade. The refusal records remain private.

### Reproduce on a dedicated lab

Start a fresh job with `capture_job --interrupt-inspection` as above. Set `JOB` from stderr. Use this sequence in place of the ordinary resume commands on a qualified exclusive lab. Keep the shutdown timer active. Check each result before continuing.

```sh
capture_job --resume-capture "$JOB" --refuse-inspection
capture_job --resume-capture "$JOB" --check-only
capture_job --resume-capture "$JOB" --interrupt-inspection
capture_job --resume-capture "$JOB" --refuse-inspection
capture_job --resume-capture "$JOB" --check-only
capture_job --resume-capture "$JOB" > recovered.json
```

For each arm require 69 events, generation 2 and next generation 3 after refusal. The driver acquires the fence and checks the graph and guest devices before returning the injected error. It stops before admitting cleanup. The operator requires that exact error, an empty report, unchanged history and two matching inventory reads before and after. Resources remain live.

For each arm require events 1–69 identical to its own pre-refusal history, generation 3 at the second inspector import at 70, matching scans at 82, two complete 139-event forks, 28 grading events, the original verdict controls and independent empty inventories. A generation gap alone cannot prove why an attempt failed or rule out transient provider effects.

An intent without confirmation, unexpected output, changed inventory or another fence advance without a committed suffix after confirmation requires manual reconciliation. Preserve private refusal records and journals. Never delete records to enable another attempt.

## Repair a committed first scan

A controller can die after committing the first scan in SQLite but before finishing event 69 in `lab.jsonl`. A 68-line file alone cannot distinguish this from an [unfinished scan](unfinished.md). Ordinary resume and read-only checks refuse the mismatch. Preserve both files and all SQLite sidecars.

On an exclusive Virtax 0.1.21 lab with the same job, challenges, driver, grader and artifact pins, use the [operator setup](#operator-drill). Leave the interruption commands out of the setup. To repair an existing job, run these steps separately and inspect each result before proceeding.

```sh
capture_job --resume-capture "$JOB" --repair-inspection-log
capture_job --resume-capture "$JOB" --check-only
capture_job --resume-capture "$JOB" > recovered.json
```

The [operator](../../../infra/test_branch_grade.py) holds the lab lock. The [ledger verifier](../../../scripts/check_native_ledger.py) also takes the native writer lock. It requires a single generation, exactly 69 committed events, the pinned endpoint policy, a valid first file check and the exact bytes of events 1–68. The final line may be absent, an exact prefix or already complete. Two matching inventory reads precede the append. The verifier rechecks the evidence, appends only missing bytes, syncs the file and compares two further inventory reads against the original observations. It then verifies both records and the endpoint policy again. When the CLI supplies machine phases they must be present for every machine and show running throughout. ID-only listings still need the adapter’s full state checks. It leaves the machines and writer generation unchanged.

Expect `published=false`, generation 1 and 69 events. A retry after a complete append syncs again and reports zero appended bytes. If any check fails, stop and preserve the job. Never truncate a mismatched record or infer a missing SQLite event. The subsequent resume still has to validate the retained guest and obtain a matching independent scan.

### Exercise both write failures

Use fresh challenges, an empty exclusive lab and an adapter built with `virtax-021,fault-drills`. Run `capture_job --interrupt-projection` and retain the printed job name as `JOB`. The controller dies by SIGKILL before writing the first byte on the positive fork. The next interruption kills it halfway through writing the negative fork's record. These commands deliberately leave resources running between steps.

```sh
capture_job --resume-capture "$JOB" --repair-inspection-log
capture_job --resume-capture "$JOB" --check-only
capture_job --resume-capture "$JOB" --interrupt-projection
capture_job --resume-capture "$JOB" --repair-inspection-log
capture_job --resume-capture "$JOB" --check-only
capture_job --resume-capture "$JOB" > recovered.json
```

Match each interruption's `missing_bytes` against its repair's `appended_bytes`. Verify that the second writer starts at event 70 on each fork. The public recording preserves the completed histories. Proving the original byte gaps requires the private before-and-after observations.

### Live projection result

At `2ec104d` on Virtax 0.1.21, the operator observed these results on the dedicated lab.

| Fork | First scan bytes present in JSONL | Bytes appended | Bytes appended on retry | Next writer |
| --- | --- | ---: | ---: | --- |
| Positive | None | 1,475 | 0 | Event 70, generation 2 |
| Negative | First half of the record | 742 | 0 | Event 70, generation 2 |

Both ordinary resume and `--check-only` refused the damaged projections. In each case the operator compared the damaged file with the committed prefix and all 69 repaired lines against the SQLite blobs plus line endings. The repaired prefix survived completion unchanged. Neither repair published a request. The completed job refused further repair. Recovery with provider credentials unset reproduced the published bytes. Final inventory showed zero machines, disks, Points and networks. EC2 confirmed shutdown.

The [redacted recording](projection.json) and [public test challenges](projection.hex) cover 306 events and 16 challenge replies. Replay from the repository root with `cargo build --locked -p tomo` followed by `python3 scripts/audit_recordings.py`. The two scans agreed on each fork. The original passed one of nine cases, the repair passed nine and the protected test edit was rejected before execution.

## Interrupt the repair itself

A process can die after appending a newline but before syncing the journal. A read-only check sees complete bytes in this case and cannot establish durability. Retry the explicit repair even when no bytes appear missing. It syncs the original file again. On an ordinary resume from event 69 the native driver also verifies and syncs the original descriptor before advancing the writer generation.

If inventory or policy changes after an append, the operator withholds success and preserves the appended bytes. Reconcile the discrepancy before retrying. Never shorten a journal to reproduce a failure.

### Reproduce on the exclusive lab

Start a fresh projection drill as above. Before repairing the positive fork, run each interruption in its own process and confirm SIGKILL with no success output. Keep the existing job name, pins and challenges. This procedure leaves the lab running until the final resume.

```sh
capture_job --resume-capture "$JOB" --repair-inspection-log --interrupt-repair partial
capture_job --resume-capture "$JOB" --repair-inspection-log --interrupt-repair partial
capture_job --resume-capture "$JOB" --repair-inspection-log
capture_job --resume-capture "$JOB" --repair-inspection-log
capture_job --resume-capture "$JOB" --check-only
capture_job --resume-capture "$JOB" --interrupt-projection
capture_job --resume-capture "$JOB" --repair-inspection-log --interrupt-repair partial
capture_job --resume-capture "$JOB" --repair-inspection-log --interrupt-repair before-sync
capture_job --resume-capture "$JOB" --repair-inspection-log
capture_job --resume-capture "$JOB" --repair-inspection-log
capture_job --resume-capture "$JOB" --check-only
capture_job --resume-capture "$JOB" > recovered.json
```

Each partial write appends half the remaining bytes, rounded down. The drill requires at least two missing bytes. The other cuts append all remaining bytes and kill the process just before or after sync. A successful repair reports four inventory reads. Each repeated repair must append zero bytes and leave generation 1 intact. The next inspection must resume at event 70 in generation 2.

### Live repair retries

On the dedicated Virtax 0.1.21 lab at `38f66ba`, each fork experienced one controller kill during first-scan publication and two repair-process kills. The table shows bytes still missing from the JSONL file after each interruption.

| Fork | Initial gap | First partial append | Second interruption | Successful repair appended | Retry appended |
| --- | ---: | ---: | ---: | ---: | ---: |
| Positive | 1,475 | 738 | 369 after another partial append | 369 | 0 |
| Negative | 742 | 371 | 0 before sync | 0 | 0 |

After each kill the operator compared the file against the exact prefix of all 69 committed SQLite records. Their bytes and generation 1 stayed unchanged. Read-only checks rejected every incomplete prefix. No repair reserved grading. Both forks kept their repaired history when generation 2 started the second inspection at event 70. Post-completion repair was refused. Recovery with provider credentials unset reproduced the published bytes. The final inventory held no machines, disks, Points or networks and EC2 confirmed shutdown.

The [recording](retry.json) and [public test challenges](retry.hex) replay as `retry` in `python3 scripts/audit_recordings.py`. They verify 306 completed events and 16 challenge replies. The table reports private observations during the drill. The replay cannot establish the original gaps or the timing of process kills. The [local tests](../../../scripts/test_grade_capture.py) also kill the process after sync. Host power loss remains untested.
