"""Run one six-pair comparison and one repository repair per Linux boot."""
import argparse
import hashlib
import os
from pathlib import Path
import resource
import uuid

import e1_scale as scale

repeat, op, require = scale.repeat, scale.op, scale.require
archive, digest = repeat.archive, repeat.digest
REPO = "repository-repair"
ORDERS = ((scale.FRESH, scale.SIX, REPO), (scale.SIX, scale.FRESH, REPO))


def plan(driver):
    base = scale.plan(driver)
    del base["sessions"]
    return {**base, "schema": "tomo.boot.v1", "boots": ORDERS, "pairs": 6,
            "repository": [op.repo.repo_case.BEFORE, op.repo.repo_case.AFTER],
            "cpu": ["self_us", "waited_children_us"]}


def boot_hash():
    boot = uuid.UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip())
    return hashlib.sha256(boot.bytes).hexdigest()


def usage():
    def cpu(who):
        r = resource.getrusage(who)
        return round(r.ru_utime * 1e6) + round(r.ru_stime * 1e6)
    return [cpu(resource.RUSAGE_SELF), cpu(resource.RUSAGE_CHILDREN)]


def freeze(directory, binary):
    frozen = plan(hashlib.sha256(binary.read_bytes()).hexdigest())
    directory.mkdir(mode=0o700)
    repeat.publish(directory, "plan.json", frozen)
    return digest(frozen)


def repository(record, tokens):
    require(set(record) == {"runs", "meter"} and type(record["runs"]) is list
            and len(record["runs"]) == 1, "wrong repository batch")
    bundle = record["runs"][0]
    require(set(bundle) == {"schema", "rows", "summary"} and bundle["schema"] == op.repo.SCHEMA,
            "wrong repository workload")
    rows = bundle["rows"]
    summary, _ = op.repo.summarize(rows)
    require(digest(summary) == digest(bundle["summary"]), "wrong repository results")
    token = rows[0]["details"]["run_token"]
    require(token not in tokens, "repeated journal")
    tokens.add(token)
    metrics = repeat.e1_meter.validate(record["meter"])
    require(0 < rows[-1]["elapsed_us"] <= metrics["elapsed_us"], "invalid repository timing")
    point, = [e for e in rows if e["action"] == "point_ready"]
    return dict(strategy=REPO, driver_us=rows[-1]["elapsed_us"],
                preparation_us=point["elapsed_us"], **summary, **metrics)


def check_boot(record, boot, pin, tokens, boots):
    require(set(record) == {"plan_sha256", "boot", "boot_sha256", "arms"}
            and record["plan_sha256"] == pin and type(record["boot"]) is int
            and record["boot"] == boot and type(record["arms"]) is list
            and len(record["arms"]) == 3, "unexpected boot record")
    identity = op.ledger.hex_value(record["boot_sha256"], 64)
    require(identity not in boots, "repeated Linux boot")
    boots.add(identity)
    arms = []
    previous = [0, 0]
    ticks = 0
    for item, strategy in zip(record["arms"], ORDERS[boot-1], strict=True):
        require(set(item) == {"before", "after", "record"}, "unexpected CPU envelope")
        before, after = item["before"], item["after"]
        for pair in (before, after):
            require(type(pair) is list and len(pair) == 2
                    and all(type(n) is int and 0 <= n < 2**63 for n in pair), "invalid CPU counters")
        require(all(p <= a < b for p, a, b in zip(previous, before, after)), "CPU counter reset")
        previous = after
        data = item["record"]
        if strategy == REPO:
            arm = repository(data, tokens)
        else:
            arm = repeat.arm(data, boot, strategy, tokens, 6)
        samples = data["meter"]["samples"]
        require(ticks <= samples[0][1], "host CPU counter reset")
        ticks = samples[-1][1]
        arms.append(dict(boot=boot, self_us=after[0]-before[0],
                         waited_children_us=after[1]-before[1], **arm))
    return arms


