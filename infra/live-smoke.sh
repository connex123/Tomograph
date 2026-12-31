#!/usr/bin/env bash
set -Eo pipefail
set -eu
umask 077
probe_dir=$(cd "$(dirname "$0")" && pwd)
pause_after_import=off
if [[ $# == 2 && $2 == --pause-after-import ]]; then
  pause_after_import=on
  set -- "$1"
fi
epoch=off
work_args=()
supervisor=epoch_supervisor.py
accounting=off
probe=sibling_probe.py
if [[ $# == 2 ]]; then
  case "$2" in
    --accounting) accounting=on ;;
    --work) accounting=on; probe=identity_probe.py; work_args=(--work) ;;
    --identity) accounting=on; probe=identity_probe.py ;;
    --epoch-crash) epoch=on ;;
    --supervisor-loss) epoch=on; supervisor=supervisor_loss.py ;;
    --orphan-writer) epoch=on; supervisor=orphan_writer.py ;;
    --cli-loss) epoch=on; supervisor=cli_loss.py ;;
    --reply-loss) epoch=on; supervisor=reply_loss.py ;;
    --delayed-loss) epoch=on; supervisor=delayed_loss.py ;;
    --race-loss) epoch=on; supervisor=race_loss.py ;;
    --witness-loss) epoch=on; supervisor=witness_loss.py ;;
    --pending-loss) epoch=on; supervisor=pending_loss.py ;;
  esac
  if [[ $epoch == on ]]; then
    accounting=on
    probe=identity_probe.py
    writer="$probe_dir/../target/debug/examples/epoch_worker"
    [[ -x "$writer" ]]
    export TOMO_IDENTITY_PROBE="$probe_dir/identity_probe.py"
  fi
  if [[ $accounting == on ]]; then set -- "$1"; fi
fi
if [ "$#" != 1 ] || [ "$1" != "--live-disposable" ]; then
  echo "Usage: live-smoke.sh --live-disposable [--accounting|--identity|--work|--epoch-crash|--supervisor-loss|--orphan-writer|--cli-loss|--reply-loss|--pending-loss|--witness-loss|--race-loss|--delayed-loss] (exclusive empty lab only)" >&2
  exit 2
fi
: "${VIRTAX_API:?set the dedicated lab endpoint}"
: "${VIRTAX_API_KEY:?supply the lab key privately}"
: "${LAB_ROOT:?set the shared private native driver directory}"
[[ -d "$LAB_ROOT" && -O "$LAB_ROOT" && $(stat -Lc %a "$LAB_ROOT") == 700 ]]
exec 9>>"$LAB_ROOT/native.lock"
flock -n 9 || { echo "Lab busy" >&2; exit 1; }
empty_lab() {
  for kind in machine disk network point; do
    timeout 30 vx "$kind" list --json | python3 -c '
import json,sys
if json.load(sys.stdin)[sys.argv[1]+"s"] != []:
    sys.exit("lab is not empty")' "$kind"
  done
}
empty_lab
run=tomo-$(date +%s)
mkdir "$run"
cd "$run"
echo "$run"
trap 'echo "Probe interrupted. Reconcile journal and resource receipts before retrying." >&2' ERR
record() { echo "$*" >>journal; sync journal; }
receipt_id() {
  python3 -c '
import json, re, sys
value = json.load(sys.stdin)["id"]
if not re.fullmatch(r"(mch|dsk|pnt)_[a-z0-9]+", value):
    sys.exit("invalid ID")
print(value)' <"$1"
}
worker='value=$(cat /proc/sys/kernel/random/uuid)
while true; do
  if [ -e /ask ]; then
    req=$(cat /ask)
    rm /ask
    if [ "$req" != read ]; then value=$req; fi
    echo "$value" >/reply.tmp
    mv /reply.tmp /reply
  fi
  sleep 0.1
done'
sample() {
  if [[ $accounting == on ]]; then
    timeout 120 python3 "$probe_dir/$probe" "${work_args[@]}" "$@" || accounting=failed
  fi
}
sample empty
if [[ $accounting == failed ]]; then
  echo "Accounting unavailable before guest creation." >&2
  exit 1
