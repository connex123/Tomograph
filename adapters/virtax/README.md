# Native Virtax tools

[Run the Rust worker continuity proof and reset control](PROOF.md)

This independent Rust workspace pins the official virtax crate to 0.1.21. Its minimum Rust version is 1.100. The primary workspace remains on Rust 1.88. Enter this directory before running Cargo so rustup selects the adapter toolchain.

```sh
cargo test --locked
cargo test --locked --features virtax-021
cargo clippy --locked --all-targets -- -D warnings
```

The tests require no cluster. For an authorized live inventory, inject VIRTAX_API (an explicit HTTPS endpoint) and VIRTAX_API_KEY through the runtime's secret mechanism. Use a read-only identity. Run `cargo run --locked -- --read-only` on the designated host. The default inventory binary has no login fallback, cloud provisioning or lifecycle mutation. Failure returns a nonzero exit and no partial report. Keep inventory IDs private.

The reader checks the control version and lists machines, disks, networks and Points twice within one 30-second budget. It reports a stable ID-sorted view with dependency IDs, phase or storage state where applicable, build and rules. Changed reads, duplicate IDs or mixed builds fail. Two identical observations cannot establish that every resource is visible, that the view is atomic or that a resource belongs to this controller. This report must never authorize deletion or adoption. Verify cluster identity, release compatibility, label round-trip, permission scope and inventory visibility in G0 before wiring a trusted provider into recovery.

## Check worker placement

Both inventory modes compare complete decoded SDK records keyed by resource ID. Changes to a machine's worker, creation time or desired phase now fail even if the printed JSON would have stayed identical. Only the existing resource projection is printed by default. A stable inventory can still include machines in transition.

For a stricter check on a cluster with assigned machines, grant the read-only identity access to list nodes as well. From this directory on the designated host, with the same explicit HTTPS configuration, run

```sh
cargo run --locked --features virtax-021 -- --read-only --placement
```

The reader checks machine placement, reads cluster nodes once, then repeats the inventory within the original 30-second deadline. Actual and desired phases must match. Running and paused machines require a worker. Stopped and hibernated machines require no worker. Active movement, arrival, waiting, hold or graceful shutdown fields block the check. A historical cancellation alone does not.

At least one worker must be assigned. Each assigned name must resolve uniquely to a live, serving worker with no hold, the expected build and support for the active rules. Exclusion from new placements does not disqualify an existing assignment. The `tomo.inventory.placement.v1` report adds counts and explicit limits on what was verified. The extra comparison fields and worker names stay in memory. The resource IDs in the report are still private.

This is a sampled control-plane check. A worker can change between reads and return to the same state. Machine creation time does not identify a host process. The check cannot authorize CPU attribution, automated intervention, adoption or deletion.

## Runtime selection

The default target remains Virtax 0.1.20 (d9ad17fef3331ffd, rules 9). For 0.1.21 (8c7846ee18fee6db, rules 10) append `--features virtax-021` to Cargo build commands and insert it before the argument separator on Cargo run. The SDK is 0.1.21 for both targets. Historical 0.1.15 recordings retain their original SDK metadata.

