# A lost removal reply during grading recovery

Revision `9f83299` ran on the dedicated Virtax 0.1.21 lab. The grading driver died after saving both answers. The first cleanup driver stopped the right VM, sent its removal request, lost the response and died. The next driver confirmed the VM was absent and completed the original operation without issuing it again.

| Grade events | Writer | Evidence |
| --- | --- | --- |
| 1–15 | 1 | Both trials committed before SIGKILL |
| 16–18 | 2 | Stop intent and receipt, then removal intent 18 for VM alias `r04` |
| 19 | 3 | Recovered receipt for operation 18 with two absence checks |
| 20–28 | 3 | Left VM and both disks removed, final inventory empty |

The [transport drill](../../../adapters/virtax/src/bin/live/transport_fault.rs) waits for nonempty response data and cuts the connection before forwarding that data to the client. The operator tried to repeat the drill while the removal was pending. The request was refused, the JSONL hash stayed unchanged and no verdict appeared. Regular recovery then succeeded. Offline reconstruction produced identical bytes with Virtax credentials unset. External inventory showed zero VMs, disks, Points and networks. The EC2 host was stopped.

## Replay the result

From the repository root, use the [public test challenges](removal.hex) and [306-event bundle](removal.json).

```sh
cargo build --locked -p tomo
python3 -c 'import sys; sys.stdout.buffer.write(bytes.fromhex(open("docs/runs/branch-grade/removal.hex").read()))' |
  python3 infra/test_branch_grade.py --review-stdin --grader target/debug/tomo \
    --worker-sha256 21607ea668593fed464d241f083b74b2d8289337707aadf30c9fdf839d7f9e38 \
    --scanner-sha256 cf79cebd9d0f8cf9f60b15d0a31d3d9c9321c352cc3c78bd58512a911498c744 \
    --replay docs/runs/branch-grade/removal.json
```

Expect 16 verified challenge replies, rewards 0 and 1, and rejection of the edited test. The recording has 306 events. Replay validates the two writer transitions and requires a single removal intent for the right VM. The public data alone cannot authenticate the live transport failure or private inventory observations.

## What the operator can safely conclude

A timeout or disconnect leaves the removal outcome unknown. The driver cannot infer success from the missing reply. It must find the expected left VM and both boot disks, with no right VM or unrelated resources. The CLI reads inventory twice. The Rust adapter also compares two detailed observations including ownership, phase and boot identities.

If the right VM remains, the operator helper briefly polls the unchanged inventory. A persistent VM, reappearance after absence, wrong remaining VM, missing disk or additional resource blocks cleanup. Preserve the journal on refusal. Never submit the same removal again to find out whether it succeeded.

## Reproduce on an exclusive disposable lab

