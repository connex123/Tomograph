# tomo-journal

A single local controller uses SQLite WAL with full synchronous commits and an exclusive file lock. Opening a v1 file migrates the schema to v2 in a transaction, preserving the command log and outbox. Back up the database using a SQLite-aware method before migration. Earlier binaries reject v2. The local path must be stable and private to the controller.

## Creation protocol

1. Open the journal and call `begin_run` with the deployment, run name and canonical policy digest. Each successful reacquisition advances the generation. A superseded writer cannot change state.
2. Call `plan_effect` with the stable batch, child ordinal, named step, resource kind, canonical desired-specification digest, total attempt budget and attempt number starting at 1. Replaying the same plan returns its original operation and token. One disk copy is one step. Give separate disks separate names. The controller must wait for prerequisite steps to become ready before dispatching their consumers. The request prefix `tomo.effect.v1/` is reserved.
3. Only `Pending` permits `dispatch_effect`. The journal commits an unknown outcome and the dispatch event **before** invoking the callback. The provider adapter must attach the given ownership fields at creation and must disable implicit creation retries. No database transaction spans this call.
4. Fetch fresh provider inventory outside SQLite and submit it to `reconcile`. Persisted candidate IDs survive restart. The generic command methods cannot complete or redispatch a managed creation. The outbox transition and the state update commit together.
5. After a disconnect or restart, reacquire the run and call `effects` for its batch. Results are sorted by child, step and attempt. Resume only pending work. Re-read uncertain operations from inventory and leave completed siblings alone. For exports, persist the last sequence only after durable delivery and deduplicate by deployment, run and sequence.

| Evidence | Action |
|---|---|
| Outage, delayed listing, no candidates | Preserve unknown or waiting status. Never retry on absence alone. |
| Multiple identical records for one verified ID | Collapse to one ID. Wait until all rows report readiness. |
| One ready ID matching deployment, run, operation, token, kind and observed spec | Record ready and a stable result. |
| Conflicting IDs across listings, ambiguous ownership, reused ID or wrong spec | Quarantine and preserve observed IDs for manual resolution. No automatic deletion. |
| Authoritative provider rejection for this exact owner, with no observed IDs | Persist the reason. A new attempt gets a new token within the original budget. |

## Trust boundary

The adapter must independently establish the authenticated cluster namespace and verify ownership against provider data. A label alone cannot establish ownership on a shared cluster. Use the observed resource configuration to compute the spec digest. Preserve ambiguous candidates, including those with missing owner fields. Report incomplete inventory whenever coverage, consistency or pagination is uncertain. Explicit rejection requires a guarantee of no external effect. A timeout does not qualify.

Terminal outcomes are stable replay records. Later drift requires a separate inventory audit. Stale-generation replies are rejected and the active controller must obtain fresh observations. The journal does not guarantee exactly-once external execution, authorize deletion, or probe Virtax. The offline fake models a dropped reply, delayed visibility and duplicate observations. Live ownership coverage and controller crash trials require the platform adapter and an isolated runner.

Run `cargo test --locked --offline -p tomo-journal` with cached dependencies.

## Process crash campaign

Run `cargo test --locked --offline -p tomo-journal --test process_crash` on Linux. The parent controls disposable child processes by handle and waits for explicit boundary markers. Every crash is an actual SIGKILL. Separate provider files model remote resources and an unrelated sentinel. The tests compare an independently enumerated directory against the journal after restart.

| Scenario | Required result |
|---|---|
| Single disk created before local acknowledgment | Adopt the existing receipt and refuse duplicate creation. |
| Two children with two disk copies and one machine each | Kill at child two's first intent, after its provider write, while awaiting readiness and after a removal before acknowledgment. Recover across all four restarts. Verify six creation histories, six removal histories, contiguous outbox sequence numbers, no replay mutations and only the sentinel left. |
| Provider creates two objects for the same intent | Keep both IDs quarantined across restarts. Leave all provider files untouched and block the dependent machine. |
| Dispatch committed before the first provider write | A blank or incomplete listing leaves the outcome unknown across restarts. Do not redispatch. |

The test-only cleanup driver uses ordinary journal commands. Its directory listing can establish definitive absence after a removal. A live adapter must independently qualify that guarantee before using this strategy. These tests exercise OS process death with a local fake, without simulating disk power loss, Virtax propagation delays or the behavior of a live control plane. Unknown and quarantined runs remain unresolved. Disposable test teardown does not count as successful cleanup.

## Recovery-only opens and advisory epochs

`Journal::open_existing` requires an existing v3 WAL database and the writer lock. It refuses schema creation and migration. `resume_run` advances only an existing matching run. Both run acquisition paths wait for transaction commit before returning a handle.

The [epoch tables](src/epochs.rs) are initialized only in a dedicated [advisory controller](../controller/#durable-advisory-identity) database. Epoch issuance advances the counter and inserts the observation and binding digests in one transaction. A partial unique index permits at most one open issuance. On recovery a new writer verifies the contiguous receipt history against the counter and retires any open issuance. An interrupted recovery can be repeated by another writer. Ordinary command journals do not need the optional tables.
