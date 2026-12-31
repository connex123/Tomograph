# Live forks with the external interface blocked

On December 31, 2026 the project team ran Virtax 0.1.21 on a fresh Ubuntu 26.04 m7i.xlarge. The kernel was 7.0.0-1021-aws with nested KVM API 12. The host built [0748e0b](https://github.com/connex123/Tomograph/commit/0748e0bf1ca4ee1e57e0ea3b96197edba0dec5a4) and used the [offline guard](../../../infra/review_offline.py) and [smoke test](../../../infra/live-smoke.sh) introduced in this change. Both static guest artifacts matched their reviewed digests.

## What ran

| Phase | External traffic | Observation |
| --- | --- | --- |
| Preparation | Allowed | The held review recovered two checkpoint replies. It verified 16 answers across 316 events. The original passed 1/9 cases, the repair passed 9/9 and the protected edit was refused. |
| Cache-only control | Blocked | A new continuity run with batch 863 received an image import receipt but never observed disk readiness. It removed the disk and finished with empty inventory. No fresh batch verdict was produced. |
| Prepared boot disk | Allowed | The CLI imported the pinned BusyBox disk and waited for readiness. The parent had not booted yet. |
| Live fork test | Blocked | The parent booted, echoed binary input and captured a Point. A and B resumed the original process state. The cold boot retained the disk marker with a new process value. Independent writes, teardown and empty inventory checks passed. |
| Closed grading journals | Blocked | The operator removed the Virtax endpoint and API key from the replay environment. Offline reconstruction matched the earlier grading output byte for byte and the challenge replay passed. |

**Scope.** This demonstrates live branching after disk preparation and offline verification of an earlier grade. A [later run](grading-offline.md) graded fresh VMs with egress blocked after online inspection and disk preparation. New registry imports while disconnected remain unverified. An image digest identifies the content. It does not guarantee a local import. The failed control narrows the issue to the interval between import receipt and readiness. It does not establish the precise provider error.

The online held result file had SHA-256 `e6bdd78341d165cfc6b36126ef2c5222d26967d3fbeb2a02142d071c05a5dce3`. The live operator verified the prepared command's successful exit and checked the journal milestones and final inventory separately. There were zero machines, disks, Points and networks. Private evidence stayed on the disposable host. The digest alone cannot reproduce the run.

## Reproduction

Use only a dedicated, empty, single-uplink Linux lab. The test temporarily blocks **all outbound traffic on the named physical interface**, including remote management. Use a trusted checkout and a local or detached operator session with out-of-band recovery. Keep other workloads off the host. The guard installs a separate systemd cleanup timer before adding a unique netdev table. A normal exit removes that table immediately. The six-minute timer is a fallback, not a guarantee if the OS fails. A missing table or failed final probe prevents a passing result.

1. Follow the [isolated host setup](../../../infra/) and install nftables, iproute2, systemd, curl and Python 3.10+. Use the same private lab root and CLI environment as the [held review](../branch-grade/held.md#review-both-recoveries-on-a-fresh-host). Keep the API key out of shell history and logs.
2. For the grading replay, complete the held review online first. Keep its entire job tree and the printed `held-review-XXXXXXXX` directory under the same lab root. Use its basename for `REVIEW_NAME`. Omit the entire `--held-review` option for a live fork test alone.
3. As the lab administrator, identify the only physical default-route interface and set `UPLINK` to its name. Ensure `LAB_ROOT` is an absolute path. From the repository root run

```sh
python3 infra/review_offline.py --live-disposable "$UPLINK" --held-review "$REVIEW_NAME"
```

The parent process verifies HTTPS to GitHub using a fixed resolved address before and after isolation. During isolation it requires timeouts and increasing drop counters before allowing boot and after completing the checks. Counters include unrelated host traffic. The smoke test keeps the shared lab lock across import, boot and teardown. The final JSON separates `live_checks` from `recorded_grade`. Any failure requires checking the private journal and actual inventory before retrying. The output describes a controlled fixture on this host, without independent attestation.
