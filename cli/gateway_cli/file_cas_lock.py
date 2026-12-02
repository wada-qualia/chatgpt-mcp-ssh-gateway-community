from __future__ import annotations

import hashlib
import os
import stat
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class FileCasLockError(RuntimeError):
    pass


@contextmanager
def file_cas_lock(root: Path, target: Path) -> Iterator[None]:
    directory = Path.home() / ".cache" / "gateway-thin-client-cas-v1"
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        details = directory.lstat()
        if not stat.S_ISDIR(details.st_mode):
            raise FileCasLockError("File CAS lock directory is not trusted")
        if os.name != "nt" and (
            details.st_uid != os.geteuid() or stat.S_IMODE(details.st_mode) & 0o077
        ):
            raise FileCasLockError("File CAS lock directory is not private")
        root_digest = hashlib.sha256(
            os.fsencode(os.path.normcase(root))
        ).hexdigest()[:16]
        stripe = int(
            hashlib.sha256(os.fsencode(os.path.normcase(target))).hexdigest()[:8], 16
        ) % 256
        lock_path = directory / f"{root_digest}-{stripe:02x}.lock"
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(lock_path, flags, 0o600)
    except FileCasLockError:
        raise
    except OSError as exc:
        raise FileCasLockError("File CAS lock is unavailable") from exc

    with os.fdopen(descriptor, "r+b") as handle:
        if os.name == "nt":
            import msvcrt

            def acquire() -> None:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

            def release() -> None:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            acquire = lambda: fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            release = lambda: fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        deadline = time.monotonic() + 12
        while True:
            try:
                acquire()
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise FileCasLockError("File CAS lock acquisition timed out") from exc
                time.sleep(0.05)
        try:
            yield
        finally:
            release()
