"""Check the offline repair comparison against pinned Python on real SQLite."""
from copy import deepcopy
import json
import subprocess
import unittest

import multifile_case as fixture
import package_repairs as package

RUN = """
const inputs = JSON.parse(require("fs").readFileSync(0, "utf8"));
const results = inputs.map(args => {
  try { return args.length === 1 ? evaluateRepairs(...args) : simulateLedger(...args); }
  catch (error) { return {error: error.message}; }
});
process.stdout.write(JSON.stringify([inputs, results]));
"""


class RepairsEngineReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = json.loads(package.recording())
        cls.cases, cls.modules = fixture._load()

    def evaluate(self, inputs):
        proc = subprocess.run(["node", "-e", package.ENGINE.read_text() + RUN],
                              input=json.dumps(inputs), capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        original, results = json.loads(proc.stdout)
        self.assertEqual(original, inputs)
        return results

    def check_sqlite(self, version, scenario, result):
        writer, reader = fixture.VERSIONS[version]
        actual = fixture._observe(self.modules[writer + "/journal.py.txt"],
                                  self.modules[reader + "/balance.py.txt"], scenario)
        self.assertEqual(result["inserted"], actual["inserted"])
        self.assertEqual(result["balance"], actual["balance"])
        graded = "balance" in scenario
        self.assertIs(result["pass"], all(scenario[k] == v for k, v in actual.items()) if graded else None)

    def test_every_published_outcome(self):
        summary, = self.evaluate([[self.report]])
        self.assertEqual(summary.keys(), fixture.VERSIONS.keys())
        for version, entry in summary.items():
            self.assertEqual(entry["passed"], len(self.cases) - len(fixture.EXPECTED[version]))
            self.assertEqual(entry["results"].keys(), self.cases.keys())
            for name, scenario in self.cases.items():
                with self.subTest(version=version, name=name):
                    self.check_sqlite(version, scenario, entry["results"][name])

    def test_what_if_explains_first_conflict_and_contributing_rows(self):
        scenario = dict(read=["a:b", "__proto__"], postings=[
            ["a", "__proto__", "b:c", -35],
            ["a:b", "__proto__", "c", 40],
            ["a:b", "other", "c", 1],
            ["a:b", "__proto__", "b:c", -10],
            ["a:b", "__proto__", "b:c", 99],
            ["a:b", "__proto__", "'; DROP TABLE journal; --", 0],
        ])
        results = self.evaluate([[v, scenario] for v in fixture.VERSIONS])
        for version, result in zip(fixture.VERSIONS, results, strict=True):
            with self.subTest(version=version):
                self.check_sqlite(version, scenario, result)
                scoped = version in ("writer_only", "after")
                self.assertEqual(result["conflicts"], [None, None, 1, None, 3, None] if scoped
                                 else [None, None, 1, 0, 0, None])
                self.assertEqual(result["included"], {
                    "before": [0, 1, 5], "writer_only": [0, 1, 3, 5],
                    "reader_only": [1, 5], "after": [1, 3, 5],
                }[version])

    def test_rejects_changes_to_observations_scores_and_expectations(self):
        reports = [deepcopy(self.report) for _ in range(8)]
        before = [r["evidence"]["pairs"][0]["results"]["before"] for r in reports]
        before[0]["passed"] += 1
        before[1]["failed"]["absent_ledger"]["balance"] = 0
        before[2]["failed"]["shared_account_name"]["inserted"] = [True, 1]
        del before[3]["failed"]["retry_after_ledger_switch"]
        before[4]["failed"]["extra"] = {}
        reports[5]["cases"]["empty"]["balance"] = 1
        del reports[6]["cases"]["signed_cents"]["inserted"]
        reports[7]["evidence"]["pairs"][1]["mode"] = "complete"
        for index, result in enumerate(self.evaluate([[r] for r in reports])):
            self.assertIn("error", result, index)

    def test_unsafe_numbers_and_unknown_versions_fail_closed(self):
        inputs = [["after", dict(read=["x", "y"], postings=[["x", "y", "a", n], ["x", "y", "b", 1]])]
                  for n in [True, "0", 0.01, 2**53, 2**53 - 1]]
        inputs.append(["constructor", self.cases["empty"]])
        for result in self.evaluate(inputs):
            self.assertIn("error", result)

    def test_source_display_text_is_inert(self):
        report = deepcopy(self.report)
        report["sources"]["before"]["journal.py"] = "process.exit(3)"
        first, second = self.evaluate([[self.report], [report]])
        self.assertEqual(first, second)
        self.assertIn("before", first)