Use the [active grading drill](active.md#operator-procedure) through the first interruption. It requires a reviewed build with `virtax-021,fault-drills`, fresh reviewer challenges and the private job name. Do not run the ordinary cleanup command yet. Confirm the driver has stopped with two recorded trials and 15 grade events.

The next command deliberately drops the removal reply and causes a second SIGKILL. It leaves an unfinished job and returns no verdict.

```sh
python3 infra/test_branch_grade.py --resume-grade "$JOB" --driver "$LIVE" \
  --root "$LAB_ROOT" --review-stdin --grader "$TOMO" \
  --worker-sha256 "$WORKER_SHA256" --scanner-sha256 "$SCANNER_SHA256" \
  --disconnect-removal < "$CHALLENGES"
```

Continue with ordinary recovery. This command reads the 18-event prefix, reconstructs the outstanding operation and checks the remaining resources before issuing any cleanup calls.

```sh
python3 infra/test_branch_grade.py --resume-grade "$JOB" --driver "$LIVE" \
  --root "$LAB_ROOT" --review-stdin --grader "$TOMO" \
  --worker-sha256 "$WORKER_SHA256" --scanner-sha256 "$SCANNER_SHA256" \
  < "$CHALLENGES" > recovered.json
```

The [native journal](../../../adapters/virtax/src/bin/live/native.rs) checks the writer generations and original pending dispatch. The [adapter](../../../adapters/virtax/src/bin/live/platform.rs) closes operation 18 with a recovered receipt. The [independent validator](../../../scripts/check_native_ledger.py) checks the completed journal, SQLite commands and dispatch history. The grade digest covers both restart positions and their writer generations. Closed jobs can be [reconstructed offline](review.md#recover-an-interrupted-publication).

This procedure covers one lost reply for the right grader after a confirmed stop. It requires both trial results and an intact journal. Other interruption points, incomplete storage and untrusted workloads require separate validation.

## Check before cleanup

Use the following command after both trials at event 15 and again after the lost reply at event 18. It requires the same job, signed-in lab endpoint, driver file, grader, artifact pins and reviewer inputs. It reads the provider inventory and runs the local grader to verify the saved answers. It does not start the cleanup driver, rerun guests, advance the writer generation or publish a bundle.

```sh
python3 infra/test_branch_grade.py --resume-grade "$JOB" --driver "$LIVE" \
  --root "$LAB_ROOT" --review-stdin --grader "$TOMO" \
  --worker-sha256 "$WORKER_SHA256" --scanner-sha256 "$SCANNER_SHA256" \
  --check-only < "$CHALLENGES"
```

| Grade events | Expected state on a fresh drill | Required inventory |
| --- | --- | --- |
| 15 | Generation 1, no pending removal | Both graders running, both disks retained |
| 18 | Generation 2, removal pending in the journal | Left grader running, right grader absent, both disks retained |

Both successful checks report `published=false`. The current generation can be higher after an earlier writer took the lock and recorded no events. The next writer must advance exactly once from the observed generation. If the CLI supplies machine phases, they must remain visible on every read. A briefly visible right grader at event 18 must be stopped. Two consecutive observations must show its absence. A read-only check cannot authorize a later cleanup. The actual resume repeats the checks and uses the SDK to verify ownership, shape, disks and placement.

The operator verifies SQLite events, commands and dispatch records against the private JSONL file before reading inventory and again afterward. A changed job, ledger, report, writer generation or dispatch history blocks the driver. The checks apply only to this two-grader protocol. Preserve the private evidence if a check fails.

## Live cleanup checks

At `1148aec` the dedicated Virtax 0.1.21 lab ran the read-only check twice at each boundary. The operator compared the JSONL journal with every SQLite event and compared the events, run, command and outbox records before and after each check. Both 15-event checks left generation 1 intact. Both 18-event checks left generation 2 intact. A second attempt to inject a lost reply was refused. No check published a verdict.

The private outbox showed one intent and one dispatch under generation 2 for the original removal, followed by one completion under generation 3. The recovered receipt at event 19 referenced operation 18 and recorded two absence checks. Both grading prefixes survived unchanged. The closed job refused further checks. With provider credentials unset, offline recovery reproduced the published bytes. Final inventory had no machines, disks, Points or networks. EC2 confirmed shutdown.

The [preflight recording](preflight.json) and [public test challenges](preflight.hex) replay as `preflight` in `python3 scripts/audit_recordings.py` after building the grader. Replay checks the recovered receipt, its target and its position among 306 events. It also verifies 16 challenge replies. The public file excludes the private outbox and cannot independently establish provider call counts. [Regression tests](../../../scripts/test_grade_branch_recovery.py) simulate a reappearing VM, a stopped survivor, missing dispatch evidence and changes to the writer generation.

## Combine inspection and cleanup interruptions

Use fresh inputs and the [exclusive lab setup](inspection.md#operator-drill). The following procedure needs the fault-drill driver and the same artifacts, challenges and job name throughout. Start with `capture_job --interrupt-projection` and save the private job name as `JOB`.

```sh
capture_job --resume-capture "$JOB" --repair-inspection-log --interrupt-repair after-sync
capture_job --resume-capture "$JOB" --repair-inspection-log
capture_job --resume-capture "$JOB" --check-only
capture_job --resume-capture "$JOB" --interrupt-projection
capture_job --resume-capture "$JOB" --repair-inspection-log --interrupt-repair after-sync
capture_job --resume-capture "$JOB" --repair-inspection-log
capture_job --resume-capture "$JOB" --check-only
capture_job --resume-capture "$JOB" --interrupt-grade
```

Run each step independently. Each `after-sync` intentionally kills the operator after the file sync, before the operator can acknowledge success. Check that all 69 lines match the SQLite records including newlines. The explicit retry should append zero bytes and verify inventory again. A plain capture resume can now interrupt grading after both trials. Combining a grading interruption with another fault or a check in the same invocation is refused.

At grade event 15, run [the read-only check](#check-before-cleanup). On the exclusive lab, create a single temporary, unattached 1G disk with a unique name using the Virtax CLI. Save its returned ID privately and verify that it is the only change from the previous inventory. With that disk present, try the read-only check and then ordinary grading recovery. Require both to exit with `InventoryConflict`, no standard output and no published bundle. Any other error is inconclusive.

Compare the original journal, SQLite events, writer generation, commands, outbox, report, request and attempt receipt after each refusal. Confirm the inventory still includes exactly the additional disk. Remove only the new disk by its saved ID and confirm the original inventory twice. Recheck the pending grade, run the [lost-reply drill](#reproduce-on-an-exclusive-disposable-lab) and repeat the conflict test at event 18 with a new disk. Finish with ordinary grading recovery once the inventory is restored. Stop on any mismatch. This test requires exclusive control of the disposable lab.

### Combined live result

Revision `393b863` ran on the dedicated Virtax 0.1.21 lab. The positive fork lacked 1,475 bytes and the negative fork lacked 742 bytes after the first interruption. Each repair process died immediately after syncing its append. The operator compared all 69 lines with the committed SQLite records. Both explicit retries appended zero bytes on both forks. The next writer started at event 70 and the second scan agreed with the first.

| Grade boundary | Temporary conflict | Read-only check | Cleanup request | Writer generation after refusal |
| --- | --- | --- | --- | ---: |
| Both trials recorded at 15 | One extra disk | Refused | Refused | 1 |
| Removal reply lost at 18 | A different extra disk | Refused | Refused | 2 |

All four attempts exited with `InventoryConflict` and empty standard output. Each left the job unpublished. The private journal, database records, report, request and attempt receipt stayed unchanged. The temporary disk remained present until the operator removed it by its saved ID. After both inventory restorations the checks passed. The private outbox showed one dispatch for operation 18 and one completion in generation 3. Offline recovery reproduced the published bytes with provider credentials unset.

Replay the [recording](combined.json) with its [public challenges](combined.hex) by running `cargo build --locked -p tomo` and `python3 scripts/audit_recordings.py` from the repository root. The `combined` row covers 306 events, 16 challenge replies and all four writer transitions. The recording verifies the completed histories. Evidence of the process kills, temporary disks and refusals comes from the live observations. The final inventory contained no machines, disks, Points or networks. EC2 confirmed the dedicated host stopped.
