# Recovery while the first inspection is unfinished

Event 68 records a running inspector. The same prefix can survive a crash before scanner installation, while reading a disk or while returning results. It cannot prove the scanner exited. A normal resume refuses this prefix. The dedicated retirement path treats the entire attempt as unusable.

## Live result at `36aff9a`

On the dedicated Virtax 0.1.21 lab, the controller received the scanner pause signal and died by SIGKILL on each fork. Ordinary resume failed both times. Each read-only check reported generation 1, 68 committed events and two inventory reads. We compared each 68-line journal prefix byte for byte before and after retirement and completion. Neither interruption produced a grading request.

Generation 2 abandoned the old attempt at event 69. Both replacement scans agreed on each fork. The original passed one of nine cases, the repair passed nine, and the protected test edit was rejected before execution. A further retirement attempt failed after completion. Offline recovery with provider credentials unset reproduced the published bytes. The final inventory showed zero machines, disks, Points and networks. EC2 confirmed the dedicated host stopped.

### Replay the 352 events

Use the [public test challenges](unfinished.hex) and [redacted v6 recording](unfinished.json) from the repository root. The two fork journals have 162 events each and grading adds 28. This drill used a separately pinned scanner. The public journal verifies the retirement sequence. It cannot independently prove the signal, guest process state or controller kill.

```sh
cargo build --locked -p tomo
python3 -c 'import sys; sys.stdout.buffer.write(bytes.fromhex(open("docs/runs/branch-grade/unfinished.hex").read()))' |
  python3 infra/test_branch_grade.py --review-stdin --grader target/debug/tomo \
    --worker-sha256 21607ea668593fed464d241f083b74b2d8289337707aadf30c9fdf839d7f9e38 \
    --scanner-sha256 515e26f39798c9208be54baa992a0b71ee729a68a13b86656870235ab0386f07 \
    --replay docs/runs/branch-grade/unfinished.json
```

Expect 16 verified challenge replies. To compare with [recovery after a completed scan](inspection.md), run `python3 scripts/audit_recordings.py`.

## Recovery contract

| Events on each fork | Required observation |
| --- | --- |
| 1–56 | Original worker, controls and three verified Points |
| 57–68 | First inspector running on its own boot disk and two copies |
| 69 | New writer records `scan_abandoned` for that exact machine |
| 70–73 | Stop arrival and machine removal matched to their intents |
| 74–79 | Remove right, left and boot disks with matching receipts |
| 80–92 | Fresh image, copies and inspector, then the first usable file check |
| 93–105 | Another independent inspector and matching file check |
| 106–162 | Cleanup followed by empty inventory |

The [driver](../../../adapters/virtax/src/bin/live/platform.rs) checks the complete graph twice before retirement. It requires the precise inspector identity, labels, serial attachments, source Points and disk sizes. A stop must confirm the stopped machine before removal. The replacement path opens only after two more inventory reads confirm the original five machines and three Points with no extra resources. It rejects reuse of retired identities.

The [ledger](../../../scripts/check_native_ledger.py) validates the retirement sequence and both new inspections. The [operator](../../../infra/test_branch_grade.py) includes the entire history in the grade digest. Only the replacement copies supply grading inputs. If verification fails, retain evidence and reconcile the provider state. A restart during retirement requires explicit authorization after event 70, 72, 73, 74, 76 or 78. These boundaries have distinct admission checks.

## Reproduce on an exclusive disposable lab

