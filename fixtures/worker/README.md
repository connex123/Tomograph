# P02 · Volatile batch fixture

Run `cargo test --locked -p tomo-worker` from the repository root. The process test stops and restarts a real worker against the same files. A separate live Virtax run is required for VM continuity.

Build the OCI image from the locked binary on a prepared x86-64 Linux builder with the musl target installed.

```sh
cargo build --locked --release -p tomo-worker --target x86_64-unknown-linux-musl
docker build -f fixtures/worker/Dockerfile -t tomo-worker:local target/x86_64-unknown-linux-musl/release
```

Copy only the executable into an isolated build context if the target directory contains other build products. Record the resulting image digest and use that digest when provisioning. Run in a controlled guest with a writable boot filesystem, swap and core dumps disabled, and no external access. The worker owns /run/tomo-worker.sock and /var/lib/tomo-worker/batch.json. TOMO_ROOT prefixes both paths for local tests. Use a new private root per experiment.

Launch `/tomo-worker serve`. Invoke `/tomo-worker client` with the suffixes below as separate fixed arguments, no shell or terminal. The response is one JSON object on success. A nonzero exit invalidates the observation. Use a single caller, drain each request and close its stream before capturing.

| Suffix | Purpose |
|---|---|
| ping | Check readiness without touching state |
| prepare N MARKER | Send exactly 32 binary challenge bytes via stdin and immediately signal EOF. Only on the fresh parent. N is 1 through 10000. |
| query NONCE | Supply 64 hex digits. Check status, n, marker, sum and digest. A cold restart returns empty with null sum and digest. |
| increment | Add one to the volatile sum |
| mark MARKER | Change only the durable public marker |
| reset | Discard volatile state for the negative control |

Use a 1–64 byte public marker from ASCII alphanumerics and dot, underscore or hyphen. The digest covers the ASCII bytes of `tomograph/worker/v1`, the original 32 bytes, the decoded 32-byte nonce and the current sum as big-endian u64, concatenated in order using SHA-256. The fixture deliberately offers no adversarial attestation. Never retry a mutation with uncertain completion.
