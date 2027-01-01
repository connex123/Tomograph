#!/usr/bin/env bash
# Build the trusted pooled-review artifacts without contacting Virtax.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $# != 1 ]]; then
    echo "Usage: bash scripts/build_pool.sh PRIVATE_IPV4" >&2
    exit 2
fi
ip=$1
python3 -I -S - "$ip" <<'PY'
import ipaddress
import sys

address = ipaddress.IPv4Address(sys.argv[1])
if not any(address in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
    sys.exit("Expected a private lab IPv4 address")
PY
if [[ -n ${CARGO_TARGET_DIR:-} || -n ${CARGO_BUILD_TARGET:-} ]]; then
    echo "Use the default Cargo target directories for the pooled review" >&2
    exit 2
fi
bash scripts/build_review_worker.sh --with-scanner
cargo +1.88.0 build --locked -p tomo
(
    cd adapters/virtax
    TOMO_LAB_IPV4="$ip" CARGO_PROFILE_DEV_DEBUG=0 cargo +1.100.0 build --locked \
        --features virtax-021,fault-drills,disk-pool --bin live
)
work=$(mktemp -d)
trap 'rmdir "$work"' EXIT
env -i PATH="$PATH" python3 infra/check_pool.py "$work" --endpoint "http://$ip:7400"
