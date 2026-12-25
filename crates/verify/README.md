# Continuity transcript v1

Use `tomo_verify::check(&text)` on the complete JSON document. [synthetic.json](fixtures/synthetic.json) is a worked **synthetic** example of the single-boot-disk protocol. A passing result establishes internal consistency only. The verifier cannot authenticate the source, reconstruct a private challenge or establish whether inventory was obtained independently. The live driver must verify the digest against its own challenge before exporting a recorded transcript.

- Set `source` to `synthetic` for simulations or `recorded` for actual measurements. Never serialize the challenge. Use a run marker of 1–62 ASCII letters, digits, dots, hyphens or underscores so the two branch suffixes fit the worker limit.
- Sequence numbers refer to observations of completed operations, never just request acceptance. Record the parent, A, B, C and D in that order. Use one frozen boot disk, five distinct writable disks and five distinct machine IDs. C boots a copy without a Point. D starts after both writes.
- Query parent, A, B and C with the first nonce. Increment A once and set its marker to the original marker plus `-A`. Check B with that same nonce before appending `-B` to B's own original marker. Create D and query parent, A, B and D with a fresh second nonce. Include the unmodified worker response, including explicit nulls for a cold boot.
- Compute the three expected answers independently in the driver using SHA-256 over the ASCII tag `tomograph/worker/v1`, 32 challenge bytes, 32 nonce bytes and the sum as an unsigned big-endian 64-bit integer. Supply lowercase hexadecimal digests for the original sum under nonce one, original sum under nonce two, then incremented sum under nonce two. For fixture reproduction only, the synthetic challenge bytes are the integers from 0 to 31.
- Compare inventories in the same isolated scope, using unique resource IDs across all kinds and including unrelated sentinel IDs. Preserve raw receipts separately for review. Any expired wait or incomplete cleanup fails verification.

All 22 evidence positions must increase strictly from a positive start. Gaps are allowed. Finish parent readiness, Point readiness and the individual creation/readiness pairs for A, B and C before the first query. Finish D readiness before the first second-round query.

## Recorded reset control

Use `tomo verify-reset TRANSCRIPT.json` or `tomo_verify::check_reset(&text)` only for the negative control. Keep the v1 schema and all three expected digests. After marking A and before its final query, clear its volatile state. The recorded response at zero-based index 6 must identify A under nonce two with the original batch size, the suffixed marker, status `empty` and explicit nulls for both sum and digest. The cold boot remains empty as usual. All other continuity and cleanup checks still apply.

Ordinary verification rejects this pattern. Reset verification rejects an intact A, a synthetic source, or any additional inconsistency. It validates the recorded symptom only. The private driver log must establish that the reset was actually issued.

Run `cargo test -p tomo-verify -p tomo` from the workspace root.

## Synthetic repair bundle

Run `tomo demo --offline NEW_DIRECTORY`, then `tomo verify NEW_DIRECTORY`. The v1 manifest binds the run marker and branch B to SHA-256 values for continuity.json, events.json, trial.json and verdict.json in that order. The checker reads those fixed regular files only, with a 1 MiB cap per file. It rejects any missing or corrupted required artifact.

The checker independently recomputes the three public challenge answers and evaluates the synthetic repair using the batch oracle. It also compares the candidate digest to the compiled-in repair.py bytes, independently of the submitted manifest and trial. It validates the six operation histories and checks the fixture's expected subjects, disk identities, trial digest, source and generation. A changed verdict, stale event, inventory discrepancy or mismatched batch fails even after the affected file's checksum has been updated. The synthetic event clock does not measure elapsed work. Transcript sequence positions and event sequence positions are separate.

This profile is for offline practice with the known challenge only. It cannot attest origin, authenticate a manifest, run candidate code, infer complete scan coverage or establish live fork performance. The standalone transcript checker retains its original scope.
