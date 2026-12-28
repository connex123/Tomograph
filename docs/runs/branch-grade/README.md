# From a restored sibling to its grade

[Grade from held checkpoints](held.md)

[Retire an unfinished inspector](unfinished.md) · [Recover between independent scans](inspection.md) · [Resume from captured siblings](capture.md) · [Reconcile a lost removal reply](removal.md) · [Recover two live grading VMs after SIGKILL](active.md) · [Verify all 16 challenge replies and replay a recovered publication](review.md) in the follow-up experiment.

Revision `35e9737` ran on the dedicated Linux lab with Virtax 0.1.21, build `8c7846ee18fee6db`, rules 10. The [redacted recording](run.json) contains all 306 ordered events across three journals. Each journal starts and ends with two empty inventory reads.

## Replay without AWS or Virtax

From the repository root, build the Rust grader and run the Python verifier.

```sh
cargo build --locked -p tomo
python3 infra/test_branch_grade.py --replay docs/runs/branch-grade/run.json --grader target/debug/tomo
```

| Candidate | What changed | Outcome |
| --- | --- | --- |
| Restored A | Original task files | Passed 1 of 9 cases, reward 0 |
| Restored B | Repaired solution | Passed 9 of 9 cases, reward 1 |
| B in a separate control fork | Edited the expected answer | Rejected before execution, no reward |

The first case sums 317 distinct records to 50,403. The second retries record 1. A returned 50,404 and B kept the total at 50,403. The final seven cases also distinguished the solutions. Replay regenerates the cases with seed 2185029208 and checks all 18 answers independently of the Rust verdict.

## Follow the evidence

1. The [driver](../../../adapters/virtax/src/bin/live/branch.rs) installs the original task before capturing the live parent. Two restores answer the worker challenges. A changes its in-memory sum. A and B write distinct markers. A late restore keeps the initial state and a disk-only boot lacks the in-memory answer.
2. The harness changes one task file on B. It checks the bytes on both siblings, remounts each root read-only and captures the two final Points. The original parent Point cannot supply either inspection.
3. Two fresh inspectors each read independent copies of both final disks. The [ledger checker](../../../scripts/check_native_ledger.py) follows machine, Point, frozen boot, disk copy and inspector identities. The scans must agree on the protected task trees.
4. A separate fork repeats the procedure with an edit to the test. The [collector](../../../infra/test_branch_grade.py) verifies both private SQLite journals against their event logs, checks challenge replies and binds both redacted histories into the grade request. It submits only the allowed candidate bytes to two fresh grader VMs running the trials as UID 65534.
5. Each trial carries the handoff, candidate and case digests. Changing even a timestamp in a completed control history invalidates the original handoff. The [regression tests](../../../scripts/test_grade_branch.py) exercise this substitution and other mutations.

| Journal | Events | Operations | VMs | Disks | Points | Last event, seconds |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Candidate fork | 139 | 49 | 7 | 11 | 3 | 11.063 |
| Test-edit fork | 139 | 49 | 7 | 11 | 3 | 10.041 |
| Grading | 28 | 10 | 2 | 2 | 0 | 10.645 |

Clocks restart for each journal. These measurements exclude host startup, compilation and orchestration between runs. The final external inventory contained zero machines, disks, Points and networks. The EC2 instance was stopped.

## Trust boundary

This is one uninterrupted run with controlled fixture edits, one seed and a trusted host. The public replay verifies consistency and scoring. Provider IDs are replaced with per-journal aliases and run tokens are hashed. The private challenge bytes, provider records and SQLite databases are excluded. Replay cannot authenticate the host, recompute the private challenge responses or prove that an entirely fabricated replacement recording is genuine. This original recording used ephemeral challenges. The follow-up covers reviewer inputs and publication recovery. A subsequent drill covers live graders after both trials. One dropped removal reply has also been tested. Other in-flight provider calls and arbitrary submissions remain open.
