"""Read closed grading evidence without rerunning the guest or changing the journal."""
import hashlib
import json
import os
from pathlib import Path
import stat


def _read_report(path):
    """Only an absent directory entry or a genuinely empty private file is recoverable."""
    try:
        expected = path.lstat()
    except FileNotFoundError:
        return b""
    if not stat.S_ISREG(expected.st_mode):
        raise ValueError("invalid grade report file")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        if (not os.path.samestat(before, expected) or before.st_nlink != 1
                or before.st_uid != os.geteuid() or before.st_mode & 0o077
                or before.st_size > 4096):
            raise ValueError("invalid grade report metadata")
        raw = stream.read(4097)
        after = os.fstat(fd)
        if (len(raw) != before.st_size or after.st_size != before.st_size
                or after.st_ctime_ns != before.st_ctime_ns or not os.path.samestat(after, path.lstat())):
            raise ValueError("grade report changed during read")
        return raw


def closed_grade(work: Path, handoff: dict, grader: Path, *, repair=False) -> dict:
    """Check a closed run against a handoff reverified by the caller.

    Repair reconstructs missing stdout in memory only. Both receipts, both
    trials, ordered cleanup and the final inventory must already be durable.
    """
    if __package__:
        from .test_attachment_live import _encode, require, score, unique, verify_records
    else:
        from test_attachment_live import _encode, require, score, unique, verify_records

    counts, rows = verify_records(work)
    # Cleanup of an interrupted VM is valid evidence even without its
    # answer, but only the full 28-event schedule can authorize scoring.
    generations = counts["generations"]
    # Refused recoveries can acquire a generation without writing events.
    require((generations == 1 or (repair is True and generations >= 2))
            and counts == dict(events=28, operations=10, generations=generations,
                               machines=2, disks=2, points=0),
            "unexpected grading lifecycle")
    trials = [row["details"] for row in rows if row["action"] == "grade_trial"]
    require(all("seed" not in t for t in trials), "fixed grading profile required")
    require(type(handoff) is dict and handoff.get("schema") == "tomo.handoff.v1"
            and handoff.get("scope") == "task-v1", "invalid grade handoff")
    digest = hashlib.sha256(_encode(handoff)).hexdigest()
    require(len(trials) == 2 and all(t["handoff_sha256"] == digest for t in trials),
            "unbound grading ledger")
    expected = dict(schema="tomo.grade.v1", trials=trials, inventory_empty=True)
    raw = _read_report(work / "report.json")
    if raw:
        report = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        require(_encode(report) == _encode(expected), "grade report disagrees with journal")
    else:
        require(repair is True, "missing grade report")
    return dict(report=expected, ledger=counts, decisions=score(handoff, trials, grader))
