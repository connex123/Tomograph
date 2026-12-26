# Virtax 0.1.21 qualification

[Driver a64040a](https://github.com/connex123/Tomograph/commit/a64040a34ed57eb1226fb2a774254a6f0401d239) · [Upstream changes](https://github.com/boxd-sh/virtax/releases/tag/v0.1.21) · [Build selection](../../../adapters/virtax/)

## Same-host storage pilot

One eight-Point series per runtime on the same nested m7i.xlarge, local pool, 512 MiB guest and pinned BusyBox image. Both adapter binaries used Rust 1.100.0 and SDK 0.1.21. The first series ran before the upgrade. Both started at zero reported pool use.

| Runtime | Rules | After Point 1 | After Point 4 | After Point 8 |
|---|---:|---:|---:|---:|
| [0.1.20](pool-020.json) | 9 | 448 MiB | 1,216 MiB | 1,984 MiB |
| [0.1.21](pool-021.json) | 10 | 448 MiB | 1,152 MiB | 1,728 MiB |

The final sample was 256 MiB lower (12.9%). This is a cluster-wide counter including retained machine state. It cannot isolate the cost of an unchanged disk layer. The workload wrote distinct random data, the order was fixed, and there was one run per release. Treat the difference as an observation only.

The driver writes a new 16 MiB file before captures 1 and 5, records its checksum and syncs. Other captures have no driver-requested writes. The guest may still write. Each sample reads pool_used two seconds after Point readiness. Both files passed checksum checks in the parent after capture 8. The driver removes the parent and writable boot disk, then the eight Points newest first. Both experiments ended with empty inventory. This pilot does not exercise pool exhaustion, power loss or storage-server interruption.

To repeat, follow the [lab instructions](../../../infra/), build the matching binary and run the following in a new mode 0700 directory with the private environment configured. Allow headroom for all Points. The probe refuses to proceed below 8 GiB of reported free capacity.

```sh
umask 077
flock -n "$LAB_ROOT/native.lock" "$LIVE" --live-storage-probe >pool.json
```

## Migration record

The isolated deployment had no machines, Points, disks or networks at migration. An encrypted stopped-volume snapshot preceded the change. The installer, CLI archive and manifest were checked against published SHA-256 digests. Both dry run and application succeeded. During the transition build 8c7846ee18fee6db was running with rules 9. The new adapter refused a launch before creating its journal. After the documented temporary 120-second delay the cluster reported rules 10. The installer configuration was converged again with its default delay. A downgrade in place is no longer available. A return to the older lab requires restoration of its isolated pre-upgrade state, losing later changes.

The original runtime remains the default Cargo target for existing users. Build the new driver with `--features virtax-021`. An old driver must not be used to reconcile a new journal or vice versa.

## Regression results on rules 10

The [operator and recovery records](regression.json) cover four experiments and five intentional process interruptions. The authenticated console refused overlapping and repeated jobs. Continuity passed. The ID, count-all and value policies passed 4, 1 and 3 cases respectively out of four. The fork drills stopped at copy, running and removal. Each confirmed paired cleanup. The parent drills covered foreign-disk refusal and a lost receipt. Those drills do not establish general crash recovery or exercise loss of a control quorum.

The [Rust proof](proof.json) and [A reset](reset.json) used batch 997. The normal verifier accepted the positive run and rejected the reset at A observation 45. The negative verifier did the reverse. Both public files matched the lab's SHA-256 values. The static worker was unchanged from the [earlier proof](../proof/). The new driver SHA-256 was `5c9c409001985bf7973f750a1ddca7d2d6232b25b9bbe3d5eba17d4280224435`. Final CLI listings showed zero machines, disks, Points and networks.

Run `cargo build --locked -p tomo` and `python3 scripts/test_runtime_upgrade.py` from the repository root to check the published outcomes. These checks cannot reproduce the private challenge or independently authenticate the experiment. The provisional qualification covers the disposable single-node fixture only. An independent clean-host rerun, storage pressure with a constrained pool and fault injection across storage restarts remain open.

## Native ledger and crash recovery

[Driver 6cac255](https://github.com/connex123/Tomograph/commit/6cac255a10a54ea716d616dfb6432e59a6089680) · [CI](https://github.com/connex123/Tomograph/actions/runs/51909827983) · [Redacted counts](native-ledger.json) · [Private ledger verifier](../../../scripts/check_native_ledger.py)

On one dedicated nested m7i.xlarge running build `8c7846ee18fee6db` with rules 10, all 11 closed runs passed the offline ledger checks. The 469 events covered 175 resource operations, 31 machines, 32 writable disks and nine Points. The final CLI inventory showed zero machines, disks, Points and networks. The additional sentinel disk was created and removed by the harness outside the driver's totals.

| Exercise | Runs | What the harness observed |
|---|---:|---|
| Operator | 4 | Continuity passed at 17. At 10,000 items the correct, buggy and value-based policies passed 4, 1 and 3 cases respectively. Only the correct policy earned reward. Concurrent and replayed requests returned HTTP 409. |
| Fork crashes | 3 | SIGKILL after disk copy, child readiness and child removal. Each recovered with one setup dispatch and one cleanup dispatch. Truncated JSONL and a one-byte SQLite event change on isolated copies both blocked recovery. |
| Parent crashes | 2 | A foreign disk caused refusal until the harness removed it. In a separate run the driver recovered a lost boot receipt. Each run dispatched launch once and refused replay. |
| Rust witness | 2 | At 997 items the ordinary witness passed. The deliberate reset passed the reset check and failed ordinary verification. |

The ledger array contains one summary per directory in filesystem glob order. The two witness ledgers are counted once each. Raw IDs, database files, credentials and run paths stay private. These are single-host observations. They do not establish arbitrary crash recovery, independent clean-client reproduction or exactly-once remote execution.

The lab used a separate `native-v3` installation under the private lab root with the existing shared lock. Reproduction requires the matching scripts and binary. The driver SHA-256 was `98b235673f2546847593376898710d574d5eb38a32e6d7b02bb158482bd1676b` and the proof worker SHA-256 was `21607ea668593fed464d241f083b74b2d8289337707aadf30c9fdf839d7f9e38`.
