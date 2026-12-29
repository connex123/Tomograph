"""Local two-file SQLite regression. Only the checked-in, pinned bytes may run."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

if __package__:
    from .review_proof import read_file
else:
    from review_proof import read_file


ROOT = Path(__file__).resolve().parents[1]/"fixtures/multifile-case"
PINS = {
    "cases.json": "bca50748687b0fece414d52a57f3aef09e1e07deb183aa33556dae5a89f9cefd",
    "before/journal.py.txt": "a4b78d34053e8e96f99b0e2d2ea06d20e4983422b13423f42ac1795758332243",
    "before/balance.py.txt": "f803cbc46c6d7c667542184515b226afbcb5d2644fac6c6752ae654220a50b8d",
    "after/journal.py.txt": "3973945affe796a977ca3aeee755e8639c12847081c013ec03b6cf7ad3d2aec6",
    "after/balance.py.txt": "407d70b64e33187092883b821ad0fff4275987e7500b9ff125c2135e51971896",
}
VERSIONS = {
    "before": ("before", "before"),
    "writer_only": ("after", "before"),
    "reader_only": ("before", "after"),
    "after": ("after", "after"),
}
WRITE_FAILURES = {
    "same_request_different_ledgers": {"inserted": [1, 0], "balance": 0},
    "retry_after_ledger_switch": {"inserted": [1, 0, 0], "balance": 0},
}
READ_FAILURES = {
    "shared_account_name": {"inserted": [1, 1], "balance": 400},
    "absent_ledger": {"inserted": [1], "balance": 700},
}
EXPECTED = dict(before={**WRITE_FAILURES, **READ_FAILURES}, writer_only=READ_FAILURES,
                reader_only=WRITE_FAILURES, after={})


def _load():
    # Check the complete set before compiling any module. Never import from the fixture tree.
    data = {}
    for name, pin in PINS.items():
        raw = read_file(ROOT/name, 8192)
        if sha256(raw).hexdigest() != pin:
            raise ValueError(f"fixture digest mismatch for {name}")
        data[name] = raw
    cases = json.loads(data.pop("cases.json"))
    modules = {}
    for name, content in data.items():
        scope = {"__name__": name, "__builtins__": {}}
        exec(compile(content, name, "exec"), scope)
        modules[name] = scope
    return cases, modules


def _observe(writer, reader, case):
    with closing(sqlite3.connect(":memory:")) as db:
        writer["initialize"](db)
        with db:
            inserted = [writer["append"](db, *row) for row in case["postings"]]
        db.execute("PRAGMA query_only = ON")
        amount = reader["balance"](db, *case["read"])
        if type(amount) is not int or any(type(n) is not int for n in inserted):
            raise ValueError("non-integer ledger result")
        return dict(inserted=inserted, balance=amount)


def manifest(version):
    """Bind both paths and the protected cases to one named fixture revision."""
    if sha256(read_file(ROOT/"cases.json", 8192)).hexdigest() != PINS["cases.json"]:
        raise ValueError("protected case digest mismatch")
    writer, reader = VERSIONS[version]
    files = {}
    for directory, name in ((writer, "journal.py"), (reader, "balance.py")):
        path = f"{directory}/{name}.txt"
        raw = read_file(ROOT/path, 8192)
        if sha256(raw).hexdigest() != PINS[path]:
            raise ValueError(f"fixture digest mismatch for {path}")
        files[name] = dict(sha256=PINS[path], bytes=len(raw))
    return dict(schema="tomo.multifile.manifest.v1", version=version,
                cases_sha256=PINS["cases.json"], files=files)


def validate_pair(version, reports):
    """Check content agreement only. Live inspector identity and lineage are separate requirements."""
    expected = manifest(version)
    if type(reports) is not list or len(reports) != 2:
        raise ValueError("two complete disk reports required")
    for report in reports:
        if (type(report) is not dict or set(report) != {"scope", "files", "bytes_read", "needs_recovery"}
                or report["scope"] != "repo-pair-v1" or report["needs_recovery"] is not False
                or type(report["bytes_read"]) is not int or not 1024 <= report["bytes_read"] <= 16 << 20
                or report["files"] != expected["files"]
                or any(type(item["bytes"]) is not int for item in report["files"].values())):
            raise ValueError("disk report disagrees with pinned source pair")
    return expected


def run():
    cases, modules = _load()
    report = dict(schema="tomo.multifile-case.v1", cases=len(cases), live_run=False,
                  cases_sha256=PINS["cases.json"])
    for version, (write, read) in VERSIONS.items():
        writer, reader = f"{write}/journal.py.txt", f"{read}/balance.py.txt"
        failed = {}
        for name, case in cases.items():
            actual = _observe(modules[writer], modules[reader], case)
            if actual != {"inserted": case["inserted"], "balance": case["balance"]}:
                failed[name] = actual
        if failed != EXPECTED[version]:
            raise ValueError(f"unexpected regression results for {version}")
        source_pair = manifest(version)
        encoded = json.dumps(source_pair, sort_keys=True, separators=(",", ":")).encode()
        report[version] = dict(manifest_sha256=sha256(encoded).hexdigest(), passed=len(cases)-len(failed), failed=failed,
                               sha256={"journal.py": PINS[writer], "balance.py": PINS[reader]})
    return report


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
