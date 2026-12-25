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


def journal():
    lines = []
    def log(stage, action, **details):
        event = dict(elapsed_us=len(lines)*1000, stage=stage, action=action, details=details)
        lines.append(json.dumps(event).encode()+b"\n")

    def pair(action, **details):
        for stage in ("intent", "receipt"):
            log(stage, action, **details)

    log("observed", "inventory", empty_reads=2)
    roles = ("parent", "a", "b", "cold", "d")
    for role in roles:
        m = "private-m-" + role
        d = "private-d-" + role
        pair("import_image" if role == "parent" else "copy_disk", role=role, disk=d)
        log("observed", "disk_ready", role=role, disk=d)
        pair("boot" if role in ("parent", "cold") else "restore", role=role, machine=m, disk=d)
        log("observed", "running", role=role, machine=m, disk=d, nics=0)
        if role == "parent":
            pair("capture", parent=m, point="private-p")
            log("observed", "point_ready", point="private-p", frozen_boot="private-f")
    for role in reversed(roles):
        pair("stop", machine="private-m-"+role)
        pair("remove_machine", machine="private-m-"+role)
    for role in reversed(roles):
        pair("remove_disk", id="private-d-"+role)
    pair("remove_point", id="private-p")
    log("observed", "final_inventory", empty_reads=2)
    return lines


class Room(unittest.TestCase):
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
