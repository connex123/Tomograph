"""Append to e1_prefix.py before its CLI block. Run only in a disposable VM."""
import os
import stat
import sys

# Pin the logical state independently of generator changes and SQLite page layout.
DIGESTS = {
    1000: {
        "prefix": "1fb2e76a80e3fa51dc8470bb5aa5552deeef806ac49248318d6f7caeaf637cb1",
        "A": "dad2041024d430688dd11149eb6e07b7c4d0626bd7e77ab0c0b719c5122ed0bc",
        "B": "18adad90599a4b43fcbe8f4078a08c17f7342cb600a79030dd1cc1195d385a2a",
    },
    100000: {
        "prefix": "5ca990250edb1496effa6a4eb46d2b7cb5af347c799ecb5e37c064c88ae2db89",
        "A": "e8421fd90529f98a1ef9f138989b9f872501869ff25854c6105976dabdc26dec",
        "B": "c95498660c97bc6a51b533403c9aff8698184ada41a4ce7a62e0d2a19c0880e2",
    },
}


def sync_path(path, directory=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | (os.O_DIRECTORY if directory else 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private(path, directory=False):
    meta = path.lstat()
    expected = (stat.S_IFDIR | 0o700) if directory else (stat.S_IFREG | 0o600)
    if (meta.st_mode != expected or meta.st_uid != os.geteuid() or meta.st_gid != os.getegid()
            or (not directory and meta.st_nlink != 1)):
        raise ValueError("unexpected prefix ownership or mode")


ACTIONS = ("prepare", "check", "A", "B", "verify-A", "verify-B")


def run(root, rows, action):
    if type(rows) is not int or rows not in DIGESTS or action not in ACTIONS:
        raise ValueError("invalid prefix request")
    private(root, directory=True)
    path = root/"state"/"ledger.db"
    if action == "prepare":
        if any(root.iterdir()):
            raise ValueError("prefix already exists")
        prepare(path, rows)
    private(path.parent, directory=True)
    private(path)
    if set(root.iterdir()) != {path.parent} or set(path.parent.iterdir()) != {path}:
        raise ValueError("unexpected prefix files")
    pins = DIGESTS[rows]
    if action in ("verify-A", "verify-B"):
        # A fresh guest exec opens its own read-only connection after both commits.
        branch = action.removeprefix("verify-")
        digest = verify(path, rows, branch)
        if digest != pins[branch]:
            raise ValueError("unexpected final branch result")
    elif action in ADJUSTMENTS:
        # Reserve the writer before verifying the inherited database on a read-only connection.
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            if verify(path, rows) != pins["prefix"]:
                raise ValueError("unapproved prefix")
            db.execute("INSERT INTO postings VALUES (?, 42, ?)", (rows + 1, ADJUSTMENTS[action]))
        digest = verify(path, rows, action)
        if digest != pins[action]:
            raise ValueError("unexpected branch result")
    else:
        digest = verify(path, rows)
        if digest != pins["prefix"]:
            raise ValueError("unapproved prefix")
    if action in ("prepare", "A", "B"):
        sync_path(path)
        sync_path(path.parent, directory=True)
        sync_path(root, directory=True)
    return dict(action=action, sha256=digest)


if __name__ == "__main__":
    size, operation = sys.argv[1:]
    if (size not in ("1000", "100000") or operation not in ACTIONS
            or not sys.flags.isolated or not sys.flags.no_site or not sys.flags.dont_write_bytecode
            or os.geteuid() != 0):
        raise SystemExit("expected isolated guest bootstrap")
    os.umask(0o077)
    directory = Path("/tomo-prefix")
    if operation == "prepare":
        directory.mkdir(mode=0o700)
        os.chown(directory, 65534, 65534, follow_symlinks=False)
        sync_path(directory.parent, directory=True)
    os.setgroups([])
    os.setgid(65534)
    os.setuid(65534)
    print(json.dumps(run(directory, int(size), operation), sort_keys=True, separators=(",", ":")))
