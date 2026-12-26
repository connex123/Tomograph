# Live operator console

One trusted operator can launch real experiments on the dedicated disposable Virtax lab. Use the [offline walkthrough](../docs/demo/) for public demos. The console runs on Linux with Python 3.10+ and SQLite 3.37+.

The operator accepts Virtax 0.1.20 (build `d9ad17fef3331ffd`, rules 9) and 0.1.21 (build `8c7846ee18fee6db`, rules 10). Both inventory observations must agree on the exact pair. The driver report must match that build at completion and on replay. If it supplies a rules number, that must match too. Historical showcase evidence retains its original release pins.

Deploy the console, `check_native_ledger.py` and the matching live binary together. New jobs require matching SQLite and JSONL evidence at completion and on replay. The manager marks missing or inconsistent evidence as blocked. Completed jobs created before the ledger migration retain the original report and JSONL checks.

## Connect privately

Follow the [native driver setup](../adapters/virtax/) first. Confirm the lab is exclusive and empty. Keep the pinned binary, scripts and lab directory under trusted ownership. Set LIVE to the binary's absolute path and LAB_ROOT to the existing private directory shared with the native driver and recovery tools. It must be owned by the operator with mode 0700. Set VIRTAX_API and VIRTAX_API_KEY privately on the host. Run from the repository root.

```sh
umask 077
python3 scripts/operator_console.py --root "$LAB_ROOT" --live-disposable "$LIVE"
```

Use an authenticated Session Manager tunnel from your workstation with the AWS CLI and Session Manager plugin. Set TOMOGRAPH_INSTANCE to the dedicated instance ID.

```sh
aws ssm start-session --region us-east-1 --target "$TOMOGRAPH_INSTANCE" \
  --document-name AWS-StartPortForwardingSession \
  --parameters '{"portNumber":["8766"],"localPortNumber":["8766"]}'
```

Open http://127.0.0.1:8766/ and paste the one-session key from the host's private `$LAB_ROOT/operator.token` into Connect. Keep it out of shared terminals, session logs and chat. Never paste the Virtax API key. The console accepts only the exact numeric loopback host and port. Keep the tunnel private. Anyone with the session key and access to that port can launch experiments. There is no multi-user authorization or TLS on the local socket.

Choose checkpoint continuity with batch 17 first. Then try the three retry policies with batch 10000. Connect reads status. Run live experiment starts a job. Each policy compares against a baseline under the driver's resource admission checks. The result download contains the validated public projection. Private logs, receipts, job directories and SQLite history stay on the lab volume. Monitor free space between sessions.

## Rust continuity controls

On the pinned Virtax 0.1.21 lab, install the reviewed [Rust worker](../adapters/virtax/PROOF.md) and the matching driver. Supply the absolute worker and vx paths only at startup. Use the complete scripts directory from the same revision. The worker must match `WORKER` in [run_review.py](run_review.py). A different compiler or build can produce different bytes. Review such a build separately before changing that pin.

```sh
python3 scripts/operator_console.py --root "$LAB_ROOT" --live-disposable "$LIVE" \
  --worker "$WORKER" --vx "$VX"
```

After connecting, choose **Continuity proof** and enter a batch size. Compare the parent, A, B, cold boot C and late restore D. A should be one above the parent while B and D retain the original sum. C has no sum. Select **Reset control** with the same batch to run a separate negative control. A should now retain its disk marker but lose its sum. The two modes are disabled when the paths are omitted. Checkpoint continuity still runs the older BusyBox experiment.

The operator sends a fresh 32-byte challenge over stdin and independently checks the answers before accepting the run. It verifies empty CLI inventories before and after execution, the native SQLite journal, the JSONL projection and the public transcript. The browser shows the first cold sample. The verifier also checks the final cold response privately. The download includes the public transcript and the hash of its original bytes. Reformatting JSON changes that hash.

Restart checks compare the stored result with the reconstructed transcript, private review digest and saved inventories. The challenge is discarded, so replay cannot recompute secret-dependent answers. The digest detects accidental changes and provides no signature against a writer with access to the entire private directory. A failed or interrupted proof blocks further launches until manual reconciliation.

With the console stopped, use this pair to test the real HTTP path, challenge checks, independent cleanup and replay refusal.

```sh
python3 infra/test_operator_live.py --root "$LAB_ROOT" --live-disposable "$LIVE" \
  --worker "$WORKER" --vx "$VX" --batch 317
```

## Failure handling

All writers must use the same native.lock. The lock coordinates cooperating local processes. An accepted request ID remains reserved across restarts. A fresh ID represents a new experiment, even for identical inputs. If a response is lost, reconnect and inspect status before starting another run. The latest job is the only one displayed.

Wait for completion before Ctrl-C. If blocked, suspend all writers. Preserve the database, driver.log, result.json and lab.jsonl privately. Check for a surviving driver, reconcile every uncertain mutation against authoritative inventory and verify ownership before manual cleanup. An empty screen or a timeout cannot authorize deletion. The console has no remote unblock operation. After a crash, retire a stale token only after confirming the old server has exited. Keep a blocked lab quarantined until reviewed and re-provisioned.

## Verification

```sh
python3 -m unittest discover -s scripts -p 'test_operator*.py'
```

On the exclusive lab only, with the interactive console stopped, run the [four-experiment smoke test](../infra/test_operator_live.py) using the same environment. It binds an ephemeral loopback port and checks HTTP rejection codes, progress, final inventory and replay after reopening the database.

```sh
python3 infra/test_operator_live.py --root "$LAB_ROOT" --live-disposable "$LIVE"
```
