#!/usr/bin/env bash
# Make the worker independent of the local Cargo registry path and system linker.
set -euo pipefail
cd "$(dirname "$0")/.."
if (( $# > 1 )) || [[ $# == 1 && $1 != --with-scanner ]]; then
    echo "Usage: bash scripts/build_review_worker.sh [--with-scanner]" >&2
    exit 2
fi
registry=$(realpath -m "${CARGO_HOME:-$HOME/.cargo}/registry")
export CARGO_ENCODED_RUSTFLAGS="--remap-path-prefix=$registry=/cargo/registry"$'\x1f''-Clinker=rust-lld'
cargo +1.88.0 build --locked --release --target x86_64-unknown-linux-musl -p tomo-worker
pin=$(PYTHONPATH=scripts python3 -c 'from run_review import REVIEW_WORKER; print(REVIEW_WORKER)')
printf '%s  %s\n' "$pin" target/x86_64-unknown-linux-musl/release/tomo-worker | sha256sum --check
echo "$pin"
if [[ ${1:-} == --with-scanner ]]; then
    cargo +1.88.0 build --locked --release --target x86_64-unknown-linux-musl -p tomo-inspector --bin tomo-scan
    scanner=ed659b15fdbb2d0cf04c1cc01844453db31ef5a8b23f36a6c73939233732a25a
    printf '%s  %s\n' "$scanner" target/x86_64-unknown-linux-musl/release/tomo-scan | sha256sum --check
    echo "$scanner"
fi
