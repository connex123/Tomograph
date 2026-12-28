"""Only the parent receives the repository files. Restores check inherited bytes."""
import hashlib
import json
import os
from pathlib import Path
import resource
import sys

root = Path("/tomo-repository")
action, expected = sys.argv[1:]
os.umask(0o022)
if action in ("prepare", "repoleft", "reporight"):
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
staged = {name: (root/name).read_bytes().decode() for name in names}
encoded = json.dumps(staged, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
if hashlib.sha256(encoded).hexdigest() != expected:
    raise ValueError("staged source mismatch")
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
os.setgroups([])
os.setgid(65534)
os.setuid(65534)
os.chdir(root)
os.execve(sys.executable, [sys.executable, "-I", "-S", "-B", "scripts/repo_guest.py", action], {})
