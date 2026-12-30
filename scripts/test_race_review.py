from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import race_review as review
import witness_review


def fixture():
    # Only the barrier and per-contender call evidence is synthetic.
    witness = witness_review.recording()
    races = []
    for i, owner in enumerate(witness["owners"][1:], 1):
        launch, locked = owner["launch_ns"], owner["locked_ns"]
        check = witness["reply"]["supervisors"][i]["confirmed"]
        calls = [dict(action="wait", at_ns=check["start_ns"]+1), dict(action="get", at_ns=check["end_ns"]-1)]
        if i == 1:
            calls.append(dict(action="wake", at_ns=witness["attempts"][1]["at_ns"]+1))
        winner = dict(launch_ns=launch, ready_ns=launch+2, try_ns=launch+5, status=owner["status"], calls=calls)
        loser = dict(launch_ns=launch+1, ready_ns=launch+3, try_ns=launch+6, status=75, calls=[])
        races.append(dict(release_ns=launch+4, loser_exit_ns=locked+(1 if i == 1 else -1), proceed_ns=locked+2,
                          contenders=[winner, loser] if i == 1 else [loser, winner]))
    return dict(schema="tomo.race.v1", witness=witness, races=races)


class RaceReview(unittest.TestCase):
    def test_published_run(self):
        self.assertEqual(review.published(), dict(races=2, winners=2, busy=2, loser_calls=0,
                                                  attempts=2, progress=9))

    def test_pin_covers_witness_and_both_races(self):
        raw = json.dumps(fixture()).encode()
        with TemporaryDirectory() as directory, patch.object(review, "ROOT", Path(directory)), \
                patch.object(review, "PIN", sha256(raw).hexdigest()):
            path = review.ROOT/"race.json"
            path.write_bytes(raw)
            self.assertEqual(review.published(), dict(races=2, winners=2, busy=2, loser_calls=0, attempts=2, progress=9))
            path.write_bytes(raw+b" ")
            with self.assertRaisesRegex(ValueError, "changed race recording"):
                review.published()

    def test_timeline_replays_only_verified_races(self):
        data = fixture()
        lines = review.timeline(data).splitlines()[1:]
        elapsed = [float(line.split()[0]) for line in lines]
        self.assertEqual(elapsed, sorted(elapsed))
        self.assertEqual(sum("zero CLI calls" in line for line in lines), 2)
        data["witness"]["reply"]["supervisors"][1]["confirmed"] = None
        with self.assertRaises(ValueError):
            review.timeline(data)

    def test_schema_and_coverage(self):
        data = fixture()
        races = data["races"]
        for change in (dict(extra=1), dict(schema="other"), dict(races=None), dict(races=races[:1]),
                       dict(races=races[::-1]), dict(races=races+races)):
            with self.subTest(change=list(change)), self.assertRaises(ValueError):
                review.analyze(data | change)

    def test_exclusive_ownership_and_barrier(self):
        data = fixture()
        for i, race in enumerate(data["races"]):
            owner = data["witness"]["owners"][i+1]
            previous = data["witness"]["owners"][i]
            parent = data["witness"]["reply"]["supervisors"][i+1]
            pair = race["contenders"]
            winner, loser = pair[i], pair[1-i]
            for target, changes in (
                ("race", [dict(contenders=pair[:1]), dict(contenders=pair+pair), dict(extra=1),
                          dict(release_ns=winner["try_ns"]), dict(release_ns=loser["ready_ns"]),
                          dict(proceed_ns=owner["locked_ns"]), dict(proceed_ns=parent["launch_ns"]),
                          dict(loser_exit_ns=loser["try_ns"]), dict(loser_exit_ns=race["proceed_ns"])]),
                ("winner", [dict(launch_ns=winner["launch_ns"]-1), dict(ready_ns=winner["launch_ns"]),
                            dict(try_ns=owner["locked_ns"]), dict(status=75), dict(status=False)]),
                ("loser", [dict(launch_ns=previous["exit_ns"]), dict(launch_ns=owner["launch_ns"]),
                           dict(try_ns=race["release_ns"]), dict(status=winner["status"]), dict(status=75.0),
                           dict(calls=None), dict(calls=[winner["calls"][0]])]),
            ):
                for change in changes:
                    copy = deepcopy(data)
                    current = copy["races"][i]
                    dest = current if target == "race" else current["contenders"][i if target == "winner" else 1-i]
                    dest.update(change)
                    with self.subTest(i=i, target=target, change=change), self.assertRaises(ValueError):
                        review.analyze(copy)

    def test_call_order_scope_and_mutation_count(self):
        data = fixture()
        for i, race in enumerate(data["races"]):
            calls = race["contenders"][i]["calls"]
            wait, get = calls[:2]
            parent = data["witness"]["reply"]["supervisors"][i+1]
            check = parent["confirmed"]
            blocked = data["witness"]["owners"][i+1]["blocked_ns"]
            changes = [[], calls[1:], [get, wait]+calls[2:], [wait | dict(extra=1)]+calls[1:],
                       [wait | dict(at_ns=check["start_ns"])]+calls[1:],
                       [wait, get | dict(at_ns=check["end_ns"])]+calls[2:],
                       calls+[dict(action="list", at_ns=blocked)], calls+[dict(action="hibernate", at_ns=blocked-1)],
                       calls+[dict(action="wake", at_ns=blocked-1)], calls+[get]]
            if i == 0:
                for stamp in (data["witness"]["attempts"][1]["at_ns"], parent["cli"]["done_ns"]):
                    changes.append([wait, get, dict(action="wake", at_ns=stamp)])
                changes.append([wait, get])
            for change in changes:
                copy = deepcopy(data)
                copy["races"][i]["contenders"][i]["calls"] = change
                with self.subTest(i=i, calls=change), self.assertRaises(ValueError):
                    review.analyze(copy)
