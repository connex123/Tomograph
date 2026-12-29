"""Build the offline pilot explorer from verified trial records."""
from pathlib import Path

import e1_memory
import e1_phases
from e1_repo import canonical

TEMPLATE = Path(__file__).with_name("e1_dashboard.html")
OUTPUT = e1_phases.e1_summary.ROOT.parent/"explorer.html"


def render():
    trials = [dict(row, memory=e1_memory.diagnose(observations["meter"]))
              for row, observations in e1_phases.records()]
    payload = canonical(trials).decode().replace("<", r"\u003c")
    return TEMPLATE.read_text().replace("/*TRIALS*/", payload)


if __name__ == "__main__":
    OUTPUT.write_text(render())
