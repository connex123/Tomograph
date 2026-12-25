"""Build a dependency-free offline walkthrough from checked public summaries."""
import json
from pathlib import Path
if __package__:
    from .verify_showcase import load_verified
else:
    from verify_showcase import load_verified


def build(root):
    records = load_verified(root)
    data = json.dumps(records, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
    template = (root / "scripts/showcase.template.html").read_text()
    return template.replace("/*EVIDENCE*/", data)


if __name__ == "__main__":
    repo = Path(__file__).resolve().parents[1]
    (repo / "docs/demo/index.html").write_text(build(repo))
