"""Only publish the full pipeline after a continuous guard and restored connectivity."""
from contextlib import contextmanager
import unittest
from unittest.mock import patch

from infra import review_disconnected as review


class Disconnected(unittest.TestCase):
    def exercise(self, served=("busybox", "python"), counters=(0, 1, 5, 6), restore=True):
        self.events = []
        self.published = []
        drops = iter(counters).__next__

        @contextmanager
        def span(name, value):
            self.events.append(name)
            try:
                yield value
            finally:
                self.events.append("end " + name)

        def probe(address, blocked):
            self.events.append("blocked" if blocked else "restored")
            if not blocked and not restore:
                raise RuntimeError("no uplink")

        def run(*args, outer_guard):
            self.assertIs(outer_guard, drops)
            self.events.append("pipeline")
            return "job", dict(blocked_packets=5)

        def publish(job, name, payload):
            self.published.append((job, name))
            self.events.append("publish")
            return True

        with patch.object(review.mirror, "registry", return_value=span("registry", set(served))), \
                patch.object(review.guard, "isolated", return_value=span("guard", drops)), \
                patch.object(review.guard, "probe", probe), patch.object(review.pipeline, "run", run), \
                patch.object(review.live, "inventory", return_value={}), \
                patch.object(review.live, "cli_env", return_value={}), patch.object(review.live, "publish", publish):
            return review.run(None, None, "uplink", "test", 1)

    def test_order_and_single_guard(self):
        self.assertEqual(self.exercise()["blocked_packets"], 6)
        self.assertEqual(self.events, ["registry", "guard", "blocked", "pipeline", "blocked",
                                       "end guard", "end registry", "restored", "publish"])
        self.assertEqual(self.published, [("job", "pipeline.json")])

    def test_no_final_receipt_on_partial_evidence(self):
        for kwargs in (dict(served=["busybox"]), dict(counters=(0, 0)),
                       dict(counters=(0, 1, 2, 3)), dict(counters=(0, 1, 5, 5)), dict(restore=False)):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(RuntimeError):
                    self.exercise(**kwargs)
                self.assertIn("end guard", self.events)
                self.assertIn("end registry", self.events)
                self.assertEqual(self.published, [])
