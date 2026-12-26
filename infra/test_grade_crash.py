"""Explicit SIGKILL drill for an exclusive, disposable Virtax grading lab."""
import argparse
import json
import os
from pathlib import Path
import re
import signal
import sys

if __package__:
    from . import test_attachment_live as live
else:
    import test_attachment_live as live


def interrupt(action, after):
    """Kill only this drill's child, at the specified publication boundary."""
    reader, writer = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(reader)
        publish = live.publish

        def cut(work, name, payload):
            if name != "verdict.json":
                return publish(work, name, payload)
            if after:
                live.require(publish(work, name, payload), "unexpected prior verdict")
            os.write(writer, work.name.encode("ascii"))
            os.kill(os.getpid(), signal.SIGKILL)

        live.publish = cut
        try:
            action()
        finally:
            os._exit(1)
    os.close(writer)
    try:
        _, status = os.waitpid(pid, 0)
        live.require(os.waitstatus_to_exitcode(status) == -signal.SIGKILL, "missed crash boundary")
        return os.read(reader, 128).decode("ascii")
    finally:
        os.close(reader)


def drill(root, binary, scanner, pin, grader):
    first = interrupt(lambda: live.run(root, binary, scanner, pin, grader, True), False)
    work = live._job(root, first)
    verdict = work / "verdict.json"
    live.require(not os.path.lexists(verdict), "premature publication")

    def retry():
        return live.resume(root, first, pin, grader)

    live.require(interrupt(retry, True) == first, "wrong grade job")
    before = verdict.stat()
    saved = verdict.read_bytes()
    for _ in range(2):
        receipt = retry()
        live.require(receipt.pop("created") is False and live._encode(receipt) == saved
                     and os.path.samestat(before, verdict.stat())
                     and verdict.stat().st_ctime_ns == before.st_ctime_ns, "replay changed verdict")
    result = receipt["result"]
    graded = result["graded"]
    return dict(schema="tomo.grade-recovery.v1", job=receipt["job"], receipt_sha256=live._digest(saved),
                cuts=["before_publication", "after_publication"], unchanged_replays=2,
                verdict_records=1, grade_ledger=graded["ledger"], trials=graded["report"]["trials"],
                decisions=graded["decisions"], tamper=result["tamper"]["policy"]["right"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--live-disposable", type=Path, required=True)
    parser.add_argument("--grader", type=Path, required=True)
    parser.add_argument("--scanner", type=Path, required=True)
    parser.add_argument("--scanner-sha256", required=True)
    args = parser.parse_args()
    if not all(os.environ.get(k) for k in ("VIRTAX_API", "VIRTAX_API_KEY")):
        parser.error("Dedicated host and credentials required")
    if not re.fullmatch("[a-f0-9]{64}", args.scanner_sha256):
        parser.error("Invalid scanner pin")
    os.umask(0o077)
    print(json.dumps(drill(args.root.resolve(strict=True), args.live_disposable.resolve(strict=True),
                           args.scanner.resolve(strict=True), args.scanner_sha256,
                           args.grader.resolve(strict=True))))
