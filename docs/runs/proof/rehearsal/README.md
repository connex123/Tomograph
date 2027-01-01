# Did the result repeat on a fresh host?

On January 1, 2027 the project ran [d1c9f53](https://github.com/connex123/Tomograph/commit/d1c9f53934bb7434686b2bb6b8413dbd93485884) from a clean checkout on a new m7i.xlarge. The lab used Ubuntu 26.04 amd64, kernel 7.0.0-1021-aws, nested KVM, Virtax 0.1.21 and a 64 GiB file pool. The [original](../portable/recording.json) and [repeat](recording.json) use seed `1327046951`. Both trials were project-operated.

## Check both recordings

From the repository root, use Python 3.10+ with no additional packages.

```sh
python3 -I -S scripts/compare_replays.py
```

The [comparison](../../../../scripts/compare_replays.py) verifies each recording first. It then requires different branch histories and grading handoffs, and rejects shared run tokens, checkpoint points, barriers, bound machines or sessions. Two files with different formatting but the same history fail this check. An optional positional argument replaces the repeat with a new redacted JSON export.

| Compared across runs | Agreement |
| --- | --- |
| Action, stage and writer generation in journal order | 347 of 347 |
| Guest reply status, entry count and sum, including cold controls | 20 of 20 |
| Inspection reports including files and device observations | 4 of 4 |
| Answers from four fresh grading VMs | 36 of 36 |

The original scored **1/9** and the repair **9/9** in both orders. The protected-test control was excluded before grading. The operator recovered two lost checkpoint replies and checked seven source copies and 16 private replies. The private reply count covers ready workers. The public guest comparison also includes four empty cold-boot responses. Event timings, run-specific identifiers and challenge digests are expected to differ.

## Measured setup and execution

The host recorded whole-second timestamps around setup and the trial. Provisioning the stack preceded the first timestamp. The build and installer overlapped.

| Milestone | Seconds since host setup began |
| --- | ---: |
| Begin package installation, checkout and build | 0 |
| Pinned binaries built and local preflight passed | 115 |
| Virtax installation complete, including one retry | 279 |
| Lab preflight passed and live operator started | 317 |
| Operator exited successfully | 372 |

The full trial took **55 seconds** including online source preparation, blocked-egress workload, source removal and the restored connectivity check. The inner grading interval was 18.24 seconds. These single-run timings exclude post-run replay and AWS teardown.

**Setup issue.** The first installer attempt timed out waiting for a leader. The control log already showed an election. The temporary loopback SSH configuration had disabled forwarding required by the installer's [control session](https://github.com/boxd-sh/virtax/blob/v0.1.21/installer/src/control_api.rs). Restricting forwarding to the host's control endpoints on port 7400 let the installer finish. No inbound security group rule was added.

**Verification and retirement.** A Systems Manager status request timed out during the network interruption. A later query confirmed a successful detached process, journal lengths of 144, 144 and 59, and no remaining review tables. The operator reported empty inventory. Private replay, export and both public verifiers ran in fresh network namespaces. After transfer the recording matched its host digest and passed both public verifiers again. CloudFormation reported deletion complete. EC2 reported the rehearsal instance terminated and its root volume absent.

These infrastructure observations rely on operator checks. A public comparison cannot authenticate the recordings, prove separate physical hosts, verify private challenges or establish network isolation and cleanup. Independent operator reproduction remains open.

[Live reproduction guide](../pooled.md#reproduction) · [Published checksums](../../../release/SHA256SUMS) · [Release checks](../../../release/)
