"""Files the guards keep under `<config dir>/guard-state/` (ADR 0028, ADR 0063 §1).

Each level is a real directory private to this user, and each file is a private regular file,
written atomically and read without following a symlink. guard-paths refuses agent writes to
the config dir by its physical path (ADR 0029); the residual is the one ADR 0028 accepts.
"""

from __future__ import annotations

import fcntl
import os
import stat
import tempfile
import time
from pathlib import Path

ROOT = "guard-state"
MAX_BYTES = 1 << 20
TEMP_PREFIX = ".tmp-"
LOCK_TRIES, LOCK_PAUSE = 200, 0.01
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


class GuardStateError(Exception):
    """A guard-state directory or file is missing, planted, or not private to this user."""


def config_dir() -> Path:
    """The Claude config directory: CLAUDE_CONFIG_DIR, else ~/.claude."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude"))


def private(st: os.stat_result) -> bool:
    return st.st_uid == os.geteuid() and not st.st_mode & 0o077


def directory(config: Path, *parts: str, create: bool) -> Path:
    """`<config>/guard-state/<parts…>`, every level a private real directory; made 0700 with `create`."""
    if not parts or any(not p or "/" in p or p in (".", "..") for p in parts):
        raise GuardStateError("a guard-state directory needs plain path parts")
    path = Path(config)
    for part in (ROOT, *parts):
        path = path / part
        if create:
            try:
                os.mkdir(path, 0o700)
            except FileExistsError:
                pass  # checked below like any existing level
            except OSError as err:
                raise GuardStateError(f"guard-state could not be made ({type(err).__name__})") from err
        try:
            st = os.lstat(path)
        except FileNotFoundError as err:
            raise GuardStateError("the guard-state directory is missing") from err
        if not stat.S_ISDIR(st.st_mode) or not private(st):
            raise GuardStateError("the guard-state directory is not private to this user")
    return path


def read(path: Path) -> str | None:
    """The file's text, or None when there is none. A planted or oversized file raises."""
    try:
        fd = os.open(path, READ_FLAGS)
    except FileNotFoundError:
        return None
    except OSError as err:
        raise GuardStateError(f"a guard-state file cannot be opened ({type(err).__name__})") from err
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or not private(st):
            raise GuardStateError("a guard-state file is not a private regular file")
        data = fh.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise GuardStateError("a guard-state file is larger than any this base writes")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as err:
        raise GuardStateError("a guard-state file is not UTF-8") from err


def append(path: Path, text: str, *, create: bool = False) -> None:
    """Append `text` to a private regular file, locked, never following a link, bounded in size.

    The file must exist unless `create`. A planted link, a file open to others or one past
    MAX_BYTES raises, so a ledger line is never written where it will not be read back.
    """
    flags = os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    if create:
        flags |= os.O_CREAT | os.O_EXCL  # a file planted before the create is refused, not adopted
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as err:
        raise GuardStateError(f"a guard-state file cannot be opened for append ({type(err).__name__})") from err
    try:
        _lock(fd)  # before the size is read, so parallel hooks cannot both pass it
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not private(st):
            raise GuardStateError("a guard-state file is not a private regular file")
        data = text.encode("utf-8")
        if st.st_size + len(data) > MAX_BYTES:
            raise GuardStateError("a guard-state file would pass the size any this base reads")
        if st.st_size and os.pread(fd, 1, st.st_size - 1) != b"\n":
            # an earlier append was cut short: another record after it would glue the two into one line
            raise GuardStateError("a guard-state file does not end in a newline")
        if os.write(fd, data) != len(data):  # one write, so a record is whole or cut short, never interleaved
            raise GuardStateError("a guard-state append was cut short")
        os.fsync(fd)
    except OSError as err:
        raise GuardStateError(f"a guard-state file cannot be appended to ({type(err).__name__})") from err
    finally:
        os.close(fd)


def _lock(fd: int) -> None:
    """An exclusive lock, waited for at most about two seconds: a holder that never lets go must not stall a
    hook past its deadline, where a timeout fails open."""
    for _ in range(LOCK_TRIES):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            time.sleep(LOCK_PAUSE)
    raise GuardStateError("a guard-state file stayed locked by another process")


def create(path: Path, text: str) -> bool:
    """Create the file with all of `text`, or leave an existing one alone: True when this call created it.

    A private temporary file is written whole, then hard-linked to the name, which fails when the name exists
    (a file, or a planted link). So the file never exists part-written, and of two racing creators exactly one
    wins."""
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise GuardStateError("a guard-state file would pass the size any this base reads")
    try:
        fd, temp = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=path.parent)  # 0600, O_EXCL
    except OSError as err:
        raise GuardStateError(f"a guard-state file cannot be created ({type(err).__name__})") from err
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.link(temp, path, follow_symlinks=False)
    except FileExistsError:
        return False
    except OSError as err:
        raise GuardStateError(f"a guard-state file cannot be created ({type(err).__name__})") from err
    finally:
        try:
            os.unlink(temp)
        except FileNotFoundError:
            pass  # never left behind; any original error is re-raised
    return True


def write(path: Path, text: str) -> None:
    """Replace the file atomically: a private temporary file, then a rename over the name."""
    fd, temp = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=path.parent)  # 0600, O_EXCL
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, path)  # replaces a planted symlink itself, never its target
    except BaseException:
        try:
            os.unlink(temp)
        except FileNotFoundError:
            pass  # renamed already, or never made; the original error is re-raised
        raise
