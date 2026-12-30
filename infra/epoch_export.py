"""Validate the closed drill against private SQLite state before publishing."""
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys

from grade_store import publish

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
from epoch_review import analyze, require


def read(name):
    return json.loads(Path(name).read_bytes())


def export(profile):
    loss = profile != "epoch_supervisor.py"
    require(Path("lifetimes.json").exists() == loss, "wrong recovery profile")
    identity = read("samples.json")
    b = read("B.json")["id"]
    for action in ("hibernate", "wake"):
        require(read(action+".intent") == dict(action=action, machine=b), "wrong dispatch target")
    require(Path("journal").read_text().splitlines()[-1] == "complete", "incomplete smoke run")
    db = sqlite3.connect("file:epoch.db?mode=ro", uri=True)
    try:
        db.execute("BEGIN")
        require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "bad journal")
        [(generation, policy)] = db.execute("SELECT generation, policy FROM runs")
        require(sha256(Path("B.json").read_bytes()).digest() == policy, "wrong slot")
        [(high,)] = db.execute("SELECT high FROM epoch_head")
        rows = db.execute("SELECT epoch,writer,retired_by,receipt FROM epoch_receipts ORDER BY epoch")
        receipts = []
        for stage, (epoch, writer, retired, digest) in zip(("resumed", "awake"), rows, strict=True):
            data = json.dumps(identity["steps"][stage], sort_keys=True, separators=(",", ":")).encode()
            require(sha256(data).digest() == digest, "wrong observation digest")
            receipts.append([epoch, writer, retired])
    finally:
        db.close()
    report = dict(schema="tomo.live-epoch.v1", identity=identity, supervisor=read("supervisor.json"),
                  journal=dict(generation=generation, high=high, receipts=receipts), verdict=read("verdict.json"))
    analyze(report)
    name = "epoch.json"
    if profile in ("reply_loss.py", "pending_loss.py", "witness_loss.py", "race_loss.py", "delayed_loss.py"):
        import reply_review
        name = "reply.json"
        report = dict(schema="tomo.reply.v1", epoch=report, supervisors=read("lifetimes.json"))
        reply_review.analyze(report)
        if profile in ("witness_loss.py", "race_loss.py", "delayed_loss.py"):
            import witness_review
            name = "witness.json"
            attempts = [json.loads(line) for line in Path("attempts.jsonl").read_bytes().splitlines()]
            report = dict(schema="tomo.witness.v1", reply=report, attempts=attempts, owners=read("owners.json"))
            if profile == "delayed_loss.py":
                import delayed_review
                name = "delayed.json"
                report = dict(schema="tomo.delayed.v1", witness=report, schedule=read("schedule.json"))
                delayed_review.analyze(report)
            else:
                witness_review.analyze(report)
            if profile == "race_loss.py":
                import race_review
                name = "race.json"
                report = dict(schema="tomo.race.v1", witness=report, races=read("races.json"))
                race_review.analyze(report)
        elif profile == "pending_loss.py":
            import pending_review
            name = "pending.json"
            attempts = [json.loads(line) for line in Path("attempts.jsonl").read_bytes().splitlines()]
            report = dict(schema="tomo.pending.v1", reply=report, attempts=attempts, refusals=read("refusals.json"))
            pending_review.analyze(report)
    elif profile == "cli_loss.py":
        import cli_review
        name = "cli.json"
        report = dict(schema="tomo.cli.v1", epoch=report, supervisors=read("lifetimes.json"))
        cli_review.analyze(report)
    elif profile == "orphan_writer.py":
        import orphan_review
        name = "orphan.json"
        report = dict(schema="tomo.orphan.v1", epoch=report, supervisors=read("lifetimes.json"))
        orphan_review.analyze(report)
    elif loss:
        import supervisor_review
        name = "supervisor-loss.json"
        report = dict(schema="tomo.supervisor-loss.v1", epoch=report, supervisors=read("lifetimes.json"))
        supervisor_review.analyze(report)
    require(publish(Path.cwd(), name, json.dumps(report, separators=(",", ":")).encode()),
            "duplicate epoch report")


if __name__ == "__main__":
    profiles = ("epoch_supervisor.py", "supervisor_loss.py", "orphan_writer.py", "cli_loss.py",
                "reply_loss.py", "pending_loss.py", "witness_loss.py", "race_loss.py", "delayed_loss.py")
    require(len(sys.argv) == 1 or (len(sys.argv) == 2 and sys.argv[1] in profiles), "unknown profile")
    export(sys.argv[1] if len(sys.argv) == 2 else profiles[0])
