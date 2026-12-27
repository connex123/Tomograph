"""Build the offline judge view from one pinned recording after full replay."""
from audit_recordings import ROOT, RECORDINGS, branch, verify


def build(root=ROOT):
    bundle, _, summary = verify("inspection", root)
    branch.require(bundle["schema"] == branch.INSPECTED and
                   all(branch.restart_index(bundle[k]) == 69 for k in ("positive", "negative")),
                   "requires two interrupted inspections")
    data = dict(bundle=bundle, digest=RECORDINGS["inspection"], verified=summary["challenge_replies_verified"],
                expected=[str(sum(dict(case).values())) for case in branch.ledger.seeded_cases(branch.SEED)])
    template = (root/"scripts/inspection.template.html").read_text()
    return template.replace("/*RECORDING*/", branch.bench.compact(data).decode().replace("<", r"\u003c"))


if __name__ == "__main__":
    (ROOT/"docs/demo/inspection.html").write_text(build())
