# Rust worker continuity proof

This standalone experiment runs trusted code on a private disposable Virtax lab. The [operator console](../../scripts/operator.md#rust-continuity-controls) supports this proof on Virtax 0.1.21 alongside the older BusyBox control. A new proof uses the pinned BusyBox image as a bootstrap, then transfers a reviewed static Rust executable into the parent by binary stdin and verifies its SHA-256 inside the guest. No registry push is needed.

## Build

Use the [native lab setup](README.md) on the dedicated x86-64 Linux host with the Rust toolchains pinned in the repository. The adapter embeds the control host's private IPv4 address at build time. These commands target Virtax 0.1.21 with rules 10. From the checkout root, build in the default Cargo target directories.

```sh
rustup toolchain install 1.88.0 --profile minimal --target x86_64-unknown-linux-musl
rustup toolchain install 1.100.0 --profile minimal
bash scripts/build_review_worker.sh
cargo +1.88.0 build --locked -p tomo
(cd adapters/virtax && TOMO_LAB_IPV4="$PRIVATE_IP" CARGO_PROFILE_DEV_DEBUG=0 cargo +1.100.0 build --locked --features virtax-021 --bin live)
sha256sum target/x86_64-unknown-linux-musl/release/tomo-worker
```

The direct review CLI pins the worker built by this script. It remaps Cargo registry paths embedded in panic messages and uses the bundled Rust linker. Stop on a digest mismatch. The loopback operator retains its separately deployed worker pin.

Install the reviewed driver and worker in a trusted directory. Set LIVE, WORKER and TOMO to their absolute paths and WORKER_SHA256 to the approved 64-digit worker digest. A digest supplied by the operator checks the transferred bytes. It does not establish who built them.

## Private run

Ensure all other writers are stopped. Use the same private LAB_ROOT, lock, VIRTAX_API and private VIRTAX_API_KEY as the [driver](README.md). Check that all four inventory lists are empty and capacity is available for five 512 MiB machines and their disk copies. Use a fresh private working directory for each attempt. The following shell block launches three real experiments.

```sh
set -eu
umask 077
run_proof() {
    dir=$(mktemp -d "$LAB_ROOT/proof-XXXXXXXX")
    (
        cd "$dir"
        flock -n "$LAB_ROOT/native.lock" "$LIVE" "$1" "$2" "$WORKER" "$WORKER_SHA256" >transcript.json
        if [ "$1" = --live-reset-control ]; then
            "$TOMO" verify-reset transcript.json
            if "$TOMO" verify transcript.json; then exit 1; fi
        else
            "$TOMO" verify transcript.json
        fi
    )
    for kind in machine disk point network; do
        VIRTAX_API="$PRIVATE_IP" timeout 30 vx "$kind" list --json |
          python3 -c 'import json,sys
if json.load(sys.stdin)[sys.argv[1]+"s"] != []:
    sys.exit("inventory is not empty")' "$kind"
    done
}
run_proof --live-proof 137
run_proof --live-proof 4093
run_proof --live-reset-control 137
```

Independently list machines, disks, Points and networks after each run before reusing the lab. Preserve the private lab.jsonl on any interruption. It contains raw IDs and additional proof events that must stay private. An ambiguous outcome requires manual inventory reconciliation. Never retry solely because the driver timed out.

## What the verifier sees

The parent receives a 32-byte challenge only on stdin before capture. The long-running Rust worker holds it in memory and writes the sequence and a random marker to its boot disk. Restores A and B must answer the same fresh question as the parent. A cold disk copy must boot, read the original sequence and marker, and return empty with no digest. After incrementing A and changing its marker, query B before changing its marker. Restore D last and use a second question to check every live branch. A separate negative trial checks A's incremented response before issuing reset. Only its final memory state may be missing. A's durable marker must remain.

The driver computes expected responses independently from the worker and uses the shared Rust transcript verifier before export. The transcript uses run-scoped hashed identities and one-based positions in the driver's synced receipt log. Successful inventory entries represent two empty SDK reads at each endpoint. Offline checks compare the recorded answers, ordering, isolation, lineage and inventories. They cannot recompute the private challenge, authenticate a recording, prove that reset caused an empty response or establish safety against a hostile guest. Keep transcripts private until reviewed for publication.

## Challenge-aware review on Virtax 0.1.21

Use a fresh checkout and empty Cargo target directory. Build the live client with the locked adapter and `--features virtax-021`. This review requires build `8c7846ee18fee6db`, rules 10 and the reviewed static worker pinned in [run_review.py](../../scripts/run_review.py). Use a trusted Linux lab with swap and core dumps disabled. Set the same private variables and exclusive lab root as above. Pick a previously untested batch in 2 through 10000.

```sh
umask 077
ulimit -c 0
LIVE="$PWD/adapters/virtax/target/debug/live"
WORKER="$PWD/target/x86_64-unknown-linux-musl/release/tomo-worker"
export VIRTAX_API="http://${PRIVATE_IP:?}:7400"
test -n "${VIRTAX_API_KEY:?}"
: "${BATCH:?}" "${LAB_ROOT:?}"
python3 scripts/run_review.py --root "$LAB_ROOT" --live-disposable "$LIVE" \
    --worker "$WORKER" --batch "$BATCH"
```

The harness holds the lab lock across both runs. It records separate CLI inventory listings before and after each run, supplies independent random challenges through binary stdin, and checks the private ledger against each public export. It recomputes all three answers in memory, including the answer A would have returned without a reset. It also checks a separate live probe of A just before reset and a second cold-worker observation after both writes. These extra observations stay in the private ledger. The public v1 transcript still has nine queries.

Each run creates a private `review-*` directory. Preserve the whole directory on failure. Inspect actual inventory before another run. For offline cross-checks use `python3 scripts/review_proof.py "$RUN_DIR" "$BATCH"` and add `--reset` for the negative control. Recheck both exports with the Rust CLI as above. The offline command cannot repeat the challenge calculation once the harness exits. A successful check establishes consistency within this trusted experiment. The recording alone cannot authenticate its producer or establish what caused A to lose state.
