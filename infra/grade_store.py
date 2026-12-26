"""Atomic, write-once grading records in a trusted Linux run directory."""
import os
from pathlib import Path
import stat


def _matches(directory, name, payload):
    # Pin the entry without opening devices, blocking on FIFOs or following links.
    try:
        entry = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=directory)
    except FileNotFoundError:
        return False
    try:
        meta = os.fstat(entry)
        if (not stat.S_ISREG(meta.st_mode) or stat.S_IMODE(meta.st_mode) != 0o400
                or meta.st_uid != os.geteuid() or meta.st_nlink != 1
                or meta.st_size != len(payload)):
            raise ValueError("unsafe or conflicting grade record")
        with open(f"/proc/self/fd/{entry}", "rb") as stream:
            if stream.read(len(payload) + 1) != payload:
                raise ValueError("conflicting grade record")
            # An earlier publisher could have died just after linking the file.
            os.fsync(stream.fileno())
        return True
    finally:
        os.close(entry)


def publish(work: Path, name: str, payload: bytes) -> bool:
    """Return True for the first publication, False for a byte-identical retry.

    Conflict or I/O failure raises. After an uncertain write, retry the same
    bytes under the same name. The caller owns a durable 0700 directory and
    must keep its ancestors and published records free from outside changes.
    Requires O_TMPFILE and procfs. Unsupported filesystems fail closed.
    """
    if not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "\0" in name:
        raise ValueError("expected a single record name")
    if not isinstance(payload, bytes):
        raise TypeError("expected record bytes")
    directory = os.open(work, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        meta = os.fstat(directory)
        if meta.st_uid != os.geteuid() or stat.S_IMODE(meta.st_mode) != 0o700:
            raise ValueError("expected a private run directory")
        created = False
        if not _matches(directory, name, payload):
            # Anonymous until fully synced. SIGKILL cannot leave a partial
            # target or a named temporary file in the evidence directory.
            fd = os.open(".", os.O_WRONLY | os.O_TMPFILE, 0o600, dir_fd=directory)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fchmod(fd, 0o400)
                os.fsync(fd)
                try:
                    os.link(f"/proc/self/fd/{fd}", name, dst_dir_fd=directory, follow_symlinks=True)
                    created = True
                except FileExistsError:
                    if not _matches(directory, name, payload):
                        raise ValueError("grade record vanished during publication") from None
        os.fsync(directory)
        return created
    finally:
        os.close(directory)