Check `vx cluster version` before starting. A mixed cluster, pending raise or mismatched pair blocks inventory, live admission and recovery. Finish recovery before upgrading. Never edit the original journal to make it match the target. The [release notes](https://github.com/boxd-sh/virtax/releases/tag/v0.1.21) describe the irreversible rules change and storage fixes. Preserve a stopped, consistent backup of the entire isolated deployment before migration. Validate the new platform separately from the original recordings.

## Live experiment

The separate `live` binary creates and removes real resources. Use an exclusive, empty, disposable [single-host lab](../../infra/) only. Build on the control host with TOMO_LAB_IPV4 set to its private address. An unpinned build refuses to connect. Verify the exact build and rules in src/lib.rs before deployment. The adapter uses the private HTTP API on port 7400, without transport encryption. Keep the endpoint on the same host and inaccessible from external clients. A pinned IP and matching software build do not authenticate a cluster.

From this directory build as an unprivileged user without operator credentials.

```sh
TOMO_LAB_IPV4="$PRIVATE_IP" cargo build --locked --bin live
```

Install the reviewed binary in a trusted path. Use a single operator and the same lock file across runs. On the lab host supply VIRTAX_API_KEY privately at runtime, set LAB_ROOT to the private lab directory and LIVE to the installed binary's absolute path and run from a new private directory. Do not enable shell tracing.

```sh
umask 077
export VIRTAX_API="http://${PRIVATE_IP}:7400"
run=$(mktemp -d)
cd "$run" || exit 1
flock -n "$LAB_ROOT/native.lock" "$LIVE" --live-disposable 17 >report.json
```

Use a batch of 2 to 10,000. The parent computes a pending sum and keeps a random challenge in its running process. Two children restore from the same Point. A double-counts the retry, B deduplicates it. A third copy boots from disk alone. A late restore checks the original Point again after the writes. The host validates twelve observations, including the final states of the parent, A and B. Each command uses a separate nonterminal stream. Only a successful run with two empty inventory reads after cleanup emits a report.

The disposable driver checks settled placement at launch, pair restoration, inspector readiness and cleanup. After recording a stop or machine removal intent it fetches the machine again and compares the complete SDK record before submitting the operation. A failed read or mismatch leaves an unresolved intent. Preserve the journal for reconciliation. The final read cannot prevent an external change before the request reaches Virtax.

Treat a nonzero exit or a missing report as inconclusive. Keep the entire run directory private, including `lab.jsonl`, `native.sqlite` and any SQLite sidecars. Each new run uses a random token. The driver commits a command and dispatch marker before calling Virtax, then records the returned resource identity. The JSONL file mirrors the SQLite events. A crash between writes can leave a mismatch. The driver refuses recovery on that evidence and blocks dependent cleanup while a dispatch remains unresolved. Finish older runs with their original binary. Reconcile uncertain outcomes against the actual inventory before retrying. Never authorize cleanup by name or inherited label. The driver attempts cleanup of known IDs after experiment errors only when all mutations have receipts. It stops cleanup at the first unconfirmed removal and preserves the remaining dependencies for reconciliation. A process crash or an uncertain remote mutation can leave resources behind. Only the specific parent and fork checkpoints below support automatic recovery.

After a successful run and driver exit, check the private records locally with `python3 "$REPO/scripts/check_native_ledger.py" "$RUN_DIR"`. This verifies command digests, outbox order, exact event bytes and resource lifetimes. It prints counts only. The records share a writer and cannot establish provider truth or authenticate coordinated alterations.

Render a successful report offline from the repository root with `python3 scripts/live_report.py report.json report.html`. The aggregate report omits credentials, provider IDs and challenges. It checks a fixed trusted BusyBox fixture with a mutable 1.37 image tag. It cannot prove guest authenticity, hostile isolation or general correctness of candidate patches. The HTML reader checks the grade arithmetic and displays the driver's observations. It cannot authenticate its input.

## Recovery drill for a disposable parent

The separate crash harness tests a specific launch boundary. It requires a fresh run on the same isolated lab, an absolute path to the pinned live binary, a private working directory shared by all drill invocations, and the same environment as the live experiment. Ensure no other operator or tool can write to the lab. Use the same native.lock file for every caller. Run these commands from the private directory, with REPO set to an absolute path and vx on PATH.

```sh
python3 "$REPO/infra/test_live_crash.py" --live-disposable "$LIVE"
python3 "$REPO/infra/test_live_crash.py" --live-disposable "$LIVE" --with-sentinel
```

Each run creates a directory holding sensitive IDs, a receipt log and a SQLite journal. After the parent reaches running state the harness kills the driver before the aggregate SQLite launch has been reconciled. Recovery compares two inventory snapshots with both returned IDs, the run token, role, build and boot relationship. It requires the expected machine and disk to be the only resources of the four inventoried kinds. A fresh generation records the reconciliation before dispatching cleanup once. The harness checks that another recovery attempt refuses to repeat it.

The optional sentinel creates a separate 1 GiB disk. Recovery must refuse to touch anything while it is present. The harness then removes only its own returned sentinel ID before trying recovery again. If a check fails, inspect the private records and inventory before any further mutation. Recovery from an incomplete receipt, interrupted removal or partial multi-branch launch requires manual reconciliation. This drill cannot establish exactly-once behavior under arbitrary failures.

## Fork recovery and candidate grading

Use the same pinned host, private environment, single operator and disposable lab as above. From LAB_ROOT, with no other experiment running, the fork harness acquires native.lock and runs ten real SIGKILL drills. Keep vx on PATH for independent inventory checks.

```sh
python3 "$REPO/infra/test_fork_crash.py" --live-disposable "$LIVE" --with-sentinel
```

Use `--cuts` followed by one or more checkpoint names to select a subset. The optional `--with-sentinel` requires at least one lost-receipt checkpoint. For each selected lost-receipt checkpoint it creates a separate 1 GiB disk and requires refusal with unchanged inventory before the harness removes that disk by its returned ID.

| Checkpoint | Last event before SIGKILL |
|---|---|
| disk | Parent image disk ready |
| capture | Point and frozen boot disk ready |
| copy | Child writable copy ready |
| lost_restore | Restore intent persisted, SDK response discarded |
| running | Restored child running |
| removed | Child removal confirmed |
| disk_removed | Child writable disk removal confirmed |
| lost_machine_remove | Child machine delete dispatched, receipt omitted |
| lost_disk_remove | Child writable disk delete dispatched, receipt omitted |
| lost_point_remove | Point delete dispatched before creating a child, receipt omitted |

For a lost restore, the driver requires one additional machine with the expected run token, role, shape and boot disk. It may observe an existing start. It never resubmits the restore. A recovered receipt completes the original dispatch before any cleanup. Confirmed removals are excluded from the remaining cleanup plan.

For each lost removal the test process checks the SDK response and deliberately omits the durable receipt. The harness kills the process, independently lists the surviving IDs twice and exercises the foreign disk guard if enabled. Recovery checks two full SDK snapshots against the exact expected survivors. Removing a Point must also release its frozen disk. Recovery completes the original journal command with `recovered=true` and `absent_reads=2`. A still-present target, inconsistent inventories or missing survivor blocks cleanup. This procedure only covers the sealed interruption boundaries above.

A successful checkpoint stores the run token and exact receipt log in fork.sqlite. Each recovery first compares the log, then checks the live machine, disk, network and Point inventories twice. Any uncertainty requires private reconciliation. Do not discard the drill directory or rerun a failed mutation blindly.

### Interrupted parallel restores with a protected VM and Point

Run from the same empty private lab root with the common lock available. The harness needs the matching driver, `test_live_crash.py` alongside it in the infra directory, and the authenticated vx CLI on PATH.

```sh
python3 "$REPO/infra/test_pair_crash.py" --live-disposable "$LIVE"
```

Each trial dispatches both restores through the ordinary parallel path and deliberately suppresses one successful response before saving its receipt. The harness kills the driver, executes a command on the sibling with the saved receipt, and uses the CLI to create a separate VM and capture a Point. The recovery process reads the four protected IDs from private `guard.json`. They can never be cleanup targets. Two matching inventories must account for both branches, their exact boot disks, the parent, both Points and all protected resources. An unknown ID, alias or inconsistent ownership requires private reconciliation.

After recovering the missing receipt, the driver removes only experiment resources. The driver records `final_protected_inventory` instead of an empty inventory. The harness checks replay refusal, asks the protected VM a fresh question and restores a verification child from the retained Point. Both must return the original in-memory marker. The harness then removes its own resources by receipt and checks for empty inventory twice. Preserve the entire private directory on failure, including the separate guard journal. Never start another trial on a nonempty lab.

### Accepted restore without a receipt or checkpoint

Run on the same private empty lab with all crash scripts in the infra directory and the authenticated vx CLI available.

```sh
python3 "$REPO/infra/test_unsealed_crash.py" --live-disposable "$LIVE"
```

The driver binds its run token to the setup request before dispatch. Immediately after a successful restore response it sends itself SIGKILL. There is no checkpoint handoff. The harness requires 14 native events, one pending restore, an unfinished setup and a responsive child observed through the CLI. The recovering driver reads only its own journals and live inventory. It must match the token, Point, machine shape, labels and exact boot disk before issuing any cleanup. The harness compares the recovered machine ID with its separate observation and checks replay refusal.

Use a single writer. Some running machines clear their source Point field. Inventory agreement supports cleanup under that assumption and cannot prove continuity of guest memory. Preserve private evidence on any failure. Recovery here supports exactly this interruption and can refuse delayed inventory or a further crash.

### Restore timeout and a full receipt log

Use the same dedicated lab and shared lock. Check empty inventory before each trial. Stop on failure and preserve the private directory.

```sh
python3 "$REPO/infra/test_unsealed_crash.py" --live-disposable "$LIVE" --cut timeout &&
python3 "$REPO/infra/test_unsealed_crash.py" --live-disposable "$LIVE" --cut full
```

* **timeout** gives the controller 250 ms to receive the result. An injected delay holds the SDK reply until the receiver closes. The harness requires a successful SDK request, failed reply delivery and a responsive child. Recovery must reconcile the original pending intent. This tests the controller boundary with a healthy network.
* **full** directs only the child's running observation to Linux /dev/full after SQLite commits event 16. The kernel returns ENOSPC. The JSONL file still has 15 complete lines. No host filesystem is filled. Recovery requires a matching setup token and policy, an exact 15-line prefix, a canonical observation from the initial writer, a matching receipt and corroborating live inventory. Only then can it append the missing bytes to the original descriptor, sync them and verify them by reading them back before cleanup.

The full mode refuses partial lines and other gaps. Ordinary recovery still requires exact agreement between SQLite and JSONL. A failure during repair or a missing SQLite commit requires separate reconciliation.

### SQLite rollback and transport disconnect

Build the pinned lab driver with the extra `fault-drills` feature. Ordinary builds refuse to arm either fault. Use the empty private lab root and the same exclusive lock as above.

```sh
python3 "$REPO/infra/test_unsealed_crash.py" --live-disposable "$LIVE" --cut sqlite &&
python3 "$REPO/infra/test_unsealed_crash.py" --live-disposable "$LIVE" --cut transport
```

The SQLite trial uses the ordinary restore request. After Virtax returns, a connection-local page cap and temporary trigger force SQLite to allocate a 1 MiB value while the completion transaction is still open. Only SQLITE_FULL qualifies. If pages are available the trigger aborts with a distinct error. The harness verifies that the reply and its completion event rolled back together. Closing the journal removes the trigger and page cap.

The transport trial uses the pinned Virtax generated gRPC client for one restore. A private connector opens one TCP socket to the compile-time lab address. It forwards the request and connection control frames, withholds the response headers and disconnects on the first response DATA byte. There is no listener or second socket. This tests a lost response over the real connection. It bypasses the high-level SDK's leader routing for that request. Other calls use the ordinary SDK.

In each case the harness requires 14 events, a pending restore with one dispatch, a responsive child discovered through the CLI and a matching receipt after recovery. Preserve the private directory and inspect the exact inventory if any step fails. Never repeat a restore on an ambiguous result.

### Missing child and interrupted recovery

Use the same exclusive, empty lab and `fault-drills` binary. Both trials send SIGKILL to the setup driver after restore acceptance and before its receipt.

```sh
python3 "$REPO/infra/test_unsealed_crash.py" --live-disposable "$LIVE" --cut hidden &&
python3 "$REPO/infra/test_unsealed_crash.py" --live-disposable "$LIVE" --cut twice &&
python3 "$REPO/infra/test_unsealed_crash.py" --live-disposable "$LIVE" --cut receipt &&
python3 "$REPO/infra/test_unsealed_crash.py" --live-disposable "$LIVE" --cut cleanup
```

In `hidden`, the first recovery omits one verified child from its own machine listing. The real child remains visible to the independent CLI. Recovery must refuse cleanup and leave all 14 native events unchanged. The harness checks the child and inventory again before requesting another inspection. With no visible child the restore stays unresolved. Never assume failure from an empty result or resubmit the request.

In `receipt`, SIGKILL lands after the recovered receipt but before the running observation. Recovery must inspect the same live child again before appending the missing observation.

In `cleanup`, SIGKILL lands after child removal. Recovery verifies the completed setup digest, the original pending disposal and its five aggregate events. It requires the exact surviving parent and storage before continuing the existing disposal. It must never reissue the child removal.

In `twice`, the recovering process sends itself SIGKILL after committing the recovered receipt and running observation. The next process checks the first 14 events from writer one, events 15 and 16 from writer two, the original dispatch and its single completion. It must revalidate the same child and storage against live inventory before cleanup. The setup digest still covers exactly the original 14 lines. A partial receipt, an extra cleanup intent or a mismatched generation requires private reconciliation.

### One rejected restore before setup completion

Use the same isolated empty lab, exclusive lock and CLI as the protected VM drill. Keep the crash harness scripts together.

```sh
python3 "$REPO/infra/test_reject_crash.py" --live-disposable "$LIVE"
```

Each trial requests two restores and gives one a 4096-byte name. The driver requires a successful sibling receipt and a typed Virtax name limit error. A timeout leaves the outcome unknown. The harness kills the driver after both individual outcomes are durable while the aggregate setup is still dispatching. It checks the surviving guest and both writable copies independently.

Recovery binds the run token to the original setup request and validates both journals before connecting. It waits up to 45 seconds for two matching inventories. Missing rows reset the count. Conflicting ownership or unexpected resources block cleanup immediately. Only the parent and the accepted sibling have machine removal commands. Both copies still require disk removal. Keep the private directory on any failure. This drill cannot resume an arbitrary interruption during cleanup.

### Candidate grading

For candidate grading, enter a fresh private run directory and use the same shared lock.

```sh
flock -n "$LAB_ROOT/native.lock" "$LIVE" --live-candidates 17 >candidates.json
```

The two programs are compiled into the driver as reviewed source strings. The workload accepts a batch size from 2 through 10,000. See [observations and limitations](../../docs/runs/forks/).

## Submit a duplicate-handling policy

In a fresh private directory use the same host, runtime key, private endpoint and single lab lock as above.

```sh
flock -n "$LAB_ROOT/native.lock" "$LIVE" --live-submit 10000 "$REPO/adapters/virtax/examples/correct.json" >submission.json
```

The operator supplies a regular, single-link JSON file up to 4096 bytes. The schema contains exactly three string fields. Set aggregation to sum. The allowed dedup_key and handling pairs are event_id and first, value and first, or none and all. Only these reviewed programs can run. No user text is substituted into shell commands. Select files from a trusted directory. The path is operator-controlled.

The two children restore concurrently after disk preparation. Each runs four cases. A zero reward is a valid completed experiment. Check the exit status, reward and inventory_empty separately. See [measurements](../../docs/runs/submissions/).

To exercise a missing boot receipt, run this fault injection from LAB_ROOT with an exclusive empty lab and vx available.

```sh
python3 "$REPO/infra/test_live_crash.py" --live-disposable "$LIVE" --lost-receipt --with-sentinel
```

This deliberately kills a driver after the SDK returns. If evidence is absent or ambiguous, do not resubmit creation. Reconcile the private journal against provider state.

## Pinned image and admission

The native driver imports BusyBox by its Linux amd64 manifest digest. Run `python3 scripts/verify_image.py` from the repository root to check the current 1.37 index, manifest, config and layer bytes against Docker Hub. This optional online check does not start a VM. If the tag changes, review the new image before updating the pin. Finish pending recovery journals with the original driver. Switching image references changes the journal policy digest.

For `--live-submit`, TOMO_MAX_PARALLEL accepts 1 or 2 and defaults to 2. Run one trial at a time from a private lab root with LIVE, REPO, VIRTAX_API and VIRTAX_API_KEY set as above.

```sh
for mode in serial parallel affinity; do
  (
    set -eu
    umask 077
    export TOMO_MAX_PARALLEL=2
    cd "$(mktemp -d "$LAB_ROOT/trial-XXXXXXXX")"
    pwd
    set --
    case "$mode" in
      serial) export TOMO_MAX_PARALLEL=1 ;;
      affinity) set -- taskset -c 0,1 ;;
    esac
    flock -n "$LAB_ROOT/native.lock" "$@" "$LIVE" --live-submit 10000 "$REPO/adapters/virtax/examples/correct.json" >report.json
  ) || break
done
```

The affinity example assumes CPUs 0 and 1 are allowed. See [measured scheduling decisions](../../docs/runs/admission/). This policy applies only to submissions on a co-located driver and worker.

## Disposable attachment probe

Run on the exclusive, empty Virtax 0.1.21 lab with the console stopped. Build the pinned live binary with `--features virtax-021`. Use an operator-owned private lab directory and the same host and credentials as the other drills. Put the trusted vx binary on PATH.

```sh
python3 infra/test_attachment_live.py --root "$LAB_ROOT" --live-disposable "$LIVE"
```

The driver writes and syncs two different markers on a harmless parent fixture. Each capture supplies one frozen boot disk. A fresh BusyBox VM gets its own imported boot disk plus writable copies named left and right, with no mount targets or network devices. The driver checks the three provider disk IDs and labels. Virtax [reports the block name as a serial](https://github.com/boxd-sh/virtax/blob/v0.1.21/guest/init/src/disks.rs). The guest maps those serials to Linux block devices and compares mount numbers in its mount namespace before reading two bytes at offset 1080 on each unmounted copy.

Two observations one second apart must agree. Both copies must have the expected capacity, ext4 signature, zero mounts and zero completed writes or sectors written. The shell refuses ambiguous device layouts. The native journal records the outcome. The harness verifies the closed lifecycle, compares the report with the recorded measurements, and repeats independent CLI inventory checks after cleanup. A completed lifecycle alone can also record a failed probe.

Keep the private trial directory on any failure. Check the driver log, native journal and independent inventory before considering another run. Never infer a disk is safe to remove from a serial alone. This test does not verify the marker contents on the copies, exclude transient mounts in other namespaces, enforce read-only hardware, or authorize inspection of untrusted filesystems.

### Read the protected task trees

Use the same empty lab and driver. Build the scanner and policy CLI from the same revision at the repository root. Set SCANNER_SHA256 to the digest approved for this build.

```sh
cargo build --release --locked --target x86_64-unknown-linux-musl -p tomo-inspector --bin tomo-scan
cargo build --locked -p tomo
SCANNER="$PWD/target/x86_64-unknown-linux-musl/release/tomo-scan"
sha256sum "$SCANNER"
python3 infra/test_attachment_live.py --root "$LAB_ROOT" --live-disposable "$LIVE" \
  --scanner "$SCANNER" --scanner-sha256 "$SCANNER_SHA256" --grader "$PWD/target/debug/tomo"
```

The parent writes a known buggy solution and then a known repair. It syncs and remounts its root read-only before each capture, returning to read-write mode between captures. Two networkless Inspectors each receive copies from both frozen sources. The scanner opens whole devices read-only and exclusively. Each file is limited to 512 bytes and each device to 16 MiB of scanner reads.

The task-v1 fixture requires root ownership, 0755 directories, an empty /opt/deps and exactly three files under /testbed. It checks solution.py and tests/test_solution.py at mode 0644 and .policy at 0600. A separate /tomo-fixture marker identifies the side. The scanner rejects unexpected names, aliases with multiple links, dirty filesystems and unsupported layouts. The link check supports traditional descriptor tables and at most 64 blocks in each directory it traverses, with depth-zero extent trees. Extended attributes, ACLs, timestamps and unrelated system paths are outside scope. Keep untrusted disks out of this test.

After cleanup, the harness verifies both observations and creates private handoff.json in the run directory. It binds each source to its Point, frozen disk, two copies, scanner digest and batch/v1 task. The harness recomputes the handoff from the verified journal before feeding each scan to tomo grade. With no trial, both decisions must remain inconclusive with no reward. No extracted Python runs. Keep the private receipts on the host. Older three-file reports remain readable for replay and cannot create a handoff.

### Isolated grading controls

Append `--functional` to the scoped inspection command above. Keep the lab exclusive for the three complete lifecycles. The host needs access to the pinned Python 3.12 slim image in addition to BusyBox. Both images are imported by Virtax. No guest needs a network interface.

1. Capture the original and repair. Verify both protected trees twice and stage the private handoff.
2. Repeat with the original code and an altered visible assertion. Confirm that policy rejects the second checkpoint. The controller refuses to construct an execution request from this pair.
3. After teardown and empty inventory checks, import two fresh Python boot disks. Each VM receives one reviewed solution, its digest and the same cases. The launcher clears its environment, drops groups and privileges, sets resource limits and runs a new Python process per case. The grader outside the VMs computes the verdicts.

The driver accepts only the two compiled-in sources and the pinned batch 317 cases. Each grade observation carries the digest of the verified handoff. The controller recomputes that binding before scoring. Keep private journals and handoffs for reconciliation if any phase fails. A missing report, inconsistent receipt or unexpected decision fails qualification. This drill does not admit arbitrary submissions.

### Resume a closed grade

Functional runs print a private job name on stderr before launching either grader VM. The driver writes the grading intent in that directory and reserves the same attempt in the original inspection directory. Keep the lab on a local Linux filesystem supporting `O_TMPFILE`, directory fsync and procfs. Keep the controller files, original grader binary, scanner digest and private evidence together.

If the controller stops before returning the final decision, use that job name on the same exclusive lab.

```sh
python3 infra/test_attachment_live.py --root "$LAB_ROOT" --resume-grade "$JOB" \
  --grader "$PWD/target/debug/tomo" --scanner-sha256 "$SCANNER_SHA256"
```

Resume takes the lab lock and uses the existing operator environment for read-only inventory checks. It never starts a VM or performs cleanup. It checks both inspection journals, policies, the grader binary digest, endpoint, grading trials, cleanup receipts and final inventory. Only a missing or zero-length grading report can be reconstructed in memory. A nonempty inconsistent report, partial journal, conflicting verdict or remaining resources block publication. Preserve the work directory for reconciliation in those cases.

The private `verdict.json` holds the job digest and result. The resume response adds `created`, indicating whether this call published that file. A retry returns the same job and result. Consumers must deduplicate by job digest even if the first response was lost. This is a local file guarantee for a trusted operator directory. It does not guarantee exactly-once delivery to another system.

For the destructive drill, invoke `infra/test_grade_crash.py` with the same root, live binary, scanner, digest and grader arguments as the scoped inspection command. Omit `--functional`. The harness kills its own child before publication, kills the recovery process after publication, then rechecks the verdict twice. Run only on an empty dedicated lab.

### Recover an interrupted grading VM

Use this command only on the exclusive lab with the original trusted build and endpoint. It can stop VMs and remove disks. It accepts three exact journal boundaries with no pending provider operation.

| Last durable event | Expected resources | Recovery |
|---|---|---|
| 14 · Second VM running, only the first answer recorded | Both VMs and both disks | Dispose both pairs. No verdict. |
| 15 · Both answers recorded | Both VMs and both disks | Dispose both pairs, then verify and score. |
| 19 · Second VM removal acknowledged | First VM and both disks | Dispose the first VM and both disks, then verify and score. |

```sh
python3 infra/test_active_grade.py --root "$LAB_ROOT" --live-disposable "$LIVE" \
  --grader "$PWD/target/debug/tomo" --scanner-sha256 "$SCANNER_SHA256" --recover "$JOB"
```

Use the private job name printed before grading. The controller holds the lab lock, verifies the two controls and handoff, compares SQLite to JSONL and checks inventory twice through the CLI. The Rust driver checks the original command history and two SDK snapshots, including role and run labels, machine placement, phase, boot disk and network isolation. Any extra machine, disk, Point or network blocks disposal. Keep the exclusive lock discipline throughout. Two observations cannot exclude an external writer.

For a closed journal with both answers, use the separate `--resume-grade` command above. Do not retry a missing answer or infer a reward from a single completed candidate. If the history ends at an unsupported boundary, preserve the journal and reconcile it separately.

To run the fault drill on a fresh empty lab, build the driver with `--features virtax-021,fault-drills` and replace `--recover "$JOB"` with `--drill "$SCANNER"`. The drill starts three independent jobs and sends SIGKILL to each grading driver at a different boundary. The first interruption occurs after the right guest answers and before the driver commits that answer.

### Seeded evaluation and timing

Build the scanner, grader CLI and Virtax 0.1.21 driver as for isolated grading. On the same dedicated, empty lab, run the following command under the operator account.

```sh
python3 infra/test_seeded_grade.py --root "$LAB_ROOT" --live-disposable "$LIVE" \
  --scanner "$SCANNER" --scanner-sha256 "$SCANNER_SHA256" --grader "$PWD/target/debug/tomo"
```

Each invocation creates three independent jobs. Each job uses a new pair of inspection controls and two grading VMs. The default seeds are sampled without replacement from the nonzero unsigned 32-bit range. Pass `--seeds 1 42 317` to reproduce those particular workloads. Record the returned JSON and keep private receipts on the host. The live command requires Linux, procfs, private directories and a filesystem supporting the write-once grade store.

This profile uses `batch/seeded-v1` and the same two trusted solutions. It requires uninterrupted journals for timing. If a run fails, preserve the private directory and reconcile the inventory. The fixed-profile recovery commands do not support seeded trials.

### Compare fresh imports with a clean template

Use the same build and exclusive lab as the seeded evaluation. Reserve capacity for two simultaneous grading VMs and three disks during grading. The preceding inspection controls use their own resources. Run only with the two trusted fixtures.

```sh
python3 infra/test_grade_startup.py --root "$LAB_ROOT" --live-disposable "$LIVE" \
  --scanner "$SCANNER" --scanner-sha256 "$SCANNER_SHA256" --grader "$PWD/target/debug/tomo"
```

The command first cancels a separate job after the first pair has been retired. It checks for a cancellation record, confirmed template removal, empty inventory and absence of a verdict. This exercises cooperative cancellation. For a process kill during the timed template run, check the [supported recovery boundaries](#clean-up-a-template-crash-with-both-vms-active). Interrupted removals still require manual reconciliation.

The timed comparison repeats the three published seeds. Version 2 removes both VMs and writable copies before the third copy. It requires a template-only inventory between pairs. The verifier counts allocations from intent through removal receipt and checks both cleanup windows. The ledger checker still reads version 1 traces, but the benchmark rejects their higher peak. Each fresh handoff authorizes one comparison with two independent grading lifecycles and one template lifecycle. Each template guest must create a new marker on its writable root before the candidate runs. The second template pair runs in reverse order. All four pairs must agree on the answers and decisions. The wrapper writes one private `comparison.json` per successful job and emits the aggregate JSON on stdout. Keep the private journals for inspection. An interrupted campaign is incomplete and requires inventory reconciliation before a new run.

#### Recover a closed comparison

If the controller died after the three successful driver reports, use the private job name printed at reservation. Keep the same CLI binary, scanner pin and lab endpoint. This command takes the exclusive lock, checks the two inspection controls, replays all three SQLite journals and reports, and requires two empty inventory reads. It never launches a guest or removes resources.

```sh
python3 infra/recover_grade_startup.py --root "$LAB_ROOT" --job "$JOB" \
  --scanner-sha256 "$SCANNER_SHA256" --grader "$PWD/target/debug/tomo"
```

A missing comparison is published once with `recovered=true` and the two new inventory reads. An identical existing receipt is preserved. Conflicts, cancellations, partial journals and active resources block publication. This recovers one comparison only. It cannot resume an interrupted VM operation or supply missing benchmark samples.

#### Clean up a template crash with both VMs active

Use the original private comparison job, CLI, scanner digest and endpoint. The normal Virtax 0.1.21 driver supports cleanup. On the dedicated lab, pass the parent `attachment-…` job name printed by the controller. The immutable plan selects the template subdirectory.

```sh
python3 infra/test_active_template.py --root "$LAB_ROOT" --recover "$JOB" \
  --live-disposable "$LIVE" --scanner-sha256 "$SCANNER_SHA256" --grader "$PWD/target/debug/tomo"
```

Only four settled prefixes are supported. The second guest in either pair must have a running observation and either zero or one committed answer record. The JSONL and SQLite records must match. Recovery checks the seed, inspected inputs, answers, earlier retirement receipts and both live boots. Two CLI reads must match the expected IDs, and two SDK reads must agree on identities, attachments, labels and state. Recovery records an abort, retires both VMs, their copies and the template, then checks for an empty inventory. Keep the private journals. No interrupted job supplies a comparison, timing sample or verdict.

For a destructive test on an empty exclusive lab, build the live driver with `--features virtax-021,fault-drills` and use the following command. Each drill sends SIGKILL only to its driver process. Four independent jobs run sequentially.

```sh
python3 infra/test_active_template.py --root "$LAB_ROOT" --drill "$SCANNER" \
  --live-disposable "$LIVE" --scanner-sha256 "$SCANNER_SHA256" --grader "$PWD/target/debug/tomo"
```

#### Resume interrupted template cleanup

Use the same `--recover "$JOB"` command above. It detects the second writer from SQLite and checks the complete journal prefix. Count the abort record as event one. A second crash is recoverable immediately before or after the following receipts.

| Action within the active pair | Before receipt | After receipt |
|---|---:|---:|
| Stop second VM | 2 | 3 |
| Remove second VM | 4 | 5 |
| Stop first VM | 6 | 7 |
| Remove second writable disk | 10 | 11 |
| Remove template | 14 | 15 |

For a stop, the exact guest must still exist. Two matching SDK reads must show both phase fields stopped and the worker released. If the receipt was lost, recovery records the observation against the pending command. The driver checks the stopped state again before removal and will never repeat the stop.

When a removal receipt is missing, the controller allows up to five inventory checks for the target to disappear. It waits only while that exact target is the sole difference and has never disappeared. Any reappearance blocks cleanup. Two consecutive CLI inventory reads and both SDK snapshots must show the expected remaining resources and the target must be absent. The driver then records a recovered receipt against the original dispatch. A target still present, a torn record, an unsupported boundary or a further interruption requires separate reconciliation. Never repeat a mutation to discover whether it succeeded.

To exercise the six removal interruptions, use the fault-drill build on the empty exclusive lab. Each job interrupts grading and then interrupts its recovery. The parent controller checks both SIGKILL exit statuses, the three writers' journal records and final inventory.

```sh
python3 infra/test_active_template.py --root "$LAB_ROOT" --double-drill "$SCANNER" \
  --live-disposable "$LIVE" --scanner-sha256 "$SCANNER_SHA256" --grader "$PWD/target/debug/tomo"
```


To exercise both stop operations with and without their receipts, use the same exclusive setup and run four jobs.

```sh
python3 infra/test_active_template.py --root "$LAB_ROOT" --stop-drill "$SCANNER" \
  --live-disposable "$LIVE" --scanner-sha256 "$SCANNER_SHA256" --grader "$PWD/target/debug/tomo"
```

#### Lose the removal reply and check torn journals

Use the same pinned fault-drill build and empty dedicated lab. This command runs two independent jobs, one per active pair.

```sh
python3 infra/test_active_template.py --root "$LAB_ROOT" --disconnect-drill "$SCANNER" \
  --live-disposable "$LIVE" --scanner-sha256 "$SCANNER_SHA256" --grader "$PWD/target/debug/tomo"
```

After a grading interruption the recovery driver confirms ownership, stops the second VM and records a removal intent. It sends a single Machine.Remove through the pinned connection and drops the response before the client can decode it. The drill requires response data and a transport error. Neither tells the controller whether removal succeeded. It must reconcile the outstanding dispatch from the journal and independent inventory checks.

The harness also backs up the open job's SQLite database and copies its JSONL projection into a private temporary directory. It checks an intact copy before testing partial and missing records, a missing newline and a truncated SQLite file. Only the intact original can drive cleanup. Preserve any damaged original for separate review. Never synthesize a missing command or retry a pending removal.

## Placement demo

Start with the [exclusive disposable lab](#live-experiment) and a host-pinned build with the `virtax-021` feature. This command creates real guests and storage. Use a new private directory and the same operator environment as the live experiment. Set CHECKOUT to the absolute path of the reviewed source tree.

```sh
umask 077
run=$(mktemp -d)
cd "$run" || exit 1
flock -n "$LAB_ROOT/native.lock" "$LIVE" --live-placement-demo >placement.json &&
  python3 "$CHECKOUT/scripts/placement_review.py" --require-final-reads placement.json &&
  python3 "$CHECKOUT/scripts/check_native_ledger.py" "$run"
```

The parent posts 1,000 entries to SQLite. Two guests resume from one Point with separate boot copies. A adds 700 cents and B subtracts 300 cents from account 42 at the same sequence number. After both writes commit, two fresh guest commands reopen each ledger read-only and verify all rows, the posting index and the expected adjustment. Finally the parent digest must match the original. A late change to A during B’s write must fail even if A’s first reply was correct.

Before and after the two writes and three final reads, the driver checks the receipts for the parent, both children, the Point and their disks. Each worker health check sits between two machine inventory reads. The four sets of decoded machine records must agree, ignoring list order. All machines must be running on one serving worker with a compatible build. A failed check prevents a success report. The driver attempts ordinary cleanup before reporting. Follow the live recovery instructions on any interruption.

The verifier runs the SQLite workload locally using replay and database backups. It checks the six ordered digests and the reported placement and cleanup fields. The private journal check also ties each read to its original machine and checks the cleanup sequence. Keep both checks on the host. Without the strict flag, the verifier can still review historical four-step v1 reports and returns `final_sibling_reads: false` for them. The guest and verifier share workload code. This checks logical results and internal consistency. It cannot authenticate an execution, establish continuous placement or authorize enforcement. Keep the run directory private.
