# Same files, different forks

Can a valid grading request for fork B authorize fork A when every approved file matches? Two fresh Virtax 0.1.21 forks produced identical left and right manifests. Each fork had two independent inspections. Their run tokens and journal fingerprints differed.

| Inspections | Request | Grading request written | Observed driver launches | Grade VM boots in journals |
| --- | --- | --- | ---: | ---: |
| A | B | No | 0 | — |
| B | A | No | 0 | — |
| A | A | Yes | 1 | 2 |
| B | B | Yes | 1 | 2 |

Both matched controls scored 4/8 on the original and 8/8 on the repair. Each completed 54 operations over 144 events. The matching controls ran last to check that grading worked after both refusals.

## Replay offline

Run from the repository root with Python 3.10 or newer on Linux.

```sh
python3 scripts/fork_swap.py replay docs/runs/multifile/swap abfd56db798eababa1355115dcc4c16afb437f1314e38d230c99dcd1412ff48e
```

The verifier reconstructs each request from its journal, repeats the comparison used by the operator, and checks all four ordered traces, distinct journal tokens, receipts and results. [Run a fresh trial](../../../../fixtures/multifile-case/#cross-fork-grading-requests) in a dedicated lab.

The operator held one exclusive lock. Each refusal raised the specific handoff mismatch and left an empty private grading directory. The [dispatch monitor](../../../../scripts/dispatch_audit.py) recorded subprocess launches between inventory checks. This evidence covers this operator. It cannot independently authenticate the collector or exclude activity elsewhere on the host. Replacing a journal and its matching request together is outside this test.

## Separate Linux CPU calibration

Before the VM trial two owned worker processes ran on the same lab host. The parent sampled user and system ticks from Linux procfs. Each child measured its own process CPU time. An idle sample fixed a 20.033 ms tolerance before scoring, including two 10 ms ticks, two clock resolution increments and measured idle overhead.

| Active workers | A measured CPU (ms) | B measured CPU (ms) |
| --- | ---: | ---: |
| Neither | 0 | 0 |
| A | 120 | 0 |
| B | 0 | 110 |
| Both | 120 | 110 |

The target was 120 ms of CPU per active worker. The largest absolute difference between counters was 10.001 ms. Both counters rely on Linux accounting. These numbers describe worker processes only. VM boundaries, shared backend costs and cgroup attribution remain unverified.

Run `python3 scripts/vm_accounting.py` for fresh samples. The [calibration tests](../../../../scripts/test_vm_accounting_review.py) recompute the deltas and threshold from [process.json](process.json). This separate file is outside the swap fingerprint.
