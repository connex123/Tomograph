"""Run held capture, recovery, inspection and grading offline from two prepared disks."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

if __package__:
    from . import review_pipeline as pipeline, pool_receipts, check_pool
else:
    import review_pipeline as pipeline
    import pool_receipts
    import check_pool
from check_native_ledger import IMAGE, GRADE_IMAGE

grade, live = pipeline.grade, pipeline.live
guard, require = grade.guard, live.require
PINS = {"busybox": IMAGE, "python": GRADE_IMAGE}


class Pool:
    """The exclusive operator owns the two imports. Drivers own only their copies."""

    def __init__(self, root, lock):
        self.work = Path(tempfile.mkdtemp(prefix="sources-", dir=root))
        self.lock = lock
        self.env = live.cli_env()
        self.sources = {}
        self.receipts = {}

    def vx(self, *args):
        return subprocess.check_output(["vx", "disk", *args], cwd=self.work, env=self.env,
                                       pass_fds=(self.lock.fileno(),), timeout=120, stderr=subprocess.DEVNULL)

    def check(self, expected):
        require(live.inventory(self.env) == dict(machine=[], point=[], network=[], disk=sorted(expected)),
                "unexpected source inventory")

    def prepare(self):
        self.check([])
        for role, pin in PINS.items():
            raw = self.vx("from-image", pin, "--name", "tomo-pool-" + role,
                          "--label", "tomo-pool=" + role, "--json")
            require(live.publish(self.work, role + ".json", raw), "duplicate source receipt")
            disk = json.loads(raw, object_pairs_hook=live.unique)["id"]
            require(re.fullmatch("dsk_[a-z0-9]+", disk) and disk not in self.sources.values(),
                    "invalid source identity")
            self.sources[role] = disk
            self.receipts[role] = live._digest(raw)
            self.vx("wait", disk)
            self.check(self.sources.values())
        require(live.publish(self.work, "sources.json", self.manifest()), "duplicate source manifest")

    def manifest(self):
        return live._encode(dict(pins=PINS, sources=self.sources, receipts=self.receipts))

    def verify(self):
        require(self.sources.keys() == PINS.keys() and len(set(self.sources.values())) == 2
                and live._read_job(self.work / "sources.json") == self.manifest(), "source manifest changed")
        for role, disk in self.sources.items():
            path = self.work / (role + ".json")
            live.private(path)
            raw = path.read_bytes()
            require(live._digest(raw) == self.receipts[role] and
                    json.loads(raw, object_pairs_hook=live.unique)["id"] == disk, "source receipt changed")

    def driver_env(self):
        self.verify()
        return dict(os.environ, TOMO_POOL=json.dumps(self.sources))

    def inventory(self, env):
        self.verify()
        actual = live.inventory(env)
        # Preserve the CLI's machine phase map and all non-pool entries, including
        # unexpected disks. The caller still compares its exact expected set.
        for disk in self.sources.values():
            require(actual["disk"].count(disk) == 1, "missing or duplicated source disk")
            actual["disk"].remove(disk)
        return actual

    def verify_template(self, work, disk):
        self.verify()
        pool_receipts.verify_template(work, self.sources, disk)

    def verify_arms(self, job):
        self.verify()
        return pool_receipts.verify_arms(job, self.sources)

    def release(self):
        remaining = set(self.sources.values())
        for disk in self.sources.values():
            self.verify()
            self.check(remaining)
            self.vx("remove", disk)
            remaining.remove(disk)
            self.check(remaining)


def run(root, lock, device, address, seed):
    check_pool.check(root, os.environ["VIRTAX_API"])
    for tool in ("vx", "nft", "systemd-run", "systemctl"):
        require(shutil.which(tool), f"missing pooled review tool: {tool}")
    pool = Pool(root, lock)
    print(f"Private pool sources {pool.work.name}", file=sys.stderr, flush=True)
    pool.prepare()
    with guard.isolated(device, host_output=True) as drops:
        before = drops()
        guard.probe(address, True)
        require(drops() > before, "missing initial drops")
        job, result = pipeline.run(root, lock, device, address, seed, outer_guard=drops, pool=pool)
        require(live.publish(job, "sources.json", pool.manifest()), "duplicate source binding")
        binding = pool_receipts.verify(job, pool.sources)
        pool.release()
        require(pool_receipts.verify(job, pool.sources) == binding, "copy evidence changed")
        previous = drops()
        guard.probe(address, True)
        final = drops()
        require(final > previous >= result["blocked_packets"], "invalid egress counters")
    guard.probe(address, False)
    pool.check([])
    pool.verify()
    require(live._read_job(job / "sources.json") == pool.manifest(), "source binding changed")
    result.update(schema="tomo.pooled.v1", prepared_sources=2, copy_receipts=7,
                  copy_sha256=binding, sources_sha256=live._digest(pool.manifest()), blocked_packets=final)
    require(live.publish(job, "pipeline.json", live._encode(result)), "duplicate pooled result")
    return result


if __name__ == "__main__":
    grade.main(run, __doc__)
