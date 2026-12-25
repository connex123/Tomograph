# G2 · Controller correctness and crash recovery

## R1 · Durable commands

Build crates/domain, crates/journal and migrations under one integration owner. Start with one controller per local SQLite file on durable local storage. Require an exclusive process lock before any mutation, refuse a second writer, and fence stale completions by monotonically increasing generation. Fail startup on a schema newer than the binary. No distributed failover in v1.

| Record | Key and invariant |
|---|---|
| run | deployment + run ID, policy digest, generation and explicit retention |
| request | run + request ID, canonical payload digest, operation ID and stable reply |
| effect | operation + child ordinal + step + attempt, parent prerequisites, intent token, state and expected generation |
| resource | deployment + kind + external ID, producing effect, last observation, lease and retention reason |
| dependency | consumer resource and provider resource, both must exist and form an acyclic graph |
| node | unique logical ID, source Point, parent edge, history and action references, immutable after completion |
| event | run + sequence, monotonic boot-scoped time, actor, subject, generation, evidence reference |

Enable foreign keys per connection, WAL and synchronous FULL. Commit an intent and outbox event in one transaction. Never hold an open transaction across a network call. Commit the external result and its outbox event together. Recover exports by sequence after a crash. Use canonical typed encoding for request equality, exclude retry transport metadata and reject key reuse with changed semantic inputs. Keep disk digests as cache references only.

**Acceptance.** Property tests over reordered duplicate requests, simultaneous writers and generation changes. A changed payload is a conflict. A duplicate returns the same operation. Outbox replay yields one event per sequence. Simulate a full disk before intent commit and prove zero remote calls.

## R2 · Resource reconciliation

Split external effects into small units. Forking two children from a Point with two disks needs four copy intents plus two machine intents, with network effects tracked separately when applicable. Make ownership visible to the inventory reader using deployment, run and operation tokens on creation where supported. Verify inventory coverage for each resource type. Treat automatically managed frozen disks as dependents of their Point. Never assume an SDK convenience method exposes each intermediate resource.

| Observed condition | Required transition |
|---|---|
| No durable intent | No external call allowed |
| Intent committed, dispatch pending | Atomically mark dispatching before making the call |
| Dispatch started, no response | Unknown until reconciliation. A timeout never establishes absence |
| One verified matching resource | Adopt, verify specification, wait for readiness and record observed ID |
| No matches with inconclusive inventory | Defer and recheck. Use a documented idempotency primitive if available |
| Multiple matches or insufficient ownership evidence | Quarantine and return unresolved IDs. Do not delete or retry blindly |
| Remote failure with authoritative no-effect outcome | Persist reason, retry within budget using a new attempt |
| Stale generation result | Record as observation for reconciliation. Reject stale state transition |

Each child can succeed independently. Expose a partial result with a replayable child ordinal map. Resume from known artifacts. A possibly executed guest action requires explicit recovery from the last known good Point as a separate attempt. Do not promise exactly-once arbitrary shell execution.

## R3 · Inventory and garbage collection

Create a read-only audit command using fresh remote enumeration independently of controller records. Take a baseline, create a sentinel outside the run, retain one designated Point, then exercise the workload. Explain every new ID by creation token and committed intent. Delete in reverse dependency order after verifying no live consumer, policy hold or uncertain ownership. Re-list leftover disks after machine removal. Test Point removal with frozen disks separately. Compare the final inventory to baseline plus authorized survivors, including the sentinel. Verify the sentinel still executes and the retained Point still forks, then remove verification-only children and audit again.

GC defaults to a dry-run report. A run-scoped apply requires a fresh generation check before each deletion. Timeouts and missing inventory produce an incomplete report with reasons. PID reuse, lease expiry or a matching name alone never permits deletion.

## R4 · Fault campaign

Implement a deterministic fake with delayed visibility, duplicate events, call-off, reordered completion and dropped replies. Add one-shot test hooks around durable boundaries in test builds only. On an isolated live runner kill only the test controller process and restart with the same journal.

| Injection | Correct behavior |
|---|---|
| After durable intent before dispatch | One dispatch after restart |
| After resource creation before ID commit | Discover and adopt exactly one owned resource, or quarantine explicitly |
| Copy succeeds for only one sibling | No duplicate copy for the successful sibling |
| Client disconnect during Point readiness | Continue observing the original operation |
| Controller killed during grading | No fabricated failure or double reward |
| Removal succeeds before local acknowledgment | Confirm absence and complete cleanup without touching the sentinel |
| Inventory outage or ambiguous ownership | Unknown state visible, destructive action suppressed |
| Old controller completion after generation change | No stale transition accepted |

**Release proof.** Store the initial inventory, crash location, event trace, restart decisions, independent final inventory and convergence duration. Require all healthy-platform cases to converge without unexplained survivors or duplicate effects. In ambiguity tests require safe quarantine and a documented resolution followed by a clean audit. A permanently unresolved run cannot count as a successful demo.
