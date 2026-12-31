"""Disposable lab experiment. Boot two rounds from two never-booted source disks offline."""
import json
import re
import subprocess
import tempfile
from pathlib import Path

if __package__:
    from . import review_grade as grade
else:
    import review_grade as grade
from check_native_ledger import IMAGE, GRADE_IMAGE

live, guard = grade.live, grade.guard


def run(root, lock, device, address, seed):
    env = live.cli_env()
    work = Path(tempfile.mkdtemp(prefix="pool-", dir=root))
    disks, machines, issued, boots = set(), set(), set(), set()

    def check():
        live.require(live.inventory(env) == dict(machine=sorted(machines), disk=sorted(disks),
                                                 point=[], network=[]), "unexpected lab inventory")

    def vx(*args):
        return subprocess.check_output(["vx", *args], env=env, cwd=work, timeout=90,
                                       pass_fds=(lock.fileno(),), stderr=subprocess.DEVNULL)

    def create(kind, name, *args):
        record = vx(kind, *args, "--name", "tomo-" + name, "--json",
                    *(["--", "sh", "-ec", "while :; do sleep 10; done"] if kind == "machine" else []))
        live.require(live.publish(work, name + ".json", record), "duplicate receipt")
        item = json.loads(record, object_pairs_hook=live.unique)["id"]
        machine = kind == "machine"
        prefix = "mch" if machine else "dsk"
        live.require(re.fullmatch(prefix + "_[a-z0-9]+", item) and item not in issued, "invalid receipt")
        issued.add(item)
        (machines if machine else disks).add(item)
        vx(kind, "wait", item, *(["running"] if machine else []))
        check()
        return item

    def remove(kind, item):
        check()
        if kind == "machine":
            vx(kind, "stop", item, "--wait")
        vx(kind, "remove", item)
        (machines if kind == "machine" else disks).remove(item)
        check()

    check()
    sources = {role: create("disk", role, "from-image", image)
               for role, image in (("busybox", IMAGE), ("python", GRADE_IMAGE))}
    with guard.isolated(device) as drops:
        before = drops()
        guard.probe(address, True)
        live.require(drops() > before, "missing initial drops")
        for index, role in enumerate(("busybox", "python", "python", "busybox")):
            disk = create("disk", f"copy{index}", "copy", sources[role])
            machine = create("machine", f"boot{index}", "create", disk, "--memory", "512M", "--cpus", "1")
            marker = str(seed + index)
            command = ("test ! -e /tomo-copy; echo " + marker + " >/tomo-copy; sync; "
                       "cat /proc/sys/kernel/random/boot_id; cat /tomo-copy")
            if role == "python":
                command += "; python -c 'import sys; assert sys.version_info.major == 3'"
            boot, value = vx("machine", "exec", machine, "--no-terminal", "--", "sh", "-ec",
                             command).decode().splitlines()
            live.require(re.fullmatch("[a-f0-9-]{36}", boot) and boot not in boots and value == marker,
                         "unexpected guest state")
            boots.add(boot)
            remove("machine", machine)
            remove("disk", disk)
        for source in sources.values():
            remove("disk", source)
        check()
        previous = drops()
        guard.probe(address, True)
        live.require(drops() > previous, "missing final drops")
    guard.probe(address, False)
    check()
    result = dict(schema="tomo.disk-pool.v1", seed=seed, sources=2, fresh_boots=len(boots),
                  inventory_empty=True, marker_checks=4)
    live.require(live.publish(work, "result.json", live._encode(result)), "duplicate result")
    return result


if __name__ == "__main__":
    grade.main(run, __doc__)
