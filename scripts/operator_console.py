"""Single-operator live console. Only run on the dedicated lab host."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import subprocess
import threading
from contextlib import closing

if __package__:
    from .check_native_ledger import verify
    from .control_room import compatible, snapshot, unique
    from .operator_http import server
    from .operator_result import sanitize
else:
    from check_native_ledger import verify
    from control_room import compatible, snapshot, unique
    from operator_http import server
    from operator_result import sanitize


POLICIES = {"buggy": ("none", "all"), "correct": ("event_id", "first"),
            "value": ("value", "first")}
MODES = (*POLICIES, "continuity")


def checked_result(raw, mode, batch, progress):
    """Recheck the same receipt and driver binding on completion and replay."""
    result = sanitize(json.loads(raw, object_pairs_hook=unique), mode, batch)
    if (progress["status"] != "Final inventory empty"
            or result["build"] != progress["build"]
            or not compatible(result["build"], progress["rules"])
            or result.get("execution_mode", "continuity") != progress["schedule"]):
        raise ValueError("Driver report disagrees with journal")
    return result


def private_file(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
        os.close(fd)
        raise ValueError("Expected an operator-owned regular file")
    return os.fdopen(fd, "r+b")


class Manager:
    def __init__(self, root, binary):
        self.root = Path(root).resolve(strict=True)
        self.binary = Path(binary).resolve(strict=True)
        info = self.root.stat()
        if not self.root.is_dir() or info.st_mode & 0o077 or info.st_uid != os.geteuid():
            raise ValueError("Use an operator-owned directory with permissions 0700")
        if not self.binary.is_file() or not os.access(self.binary, os.X_OK):
            raise ValueError("Driver is not executable")
        self.database = self.root / "operator.sqlite"
        with private_file(self.database):
            pass
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                seq INTEGER PRIMARY KEY, request TEXT UNIQUE NOT NULL, mode TEXT NOT NULL,
                batch INTEGER NOT NULL, state TEXT NOT NULL, result TEXT) STRICT""")
            if "ledger" not in {row[1] for row in db.execute("PRAGMA table_info(jobs)")}:
                db.execute("ALTER TABLE jobs ADD COLUMN ledger INTEGER NOT NULL DEFAULT 0")
            db.commit()
        self.guard = threading.RLock()
        self.active = None

    def connect(self):
        db = sqlite3.connect(self.database, isolation_level=None)
        db.execute("PRAGMA synchronous=FULL")
        return db

    def start(self, mode, batch, request_id):
        if (mode not in MODES or type(batch) is not int or not 2 <= batch <= 10000
                or not isinstance(request_id, str) or not re.fullmatch("[a-f0-9]{32}", request_id)):
            return False
        with self.guard:
            if self.active is not None:
                return False
            lock = private_file(self.root / "native.lock")
            try:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return False
                if self.status()["state"] == "blocked":
                    return False
                # Keep the reservation even if the worker exits before its first receipt.
                with closing(self.connect()) as db:
                    if db.execute("SELECT 1 FROM jobs WHERE state!='complete' LIMIT 1").fetchone():
                        return False
                    if not db.execute("INSERT OR IGNORE INTO jobs(request,mode,batch,state,ledger) "
                                      "VALUES (?,?,?,'running',1)", (request_id, mode, batch)).rowcount:
                        return False
                self.active = request_id
                worker = threading.Thread(target=self._worker, args=(lock, request_id, mode, batch),
                                          daemon=False)
                worker.start()
                lock = None
                return True
            finally:
                if lock is not None:
                    lock.close()
                    self.active = None

    def _worker(self, lock, request_id, mode, batch):
        result = None
        try:
            work = self.root / ("job-" + request_id)
            work.mkdir(mode=0o700)
            command = [self.binary, "--live-disposable", str(batch)]
            if mode != "continuity":
                key, handling = POLICIES[mode]
                policy = work / "policy.json"
                policy.write_text(json.dumps(dict(aggregation="sum", dedup_key=key, handling=handling)))
                command = [self.binary, "--live-submit", str(batch), policy]
            env = {k: os.environ[k] for k in ("VIRTAX_API", "VIRTAX_API_KEY", "TOMO_MAX_PARALLEL")
                   if k in os.environ}
            env["PATH"] = "/usr/bin:/bin"
            # The child retains the lock if the console dies mid-run.
            with (work / "result.json").open("xb") as out, (work / "driver.log").open("xb") as err:
                subprocess.run(command, cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=out,
                               stderr=err, check=True, timeout=780, pass_fds=(lock.fileno(),))
            verify(work)
            progress = snapshot(work / "lab.jsonl", submission=mode != "continuity")
            with (work / "result.json").open("rb") as f:
                raw = f.read(65537)
            if len(raw) > 65536:
                raise ValueError("Oversized result")
            result = checked_result(raw, mode, batch, progress)
        except Exception:
            # Never expose subprocess errors, paths or private receipts to HTTP.
            result = None
        finally:
            with self.guard:
                try:
                    with closing(self.connect()) as db:
                        db.execute("UPDATE jobs SET state=?,result=? WHERE request=? AND state='running'",
                                   ("complete" if result is not None else "blocked",
                                    json.dumps(result, allow_nan=False), request_id))
                finally:
                    self.active = None
                    lock.close()

    def status(self):
        with self.guard, closing(self.connect()) as db:
            row = db.execute("SELECT request,mode,batch,state,result,ledger FROM jobs "
                             "ORDER BY seq DESC LIMIT 1").fetchone()
            if not row:
                return dict(state="idle", mode=None, batch=None, progress=None, result=None)
            request, mode, batch, state, output, ledger = row
            if state == "running" and self.active != request:
                state = "blocked"
            progress = snapshot(self.root / ("job-" + request) / "lab.jsonl",
                                submission=mode != "continuity")
            result = None
            if state == "complete":
                try:
                    if ledger:
                        verify(self.root / ("job-" + request))
                    result = checked_result(output, mode, batch, progress)
                except (ValueError, TypeError, KeyError):
                    state = "blocked"
            return dict(state=state, mode=mode, batch=batch, progress=progress, result=result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-disposable", type=Path, required=True, metavar="BINARY")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    if not all(os.environ.get(k) for k in ("VIRTAX_API", "VIRTAX_API_KEY")):
        parser.error("Configure the dedicated host and key first")
    os.umask(0o077)
    manager = Manager(args.root, args.live_disposable)
    token = secrets.token_urlsafe(32)
    path = manager.root / "operator.token"
    with server(manager, token, args.port) as app:
        with path.open("x", opener=lambda name, flags: os.open(name, flags, 0o600)) as f:
            f.write(token + "\n")
        try:
            print(f"Operator console on http://127.0.0.1:{app.server_port}/", flush=True)
            print(f"Read the session key locally from {path}", flush=True)
            app.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
