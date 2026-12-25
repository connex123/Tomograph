"""Compile the v1 schema and independently decode the Rust fixtures."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as out:
    subprocess.run([sys.executable, "-m", "grpc_tools.protoc",
                    "-I", str(ROOT / "proto/v1"), f"--python_out={out}",
                    "events.proto"], check=True)
    sys.path.insert(0, out)
    import events_pb2 as wire

def decode(name):
    events = json.loads((ROOT / f"fixtures/contracts/v1/{name}.json").read_text())
    completed = set()
    for n, data in enumerate(events, 1):
        data["kind"] = wire.State.Value(data["kind"].upper())
        event = wire.Event.FromString(wire.Event(**data).SerializeToString())
        if event.sequence != n or event.version != 1 or event.operation in completed:
            raise ValueError(f"invalid event {n}")
        if event.kind in (wire.COMPLETED, wire.FAILED):
            completed.add(event.operation)
    return completed

if decode("reconciled") != {"copy-1"}:
    sys.exit("expected one completion")
try:
    decode("invalid")
except ValueError as error:
    if str(error) != "invalid event 6":
        raise
else:
    sys.exit("accepted duplicate completion")
print("v1 protobuf fixtures passed")
