# Rust worker continuity proof

This standalone experiment runs trusted code on a private disposable Virtax lab. The operator console still runs the older BusyBox control. Keep the two results separate. A new proof uses the pinned BusyBox image as a bootstrap, then transfers a reviewed static Rust executable into the parent by binary stdin and verifies its SHA-256 inside the guest. No registry push is needed.

## Build

Use the [native lab setup](README.md) on the dedicated x86-64 Linux host with the Rust toolchains pinned in the repository. The adapter embeds the control host's private IPv4 address at build time. The commands below target the original 0.1.20 runtime. For rules 10 add `--features virtax-021` to the adapter build only. From the checkout root, build in the default Cargo target directories.

```sh
rustup target add x86_64-unknown-linux-musl
cargo build --locked --release -p tomo-worker --target x86_64-unknown-linux-musl
cargo build --locked -p tomo
(cd adapters/virtax && TOMO_LAB_IPV4="$PRIVATE_IP" cargo build --locked --bin live)
sha256sum target/x86_64-unknown-linux-musl/release/tomo-worker
```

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

Independently list machines, disks, Points and networks after each run before reusing the lab. Preserve the private lab.jsonl on any interruption. It contains raw IDs and additional proof events outside the older console viewer's schema. An ambiguous outcome requires manual inventory reconciliation. Never retry solely because the driver timed out.

## What the verifier sees

The parent receives a 32-byte challenge only on stdin before capture. The long-running Rust worker holds it in memory and writes the sequence and a random marker to its boot disk. Restores A and B must answer the same fresh question as the parent. A cold disk copy must boot, read the original sequence and marker, and return empty with no digest. After incrementing A and changing its marker, query B before changing its marker. Restore D last and use a second question to check every live branch. A separate negative trial checks A's incremented response before issuing reset. Only its final memory state may be missing. A's durable marker must remain.

The driver computes expected responses independently from the worker and uses the shared Rust transcript verifier before export. The transcript uses run-scoped hashed identities and one-based positions in the driver's synced receipt log. Successful inventory entries represent two empty SDK reads at each endpoint. Offline checks compare the recorded answers, ordering, isolation, lineage and inventories. They cannot recompute the private challenge, authenticate a recording, prove that reset caused an empty response or establish safety against a hostile guest. Keep transcripts private until reviewed for publication.
