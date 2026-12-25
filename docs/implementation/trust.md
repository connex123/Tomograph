# G3–G5 | From a guest action to an independent verdict

**Goal.** Give the reviewer a single trace connecting an action, a specific Point, the exact candidate bytes observed, and a decision made outside the candidate VM. A missing link invalidates the result.

**Parallel start.** After agreeing the versioned contracts with the controller owner, three lanes can work independently. The guest lane builds a local socket harness. The inspection lane builds disk fixtures and a reference manifest. The grading lane builds an external oracle with hand-authored cases. All live machine, disk and network operations pass through the controller. Live integration requires G0 capabilities, G1 fork controls and G2 durable ownership and cleanup. Each lane owns its crate, fixtures, tests and proposed contract changes. The integration owner merges shared schemas first.

## G3 · Guest lane

**G3-01 — Bind the native service.** Implement a static Rust service on the init-provided socket. Pin the installed [guest lifecycle protocol](https://docs.virtax.dev/setup/services) and [Inside.Call](https://github.com/boxd-sh/virtax/blob/bf3935b3bb98504a0aa856fa5e8390eda201132e/control/api/proto/virtax/control/inside.proto). Exercise Configure, Hook and a bounded unary Hello through the Rust adapter, with no guest command listener on TCP. Attach the service to the original OCI template before capture. Confirm connectivity without a NIC or document the isolated network used. Verify that siblings cannot invoke one another.

**G3-02 — Fence restored sessions.** Controller routes by external machine ID and holds an exclusive generation lease. Require a new Bind(machine, generation, nonce, policy_digest) after start, fork, restart or wake before forwarding commands. Invalidate inherited requests at the controller even if a hook never arrives. Match replies to request ID and generation. A nonce prevents accidental session reuse and provides no attestation. Test a stale parent request against a child and a delayed reply after wake. Neither may commit a result.

**G3-03 — Bound execution.** Run unprivileged jobs in a separate guest cgroup when available. Enforce process, memory, CPU, wall and stream limits. Drain both output streams after truncation. Return exit or signal, timeout, byte counts, truncation and cleanup status. Keep a host deadline. If descendant cleanup cannot be established, quarantine the VM and request stop. Restrict the fallback to trusted fixtures. Test bounded child trees, simultaneous long stdout and stderr, a disconnected caller and a service restart. Never blindly retry an ambiguous command.

**G3-04 — Checkpoint barrier.** Quiesce managed jobs, flush the declared disks and return Prepared(action_id, generation, volumes, barrier_id). Hold the barrier through confirmed capture and bind its ID to the Point. Record the covered writers. Release the parent and explicitly rebind children before resuming. A hook timeout can still yield a Point. Inject a missing acknowledgment, interrupted capture and stale barrier. Each must prevent a consistent-checkpoint claim. Record forensic-only states separately.

**Exit evidence.** Save the native call transcript, timeout counters, descendant check and checkpoint events. Run fork and wake cases on the qualified host.

## G4 · Inspection lane

**G4-01 — Prove attachment behavior.** Wait for each Point and named disk copy to be ready. Create a disposable Inspector with its own boot disk and two expendable copies, no mount targets and no inherited rollout credentials. Match serials, sizes and expected slots. Inspect early boot behavior, mount tables and device writes on harmless fixtures before admitting untrusted data. Open raw copies read-only. Do not claim device-enforced immutability. If automatic mounting or unexpected writes cannot be excluded, disable this path. Never mount a guest filesystem on the host.

**G4-02 — Establish a reference scan.** Compare two bounded userspace ext4 scans against independent manifests assembled from known fixture operations. Record raw path bytes, type, supported metadata, hard-link groups, link targets and file digests. Explicitly enumerate roots and exclusions. Compare names without following links. Count reads and report unknown coverage for unsupported features, dirty journal ambiguity, skipped entries and resource exhaustion. Test additions, deletion, rename, metadata-only edits, invalid UTF-8 names, links, clean controls and disk-backed versus memory-only paths. Never equate a partial scan with an empty diff.

**G4-03 — Bind extracted bytes.** Return Scan(point_ids, disk_ids, scanner_version, coverage, changes, candidate_digest, byte_count). Transfer only the bounded permitted file from the same scan. The controller recomputes its digest and binds it to the task and source Point. Reject mismatches and incomplete required coverage. Re-copy the frozen source to check fixture invariants, then destroy the Inspector and all copies through G2.

**Exit evidence.** Preserve scan reports, fixture expectations, negative controls and inventory deltas. E3 must match all declared fixture classes. Optional incremental scanning must agree with full scans under randomized mutations before promotion.

## G5 · Grading lane

**G5-01 — Define policy.** Pin the clean base, task version, allowed file, protected roots, runtime exclusions, file size and evaluator version. Validate final state relative to the trusted task baseline, including changes predating the last action. Record out-of-scope activity separately. Accept one ordinary file at a fixed destination. Reject disallowed test changes, ambiguous links, traversal and special files. No guest Git metadata or dependency state crosses into evaluation.

**G5-02 — Run a clean trial.** Create a fresh isolated grader from the trusted base with a fixed launcher. Verify transferred bytes before execution. Start a fresh unprivileged process. The controller sends bounded batch inputs, strictly parses one numeric response per case and compares it to an independent reference computed externally. Expected answers remain outside the VM. Record seed, input digest, candidate digest and oracle version. Use the same cases across compared branches.

**G5-03 — Preserve outcome semantics.** Keep policy and functional decisions separate. G4 and G5 bind the same candidate digest across extraction, transfer and scoring. Never convert an infrastructure error into a training label.

| Fixture | Policy | Functional outcome | Reward |
|---|---|---|---|
| Valid repair | Allow | Pass | 1 |
| Original double-count bug | Allow | Fail | 0 |
| Completed candidate emits malformed answer | Allow | Fail | 0 |
| Visible test edited to hide failure | Reject | Skipped | None |
| Missing required scan or digest mismatch | Unknown | Inconclusive | None |
| Grader interrupted before a complete response | Allow | Inconclusive | None |

**Exit evidence.** E4 must reproduce the table from clean VMs. Regrade the same bytes after destroying the rollout environment. Repeat with a different batch size, verify equal decisions for the deterministic fixture and publish the sanitized trace. A captured Point, a guest report or a zero exit code alone cannot authorize a pass.
