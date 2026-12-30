"""Private per-contender CLI log. Retain only action names and host times."""
import json
import os
from pathlib import Path
import sys
import time


def main(args):
    control = args == ["--audit-ready"]
    if not control and (len(args) < 2 or args[0] != "machine"):
        sys.exit("unexpected CLI operation")
    event = dict(action="ready" if control else args[1], at_ns=time.monotonic_ns())
    with Path(__file__).with_name("calls").open("a") as log:
        print(json.dumps(event), file=log, flush=True)
        os.fsync(log.fileno())
    if not control:
        real = os.environ["TOMO_AUDIT_VX"]
        os.execv(real, [real, *args])


if __name__ == "__main__":
    main(sys.argv[1:])
