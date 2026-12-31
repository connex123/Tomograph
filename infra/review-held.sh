#!/usr/bin/env bash
# Explicitly opt in on one empty, disposable Virtax host. Use its shared lab lock.
set +x
set -euo pipefail
umask 077
ulimit -c 0
if [[ $# != 1 || $1 != --live-disposable ]]; then
    echo "Usage: LAB_ROOT=... bash infra/review-held.sh --live-disposable" >&2
    exit 2
fi
cd "$(dirname "$0")/.."
: "${VIRTAX_API:?}" "${VIRTAX_API_KEY:?}"
LAB=$(realpath -e "${LAB_ROOT:?}")
[[ $(stat -c '%u:%a' "$LAB") == "$EUID:700" && -d "$LAB" ]]
LIVE="$PWD/adapters/virtax/target/debug/live"
TOMO="$PWD/target/debug/tomo"
WORKER="$PWD/target/x86_64-unknown-linux-musl/release/tomo-worker"
SCANNER="$PWD/target/x86_64-unknown-linux-musl/release/tomo-scan"
worker_pin=b74698cdea521ed7ef3495af0fdd779988a97d51897aa05f7025c8989e2162de
scanner_pin=ed659b15fdbb2d0cf04c1cc01844453db31ef5a8b23f36a6c73939233732a25a
printf '%s  %s\n' "$worker_pin" "$WORKER" "$scanner_pin" "$SCANNER" | sha256sum --check --status
check_empty() {
    PYTHONPATH=scripts python3 - <<'PY'
from infra.test_live_crash import cli_env, inventory
if any(inventory(cli_env()).values()):
    raise SystemExit("Lab contains resources. Check inventory before proceeding.")
PY
}
check_empty
work=$(mktemp -d "$LAB/held-review-XXXXXXXX")
echo "Private review directory $work" >&2
python3 -c 'import secrets,sys; sys.stdout.buffer.write(secrets.token_bytes(64))' > "$work/questions.bin"
review=(python3 infra/test_branch_grade.py --review-stdin --grader "$TOMO"
    --worker-sha256 "$worker_pin" --scanner-sha256 "$scanner_pin")
capture=("${review[@]}" --root "$LAB" --held-checkpoint --live-disposable "$LIVE"
    --worker "$WORKER" --scanner "$SCANNER")
"${capture[@]}" --disconnect-checkpoint < "$work/questions.bin" > "$work/pending.json"
job=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["job"])' < "$work/pending.json")
resume=("${capture[@]}" --resume-capture "$job")
"${resume[@]}" --check-only < "$work/questions.bin" > "$work/check-positive.json"
"${resume[@]}" --disconnect-checkpoint < "$work/questions.bin" > "$work/second.json"
"${resume[@]}" --check-only < "$work/questions.bin" > "$work/check-negative.json"
"${resume[@]}" < "$work/questions.bin" > "$work/result.json"
check_empty
# Reconstruct from closed journals without a provider endpoint or credentials.
unset VIRTAX_API VIRTAX_API_KEY
"${review[@]}" --root "$LAB" --recover "$job" < "$work/questions.bin" > "$work/rebuilt.json"
cmp "$work/result.json" "$work/rebuilt.json"
"${review[@]}" --replay "$work/rebuilt.json" --held-summary < "$work/questions.bin"
