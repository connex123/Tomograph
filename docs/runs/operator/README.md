# Live operator acceptance run

## Rust proof and reset on Virtax 0.1.21

[Operator revision fcea14a](https://github.com/connex123/Tomograph/commit/fcea14a2c90c3a2bcd670f7e7c6a46332894c51c) · [HTTP results and binary hashes](proof-021.json) · [Run the pair](../../../scripts/operator.md#rust-continuity-controls)

The private loopback API accepted a batch of 317 on a dedicated nested Linux host. Each experiment started with a different challenge and a separate capture. The operator checked the secret-dependent answers in memory and compared the public transcript with the private journal. Both runs produced nine public observations. A separate CLI check confirmed that machines, disks, Points and networks were empty before and after each experiment.

| Public transcript | Parent, B and D | A | Cold C | Events | Ordinary verifier |
|---|---:|---:|---|---:|---|
| [Continuity](../proof/batch-317.json) | 50,403 | 50,404 | Empty | 80 | Accept |
| [Reset](../proof/reset-317.json) | 50,403 | Empty | Empty | 81 | Reject at A observation 45 |

The reset removed A’s volatile sum but left its disk marker intact. The reset verifier accepted only the second transcript. An operator job marked complete means the requested experiment met its own checks, including an expected loss of continuity in reset mode.

Unauthenticated requests returned 401. Concurrent launches and repeated request IDs returned 409. Reopening the manager returned the same verified evidence and refused a repeated launch. Each run showed 14 distinct journal lengths during polling. This measures what the client saw, independent of the total event count.

The harness exercised the HTTP API. Browser interactions were checked separately with simulated DOM inputs. The [offline replay](../proof/) checks the public answers, aliases and verifier outcomes. It cannot repeat the private challenge or prove the origin of a recording.

## Earlier four-experiment run

The [smoke harness](../../../infra/test_operator_live.py) at [c59bd90](https://github.com/connex123/Tomograph/commit/c59bd90dd61afb0e27261189f837103ad9c1f0e1) drove four consecutive experiments through the private loopback API on one m7i.xlarge lab with nested virtualization. All nodes reported build d9ad17fef3331ffd. The driver was rebuilt with the locked dependencies. The deployed Python files and HTML matched local SHA-256 checksums.

| Experiment | Batch | Result | Journal events | Receipts |
|---|---:|---|---:|---:|
| Continuity | 17 | Verified | 67 | 27 |
| First event per ID | 10000 | 4/4 | 43 | 17 |
| Count every event | 10000 | 1/4 | 43 | 17 |
| First event per value | 10000 | 3/4 | 43 | 17 |

Only the ID policy earned a reward. The value policy loses legitimate events when two IDs carry the same value. Every run ended with two empty inventory reads. Separate Virtax CLI checks before and after the suite returned empty machine, disk, Point and network lists.

Unauthenticated reads and launches returned HTTP 401. A second launch during each run and a replay after completion returned HTTP 409. A fresh manager reopening the same database also refused each replay.

The [aggregate output](results.json) counts distinct journal lengths observed while polling every 200 ms. Polling can skip intermediate events. Null fields indicate measures that do not apply to that mode. This is one end-to-end integration check. Browser interaction was tested separately using a local fixture driver. No public endpoint is deployed.

[Private operator instructions](../../../scripts/operator.md)
