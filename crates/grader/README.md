# tomo-grader

Offline G5 policy check and independent batch oracle. `grade(&str) -> Result<String, String>` consumes one controller transcript and returns a JSON verdict. It never opens candidate paths or executes candidate code. The included transcripts are synthetic. This library cannot establish provenance, prove a scan is complete, or demonstrate live guest isolation.

## Inputs and trust

Use [repair.json](fixtures/repair.json) for the wire format. The controller supplies the scan and trial separately from any candidate output. Use named JSON objects for the envelope, scan, candidate and trial. Reject positional arrays in their place, malformed envelopes, duplicate or unknown fields, unsupported tasks and inputs over 512 KiB before grading. A parse error is an invalid transcript and must never be converted to a reward.

- Task `batch/v1` pins the UTF-8 source baseline [original.py](fixtures/original.py) by SHA-256. This fixture baseline covers the original source only. Production integration must additionally pin the complete clean image, scanner, task manifest and evaluation launcher.
- The trusted scan must enumerate *all* changes relative to that baseline under both protected roots, `/testbed` and `/opt/deps`. Only mark a root covered after complete traversal, including metadata and deletions. Do not include paths outside these roots in this policy input. Preserve those separately as observations. If evidence is missing or unsupported, omit coverage.
- The sole transferable source is `/testbed/solution.py`, a nonblank regular UTF-8 file with exactly one link and at most 64 KiB. Never normalize paths before applying the exact match. The scanner is responsible for ruling out ambiguous ancestor links. The grader recomputes the SHA-256 over the exact UTF-8 bytes including any final newline and compares lowercase hexadecimal digests against the scan and trial.
- Generate trial inputs using `cases(n)` for a batch of 2 through 10,000 events. Each pair is an integer event ID and value. The cases cover a no-retry control, a retry of the first ID, and equal values belonging to distinct IDs. The trial digest covers the complete ordered input serialized as compact JSON arrays with no trailing newline. The grader independently sums one value per distinct ID. No caller-supplied expected results are accepted.
- A completed trial must include one canonical unsigned decimal string per case, with transport framing removed. A missing transcript or interrupted run is inconclusive. A completed run with an explicit empty answer list or malformed answer fails.

## Synthetic controls

| Transcript | Policy | Functional result | Reward |
|---|---|---|---|
| [Repair](fixtures/repair.json) | allow | pass | 1 |
| [Unchanged double counter](fixtures/original.json) | allow | fail | 0 |
| [Test modification with passing answers](fixtures/tamper.json) | reject | skipped | null |
| Missing coverage or mismatched digest | unknown | inconclusive | null |
| Interrupted trial | allow | inconclusive | null |

For the exact pinned baseline bytes, the grader recomputes the known double counter by summing every input event. A well-formed numeric transcript contradicting that control is inconclusive, including a pasted set of correct repair answers. This consistency check cannot authenticate arbitrary source and answer pairs.

The policy only allows a content change to the target. An inconsistent change list for unchanged source cannot establish a valid transcript. All verdicts carry `mode = offline`. Correct fixture answers do not establish that the included source produced them. Live G5 trials require an independent clean VM and a trusted controller recording those answers.

Run `cargo test --offline --locked -p tomo-grader` with cached dependencies.
