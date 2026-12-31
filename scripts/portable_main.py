"""Entry point embedded in the portable replay ZIP."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from zipfile import ZipFile

import verify_portable as verifier


def run():
    with ZipFile(Path(sys.argv[0])) as archive:
        raw = archive.read("recording.json")
        expected = archive.read("recording.sha256").decode("ascii").strip()
    verifier.check(sha256(raw).hexdigest() == expected, "unexpected recording digest")
    bundle = json.loads(raw.decode(), object_pairs_hook=verifier.unique)
    outcome = verifier.verify(bundle)
    print(f"Tomograph   /   {outcome['events']} recorded events   /   seed {outcome['seed']}")
    print(f"Original {outcome['original']}/9   Repair {outcome['repair']}/9   Protected edit {outcome['protected_edit']}")
    print("Handoff SHA-256", outcome["handoff_sha256"])
    for name, edit in [
        ("Only one recovery read", ("positive", 10, "inventory_reads", 1)),
        ("Duplicated inspection round", ("negative", 86, "round", 1)),
        ("Wrong answer in reverse order", ("grade", 36, "answers", ["0"] * 9)),
    ]:
        corrupted = deepcopy(bundle)
        stream, index, field, replacement = edit
        verifier.check(corrupted[stream][index]["details"][field] != replacement, "unchanged test edit")
        corrupted[stream][index]["details"][field] = replacement
        try:
            verifier.verify(corrupted)
        except ValueError:
            print("Rejected   /  ", name)
        else:
            raise ValueError("accepted a changed recording")
    print("PASS   /   Offline consistency only. Host isolation and private challenges require live checks.")


if __name__ == "__main__":
    try:
        run()
    except (ValueError, LookupError, TypeError, RecursionError, OSError) as error:
        sys.exit(f"Recording rejected ({error})")
