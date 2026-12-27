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

The [ledger](../../../scripts/check_native_ledger.py) validates the retirement sequence and both new inspections. The [operator](../../../infra/test_branch_grade.py) includes the entire history in the grade digest. Only the replacement copies supply grading inputs. If verification fails, retain evidence and reconcile the provider state. A partially completed retirement cannot be resumed automatically.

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

A committed SQLite event 69 missing from JSONL is a different failure. Quarantine conflicting records. Further crashes during retirement, lost capture receipts and untrusted workloads remain outside this procedure.
