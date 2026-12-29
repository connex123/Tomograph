"""Only parents and clean graders receive files. Restores check inherited bytes."""
import hashlib
import json
import os
from pathlib import Path
import resource
import sys

root = Path("/tomo-repository")
action, expected = sys.argv[1:]
os.umask(0o022)
ledger_grades = ("grade_before", "grade_writer_only", "grade_reader_only", "grade_after")
if action in ("prepare", "repoleft", "reporight", "repomask", *ledger_grades):
    raw = sys.stdin.buffer.read(131073)
    if len(raw) > 131072 or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("wrong repository payload")
    files = json.loads(raw)
    root.mkdir()
    for name, text in files.items():
        if Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError("invalid staged name")
        path = root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            output.write(text.encode())
    (root/"manifest").write_text(json.dumps(sorted(files)))
    (root/"work").mkdir(mode=0o700)
    os.chown(root/"work", 65534, 65534)
    os.sync()

names = json.loads((root/"manifest").read_text())


def verified():
    staged = {name: (root/name).read_bytes().decode() for name in names}
    encoded = json.dumps(staged, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest() == expected


if not verified():
    raise ValueError("staged source mismatch")
guest = "scripts/ledger_guest.py" if "scripts/ledger_guest.py" in names else "scripts/repo_guest.py"
if guest not in names:
    raise ValueError("missing guest entry point")
if action == "test_edit":
    # Inject one known fault on disposable D before any staged Python is imported.
    path = root/"scripts/repo_case.py"
    old = b'"partial_index": ({"wal": 0, "shm": 7}, "rejected")'
    original = path.read_bytes()
    if original.count(old) != 1:
        raise ValueError("missing protected assertion")
    path.write_bytes(original.replace(old, old.replace(b"rejected", b"accepted")))
    if verified():
        raise ValueError("test edit escaped detection")
    source = (root/"work/candidate.py").read_bytes()
    result = dict(action=action, passed=None, failed=None,
                  source_sha256=hashlib.sha256(source).hexdigest(),
                  test_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    raise SystemExit(0)

resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
os.setgroups([])
os.setgid(65534)
os.setuid(65534)
os.chdir(root)
os.execve(sys.executable, [sys.executable, "-I", "-S", "-B", guest, action], {})
