# Concurrent submission trials

[Sanitized measurements](results.json) · [Tested driver](https://github.com/connex123/Tomograph/commit/1d628a3c23f637ed3ca207a7eb9255acbdd14268) · [Example inputs](../../../adapters/virtax/examples/)

One 10,000-event trial per policy on the dedicated single-worker lab. Each trial used a fresh parent and two copies of a captured boot disk. The driver recorded both restore intents before launching either child. The private journals confirmed distinct machine receipts and corresponding removals. Neither child had a network interface. Each guest received an independently installed program at the same path. The host compared the submission against a first-event-per-ID reference, with an all-events baseline in the other guest.

| Policy | Cases passed | Reward | Pair ready | Trial overlap | Submission busy ticks |
|---|---:|---:|---:|---:|---:|
| First event per ID | 4/4 | 1 | 80.269 ms | 37.643 ms | 5 |
| Count all | 1/4 | 0 | 63.788 ms | 34.855 ms | 4 |
| First event per value | 3/4 | 0 | 68.405 ms | 36.760 ms | 6 |

The value policy missed a case where two different event IDs each carried a value of seven. It returned seven instead of fourteen. The four inputs cover unique events, a single retry, repeated IDs with equal values and a repeated reverse-order subset.

Pair readiness includes serial disk provisioning, concurrent restore requests and readiness checks. Overlap measures the intersection of two host-observed trial intervals, including communication and waits. It does not measure simultaneous CPU execution or establish a speedup. The guest-wide counters include kernel, probe and background activity. Busy ticks exclude idle, iowait and steal. MemAvailable endpoints cannot establish peak consumption. These short trials are insufficient to rank the programs by resource efficiency.

## Missing boot receipt

The SDK received a real create response. The fault hook discarded it before the controller stored the machine ID. The harness then killed the driver and checked that the durable log ended at boot intent. A foreign disk forced recovery to refuse the first attempt. The harness verified the inventory remained unchanged, removed its sentinel separately, then retried. Generation three found one matching running machine by its disk, token, role and shape. SQLite recorded one launch dispatch. Recovery removed the owned resources and refused replay.

The drill models controller-side receipt loss. It does not establish what happens during a network partition or ambiguous provider-side commit. The final independent inventory had no machines, disks, networks or Points.
