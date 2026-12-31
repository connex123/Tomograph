"""Run prepared Virtax reviews on a disposable single-uplink Linux host."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def validate_interface(device, links, routes):
    physical = [link for link in links if (Path("/sys/class/net") / link / "device").exists()]
    if (not re.fullmatch(r"[a-zA-Z0-9_-]{1,15}", device) or physical != [device]
            or not routes or any(route.get("dev") != device for route in routes)):
        raise ValueError("expected the only physical interface and default route")


def probe(address, blocked):
    result = subprocess.run(["curl", "-q", "--noproxy", "*", "--head", "--silent",
                             "--output", "/dev/null", "--max-time", "5",
                             "--resolve", f"github.com:443:{address}", "https://github.com/"])
    if result.returncode != (28 if blocked else 0):
        raise RuntimeError(f"unexpected external probe result {result.returncode}")


@contextmanager
def _filter(device, family):
    # A separate systemd timer removes only this randomly named table if we die.
    nft = shutil.which("nft")
    if not nft:
        raise RuntimeError("nft required")
    table = "tomo_review_" + secrets.token_hex(12)
    remove = [nft, "delete", "table", family, table]
    subprocess.run(["systemd-run", "--quiet", "--unit=" + table, "--on-active=6min",
                    "--timer-property=AccuracySec=1s", *remove], check=True)
    active = False
    try:
        if family == "netdev":
            rules = (f'create table netdev {table}\n'
                     f'add chain netdev {table} outside {{ type filter hook egress device "{device}" '
                     'priority -500; policy drop; }\n'
                     f'add rule netdev {table} outside counter drop\n')
        else:
            rules = (f'create table inet {table}\n'
                     f'add chain inet {table} outside {{ type filter hook output priority -500; policy accept; }}\n'
                     f'add rule inet {table} outside oifname "{device}" counter drop\n')
        subprocess.run([nft, "-f", "-"], input=rules, text=True, check=True)
        active = True

        def drops():
            rows = json.loads(output(nft, "-j", "list", "table", family, table))["nftables"]
            [chain] = [r["chain"] for r in rows if "chain" in r]
            [rule] = [r["rule"] for r in rows if "rule" in r]
            expressions = rule["expr"]
            if family == "netdev":
                if (chain["hook"], chain["dev"], chain["policy"]) != ("egress", device, "drop"):
                    raise RuntimeError("egress policy changed")
            else:
                match = {"match": {"op": "==", "left": {"meta": {"key": "oifname"}}, "right": device}}
                if (chain["hook"], chain["policy"]) != ("output", "accept") or expressions[0] != match:
                    raise RuntimeError("output interface changed")
                expressions = expressions[1:]
            counter, verdict = expressions
            if verdict != {"drop": None}:
                raise RuntimeError("missing drop verdict")
            return counter["counter"]["packets"]

        yield drops
    finally:
        if active:
            subprocess.run(remove, check=True)
        subprocess.run(["systemctl", "stop", table + ".timer"], check=False)


@contextmanager
def isolated(device, *, host_output=False):
    # For long runs also stop host IP traffic before neighbor resolution.
    # The physical link filter stays in force for forwarded and non-IP traffic.
    with _filter(device, "netdev") as link:
        if not host_output:
            yield link
            return
        with _filter(device, "inet") as host:
            def drops():
                link()  # Require the physical egress policy throughout.
                return host()
            yield drops


@contextmanager
def prepared_smoke():
    # The original shell process keeps its exclusive lab lock through teardown.
    env = dict(os.environ)
    env["VIRTAX_API"] = env["VIRTAX_API"].removeprefix("http://").removesuffix(":7400")
    with subprocess.Popen(["bash", ROOT / "infra/live-smoke.sh", "--live-disposable", "--pause-after-import"],
                          cwd=env["LAB_ROOT"], env=env, text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        run = process.stdout.readline().strip()
        if not re.fullmatch(r"tomo-[0-9]+", run) or process.stdout.readline().strip() != "disk-ready":
            raise RuntimeError("initial disk import failed")

        def boot():
            log, _ = process.communicate("isolated\n")
            checks = ["binary-echo-ok", "point-ready", "A-resume-ok", "B-resume-ok",
                      "disk-only-control-ok", "independent-writes-ok"]
            if process.returncode or not all(line in log.splitlines() for line in checks):
                raise RuntimeError("incomplete fork test, inspect private journal")
            return checks

        yield boot


def replay_held(root, name):
    """Rebuild one earlier held run under the same guard without provider access."""
    if not re.fullmatch(r"held-review-[A-Za-z0-9]{8}", name):
        raise ValueError("expected a private held review directory name")
    work = root / name
    if work.is_symlink() or not work.is_dir():
        raise ValueError("invalid review directory")
    env = dict(os.environ)
    del env["VIRTAX_API"], env["VIRTAX_API_KEY"]
    command = ["python3", "infra/test_branch_grade.py", "--review-stdin",
               "--grader", "target/debug/tomo",
               "--worker-sha256", "b74698cdea521ed7ef3495af0fdd779988a97d51897aa05f7025c8989e2162de",
               "--scanner-sha256", "ed659b15fdbb2d0cf04c1cc01844453db31ef5a8b23f36a6c73939233732a25a"]
    job = json.loads((work / "pending.json").read_bytes())["job"]
    with (work / "questions.bin").open("rb") as questions:
        rebuilt = subprocess.check_output(command + ["--root", root, "--recover", job],
                                          stdin=questions, env=env)
        if rebuilt != (work / "result.json").read_bytes():
            raise RuntimeError("closed journal reconstruction mismatch")
        questions.seek(0)
        return json.loads(subprocess.check_output(
            command + ["--replay", work / "result.json", "--held-summary"], stdin=questions, env=env))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-disposable", required=True, metavar="EXTERNAL_INTERFACE")

    parser.add_argument("--held-review", help="also verify a previously completed held-review directory name")
    args = parser.parse_args()
    device = args.live_disposable
    if os.geteuid():
        parser.error("requires a disposable host administrator")
    os.umask(0o077)
    os.chdir(ROOT)
    for key in ("VIRTAX_API", "VIRTAX_API_KEY", "LAB_ROOT"):
        if not os.environ.get(key):
            parser.error("missing " + key)
    routes = [route for family in ("-4", "-6") for route in
              json.loads(output("ip", "-j", family, "route", "show", "default"))]
    validate_interface(device, os.listdir("/sys/class/net"), routes)
    address = output("getent", "ahostsv4", "github.com").split()[0]
    probe(address, False)
    with prepared_smoke() as boot:
        start = time.monotonic()
        with isolated(device) as drops:
            before = drops()
            probe(address, True)
            first = drops()
            if first <= before:
                raise RuntimeError("no measured drops")
            checks = boot()
            replay = replay_held(Path(os.environ["LAB_ROOT"]), args.held_review) if args.held_review else None
            previous = drops()
            probe(address, True)
            final = drops()
            if final <= previous:
                raise RuntimeError("missing final drop evidence")
        duration = round(time.monotonic() - start, 2)
    probe(address, False)
    print(json.dumps(dict(live_checks=checks, recorded_grade=replay, drops=final, seconds=duration,
                          external_probe=["connected", "timeout", "timeout", "connected"])))


if __name__ == "__main__":
    main()
