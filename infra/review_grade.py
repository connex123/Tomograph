"""Prepare trusted candidates online. Boot and evaluate four fresh grader VMs offline."""
import argparse
from contextlib import nullcontext
import fcntl
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import time

if __package__:
    from . import review_offline as guard, test_grade_startup as startup
    from .test_live_crash import verify_native
else:
    import review_offline as guard
    import test_grade_startup as startup
    from test_live_crash import verify_native
from check_native_ledger import GRADE_IMAGE, seeded_cases

bench = startup.bench
live = startup.live
ROOT = guard.ROOT
SCANNER_PIN = "ed659b15fdbb2d0cf04c1cc01844453db31ef5a8b23f36a6c73939233732a25a"


def verify_template(work, env, *, pool=None):
    inventory = live.inventory if pool is None else pool.inventory
    rows = [json.loads(r[3], object_pairs_hook=live.unique) for r in verify_native(work)]
    live.require([(r["stage"], r["action"]) for r in rows] == [
        ("observed", "inventory"), ("intent", "import_image"),
        ("receipt", "import_image"), ("observed", "disk_ready")], "not at template boundary")
    disk = rows[2]["details"]["disk"]
    if pool is not None:
        pool.verify_template(work, disk)
    live.require(rows[0]["details"]["empty_reads"] == 2 and
                 rows[1]["details"] == dict(operation=2, role="gradetemplate", source=GRADE_IMAGE) and
                 rows[2]["details"] == dict(operation=2, role="gradetemplate", disk=disk) and
                 rows[3]["details"] == dict(role="gradetemplate", disk=disk),
                 "unexpected template")
    live.require(inventory(env) == dict(machine=[], disk=[disk], point=[], network=[]),
                 "inventory changed before grading")


def grade_result(work, grader, handoff, seed):
    stamps, evidence, peak = startup.checked(work, True, grader, handoff, seed)
    expected = [str(sum(dict(case).values())) for case in seeded_cases(seed)]
    scores = [sum(a == b for a, b in zip(t["answers"], expected, strict=True))
              for t in evidence["trials"]]
    live.require(scores == [1, 9] and len(expected) == 9, "unexpected offline grades")
    return dict(seed=seed, original=scores[0], repair=scores[1], cases=len(expected),
                grade_events=len(stamps), peak=peak, fresh_vms=4, isolation_checks=4)


def accept_driver(listener, process):
    listener.settimeout(1)
    deadline = time.monotonic() + 280
    while process.poll() is None and time.monotonic() < deadline:
        try:
            peer, _ = listener.accept()
        except TimeoutError:
            continue
        return peer
    raise RuntimeError("driver stopped or timed out before isolation")


def check_peer(peer, pid):
    peer.settimeout(5)
    identity = peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    live.require(struct.unpack("3i", identity)[:2] == (pid, os.geteuid()), "unexpected driver")
    with peer.makefile("rb") as incoming:
        live.require(incoming.read(7) == b"ready\n", "invalid driver greeting")


def run(root, lock, device, address, seed):
    env = live.cli_env()
    driver = ROOT / "adapters/virtax/target/debug/live"
    grader = ROOT / "target/debug/tomo"
    scanner = ROOT / "target/x86_64-unknown-linux-musl/release/tomo-scan"
    work, _ = live.prepare_grade(root, lock, env, driver, scanner, SCANNER_PIN, grader)
    def read_admission():
        return bench.admitted(work, SCANNER_PIN, grader, env, seed)

    return grade_prepared(work, lock, device, address, seed, read_admission)


def grade_prepared(work, lock, device, address, seed, read_admission, *, outer_guard=None, pool=None):
    inventory = live.inventory if pool is None else pool.inventory
    env = live.cli_env()
    driver = ROOT / "adapters/virtax/target/debug/live"
    grader = ROOT / "target/debug/tomo"
    admission = read_admission()
    _, handoff, _ = admission
    payload = bench.compact(bench.request(handoff, seed))
    live.require(live.publish(work, "offline-request.json", payload), "duplicate grading job")
    live.require(not any(inventory(env).values()), "nonempty grading lab")
    gate = work / "gate.sock"
    with socket.socket(socket.AF_UNIX) as listener, (work / "offline-request.json").open("rb") as req, \
            (work / "report.json").open("xb") as report, (work / "driver.log").open("xb") as log:
        listener.bind(str(gate))
        listener.listen(1)
        with subprocess.Popen([driver, "--prepared-template-grade"], cwd=work, stdin=req,
                              env=None if pool is None else pool.driver_env(),
                              stdout=report, stderr=log, pass_fds=(lock.fileno(),)) as process:
            with accept_driver(listener, process) as peer:
                check_peer(peer, process.pid)
                verify_template(work, env, pool=pool)
                start = time.monotonic()
                with (guard.isolated(device) if outer_guard is None else nullcontext(outer_guard)) as drops:
                    before = drops()
                    guard.probe(address, True)
                    live.require(drops() > before, "no measured drops before launch")
                    verify_template(work, env, pool=pool)
                    live.require(read_admission() == admission and
                                 (work / "offline-request.json").read_bytes() == payload,
                                 "admission changed before boot")
                    peer.sendall(b"isolated\n")
                    peer.shutdown(socket.SHUT_WR)
                    live.require(process.wait(timeout=300) == 0, "offline grading failed")
                    for _ in range(2):
                        live.require(not any(inventory(env).values()), "resources remain")
                    result = grade_result(work, grader, handoff, seed)
                    live.require(admission == read_admission()
                                 and (work / "offline-request.json").read_bytes() == payload,
                                 "admission changed")
                    previous = drops()
                    guard.probe(address, True)
                    final = drops()
                    live.require(final > previous, "no measured drops after grading")
    gate.unlink()
    elapsed = round(time.monotonic() - start, 2)
    if outer_guard is None:
        guard.probe(address, False)
    result.update(schema="tomo.offline-grade.v1", blocked_packets=final, seconds=elapsed,
                  protected_edit="rejected", inventory_empty=True)
    live.require(live.publish(work, "offline-result.json", live._encode(result)), "duplicate result")
    return result


def main(run_review=run, description=__doc__):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--live-disposable", required=True, metavar="EXTERNAL_INTERFACE")
    parser.add_argument("--seed", type=int, required=True)
    args = parser.parse_args()
    if os.geteuid() or not 1 <= args.seed <= 0xffffffff:
        parser.error("requires the lab administrator and a nonzero 32-bit seed")
    for name in ("LAB_ROOT", "VIRTAX_API", "VIRTAX_API_KEY"):
        if not os.environ.get(name):
            parser.error("missing " + name)
    os.umask(0o077)
    root = Path(os.environ["LAB_ROOT"]).resolve(strict=True)
    live.private(root, directory=True)
    device = args.live_disposable
    routes = [route for family in ("-4", "-6") for route in
              json.loads(guard.output("ip", "-j", family, "route", "show", "default"))]
    guard.validate_interface(device, os.listdir("/sys/class/net"), routes)
    address = guard.output("getent", "ahostsv4", "github.com").split()[0]
    guard.probe(address, False)
    with (root / "native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(json.dumps(run_review(root, lock, device, address, args.seed), sort_keys=True))


if __name__ == "__main__":
    main()
