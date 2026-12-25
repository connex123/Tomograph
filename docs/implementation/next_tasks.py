"""Print the next eligible work packages. No external calls or persistent writes."""
import csv
import sys
from pathlib import Path

def plan(rows, done):
    items = {r["id"]: r for r in rows}
    if len(items) != len(rows):
        raise ValueError("duplicate ticket")
    deps = {k: set(v["requires"].split()) for k, v in items.items()}
    unknown = done.union(*deps.values()) - items.keys()
    if unknown:
        raise ValueError(f"unknown tickets {sorted(unknown)}")
    reached = set()
    while len(reached) < len(items):
        ready = {k for k, d in deps.items() if d <= reached} - reached
        if not ready:
            raise ValueError("dependency cycle")
        reached.update(ready)
    for k in sorted(done):
        if not deps[k] <= done:
            raise ValueError(f"{k} missing prerequisites {sorted(deps[k]-done)}")
    return [r for k, r in items.items() if k not in done and deps[k] <= done]

if __name__ == "__main__":
    with Path(__file__).with_name("backlog.csv").open() as f:
        rows = list(csv.DictReader(f))
    try:
        ready = plan(rows, set(sys.argv[1:]))
    except ValueError as error:
        sys.exit(str(error))
    print(f"{len(rows)} tickets, {len(ready)} eligible")
    for row in ready:
        print("{id:7} {owner:13} {runner:12} {deliverable}".format(**row))
