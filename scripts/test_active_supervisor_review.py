"""Exercise real Linux process adoption and flock with a delayed fixture driver."""
import json
import multiprocessing
import os
import time
import unittest
from unittest.mock import patch

import multifile_active as active
import test_multifile_live_review as live

op = active.op


def delayed(root, lock, env, command, payload=None, *, work):
    pid = os.fork()
    if pid:
        os.waitpid(pid, 0)
        raise RuntimeError("operator missed interruption")
    try:
        os.chdir(work)
        lab = live.LivePair()
        lab.binary, lab.scanner = root/"driver", root/"scanner"
        lab.pin = op.repo.live._digest(lab.scanner.read_bytes())
        lab.substitute = False
        phases = [m+"-"+stage for m, stage in op.PHASES]
        lab.calls = [None]*phases.index(work.name)
        temp = work/"fixture"
        temp.mkdir(mode=0o700)
        lab.dispatch(root, lock, env, command, payload, work=temp)
        lines = (temp/"lab.jsonl").read_bytes().splitlines(keepends=True)
        n, _ = op.boundary(work.name)
        with (work/"lab.jsonl").open("xb") as stream:
            stream.write(b"".join(lines[:n]))
            stream.flush()
            time.sleep(0.3)
            stream.write(b"".join(lines[n:]))
        for name in ("native.sqlite", "report.json"):
            (temp/name).rename(work/name)
    except BaseException:
        os._exit(1)
    os._exit(0)


def supervisor(lab):
    os.umask(0o077)
    with patch.object(op.e1_scale, "check_endpoint"), patch.object(op.repo.live, "cli_env",
            return_value=dict(VIRTAX_API="lab", VIRTAX_API_KEY="mock")), \
            patch.object(op.repo.live, "inventory", return_value={}), \
            patch.object(op.repo.live, "execute", delayed):
        active.drill(lab.out, root=lab.root, binary=lab.binary, scanner=lab.scanner, pin=lab.plan)


class ActiveSupervisor(unittest.TestCase):
    def test_process_adoption_and_replay(self):
        lab = live.LivePair()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        proc = multiprocessing.get_context("fork").Process(target=supervisor, args=(lab,))
        proc.start()
        proc.join(30)
        if proc.is_alive():
            proc.kill()
            proc.join()
        self.assertEqual(proc.exitcode, 0)
        path = lab.out/"active.json"
        trace = json.loads(path.read_bytes())
        self.assertEqual([c["events"] for c in trace["cuts"]], [51, 7, 51, 7])
        for key, value in (("driver_exit", 1), ("lock_busy", False), ("running_sha256", "0"*64)):
            altered = json.loads(op.archive.canonical(trace))
            altered["cuts"][0][key] = value
            path.chmod(0o600)
            path.write_bytes(op.archive.canonical(altered))
            with self.assertRaisesRegex(RuntimeError, "transcript"):
                active.verify(lab.out, op.digest(altered))
