# Continuity transcript v1

Use `tomo_verify::check(&text)` on the complete JSON document. [synthetic.json](fixtures/synthetic.json) is a worked **synthetic** example of the single-boot-disk protocol. A passing result establishes internal consistency only. The verifier cannot authenticate the source, reconstruct a private challenge or establish whether inventory was obtained independently. The live driver must verify the digest against its own challenge before exporting a recorded transcript.

- Set `source` to `synthetic` for simulations or `recorded` for actual measurements. Never serialize the challenge. Use a run marker of 1–62 ASCII letters, digits, dots, hyphens or underscores so the two branch suffixes fit the worker limit.
- Sequence numbers refer to observations of completed operations, never just request acceptance. Record the parent, A, B, C and D in that order. Use one frozen boot disk, five distinct writable disks and five distinct machine IDs. C boots a copy without a Point. D starts after both writes.
- Query parent, A, B and C with the first nonce. Increment A once and set its marker to the original marker plus `-A`. Check B with that same nonce before appending `-B` to B's own original marker. Create D and query parent, A, B and D with a fresh second nonce. Include the unmodified worker response, including explicit nulls for a cold boot.
- Compute the three expected answers independently in the driver using SHA-256 over the ASCII tag `tomograph/worker/v1`, 32 challenge bytes, 32 nonce bytes and the sum as an unsigned big-endian 64-bit integer. Supply lowercase hexadecimal digests for the original sum under nonce one, original sum under nonce two, then incremented sum under nonce two. For fixture reproduction only, the synthetic challenge bytes are the integers from 0 to 31.
- Compare inventories in the same isolated scope, using unique resource IDs across all kinds and including unrelated sentinel IDs. Preserve raw receipts separately for review. Any expired wait or incomplete cleanup fails verification.

Run `cargo test -p tomo-verify` from the workspace root.
