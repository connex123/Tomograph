# Source in the calling shell so fd 9 is closed and restored there.
run_witness_drill() {
    local supervisor=$1 writer=$2 driver
    # Only the first witness retains the initial open file description.
    python3 "$supervisor" "$writer" &
    driver=$!
    exec 9>&-
    wait "$driver"
    exec 9<"$LAB_ROOT/native.lock"
    flock -n 9
    python3 "$supervisor" "$writer" --check
}
