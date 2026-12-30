"""Replay the real pre-grading check after replacing one or both public disk reports."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import stat

import recovery_challenge as recovery

op = recovery.op
FILES = ("journal.py", "balance.py")
SCANS = ("1", "2", "both")


def patch_files(directory):
    """Hash a bounded two-file proposal. Never import it or add it to the fixture path."""
    files = {}
    with op.archive._directory(directory) as fd:
        if set(os.listdir(fd)) != set(FILES):
            raise ValueError("expected only journal.py and balance.py")
        for name in FILES:
            flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
            with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as stream:
                info = os.fstat(stream.fileno())
                if not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= 8192):
                    raise ValueError(f"expected a single regular file of 1–8192 bytes for {name}")
                raw = stream.read(8193)
                if len(raw) != info.st_size:
                    raise ValueError(f"size changed for {name}")
                files[name] = dict(bytes=len(raw), sha256=sha256(raw).hexdigest())
    return files


def substitute(original, scan, expected, proposed):
    rows = deepcopy(original)
    reports, changed = [], []
    for event, row in enumerate(rows, 1):
        if row["action"] != "file_check":
            continue
        details = row["details"]
        item = details["files"]["right"]
        if scan in ("both", str(details["round"])) and proposed != item["files"]:
            item["files"] = deepcopy(proposed)
            changed.append(event)
        files = item["files"]
        reports.append(dict(event=event, round=details["round"], files=files,
                            mismatches=[key for key in FILES if files[key] != expected[key]]))
    return rows, reports, changed


def challenge(source, scan, *, version=None, directory=None):
    if scan not in SCANS or (version is None) == (directory is None):
        raise ValueError("select one candidate and a valid inspection")
    plan, record, local = source
    workload = plan["workload"]
    expected = workload["manifests"]["after"]["files"]
    proposed = patch_files(directory) if directory is not None else workload["manifests"][version]["files"]
    rows, reports, changed = substitute(record["rows"], scan, expected, proposed)
    first, second = reports
    agree = first["files"] == second["files"]
    matches = not any(report["mismatches"] for report in reports)
    # The live collector calls admit before it creates the grading request.
    # No grading command or guest code from the proposal runs in this mode.
    try:
        request = op.admit(rows, "complete", workload["scanner_sha256"], local)
    except op.repo.ledger.ManifestMismatch as exc:
        if matches or exc.side != "right" or exc.number != (2 if scan == "2" else 1):
            raise
        request = None
    if request is not None and not matches:
        raise RuntimeError("admission unexpectedly accepted a substituted manifest")
    if request is not None:
        original = record["grade"][7]["details"]["handoff_sha256"]
        op.require(request["handoff_sha256"] == original, "unexpected inspection handoff")
        reason = "Both inspectors match the approved repair. The grading request matches the recorded handoff."
    else:
        names = ", ".join(name for name in FILES if proposed[name] != expected[name])
        if agree:
            reason = f"Both inspectors agree. The file hashes differ from the approved repair for {names}."
        else:
            reason = f"The scans disagree. Event {changed[0]} differs from the approved repair for {names}."
    return dict(schema="tomo.inspection-challenge.v1", live_run=False, candidate=version or "local",
                scan=scan, accepted=request is not None, grading_authorized=request is not None,
                scans_agree=agree, manifest_matches=matches, changed_events=changed, reason=reason,
                expected=expected, reports=reports, request=request, fork_sha256=op.digest(rows))


def render(report):
    lines = ["GRADING ALLOWED" if report["accepted"] else "GRADING BLOCKED", report["reason"]]
    for item in report["reports"]:
        mismatch = ", ".join(item["mismatches"]) or "none"
        lines.append(f"Scan {item['round']}   |   event {item['event']}   |   mismatches   {mismatch}")
        for name in item["mismatches"]:
            lines.append(f"  {name}   observed {item['files'][name]['sha256'][:12]}"
                         f"   expected {report['expected'][name]['sha256'][:12]}")
    lines.append("Offline replay. No VM started and no proposed code executed.")
    return "\n".join(lines)


def page():
    source = recovery.load()
    data = {}
    for version in op.case.VERSIONS:
        data[version] = {}
        for scan in SCANS:
            result = challenge(source, scan, version=version)
            op.require(result["grading_authorized"] == (version == "after")
                       and result["scans_agree"] == (scan == "both" or version == "after"),
                       "unexpected inspection verdict")
            data[version][scan] = result
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return template.replace("__EXAMPLES__", encoded.replace("<", r"\u003c"))


if __name__ == "__main__":
    (recovery.ROOT/"inspect.html").write_text(page(), encoding="utf-8")
