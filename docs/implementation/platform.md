# G0–G1 | Prove live branching on native Virtax

**Release question.** Can a reviewer choose a batch at runtime, resume its uncommitted work in independent children, and demonstrate which state a disk-only boot loses? Produce a direct Rust SDK reference run before adding Tomograph scheduling or a custom guest service. Reuse the fixture and the independent verifier unchanged when the controller replaces the driver.

This is a work package. The interfaces below are proposed Tomograph contracts. No host or SDK version has passed qualification yet.

## Parallel work queue

| Ticket | Owner and output | Prerequisite | Review test |
|---|---|---|---|
| P01 | Platform adapter builds a version-locked Rust client and a capability matrix for the chosen release | Shared build skeleton | Build with the lockfile, enumerate resources and identify the connected cluster. Unknown versions or fields invalidate the relevant capability. |
| P02 | Fixture owner builds a pinned OCI image containing a long-lived worker and a one-request local client | Fixture protocol below | Exercise both binaries locally, restart the worker, and show durable input survives while the challenge disappears. |
| P03 | Verification owner builds an independent reference calculator and transcript checker | Matrix below | Replay golden and corrupted synthetic transcripts. Simulated input cannot qualify as live evidence. |
| P04 | Platform owner adds read-only preflight and an explicitly selected live disposable probe | P01, P02 | Record a real boot, typed input and bounded output, machine state, operation identities and inventory return to baseline. |
| P05 | Adapter owner runs the native fork, control boot and late restore | P04, P03 | Run the complete matrix twice with different batch sizes and fresh challenges. |
| P06 | Independent reviewer reruns the experiment from a clean client with the same image and cluster revision | P05 | Choose an unseen input, check raw observations independently, test a deliberate worker reset and confirm cleanup. |

P01–P03 can start together. Share the event schema with recovery and reporting owners before P04. Use an isolated test deployment with a unique run ID and exclusive mutation access. Before the durable controller exists, persist a minimal append-only intent and receipt ledger for each live probe. Do not represent this as crash recovery certification.

## G0 qualification contract

The proposed `tomo doctor` is observational by default. The proposed `tomo doctor --live` also boots a disposable fixture and verifies removal. Each check emits `{check, status, observed, source, required_for, remediation}`. Status is supported, failed, unknown or unavailable. Only an observed successful live check qualifies a platform capability.

1. Record client, server, worker, kernel, module ABI, architecture, image digest, storage topology and free pool space. Verify compatibility, actual KVM access, usable installer configuration and worker health. Record whether the host is nested or bare metal. A KVM device file or dry run alone cannot qualify the host.
2. Confirm rights to enumerate, create, inspect and remove each resource used in the run. Verify the reserved owner label and per-operation identity can be read back. Point and fork labels may inherit from the parent. Explicitly override and verify operation identity where supported. Never authorize deletion from an inherited label alone.
3. Probe native exec with non-terminal binary stdin, explicit input end, separately capped output/error streams and exit status. Open a fresh exec stream per request. No stream spans capture. Prefer no NIC. If the installed release needs a NIC, use a separate isolated network per branch, deny external egress and test isolation. Verify any host service access independently.
4. Record the capability of guest services, raw block attachment, BTF, cgroup delegation, PSI and tracepoint attribution separately. Unavailable optional checks block dependent work only. Never infer a service, filesystem or metering guarantee from a successful fork.
5. Qualify capacity for the parent and concurrent A/B. If necessary, remove C after its completed observation before creating D. Document the actual coexistence pattern. Insufficient pool space, inability to bound the experiment or ambiguous resource ownership stops provisioning.

## SDK seam and resource ownership

