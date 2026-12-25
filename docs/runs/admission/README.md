# Scheduling on a single worker

[Driver revision](https://github.com/connex123/Tomograph/commit/21e46578d590db4a94fcd5e130271caea17df550) · [Sanitized results in run order](results.json)

Each run used the same [correct policy](../../../adapters/virtax/examples/correct.json), 10,000-event workload and BusyBox linux/amd64 manifest `sha256:aa0fa572d0630601cc88d8f42cd617c4703cef2448bef4a1dbfdcd7c64c39e8a`. Each returned the same four answers, a reward of one and an empty final inventory.

| Operator cap | Driver CPU affinity | Children admitted at once | Trial window overlap |
|---:|---:|---:|---:|
| 1 | 4 | 1 | 0 ms |
| 2 | 4 | 2 | 37.446 ms |
| 2 | 2 | 1 | 0 ms |

The third run restricted the driver's CPU affinity with taskset. The Virtax worker remained on the original four-vCPU host. This tests the local scheduling decision. It does not emulate an overloaded worker. Overlap includes waits and communication. Three individual trials cannot establish a speedup.

The policy reserves 1,024 MiB plus 640 MiB for each new guest including the parent, with no sharing discount. The allowance includes 512 MiB of guest memory and an estimated 128 MiB for the virtual machine monitor. The driver needs 2,304 MiB available at entry to attempt one child or 2,944 MiB and at least three available CPUs to attempt two. It samples again before starting children. Serial execution rechecks available memory after retiring the first child. Capacity is a local estimate, without atomic reservations or remote-worker discovery.