def replay(directory, pin=None):
    arms, hashes, tokens, boots = [], [], set(), set()
    with archive._directory(directory) as fd:
        frozen = archive._read(fd, "plan.json", compact=True)
        plan_sha = digest(frozen)
        require(plan_sha == digest(plan(frozen["driver_sha256"])), "unexpected boot plan")
        for boot in (1, 2):
            record = archive._read(fd, f"boot-{boot}.json", compact=True)
            arms.extend(check_boot(record, boot, plan_sha, tokens, boots))
            hashes.append(digest(record))
    actual = digest(dict(plan=plan_sha, boots=hashes))
    require(pin is None or actual == pin, "boot recording digest mismatch")
    return dict(sha256=actual, plan_sha256=plan_sha, arms=arms, comparisons=comparisons(arms))


def comparisons(arms):
    """Pair strategies within each boot. Pool raw totals before computing overall savings."""
    results = {}
    for metric in ("elapsed_us", "cpu_us"):
        fresh, shared = [], []
        for boot in (1, 2):
            group = {a["strategy"]: a[metric] for a in arms if a["boot"] == boot}
            fresh.append(group[scale.FRESH])
            shared.append(group[scale.SIX])
        require(min(fresh + shared) > 0, "missing measurements")
        results[metric] = dict(by_boot_pct=[100*(a-b)/a for a, b in zip(fresh, shared)],
                               combined_pct=100*(sum(fresh)-sum(shared))/sum(fresh))
    return results


def capture(directory, root, binary, pin, boot):
    require(type(boot) is int and boot in (1, 2), "invalid boot")
    op.ledger.private(directory, directory=True)
    scale.check_endpoint()
    identity = boot_hash()
    tokens, boots = set(), set()
    with archive._directory(directory) as fd:
        archive._read(fd, "plan.json", pin, compact=True)
        require(digest(plan(hashlib.sha256(binary.read_bytes()).hexdigest())) == pin, "driver changed")
        if boot == 2:
            first = archive._read(fd, "boot-1.json", compact=True)
            check_boot(first, 1, pin, tokens, boots)
            require(identity not in boots, "repeated Linux boot")
    repeat.publish(directory, f"started-{boot}.json", dict(plan_sha256=pin))
    arms = []
    for strategy in ORDERS[boot-1]:
        before = usage()
        with repeat.e1_meter.Meter(root) as meter:
            if strategy == REPO:
                runs = [op.repo.capture(root, binary)]
            else:
                runs = [op.capture(root, binary, strategy, repeat.ROWS)
                        for _ in range(6 if strategy == scale.FRESH else 1)]
        after = usage()
        data = dict(runs=runs, meter=meter.report())
        if strategy != REPO:
            data.update(block=boot, strategy=strategy)
        arms.append(dict(before=before, after=after, record=data))
    record = dict(plan_sha256=pin, boot=boot, boot_sha256=identity, arms=arms)
    checked = check_boot(record, boot, pin, tokens, boots)
    repeat.publish(directory, f"boot-{boot}.json", record)
    return dict(sha256=digest(record), arms=checked) if boot == 1 else replay(directory)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True, dest="mode")
    for name in ("freeze", "live-disposable", "replay"):
        sub = modes.add_parser(name)
        sub.add_argument("directory", type=Path)
        if name != "freeze":
            sub.add_argument("pin")
        if name != "replay":
            sub.add_argument("--binary", type=Path, required=True)
        if name == "live-disposable":
            sub.add_argument("--root", type=Path, required=True)
            sub.add_argument("--boot", required=True, type=int, choices=(1, 2))
    os.umask(0o077)
    args = vars(parser.parse_args())
    command = {"freeze": freeze, "live-disposable": capture, "replay": replay}[args.pop("mode")]
    result = command(**args)
    print(result if isinstance(result, str) else archive.canonical(result).decode())