Use the [trusted lab prerequisites](review.md#run-a-fresh-review-on-a-trusted-exclusive-lab) and [capture_job shell function](inspection.md#operator-drill). Use fresh reviewer challenges and independently pin the scanner built below. Do not run the earlier interruption command. Build the adapter with `virtax-021,fault-drills` and the lab IP pin. From the repository root build the static scanner with its separate drill feature.

```sh
cargo build --release --locked --target x86_64-unknown-linux-musl \
  -p tomo-inspector --bin tomo-scan --features fault-drills
```

Set `SCANNER` and `SCANNER_SHA256` to the installed drill binary and its digest. Keep all binaries and inputs unchanged. Run `capture_job --interrupt-scan`, retain the private job directory name printed to stderr as `JOB`, and check each step before continuing. Resources stay running during interruptions.

```sh
capture_job --resume-capture "$JOB" --check-only
capture_job --resume-capture "$JOB" --retire-inspector --interrupt-scan
capture_job --resume-capture "$JOB" --check-only
capture_job --resume-capture "$JOB" --retire-inspector > recovered.json
```

Each check must identify the expected fork (positive then negative), exactly 68 committed events and the expected generation. An ordinary resume without the retirement flag must fail at this boundary. The retirement flag authorizes stopping and deleting the identified inspector and its three disposable disks. Never use this procedure on shared infrastructure.

The [drill scanner](../../../crates/inspector/src/bin/tomo-scan.rs) signals after reading and validating ext4 superblock geometry on the left copy. It then pauses for up to 60 seconds and returns an error if still running. The controller kills itself upon receiving the signal. A disconnect may end the guest process early. Recovery relies on stopping and removing its VM, regardless of whether that process survives the disconnect. The flag is unnecessary for ordinary scans.

A committed first scan at SQLite event 69 missing from JSONL has a [separate repair procedure](inspection.md#repair-a-committed-first-scan). Quarantine conflicting records. Other interruptions during retirement, lost capture receipts and untrusted workloads remain outside this procedure.

## Two crashes per fork

At `a1eed49` on Virtax 0.1.21, the first crash interrupted the scanner at event 68. The second killed the controller after event 73 confirmed removal of the inspector VM. Each fork still had all three disposable inspector disks. Ordinary resume failed, and two read-only inventory observations agreed before the next writer took over. Neither interruption published a grading request.

Generation 3 started with the right disk removal intent at event 74. It skipped the completed VM operations. Both the 68-line and 73-line prefixes survived byte for byte. Each completed fork still had 162 events. The extra crash changes the writer recorded on an existing intent.

The original passed 1/9 cases, the repair passed 9/9 and the protected test edit was rejected before execution. Repeating retirement after completion failed. Recovery without provider credentials reproduced the published bundle byte for byte. The final inventory had zero machines, disks, Points and networks. EC2 confirmed the host stopped.

Replay the [v7 recording](retirement.json) with [its public test challenges](retirement.hex) using the command above with both `unfinished` filenames changed to `retirement`. The scanner and worker pins are unchanged. The `retirement` row of `python3 scripts/audit_recordings.py` should show events 69 and 74 under generations 2 and 3 for each fork.

### Repeat the second interruption

Use the exclusive lab setup above with a fresh challenge pair. Start a new job with `capture_job --interrupt-scan` and set `JOB` from stderr. For this drill use the following sequence after that first interruption.

```sh
capture_job --resume-capture "$JOB" --retire-inspector --interrupt-retirement
capture_job --resume-capture "$JOB" --check-only
capture_job --resume-capture "$JOB" --retire-inspector --interrupt-scan
capture_job --resume-capture "$JOB" --retire-inspector --interrupt-retirement
capture_job --resume-capture "$JOB" --check-only
capture_job --resume-capture "$JOB" --retire-inspector > recovered.json
```

Each check should report 73 events, generation 2, next generation 3, two inventory reads and no publication. Check the positive fork first and the negative fork second. Stop on any mismatch. For a missing removal receipt, see the [pending removal procedure](#lost-inspector-removal-reply). For a pending right copy deletion, follow the [disk recovery procedure](#lost-right-disk-removal-reply). Stop on any other discrepancy.

## Lost inspector removal reply

Event 72 records the intent to remove the first inspector. A matching dispatch in SQLite proves that the driver reached the dispatch boundary. Neither record proves that the provider deleted the VM. The operator requires a confirmed stop of that same VM, the exact pending command and an intact journal. It checks the endpoint policy, both challenge bindings and two matching inventory observations before admitting the recovery driver.

The driver checks the full graph twice through the SDK. The inspector must be absent. All five original machines, three Points, their frozen disks, original boot disks and the three inspector disks must remain. An unexpected resource, a still-present VM or a missing disk blocks recovery. Keep the job and reconcile the discrepancy. Never repeat the deletion to test whether it worked.

After admission, the new writer closes operation 72 at event 73 with `recovered=true` and `absent_reads=2`. The original dispatch remains in the outbox. Only then can the driver retire the right copy, left copy and boot disk in order. A normal receipt already present at event 73 instead follows the [confirmed removal procedure](#two-crashes-per-fork), where the new writer starts at 74.

### Reproduce the dropped reply

Use the [exclusive disposable lab setup](#reproduce-on-an-exclusive-disposable-lab) with fresh challenges. Start with `capture_job --interrupt-scan` and save the private directory name as `JOB`. Run each step separately and stop on any discrepancy. Both disconnects intentionally leave resources running.

```sh
capture_job --resume-capture "$JOB" --retire-inspector --disconnect-inspector
capture_job --resume-capture "$JOB" --check-only
capture_job --resume-capture "$JOB" --retire-inspector --interrupt-scan
capture_job --resume-capture "$JOB" --retire-inspector --disconnect-inspector
capture_job --resume-capture "$JOB" --check-only
capture_job --resume-capture "$JOB" --retire-inspector > recovered.json
```

Expect 72 events with generation 2 and next generation 3 on each fresh fork. The read-only checks leave the pending dispatch open. A repeated disconnect and ordinary resume without retirement authorization must both fail. Verify that the private journal retains its entire prefix and the outbox has exactly one dispatch and one completion for the same command. The two independent file checks must agree before grading.

### Live inspector removal result

At `e28d6a6` on Virtax 0.1.21, the [transport drill](../../../adapters/virtax/src/bin/live/transport_fault.rs) dropped the response to the inspector removal on both forks. The controller died before recording either receipt. In each case the old inspector disappeared while the boot disk and both copies remained. A second disconnect and an ordinary resume failed. Two read-only checks left the events, run, commands, outbox and inventory unchanged. No grading request existed at this boundary.

On each fork, generation 3 preserved all 72 original records. The private outbox showed one dispatch under generation 2 and one completion under generation 3 for the same command. The recovered receipt at event 73 preceded removal of the right copy, left copy and boot disk. The replacement file checks at events 92 and 105 agreed. Closed recovery with provider credentials unset reproduced the published bytes. Final inventory showed no machines, disks, Points or networks and EC2 confirmed shutdown.

The [v8 recording](lost.json) and [public challenges](lost.hex) replay in the `lost` row of `python3 scripts/audit_recordings.py` after `cargo build --locked -p tomo`. The recording contains 352 events and 16 verified replies. It binds both writer changes, the recovered receipt and the disk order. The transport cut and private dispatch count are observations from the lab. The public file alone cannot establish the number of provider calls.

## Lost right disk removal reply

This recovery requires a normal VM removal receipt at event 73 followed by exactly one pending removal of the right copy at event 74. The old VM and right copy must be absent. The five original machines, their boot disks, three Points with frozen disks, the inspector boot disk and left copy must still match. A different target, missing survivor or reappearing resource blocks recovery. Preserve the job for investigation if any check fails.

Start a fresh job using the [dropped reply procedure](#reproduce-the-dropped-reply). Substitute `--disconnect-disk` for `--disconnect-inspector` on both forks. Expect 74 events at generation 2. Run the read-only checks before continuing with explicit `--retire-inspector` authorization. Two matching CLI inventories precede two full SDK graph checks. Generation 3 records the recovered receipt for operation 74 at event 75 without resubmitting it. Only then may the controller remove the left copy and boot disk. For a later loss, follow the [consecutive reply procedure](#consecutive-lost-replies).

### Live right disk result

At `f47aa5e` on Virtax 0.1.21, both forks lost the response to the right copy deletion. The first inspector and its right copy disappeared. Its boot disk and left copy remained. A repeated disconnect and a resume without retirement authorization failed. Two read-only checks preserved the journal, private SQLite state and inventory. Neither fork had published a grading request at the interruption.

Each private outbox recorded one dispatch under generation 2 and one completion under generation 3 for the same command. Both 74-event prefixes survived byte for byte. The replacement file checks agreed at events 92 and 105. Recovery with provider credentials unset reproduced the published bytes. The final machine, disk, Point and network inventories were empty and EC2 confirmed shutdown.

Replay the [v9 recording](disk.json) with its [public challenges](disk.hex) using `python3 scripts/audit_recordings.py` after `cargo build --locked -p tomo`. The disk row covers 352 events and 16 replies. Replay checks the writer transitions at 69 and 75, the identity of the recovered disk and the remaining removal order. The response loss and dispatch count rely on the live observations and private ledger.

## Consecutive lost replies

Each interruption below drops one response and kills the driver. The next writer must match the original dispatch, the exact journal prefix and two complete SDK reads before it can record a recovery receipt. A receipt marked recovered requires a writer transition. A normal removal receipt must stay with its original writer. This four-reply drill uses a normal stop receipt. For a lost stop reply, see the [five-reply procedure](#lost-stop-reply). The separate event 73 drill for a confirmed VM removal cannot be combined with these cuts.

Start a fresh job with `capture_job --interrupt-scan` on the exclusive disposable lab. Save its private name as `JOB`. Run each row in order using `capture_job --resume-capture "$JOB" --retire-inspector FLAG`, replacing FLAG with the indicated option. After each row run `capture_job --resume-capture "$JOB" --check-only`. Stop if the event count, surviving inventory or writer generation differs.

| Flag | Pending operation | Expected writer on a fresh drill | Surviving inspector disks |
| --- | ---: | ---: | --- |
| `--disconnect-inspector` | 72 | 2 | Boot, left and right |
| `--disconnect-disk` | 74 | 3 | Boot and left |
| `--disconnect-left` | 76 | 4 | Boot |
| `--disconnect-boot` | 78 | 5 | None |

The five original machines, their boot disks, three Points and frozen disks must survive throughout. The old inspector VM must remain absent. A repeated or earlier cut must fail. To exercise a subset, omit rows. Each omitted removal completes normally in the same writer and does not consume another generation.

After the positive fork, run `capture_job --resume-capture "$JOB" --retire-inspector --interrupt-scan` to begin the negative fork. Repeat the table there. Finish with `capture_job --resume-capture "$JOB" --retire-inspector > recovered.json`. For a full chain expect writer changes at events 69, 73, 75, 77 and 79 on each fork. Generations can skip if an unsuccessful attempt acquired a fence without writing events. Do not retry automatically when ownership or provider state is uncertain.

### Live consecutive removal result

At `8de199c` on Virtax 0.1.21, the driver lost all four replies in order on both forks. Each interruption preserved the prior journal prefix. At each boundary a repeat attempt and a resume without explicit retirement failed. A read-only check left the journal, run, commands, outbox and provider inventory unchanged. No grading request existed at any of the eight pending states.

Each of the eight affected commands had one dispatch and one completion under the next writer. The replacement inspections agreed on both forks. Closed recovery reproduced the published bytes with provider credentials unset. The machine, disk, Point and network inventories were empty before EC2 shutdown.

The [v10 recording](chain.json) and [public challenges](chain.hex) add 352 events and 16 challenge replies to the offline audit. Run `python3 scripts/audit_recordings.py` and inspect the chain row. Both forks show generations 2 through 6 at events 69, 73, 75, 77 and 79. Replay verifies the recorded identities, order, writer changes and grading decisions. The private dispatch counts and live inventory checks require separate evidence. This drill covers a confirmed stop followed by four lost deletion replies. It does not cover a missing stop receipt.

## Lost stop reply

Start with the [consecutive reply procedure](#consecutive-lost-replies). On each fork, immediately after the interruption at 68, run these commands separately before the table.

```sh
capture_job --resume-capture "$JOB" --retire-inspector --disconnect-stop
capture_job --resume-capture "$JOB" --check-only
```

The drill disconnects on the first response DATA frame of one forced Machine.Stop request. The driver observes convergence by reading the VM before it exits. It leaves the original stop dispatch open at event 70. Expect generation 2 on a fresh fork. All six machines and all disks must still exist. The inspector alone must be stopped.

On resume, two matching SDK reads must confirm the same stopped VM, desired stopped state, no assigned host, original attachments and exact surviving graph. The CLI check alone cannot establish these conditions. Absence of the VM blocks this path. The next writer closes operation 70 at event 71 with `recovered=true` and `stopped_reads=2`. A fresh identity and phase check precedes deletion. No second stop is issued.

To exercise all five lost replies, continue with the four rows above. Increase each expected generation by one. The replacement inspections then run under generation 7. To exercise the stop loss alone, omit all four rows. Never combine this path with the separate confirmed-removal interruption at 73.

### Live stop result

At `1afa402` on Virtax 0.1.21 both forks lost the inspector stop response and all four removal responses. Each of the ten interrupted commands had one dispatch in the private ledger and one completion by the next writer. At event 70 the inspector and all three disks remained. Recovery required two SDK observations of the same stopped inspector before the receipt at 71. At each interruption, repeating the cut and resuming without retirement authorization failed. Read-only checks preserved inventory, private command history and journal bytes. No grading request existed at those boundaries.

The replacement file checks agreed on each fork. Closed recovery without provider credentials reproduced the published bytes. Final inventories showed no machines, disks, Points or networks. EC2 confirmed shutdown.

Run `python3 scripts/audit_recordings.py` after building the Rust grader. The [v11 recording](stop.json) and [challenges](stop.hex) add 352 events and 16 replies. The stop row covers writer changes at events 69, 71, 73, 75, 77 and 79 on each fork. Replay rejects substituting evidence of absence for a stopped observation. The public recording cannot independently prove the transport faults, host inventory or dispatch counts.
