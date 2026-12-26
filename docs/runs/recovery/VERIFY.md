# Tomograph recovery replay

Unzip the archive and run these commands from its top directory on Linux with Python 3.10 or newer. Everything runs locally using the Python standard library.

```sh
python3 scripts/check_recovery.py docs/runs/recovery/replay-021.json
python3 scripts/check_recovery.py docs/runs/recovery/replay-v2-021.json
python3 scripts/check_recovery.py docs/runs/recovery/replay-v3-021.json
python3 scripts/check_recovery.py docs/runs/recovery/replay-v4-021.json
python3 scripts/test_recovery.py
```

The first four commands verify nine recordings in total. Each exits with status 1 on a mismatch. The fifth checks their agreement with the published counts and tests deliberate changes such as a duplicate dispatch, a swapped disk or a missing cleanup receipt.

## Trace one restore

Open any replay JSON file under `docs/runs/recovery/`. Each trial uses fresh aliases. The parent machine `m1` owns boot disk `d1`. Point `p1` holds frozen disk `d2`. Child `m2` uses writable copy `d3`. Both CLI inventories in `retained` must account for these resources, although the CLI can hide a frozen disk.

Find event 14, the restore intent. Event 15 must identify the same disk and operation. Each outbox row lists sequence, command ID, writer generation and transition. The fifth native command is the restore, so its outbox ID is 5 even though its intent is event 14. There must be exactly one dispatch.

| Trial | What the first writer left | What the second writer recorded |
|---|---|---|
| timeout | 14 events, no restore receipt | Recovered receipt and running observation |
| full | 16 SQLite events, 15 JSONL lines | Cleanup after repairing the running observation |
| restore | 14 events, no restore receipt | Recovered receipt and running observation |
| sqlite | 14 events after SQLite rolled back receipt completion | Recovered receipt and running observation |
| transport | 14 events after the dedicated connection dropped during the response | Recovered receipt and running observation |
| hidden | 14 events, child temporarily hidden from recovery | No new events. The third writer recorded the receipt and cleaned up |
| twice | 14 events, no restore receipt | Recovered receipt and running observation before a second SIGKILL |
| receipt | 14 events, no restore receipt | Recovered receipt at event 15, then SIGKILL |
| cleanup | 14 events, no restore receipt | Recovered receipt, running observation and child removal through event 20, then SIGKILL |

In the third replay file, both trials end with writer three. In `hidden`, event 15 belongs to writer three. In `twice`, events 15 and 16 belong to writer two and event 17 starts writer three. Both trials still have exactly one restore dispatch. The independent CLI retained both machine IDs while the recovery process saw an incomplete listing in the hidden trial.

In the fourth file, compare the `setup_outbox` rows for command 2. In `receipt`, writer three checks the child and records event 16 before dispatching disposal. In `cleanup`, writer two already dispatched disposal and removed the child. Writer three starts at event 21 with the parent and completes that same command. A repeated dispatch or an extra child removal would invalidate the recording.

Elapsed microseconds restart with each writer. The verifier checks that they never decrease within one generation. It also checks the exact order of deletion and the final two empty inventory readings reported by the driver.

## Limits

This is a consistency check of redacted records from driver commits `418fd39`, `eac3944`, `f80d600` and `77a1f54` on Virtax 0.1.21. The exporter checked private journal digests and matched inventories before replacing identifiers. The bundle carries no provider signature. It cannot authenticate the recording, establish the physical fault, or independently verify the harness claims about guest commands and replay refusal. The timeout, SIGKILL, SQLite and transport trials have the same recovery sequence. Their labels come from the configured setup policies.
