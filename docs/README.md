# Tomograph review guide

[Project overview](../README.md) · [Watch the demo](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/demo/replay.mp4) · [Open the replay guide](demo/#checkpoint-replay) · [Check the release](release/)

**Did the repair fix a double charge or just change the test?** Follow one recorded Virtax trial from a lost checkpoint reply to a verdict you can challenge offline.

## Trace the verdict

Use the event numbers in the [interactive timeline](demo/#checkpoint-replay). The [recording](runs/proof/portable/recording.json) stores three journals. The viewer numbers their events consecutively, while the [JSON guide](runs/proof/portable/#follow-the-evidence) starts each journal at one.

| Timeline | What to look for | Implementation |
| --- | --- | --- |
| **010–011** | The writer disappears after requesting a checkpoint. Its successor checks inventory twice and recovers the existing Virtax Point. | [Interrupted request](../adapters/virtax/src/bin/live/transport_fault.rs) · [Point matching](../adapters/virtax/src/bin/live/checkpoint_inspect.rs) |
| **048–052** | A controlled write advances only fork A. The parent, B and a later restore keep the original total. A disk-only boot loses the in-memory batch. | [Worker probes](../adapters/virtax/src/bin/live/proof.rs) |
| **074, 087, 231** | Two inspections agree on the repair. In a separate run, the candidate changes the protected assertion and never reaches grading. | [File inspection](../adapters/virtax/src/bin/live/file_probe.rs) · [Branch review](../adapters/virtax/src/bin/live/branch.rs) |
| **299, 306, 325, 332** | Four fresh VMs run nine cases each. Reversing the order leaves the original at **1/9** and the repair at **9/9**. | [Grading driver](../adapters/virtax/src/bin/live/grade.rs) · [Offline verifier](../scripts/verify_portable.py) |

**Challenge the result.** At event **325**, select **Change a passing answer**. [Export the edit](demo/#verify-the-edits) and check it with the verifier. Then [compare the two project-operated trials](runs/proof/rehearsal/). Their histories differ and all 36 answers agree.

## Choose a review path

| Goal | Start here |
| --- | --- |
| Check the recording with Python 3.10+ | [Offline ZIP](runs/proof/portable/) · [Published checksums](release/SHA256SUMS) |
| Run a new experiment | [Local Linux fixtures](experiments.md#run-the-local-experiment) · [Dedicated Virtax lab](runs/proof/pooled.md#reproduction) |
| Investigate failures | [Sixteen recovery drills](experiments.md#verify-sixteen-recorded-recovery-drills) · [Competing writers](experiments.md#wake-recovery) |
| Evaluate performance | [Four paired blocks on one host](runs/e1/balanced/) · [Earlier trial with public journals](runs/e1/matched/) |
| Find the code and design history | [Component map](experiments.md#components-and-limits) · [Virtax adapter](../adapters/virtax/) · [Original plan](master-plan.md) · [Engineering audit](implementation/audit.md) |

Public replay checks the recording for internal consistency. The [operator report](runs/proof/pooled.md#public-trial-and-offline-replay) covers private checks, host connectivity and cleanup. Independent live reproduction remains open.
