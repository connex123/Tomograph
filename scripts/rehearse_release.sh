#!/usr/bin/env bash
# Run from a trusted checkout. Build the Rust grader separately before replay.
set -euo pipefail
cd "$(dirname "$0")/.."
test -x target/debug/tomo || { echo 'Run cargo build --locked -p tomo first.' >&2; exit 1; }

sha256sum --strict --check docs/release/SHA256SUMS
python3 --version
python3 -B scripts/package_portable.py --check
python3 -B scripts/package_timeline.py --check
python3 -I -S docs/runs/proof/portable/tomograph.zip
python3 -I -S scripts/verify_portable.py docs/runs/proof/portable/recording.json
python3 -B infra/public_pool.py docs/runs/proof/portable/recording.json
# Compare the verdicts and digests, replay from an empty directory and reject
# each viewer edit using both public CLIs without the original file digest.
python3 -B -m unittest discover -v -s scripts -p test_portable_review.py
python3 -B -m unittest discover -v -s scripts -p test_timeline_review.py
python3 -I -S scripts/compare_replays.py
python3 -B -m unittest discover -v -s scripts -p test_rehearsal_review.py
python3 -I -S -B scripts/e1_balanced_summary.py
