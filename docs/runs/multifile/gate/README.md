# Can an incorrect inspection start a grader?

Nine substitutions reached the live grading boundary. All nine stopped before the operator wrote a request or launched the driver. Three fooled a simple agreement check. Both reports described the same wrong files.

| Files reported for the repair | First scan changed | Second scan changed | Both changed | Driver launches |
| --- | --- | --- | --- | --- |
| Original | Blocked | Blocked | Blocked | 0 |
| Writer only | Blocked | Blocked | Blocked | 0 |
| Reader only | Blocked | Blocked | Blocked | 0 |

The unchanged control ran last through the same function. It launched one driver. Two VM boot receipts and the clean grades (original 4/8, repair 8/8) match the [earlier experiment](../). This checks that a working grader was available.

## Repeat the decision offline

From the repository root on Linux with Python 3.10 or later, run

```sh
python3 scripts/inspection_gate.py replay docs/runs/multifile/gate 98b1952006e81932ce01f872c2daebead20b63350dca9540f647cb1018e4ec2a
```

Replay rebuilds the substitutions from the frozen manifests, repeats admission, checks each launch trace and verifies the control handoff, journals and grades against the pinned recording. The [interactive challenge](../twice/#challenge-the-disk-inspections) uses a separate recording.

## What the experiment measures

The [collector](https://github.com/connex123/Tomograph/commit/983706cfe89cf3be6fb608338f6f852bbcc5f38a) ran a fresh fork on Virtax 0.1.21. Two inspector VMs read the disks. We changed copies of the repair reports at events 52 and 65, leaving guest disks and the original journal intact. The operator compared each report against the approved pair, stopping at the first mismatch.

Under one exclusive lab lock, each attempt started and ended with empty machine, disk, Point and network inventories. A CPython audit hook observed subprocess launches during dispatch. Rejected job directories stayed empty. The control contributed 28 grading events after 116 fork and inspection events.

Zero launches applies to this operator's grading path. Inventory snapshots alone cannot exclude a short-lived VM. The trace depends on the collector and supplies no independent host-wide telemetry. Replay verifies consistency with the published digest and cannot authenticate the collector.

[Run a fresh live trial](../../../../fixtures/multifile-case/#live-grading-gate)