fi
record disk-intent "$run"
timeout 120 vx disk from-image docker.io/library/busybox@sha256:aa0fa572d0630601cc88d8f42cd617c4703cef2448bef4a1dbfdcd7c64c39e8a --name "$run" --label "probe=$run" --json >disk.json
d=$(receipt_id disk.json)
record disk "$d"
timeout 120 vx disk wait "$d" >wait.log
echo disk-ready
if [[ $pause_after_import == on ]]; then
  read -r -t 60 response
  [[ $response == isolated ]] || exit 1
fi
record machine-intent "$run" "$d"
timeout 120 vx machine create "$d" --name "$run" --label "probe=$run" --memory 512M --cpus 1 --json -- sh -ec "$worker" >machine.json
m=$(receipt_id machine.json)
record machine "$m"
timeout 90 vx machine wait "$m" running >running.log
echo machine-running
sample parent
timeout 120 vx machine get "$m" --json >observed.json
grep -q "$run" observed.json
printf 'tomo\000probe\377\n' >input
timeout 30 vx machine exec "$m" --no-terminal --input -- cat <input >output
cmp input output
echo binary-echo-ok
timeout 120 vx machine exec "$m" --no-terminal -- sh -c 'uname -m; ls /sys/class/net'
guest() { timeout 30 vx machine exec "$1" --no-terminal -- sh -ec "$2"; }
ask() { guest "$1" "echo $2 >/ask.tmp; mv /ask.tmp /ask; while [ ! -f /reply ]; do sleep 0.05; done; cat /reply; rm /reply"; }
ask "$m" read >expected
ask "$m" read >repeat
cmp expected repeat
guest "$m" 'echo original >/durable; sync'
test "$(wc -c <expected)" = 37
record capture "$m"
timeout 120 vx machine capture "$m" --name "$run-point" --json >point.json
p=$(receipt_id point.json)
record point "$p"
timeout 90 vx point wait "$p" >point.log
timeout 120 vx point get "$p" --json >snapshot.json
src=$(python3 -c 'import json; [d]=[x["disk"] for x in json.load(open("snapshot.json"))["disks"] if x["name"]=="boot"];print(d)')
echo point-ready
ask "$m" parent >/dev/null
guest "$m" 'echo parent >/durable'
for role in A B cold; do
  record copy "$src" "$role"
  timeout 120 vx disk copy "$src" --name "$run-$role" --json >"$role-disk.json"
  disk=$(receipt_id "$role-disk.json")
  record copied "$role" "$disk"
  timeout 90 vx disk wait "$disk" >"$role-disk.log"
  record create "$role" "$disk"
  if [ "$role" = cold ]; then
    timeout 120 vx machine create "$disk" --name "$run-$role" --memory 512M --cpus 1 --json -- sh -ec "$worker" >"$role.json"
  else
    timeout 120 vx machine create "$disk" --point "$p" --name "$run-$role" --json >"$role.json"
  fi
  child=$(receipt_id "$role.json")
  record created "$role" "$child"
  timeout 90 vx machine wait "$child" running >"$role.log"
  sample "$role"
  guest "$child" 'test "$(cat /durable)" = original'
  if [ "$role" = cold ]; then
    ask "$child" read >cold-witness
    test "$(wc -c <cold-witness)" = 37
    test "$(cat cold-witness)" != "$(cat expected)"
    echo disk-only-control-ok
  else
    ask "$child" read >"$role-witness"
    cmp expected "$role-witness"
    ask "$child" "$role" >/dev/null
    guest "$child" "echo $role >/durable"
    echo "$role-resume-ok"
  fi
done
for role in A B; do
  child=$(receipt_id "$role.json")
  test "$(ask "$child" read; guest "$child" 'cat /durable')" = "$(printf '%s\n%s' "$role" "$role")"
