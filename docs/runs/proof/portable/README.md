# Tomograph · replay a recovered repair

This package contains a redacted recording of 347 events and a Python 3.10+ verifier. It needs no network, cloud account, Rust compiler or third-party libraries. The verifier reads the recorded Python candidates as text. It never runs them.

## Run the check

From a trusted copy of this repository, run the following command in this directory. If you downloaded the ZIP separately, compare its SHA-256 with `tomograph.zip.sha256` from a trusted checkout before running it. On Linux, use `sha256sum -c tomograph.zip.sha256`.

```sh
python3 -I -S tomograph.zip
```

The command verifies the embedded recording and tries three edits in memory. Expect **1/9 for the original**, **9/9 for the repair**, rejection of the protected-test edit and three rejected changes. It exits with status 1 on a mismatch.

To inspect the code before running it, extract the ZIP into an empty directory. Review `verify_portable.py` and run it directly on the JSON. The optional digest below pins the published recording.

```sh
python3 -I -S verify_portable.py recording.json --sha256 0a3dafeeb4d11ccbff7a6782b7d02fa00017152156cbe2b530266d729dabe842
```

## Follow the evidence

Event numbers below start at one in each journal.

| Journal | Events | Checks |
|---|---|---|
| positive | 144 | After capture intent 10, the replacement writer records receipt 11 with two inventory reads. Scans 74 and 87 agree on a repair that counts each key once. |
| negative | 144 | The second recovery follows the same schedule. Both scans see a change to the protected test from 50403 to 50404. This candidate is excluded from the grading request. |
| grade | 59 | Four fresh VMs report answers at 11, 18, 37 and 44. The second pair runs in reverse order. |
| copies | 7 separate records | Each declared source role and destination alias matches a journal receipt. |

The verifier rebuilds the session identifiers, checks the order of operations and compares the two inspections. It reconstructs the handoff from both complete histories, generates nine seeded cases and checks all 36 recorded answers. The nine cases use a retry workload where repeating a key should leave the total unchanged.

## What replay establishes

This is an internal consistency check of a public recording. The two source disks were prepared online. The operator reported that outbound traffic was blocked during capture, recovery, inspection, grading and cleanup. The recording cannot independently establish host network isolation, the private challenge responses, physical disk ownership or the origin of a file. A checksum delivered alongside the file cannot authenticate its publisher.

Provider identifiers are replaced with aliases. The private questions, source receipts, credentials, SQLite files and host logs are excluded. The earlier 316-event interactive timeline and the two original private pooled runs are separate experiments.
