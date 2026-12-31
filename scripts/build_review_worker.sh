#!/usr/bin/env bash
# Make the worker independent of the local Cargo registry path and system linker.
set -euo pipefail
cd "$(dirname "$0")/.."
registry=$(realpath -m "${CARGO_HOME:-$HOME/.cargo}/registry")
export CARGO_ENCODED_RUSTFLAGS="--remap-path-prefix=$registry=/cargo/registry"$'\x1f''-Clinker=rust-lld'
cargo +1.88.0 build --locked --release --target x86_64-unknown-linux-musl -p tomo-worker
pin=$(PYTHONPATH=scripts python3 -c 'from run_review import REVIEW_WORKER; print(REVIEW_WORKER)')
printf '%s  %s\n' "$pin" target/x86_64-unknown-linux-musl/release/tomo-worker | sha256sum --check
echo "$pin"