- `observe_inventory(scope)` returns externally observed IDs, kinds, phases and dependencies. Save pre-run and post-run views independently of the driver's ledger.
- `submit(intent)` returns an external receipt or an uncertain outcome. Save generation, source, child ordinal, operation ID and requested name before the call. Record the returned resource ID immediately. Use explicit disk copies where a convenience helper would hide intermediate resource creation.
- `observe_until(receipt, expected, deadline)` returns the actual terminal phase, provider failure reason or unknown outcome. Track capture accepted, Point ready, copy ready, machine running and fixture responsive separately. Dropping an SDK wait does not cancel remote work. On uncertainty reconcile before another mutation. Stop if identity cannot be proved.
- `fixture_request(machine_id, generation, request)` runs the fixed in-guest client against its own worker over a local Unix socket. Route solely by the external machine identity. Verify returned generation context at the driver. Never embed credentials or branch identifiers in the parent snapshot as proof of a child's identity.
- `cleanup_owned(ledger, inventory)` removes positively identified probe resources in dependency order. Confirm machine stop and removal, enumerate remaining writable disks, remove the owned Point after all copies and checks, and verify its frozen disks disappear with it. Release unused owned networks last. Preserve unrelated and pre-existing objects. Emit unresolved IDs and fail the live check if inventory cannot converge.

## G1 fixture and oracle

For positive integer n in 1..10,000, the fixture's durable input is the sequence 1 through n and a run-specific public marker. Persist and synchronize those files and the containing directory on the boot filesystem. Verify the same marker inside every machine, including C. The worker starts with an empty accumulator on every ordinary boot. A single explicit prepare request processes the sequence into an uncommitted sum and stores a fresh 32-byte random challenge in RAM. The driver computes the expected sum independently as n(n+1)/2.

Use a transient binary input stream for the challenge. Keep it out of arguments, environment, durable inputs, logs, traces and exported transcripts. Disable swap and core dumps in this controlled fixture. Finish prepare, drain requests and put the worker in a quiescent, queryable state. Capture P while the worker remains alive. Wait for P readiness. Match every frozen disk by block name. Each child receives a separate writable copy of each required disk. Match network device names as required. C boots normally from its own equivalent copies with the same worker command and no Point.

Generate a fresh public nonce after P is ready. Ask each worker to compute SHA-256 over a fixed protocol tag, the retained challenge, the nonce and the current sum encoded as an unsigned 64-bit big-endian integer. Use the standard library implementation supplied by the chosen dependency. The controller computes expected answers independently. A fresh worker reports empty status and no digest. Never send prepare to any child. This controlled witness demonstrates continuity of the fixture. It cannot attest a hostile guest or prove arbitrary process equivalence.

| Machine | Initial query | After changing A only | File at the branch marker path |
|---|---|---|---|
| Parent | Original sum and matching digest | Original sum | Original marker |
| A from P | Original sum and matching digest | Original sum plus 1 and updated digest | A marker |
| B from P | Original sum and matching digest | Original sum | B marker after a separate explicit write |
| C cold boot | Ready, empty, durable inputs intact | Empty if retained | Original marker |
| D from P, created after A and B writes | Original sum and matching digest | Original sum | Original marker |

Read B before and after its own marker write, then recheck A and parent. Issue a second fresh nonce after mutation to prevent acceptance of cached responses. A failed C boot, missing durable input or missing worker response is an invalid control. Keep disk continuity and RAM continuity as separate assertions.

## Evidence and rejection tests

Emit the image and version manifest, native operation receipts with elapsed times, named disk lineage, run-scoped aliases, public nonces, per-machine observations, expected digest comparisons, linked inventory snapshots and cleanup results. Keep the challenge private. An offline reviewer can check equality, lineage and verdict consistency. Independent verification of the secret-dependent calculation requires a fresh live run. Record cold and warm observations separately.

Reject duplicate child disk IDs, unexpected parent mutation, swapped branch identity, missing readiness, missing C evidence, expired waits classified as success, or cleanup without an external inventory. Test the verifier with one altered observation at a time. In a separate negative live run reset one child's volatile state through the fixture protocol. The checker must flag precisely that lost continuity while durable inputs remain readable. A successful negative test never counts toward a passing positive run.

**Handoff.** G1 closes only after P06. Give recovery the operation boundaries and inventory fixtures, guest services the quiescence protocol, and benchmarking the unmodified native driver. Keep a failed run's redacted evidence. Stop dependent performance claims on any missing control, silent contamination or unresolved ownership.

Reviewed references include [Point semantics and inheritance](https://docs.virtax.dev/concepts/points.md), [SDK wait and exec behavior](https://docs.virtax.dev/reference/rust-sdk.md), [network isolation](https://docs.virtax.dev/build/isolate.md) and [single-server requirements](https://docs.virtax.dev/setup/install/one-server.md). Recheck them against the installed release at P01.
