# Native control room

Run on the same trusted Linux machine as the native driver. Use a private directory and a distinct journal per experiment. The viewer may start before the driver creates the file.

```sh
python3 scripts/control_room.py /absolute/path/to/lab.jsonl --port 8765
```

Open **http://127.0.0.1:8765/** locally. Pause display updates to inspect events. Resume to refresh from the file. Ctrl+C stops the viewer without changing the driver.

The viewer reads a regular file up to 2 MiB and polls every half second. It never calls Virtax or starts a job. The loopback listener has no authentication. Other local processes can read the redacted progress. Keep the port private. The HTTP responses contain fixed labels, counters and elapsed times. Never publish the original journal.

- Green nodes reached running or Point readiness, including machines that were later removed. The topology represents the five-machine native fixture.
- Unmatched intents may be in flight. After 15 seconds of silence the viewer flags uncertainty. A partial line waits for its newline. Invalid records, explicit errors and reversed clocks require review. Driver errors printed only on stderr cannot be identified here.
- Final inventory empty requires two reported empty reads, a matching lifecycle and all removals. This observes cleanup only. Consult the driver exit status and sanitized report for the witness verdict. Partial fault campaigns and resumed runs can have fewer milestones or restarted clocks.

Run `python3 -B scripts/test_control_room.py` to test synthetic records and a temporary loopback listener.
