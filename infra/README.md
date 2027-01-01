# Single-host Virtax lab

Use this only for an isolated, disposable development cluster. The CloudFormation template creates one m7i.xlarge, a dedicated VPC with internet egress, a public IPv4 address, an inbound-closed security group and a minimal Systems Manager channel role. It requires IMDSv2. The encrypted 100 GiB gp3 root volume survives stop and is deleted on termination. No guest ports, public API, peering or SSH ingress are needed.

## Provision and verify

1. Check for an existing Tomograph stack before creating one. Select an official Canonical Ubuntu 26.04 amd64 server image (owner 099720109477, root /dev/sda1) in the target region and a zone offering nested virtualization on m7i.xlarge. Check the regional standard vCPU quota and available credits. Use a dedicated deployment role.
2. Validate `host.json` in CloudFormation. Create the stack with the selected ImageId and Zone parameters, CAPABILITY_IAM and Project=Tomograph. Wait for CREATE_COMPLETE. Target only the HostId output. Verify the instance belongs to this stack and is online in Systems Manager.
3. From Run Command check `systemctl list-timers tomograph-stop.timer` immediately. If missing, stop the instance and investigate cloud-init. A systemd timer requests shutdown 60 minutes after each boot, even during active tests. It depends on a functioning OS and is no billing guarantee. Stop explicitly after use and verify the EC2 state.
4. Run `python3 infra/host-check.py` from the checkout root with read and write access to `/dev/kvm`. On the Ubuntu AWS image, use the host administrator for this preflight or a session in the kvm group. Build the project as an ordinary user. Exit 2 indicates blockers. Install dkms, build-essential and linux-headers-$(uname -r) as needed and rerun. The probe creates and closes an empty KVM VM, without guest code. Optional signals describe the caller's view only. Run `python3 infra/test_host.py` from the repository root for offline tests.
5. Follow the [single-node installer](https://docs.virtax.dev/) with installer, vx and cluster.toml [release] version explicitly pinned to the chosen release (0.1.21 for rules 10). Keep the installer, logs and .virtax-state in a root-only directory. Use a temporary SSH identity restricted to loopback with the local host key pinned and verify passwordless sudo. The [0.1.21 installer](https://github.com/boxd-sh/virtax/blob/v0.1.21/installer/src/control_api.rs) checks leadership through a local SSH tunnel. Permit local forwarding only to the configured control API endpoints on port 7400. A blanket forwarding ban can produce a [leader timeout](../docs/runs/proof/rehearsal/) even after election. Remove the temporary identity and authorization when done. Use the route's private source IP for at, both /32 ranges and ingress addresses, and its device for outside. Keep the optional public endpoints disabled. Verify the host VPC and the guest block (default 10.64.0.0/10) are disjoint before the first up. The Rust SDK is pinned to 0.1.21. Select the matching runtime feature in the adapter. Reserve 64 GiB for the file pool plus build and OS headroom. Check the dry run, then run up and verify the worker, storage and node list. Never print the operator key or put it in command text.
6. After a restart check the timer, kernel headers, KVM, module, services and node health again. No inbound EC2 rule protects the host from a guest. Keep guests without NICs and run trusted probes only. See the [qualification contract](../docs/implementation/platform.md) before attempting live branching.

## Cost and retirement

At illustrative us-east-1 rates, allow $0.2016 per running hour plus $0.005 for IPv4 and $8 per month for the disk even while stopped, before credits and other usage. Check pricing and billing separately. When the lab is retired, preserve any required evidence privately and delete only its dedicated stack after confirming the host and disk can be discarded.

## Live branching smoke test

One operator-run CLI experiment passed on Ubuntu 26.04, kernel 7.0.0-1021-aws, nested KVM API 12, Virtax 0.1.20 build d9ad17fef3331ffd and host module ABI 2. This lab used a custom guest range outside its VPC. The revised template uses a VPC outside the default guest range. Changing an existing VPC CIDR can replace resources. Do not apply that change to a running lab.

| Observation | Result |
|---|---|
| Nonterminal binary echo including NUL and 0xff | Byte-for-byte match |
| Two separate disk copies restored with one Point | Both returned the original process UUID |
| Third copy booted without the Point | Original durable marker, fresh process UUID |
| Parent and two children after writes | Each retained its own process value and disk marker |
| After teardown | Zero machines, disks and Points. No network created |

An earlier mount-based attempt failed because a temporary mount was absent in subsequent exec calls. The successful worker keeps a shell variable across requests. Answers briefly pass through deleted files, so this test does not demonstrate secret erasure or prove the absence of disk traces. It uses a mutable BusyBox 1.37 tag. It does not qualify the Rust client, the full witness protocol, isolation against hostile code or recovery after failure.

The [script](live-smoke.sh) packages that CLI sequence with extra entry and inventory checks. The current script uses the same pinned image as the Rust driver. Set LAB_ROOT to the shared, operator-owned mode 0700 directory containing native.lock. Use Bash and flock on the dedicated host with vx 0.1.20, Python 3 and GNU coreutils. Run from a private empty directory outside the checkout. Inject VIRTAX_API and VIRTAX_API_KEY privately for this lab only. Invoke the script by absolute path with `--live-disposable`. It creates up to four 512 MiB guests with no requested NIC. It removes its returned resources on success. On interruption it leaves receipts and potentially live resources. Reconcile the private journal and exact returned IDs against inventory before doing anything else. Never select resources for deletion by an inherited label or name alone.

### Sibling accounting

Use the dedicated empty lab and credentials described above. Run from the repository root with Python 3.10 or later, the pinned vx CLI, host procfs visibility and the unified cgroup v2 mount at /sys/fs/cgroup. The probe requires permission to inspect KVM descriptors. Keep the shared LAB_ROOT private and consistent across operators.

```sh
bash infra/live-smoke.sh --live-disposable --accounting
```

This adds paired loads and host samples to the existing smoke test. Keep bindings.json, machine receipts and the journal private. Inspect samples.json before exporting. If sampling fails the script attempts normal smoke teardown and returns failure. For any interruption reconcile the journal and inspect all four inventories before another run. Do not run host-check.py during sampling because it creates an empty VM. See the [two recorded trials](../docs/runs/siblings/) for the limits of the measurements.

### Machine identity

Use the same private, exclusive environment as sibling accounting. On the disposable lab run

```sh
bash infra/live-smoke.sh --live-disposable --identity
```

This mode deliberately pauses, resumes, hibernates, wakes, stops and starts the B guest it created. It removes B, boots a replacement on B's retained disk and verifies A's progress throughout. It uses provider receipts for control and never targets a PID. Keep bindings.json, the journal and all raw machine and disk receipts private. Verify empty inventories after the run. On interruption reconcile the last journal intent and observed resources before attempting recovery. The public [identity recordings](../docs/runs/siblings/identity/) use aliases local to each run.

### Sibling transactions during a controlled pause

Run in the same exclusive empty lab as the identity drill. Use the CLI endpoint format and the private operator environment. For manual replay set RUN_DIRECTORY to the run directory printed by the drill.

```sh
bash infra/live-smoke.sh --live-disposable --work
python3 scripts/work_review.py "$RUN_DIRECTORY/work.json"
```

The drill runs the identity lifecycle and adds three batches on A. A guest awk program applies 128 signed transactions to four balances per batch. Each batch uses a fresh public random input. The guest reads the preceding balances from its own file, checks the preceding batch identifier and replaces the file. The collector checks the output and a separate read against host calculations. The middle batch runs after B reaches paused and before the resume request. The probe checks placement and phase at both ends and checks A's guest boot and disk marker.

Replay verifies the identity lifecycle, observation order, distinct inputs and cumulative balances. It relies on the collector for execution and timing. The checks sample availability and do not establish continuous isolation, storage durability or exclusive CPU attribution. Review work.json in place. Keep recordings, private receipts and logs in the lab. A failed sample makes the drill fail after cleanup. On interruption reconcile the journal as in the identity drill.

### Live controller recovery

Use the same exclusive, empty Linux lab and private environment as the machine identity drill. This mode uses Virtax 0.1.21, Python 3.10+, a local filesystem supporting SQLite WAL and O_TMPFILE, and the Rust example built into the default debug target directory. From the checkout root, run

```sh
cargo build --locked -p tomo-controller --example epoch_worker
bash infra/live-smoke.sh --live-disposable --epoch-crash
```

The supervisor holds the existing lab lock across three Rust writers. It kills the first two by process handle after the hibernate and wake requests return successfully. The next writer must confirm the provider phase before proceeding. Other lifecycle operations use the standard identity drill. The exporter runs after teardown and empty inventory checks.

Only epoch.json is intended for publication. Keep stderr, raw receipts, bindings, SQLite sidecars, intents and the lab journal private. If the supervisor stops unexpectedly, preserve the directory and reconcile B's exact creation receipt and outstanding intent against fresh inventory before further actions. Do not replay an intent or delete the one-shot reservation. [Inspect the recorded outcome](../docs/runs/siblings/identity/#two-controller-deaths-during-a-live-hibernation-cycle).

### Supervisor loss after dispatch

Use the same deployment, private credentials and build prerequisites as [live controller recovery](#live-controller-recovery). Run from the checkout root on the dedicated empty Virtax 0.1.21 lab.

```sh
cargo build --locked -p tomo-controller --example epoch_worker
bash infra/live-smoke.sh --live-disposable --supervisor-loss
```

The outer test harness keeps the exclusive lock while it starts three separate supervisors. At each of the first two cuts, the Rust writer has reported CLI success. Its supervisor kills and reaps the writer. The harness then kills the supervisor before it persists a completion. The next supervisor sees only the pinned inputs, reservations and operation intents. It must observe the requested provider phase for the original machine before it can advance. The Rust writer checks the provider again.

Keep all private files, including supervisor logs, timestamps, reservations, machine receipts and the database, inside the private lab. Only supervisor-loss.json is intended for export. If any process stops unexpectedly, preserve the directory and reconcile the exact target and all four inventories under the lab lock. Never clear a reservation or infer failure from a missing acknowledgement. A reservation without its matching intent requires manual reconciliation.

For a local check with the real controller and a simulated provider, build the example above and run `python3 -m unittest discover -s infra -p 'test_sibling_epoch.py'`.

### Supervisor loss before dispatch

Use the [same dedicated lab](#supervisor-loss-after-dispatch) with Linux pidfds and child subreaper support. From the checkout root run

```sh
cargo build --locked -p tomo-controller --example epoch_worker
bash infra/live-smoke.sh --live-disposable --orphan-writer
```

The witness adopts the surviving writer and checks its process handle during two independent attempts to acquire the run directory lock. The writer must inherit that lock. Never explicitly unlock its shared file description or replace the run directory. Only the test harness can release the writer's stdin gate. A failed gate can leave a durable intent without a provider request. Preserve the private directory and follow the reconciliation procedure above. Export only `orphan.json` from a completed drill.

### When the Virtax command survives both parents

Use the same empty lab and Linux prerequisites as the [surviving writer drill](#supervisor-loss-before-dispatch).

```sh
cargo build --locked -p tomo-controller --example epoch_worker
bash infra/live-smoke.sh --live-disposable --cli-loss
```

Only this profile spawns the mutating `vx` command directly. The witness enforces a 100 second deadline after resume. It observes a stopped child of the writer, kills the supervisor and writer, then verifies adoption of the CLI before attempting takeover. The contender must exit busy. The witness resumes and reaps the CLI before launching the next supervisor.

If the CLI exits early, times out or returns an error, treat the operation as unresolved. Keep the private directory, check for a surviving or stopped command, and reconcile the exact VM under the lab lock before any cleanup. A failed CLI can still have changed the VM. Never repeat the operation based on its exit status. Only export `cli.json` after the complete lifecycle and inventory checks.

### Lost command results

Use the [dedicated empty lab](#when-the-virtax-command-survives-both-parents), Linux pidfds and child subreaper support.

```sh
cargo build --locked -p tomo-controller --example epoch_worker
bash infra/live-smoke.sh --live-disposable --reply-loss
```

The writer parks after launching the mutating CLI. The witness polls the process handle without collecting its exit status. It requires an exited, unreaped child of the original writer, checks the pinned target and observes the requested phase through separate read-only commands. Only after both parents die can the witness reap the CLI. The next supervisor receives no exit status or observation. It must query the provider again before starting a new writer.

Treat an interrupted run as unresolved. Preserve the private run directory and reconcile the exact VM and inventories under the lab lock before cleanup. Never retry based on a missing reply. Publish only `reply.json` from a complete run.

### Missing VM reads after a lost result

Use the same [dedicated Linux lab and build](#lost-command-results). Run from the checkout root.

```sh
cargo build --locked -p tomo-controller --example epoch_worker
bash infra/live-smoke.sh --live-disposable --pending-loss
```

The witness installs a private `vx` wrapper only for the recovery subprocess tree. It records hibernate and wake attempts against B immediately before forwarding them. It does not change the host installation. During each deliberately impaired recovery, it runs the real machine lookup and withholds the successful response. Two separate supervisors must return unresolved for each pending action. The witness checks the receipts, reservations, intents and attempt log before allowing another recovery.

An unexpected failure, missing fault marker or changed placement stops the run. Preserve all private evidence, check the exact target under the lab lock, and reconcile all inventories. Never clear an intent to force another command. Export only `pending.json` after successful cleanup. The CLI counter cannot see provider-internal retries.

### Losing the lab lock holder

Use the same [isolated lab prerequisites](#lost-command-results). The drill deliberately leaves gaps between owners. During the run, keep other jobs off this lab, including jobs that normally respect the lock.

```sh
cargo build --locked -p tomo-controller --example epoch_worker
bash infra/live-smoke.sh --live-disposable --witness-loss
```

The shell and measurement process close their copies of the original lock descriptor. The first witness inherits it. Each successor opens the existing lock file independently, takes a nonblocking exclusive lock and checks the saved device, inode, host boot, worker binary and VM receipts. The original intent and reservations select the next operation. A CLI attempt log must agree with them. The replacement supervisor confirms provider state before launching its writer.

A busy or mismatched lock, an ambiguous intent or changed inputs must stop the run. Preserve the private directory. Check for other owners and surviving processes before acquiring the lock and reconciling the exact targets. Never replace the lock file, clear a reservation or repeat a command to force recovery. Only export `witness.json` from a completed lifecycle. The shell must reacquire and verify the original lock before proceeding to teardown.

### Concurrent replacement witnesses

Use the same [dedicated lab and lock precautions](#losing-the-lab-lock-holder). No other job may use the host during this run.

```sh
cargo build --locked -p tomo-controller --example epoch_worker
bash infra/live-smoke.sh --live-disposable --race-loss
```

After each witness death the measurement process launches two fresh contenders. Each records a local control through its own CLI logger before signaling readiness. A single pipe write releases both lock attempts. The winner holds the lock until the measurement process verifies the other contender exited busy with no forwarded calls. It then follows the normal witness recovery path. A failed control, a second owner or a missing busy exit stops the drill.

Preserve the private audit logs and receipts on any interruption. Follow the same reconciliation procedure as for witness loss. Publish only `race.json` after the full lifecycle, cleanup and verification succeed.

### Delayed replacement after wake

Use the [same dedicated lab](#losing-the-lab-lock-holder) and keep all other jobs off the host.

```sh
cargo build --locked -p tomo-controller --example epoch_worker
bash infra/live-smoke.sh --live-disposable --delayed-loss
```

Three contenders start after the first witness dies. The first to start waits before attempting the lock. A single write releases the other two. The winner proceeds directly without waiting for the driver to observe the busy exit. After the winner exits, the driver releases the early contender. It must open the lock independently and reconcile the current phase. Each process has a private CLI log and a local control record.

On an unexpected exit, preserve the run directory. Check for surviving descendants and reconcile the exact VM and inventories under the lab lock. Do not issue another wake based on a missing result. Export only `delayed.json` after verification and cleanup.
