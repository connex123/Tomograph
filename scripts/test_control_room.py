"""Synthetic lifecycle tests, including a private local HTTP server."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

if __package__:
    from .control_room import summarize, server, snapshot
else:
    from control_room import summarize, server, snapshot


def journal(schedule="continuity", reverse=False, *, build="d9ad17fef3331ffd", rules=9):
    lines = []

    def log(stage, action, **details):
        event = dict(elapsed_us=len(lines)*1000, stage=stage, action=action, details=details)
        lines.append(json.dumps(event).encode()+b"\n")

    def pair(action, **details):
        for stage in ("intent", "receipt"):
            log(stage, action, **details)

    def disk(role):
        action = "import_image" if role == "parent" else "copy_disk"
        log("intent", action, role=role, source="image" if role == "parent" else "private-f")
        log("receipt", action, role=role, disk="private-d-"+role)
        log("observed", "disk_ready", role=role, disk="private-d-"+role)

    def machine(role, stage):
        restore = role not in ("parent", "cold")
        action = "restore" if restore else "boot"
        data = dict(role=role, disk="private-d-"+role)
        if stage == "intent":
            log(stage, action, **data, point=None if role == "parent" else "private-p", restore=restore)
        elif stage == "receipt":
            log(stage, action, **data, machine="private-m-"+role)
        else:
            log(stage, "running", **data, machine="private-m-"+role, nics=0)

    def launch(role):
        disk(role)
        for stage in ("intent", "receipt", "observed"):
            machine(role, stage)

    def remove(role):
        pair("stop", machine="private-m-"+role)
        pair("remove_machine", machine="private-m-"+role)

    inventory = dict(build=build, rules=rules, empty_reads=2)
    log("observed", "inventory", **inventory)
    launch("parent")
    log("intent", "capture", parent="private-m-parent")
    log("receipt", "capture", parent="private-m-parent", point="private-p")
    log("observed", "point_ready", point="private-p", frozen_boot="private-f")
    if schedule == "parallel":
        roles = ["a", "b"]
        for role in roles:
            disk(role)
        for stage in ("intent", "receipt", "observed"):
            for role in (roles[::-1] if reverse and stage == "receipt" else roles):
                machine(role, stage)
    elif schedule == "serial":
        launch("a")
        remove("a")
        pair("remove_disk", id="private-d-a")
        launch("b")
        roles = ["b"]
    else:
        roles = ["a", "b", "cold", "d"]
        for role in roles:
            launch(role)
    for role in reversed(["parent", *(roles[::-1] if reverse else roles)]):
        remove(role)
    for role in reversed(["parent", *roles]):
        pair("remove_disk", id="private-d-"+role)
    pair("remove_point", id="private-p")
    log("observed", "final_inventory", **inventory)
    return lines


class Room(unittest.TestCase):
    def test_exact_live_releases_and_matching_boundaries(self):
        old, new = "d9ad17fef3331ffd", "8c7846ee18fee6db"
        for build, rules in [(old, 9), (new, 10)]:
            for schedule in ["continuity", "serial", "parallel"]:
                raw = b"".join(journal(schedule, build=build, rules=rules))
                result = summarize(raw, submission=schedule != "continuity")
                self.assertEqual(result["status"], "Final inventory empty")
                self.assertEqual((result["build"], result["rules"]), (build, rules))
        for build, rules in [(old, 10), (new, 9), ("private", 9), (old, 9.0),
                             (new, "10"), (None, 10), (new, True), (old, None)]:
            result = summarize(b"".join(journal(build=build, rules=rules)))
            self.assertTrue(result["invalid"])
            self.assertIsNone(result["build"])
            self.assertNotIn("private", json.dumps(result))
        mixed = journal()[:-1] + journal(build=new, rules=10)[-1:]
        self.assertTrue(summarize(b"".join(mixed))["invalid"])

    def test_submission_modes(self):
        for mode, reverse in (("serial", False), ("parallel", True), ("parallel", False)):
            raw = b"".join(journal(mode, reverse))
            result = summarize(raw, submission=True)
            self.assertEqual(result["status"], "Final inventory empty")
            self.assertEqual(result["schedule"], mode)
            self.assertNotEqual(summarize(raw)["status"], "Final inventory empty")

    def test_inconsistent_lifecycle_never_completes(self):
        lines = journal()
        raw = b"".join(lines)
        for changed in (b"".join(x for x in lines if b"disk_ready" not in x),
                        raw.replace(b'"restore"', b'"boot"'),
                        raw.replace(lines[6], lines[6]*2),
                        raw.replace(b"remove_point", b"remove_disk"),
                        raw.replace(b'private-m-parent', b'private-d-parent', 1),
                        raw.replace(b'private-f', b'other', 1),
                        raw.replace(b'"rules": 9', b'"rules": 10', 1),
                        raw.replace(b'private-d-a', b'private-d-b', 1)):
            self.assertNotEqual(changed, raw)
            self.assertNotEqual(summarize(changed)["status"], "Final inventory empty")

    def test_redaction_and_complete_trace(self):
        result = summarize(b"".join(journal()))
        self.assertEqual(result["status"], "Final inventory empty")
        self.assertEqual((result["count"],result["receipts"],result["pending"]), (67,27,0))
        self.assertNotIn("private", json.dumps(result))

    def test_unfinished_and_uncertain(self):
        events = journal()
        result = summarize(b"".join(events[:2]) + events[2][:12], age=22)
        self.assertTrue(result["partial"])
        self.assertEqual(result["pending"],1)
        self.assertIn("unknown",result["status"])
        self.assertEqual(summarize(b"".join(events[:1]+events[-1:]))["status"], "Incomplete lifecycle")
        events[2] = events[2].replace(b"receipt", b"failed")
        result = summarize(b"".join(events))
        self.assertEqual(result["status"],"Review required")
        self.assertEqual(result["failures"],1)

    def test_untrusted_fields_and_invalid_lines(self):
        for raw in (b'{"action":"private"}\n',b'{"x":1,"x":2}\n',b"bad\n",
                    journal()[1].replace(b"parent",b"private")):
            self.assertTrue(summarize(raw)["invalid"])
            self.assertNotIn("private",json.dumps(summarize(raw)))

    def test_recorded_replay(self):
        if __package__:
            from .replay_room import render
        else:
            from replay_room import render
        folder = Path(__file__).resolve().parents[1] / "docs/runs/forks"
        data = json.loads((folder / "observations.json").read_text())
        page = render(data)
        self.assertEqual(page, (folder / "replay.html").read_text())
        self.assertNotIn("fetch(", page)
        self.assertEqual([d["cut"] for d in data["drills"]], ["copy", "running", "removed"])
        for row in data["candidates"]:
            self.assertEqual(row["grades"]["B"]["observed"], row["expected"])
            self.assertNotEqual(row["grades"]["A"]["observed"], row["expected"])
        data["events"][-1][2] = "Incomplete"
        with self.assertRaises(ValueError):
            render(data)

    def test_listener(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"lab.jsonl"
            self.assertEqual(snapshot(path)["status"], "Waiting for journal")
            path.write_bytes(b"".join(journal()))
            link = path.with_name("link")
            link.symlink_to(path)
            self.assertTrue(snapshot(link)["invalid"])
            with server(path,0) as app:
                self.assertEqual(app.server_address[0],"127.0.0.1")
                thread=threading.Thread(target=app.serve_forever,daemon=True)
                thread.start()
                try:
                    for url, headers, status in [("/",{},200),("/events",{},200),
                                                 ("/lab.jsonl",{},404),("/events",{"Host":"evil"},403)]:
                        client=http.client.HTTPConnection(*app.server_address,timeout=3)
                        client.request("GET",url, headers=headers)
                        reply=client.getresponse()
                        self.assertEqual(reply.status,status)
                        self.assertNotIn(b"private-m",reply.read())
                        client.close()
                finally:
                    app.shutdown()
                    thread.join()


if __name__=="__main__":
    unittest.main()
