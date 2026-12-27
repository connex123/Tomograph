# Recover two live grading VMs after a process crash

Revision `59bc533` ran the full fork-to-grade experiment with two external challenges on the dedicated Virtax 0.1.21 lab. The Rust driver killed itself with SIGKILL immediately after recording the second candidate's answers. Both grading VMs and both disks remained live. There was no published bundle.

A new process recovered the two trials, stopped and removed both machines, removed both disks and verified an empty inventory. With Virtax credentials unset, offline reconstruction then produced the same bytes as the live recovery. The final external listing found zero machines, disks, Points and networks. The EC2 host was stopped.

## Check the recorded result

From the repository root, use the [public test challenges](active.hex) and [306-event bundle](active.json).

```sh
cargo build --locked -p tomo
python3 -c 'import sys; sys.stdout.buffer.write(bytes.fromhex(open("docs/runs/branch-grade/active.hex").read()))' |
  python3 infra/test_branch_grade.py --review-stdin --grader target/debug/tomo \
    --worker-sha256 21607ea668593fed464d241f083b74b2d8289337707aadf30c9fdf839d7f9e38 \
    --scanner-sha256 cf79cebd9d0f8cf9f60b15d0a31d3d9c9321c352cc3c78bd58512a911498c744 \
    --replay docs/runs/branch-grade/active.json
```

Expect 16 verified challenge replies. The original scored 0, the repair scored 1 and the test edit was denied execution. The two fork histories each contain 139 events. The remaining 28 belong to the grade journal.

| Grade events | Writer | Recorded work |
| --- | --- | --- |
| 1–15 | Generation 1 | Initial inventory, two disk imports, two VM boots and two trials with nine answers each |
| 16–27 | Generation 2 | Six cleanup operations, each with an intent and receipt |
| 28 | Generation 2 | Final empty inventory |

The v2 bundle binds the restart position and generation into the grade digest. Event 16 is the only supported transition. Each writer has its own elapsed clock. The private validator checks the writer transition in SQLite and compares the original 15 records byte for byte. Public replay checks the exported sequence and scores. It cannot independently authenticate the host, SIGKILL or the private inventory reads.

## Operator procedure

Use the [trusted lab setup and reviewer inputs](review.md#run-a-fresh-review-on-a-trusted-exclusive-lab). The interruption is a deliberate drill. Build the adapter with `--features virtax-021,fault-drills` and keep the same driver and grader for recovery. Use fresh challenge bytes. A successful interruption leaves resources running and prints the private job name on stderr. Preserve the directory and keep the lab exclusive.

```sh
umask 077
python3 infra/test_branch_grade.py --review-stdin --grader "$TOMO" \
  --worker-sha256 "$WORKER_SHA256" --scanner-sha256 "$SCANNER_SHA256" \
  --worker "$WORKER" --scanner "$SCANNER" --root "$LAB_ROOT" \
  --live-disposable "$LIVE" --interrupt-grade < "$CHALLENGES"
```

Set `JOB` to the printed directory name. The same recovery command also applies to a reviewed run that crashed naturally at this precise boundary.

```sh
python3 infra/test_branch_grade.py --resume-grade "$JOB" --driver "$LIVE" \
  --root "$LAB_ROOT" --review-stdin --grader "$TOMO" \
  --worker-sha256 "$WORKER_SHA256" --scanner-sha256 "$SCANNER_SHA256" \
  < "$CHALLENGES" > recovered.json
```

The [operator checks](../../../infra/branch_cleanup.py) bind the endpoint, executable hashes, job name and grade request to the original attempt. Two independent CLI listings must match the recorded identities. The [Rust parser](../../../adapters/virtax/src/bin/live/grade_recovery.rs) recomputes the seeded answers before the adapter checks live resource ownership and topology. The recovery command has no candidate launch path.

After cleanup, use [offline publication recovery](review.md#recover-an-interrupted-publication) for further copies. Preserve all evidence on refusal. An incomplete trial, uncertain provider reply or second interruption during cleanup needs separate reconciliation. This drill covers a process crash between settled operations on trusted fixtures. It does not establish automatic recovery for every VM operation.
