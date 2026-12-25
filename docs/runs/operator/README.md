# Live operator acceptance run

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
