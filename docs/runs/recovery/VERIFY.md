# Tomograph recovery replay

Unzip the archive and run these commands from its top directory on Linux with Python 3.10 or newer. Everything runs locally using the Python standard library.

```sh
python3 scripts/check_recovery.py docs/runs/recovery/replay-021.json
python3 scripts/check_recovery.py docs/runs/recovery/replay-v2-021.json
python3 scripts/test_recovery.py
```

The first two commands verify three and two recordings respectively. Each exits with status 1 on a mismatch. The third checks their agreement with the published counts and tests deliberate changes such as a duplicate dispatch, a swapped disk or a missing cleanup receipt.

## Trace one restore

Open either replay JSON file under `docs/runs/recovery/`. Each trial uses fresh aliases. The parent machine `m1` owns boot disk `d1`. Point `p1` holds frozen disk `d2`. Child `m2` uses writable copy `d3`. Both CLI inventories in `retained` must account for these resources, although the CLI can hide a frozen disk.

Find event 14, the restore intent. Event 15 must identify the same disk and operation. Each outbox row lists sequence, command ID, writer generation and transition. The fifth native command is the restore, so its outbox ID is 5 even though its intent is event 14. There must be exactly one dispatch.

| Trial | What the first writer left | What the second writer recorded |
|---|---|---|
| timeout | 14 events, no restore receipt | Recovered receipt and running observation |
| full | 16 SQLite events, 15 JSONL lines | Cleanup after repairing the running observation |
| restore | 14 events, no restore receipt | Recovered receipt and running observation |
| sqlite | 14 events after SQLite rolled back receipt completion | Recovered receipt and running observation |
| transport | 14 events after the dedicated connection dropped during the response | Recovered receipt and running observation |

Elapsed microseconds restart with each writer. The verifier checks that they never decrease within one generation. It also checks the exact order of deletion and the final two empty inventory readings reported by the driver.

## Limits

This is a consistency check of redacted records from driver commits `418fd39` and `eac3944` on Virtax 0.1.21. The exporter checked private journal digests and matched inventories before replacing identifiers. The bundle carries no provider signature. It cannot authenticate the recording, establish the physical fault, or independently verify the harness claims about guest commands and replay refusal. The timeout, SIGKILL, SQLite and transport trials have the same recovery sequence. Their labels come from the configured setup policies.