done
test "$(ask "$m" read; guest "$m" 'cat /durable')" = "$(printf 'parent\nparent')"
echo independent-writes-ok
b_file=B.json
if [[ $accounting == on && $probe == identity_probe.py ]]; then
  a=$(receipt_id A.json)
  b=$(receipt_id B.json)
  guest "$b" sync
  sample before "$a" "$b"
  if [[ $accounting == on ]]; then
    record pause "$b"
    timeout 120 vx machine pause "$b" >/dev/null
    timeout 90 vx machine wait "$b" paused >/dev/null
    sample paused "$a" "$b"
    record resume "$b"
    timeout 120 vx machine resume "$b" >/dev/null
    timeout 90 vx machine wait "$b" running >/dev/null
    sample resumed "$a" "$b"
  fi
  if [[ $accounting == on && $epoch == on ]]; then
    record supervise "$b"
    if [[ $supervisor == witness_loss.py || $supervisor == race_loss.py || $supervisor == delayed_loss.py ]]; then
      source "$probe_dir/witness-lock.sh"
      run_witness_drill "$probe_dir/$supervisor" "$writer"
    else
      python3 "$probe_dir/$supervisor" "$writer"
    fi
    record recovered "$b"
  elif [[ $accounting == on ]]; then
    record hibernate "$b"
    timeout 120 vx machine hibernate "$b" >/dev/null
    timeout 90 vx machine wait "$b" hibernated >/dev/null
    sample hibernated "$a" "$b"
    record wake "$b"
    timeout 120 vx machine wake "$b" >/dev/null
    timeout 90 vx machine wait "$b" running >/dev/null
    sample awake "$a" "$b"
  fi
  if [[ $accounting == on ]]; then
    record stop "$b"
    timeout 120 vx machine stop "$b" --wait >/dev/null
    sample stopped "$a" "$b"
    record start "$b"
    timeout 120 vx machine start "$b" >/dev/null
    timeout 90 vx machine wait "$b" running >/dev/null
    sample restarted "$a" "$b"
  fi
  if [[ $accounting == on ]]; then
    disk=$(receipt_id B-disk.json)
    record replace "$b" "$disk"
    timeout 120 vx machine stop "$b" --wait >/dev/null
    timeout 120 vx machine remove "$b"
    sample absent "$a" "$b"
    b_file=replacement.json
    record create replacement "$disk"
    timeout 120 vx machine create "$disk" --name "$run-replacement" --memory 512M --cpus 1 --json -- sh -ec "$worker" >"$b_file"
    replacement=$(receipt_id "$b_file")
    record created replacement "$replacement"
    test "$replacement" != "$b"
    timeout 90 vx machine wait "$replacement" running >/dev/null
    sample replacement "$a" "$replacement"
  fi
elif [[ $accounting == on ]]; then
  sample phases "$(receipt_id A.json)" "$(receipt_id B.json)"
fi
for role in cold B A; do
  file=$role.json
  if [[ $role == B ]]; then file=$b_file; fi
  child=$(receipt_id "$file")
  disk=$(receipt_id "$role-disk.json")
  record teardown "$child" "$disk"
  timeout 120 vx machine stop "$child" --wait >/dev/null
  timeout 120 vx machine remove "$child"
  timeout 120 vx disk remove "$disk"
  sample "removed-$role"
done
record remove-point "$p"
timeout 120 vx point remove "$p"
timeout 120 vx point list --json
record stop "$m"
timeout 120 vx machine stop "$m" --wait >/dev/null
record remove-machine "$m"
timeout 120 vx machine remove "$m"
record remove-disk "$d"
timeout 120 vx disk remove "$d"
timeout 120 vx machine list --json
timeout 120 vx disk list --json
empty_lab
record complete
trap - ERR
sample final
if [[ $accounting == failed ]]; then
  echo "Incomplete accounting observations. Lab cleanup completed." >&2
  exit 1
fi
if [[ $epoch == on ]]; then
  python3 "$probe_dir/epoch_export.py" "$supervisor"
fi
if [[ ${#work_args[@]} == 1 ]]; then
  python3 "$probe_dir/../scripts/work_review.py" work.json
fi
