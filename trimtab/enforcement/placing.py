"""Put fetched packs and one ref into a checkout without running git there (ADR 0063 Amendment 8).

The recorder is not bound by a run session's limits, and the session can write anything in its checkout at any moment:
a link where git keeps its refs, packs or reflogs, or a configuration that names a hook. A git command that writes there
could be turned to another file, another ref or a program, and a check made first only narrows the window. So nothing
that writes runs under the checkout's configuration, and every directory from the root down is opened once, never through
a link, from the one before it: a directory swapped afterwards is not the one held open.

The files are those git's own files backend writes: `<ref>.lock` taken exclusively and renamed over the ref, and a pack
whose index is named last. No reflog is written.
"""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

# O_PATH: like git, this needs to enter a directory, not to list it. macOS has none, so there it must list it too.
DIRECTORY = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
POINTER_LIMIT = 8192  # bytes of a file that names a directory
SUFFIXES = (".pack", ".rev", ".idx")  # git finds a pack by its index, so that is put in place last


class PlaceError(Exception):
    """Something in the checkout is not as git makes it, or is in use. The ref was not moved."""


@contextmanager
def _directory(name: str, within: int | None = None, make: bool = False) -> Iterator[int]:
    try:
        if make:
            try:
                os.mkdir(name, dir_fd=within)
            except FileExistsError:
                pass
        held = os.open(name, DIRECTORY, dir_fd=within)
    except OSError as err:
        try:
            linked = stat.S_ISLNK(os.lstat(name, dir_fd=within).st_mode)
        except OSError:
            linked = False
        why = "is a link" if linked else f"cannot be opened as a directory ({type(err).__name__})"
        raise PlaceError(f"{name!r}, in the checkout's path or git directory, {why}") from err
    try:
        yield held
    finally:
        os.close(held)


@contextmanager
def _below(held: int, parts: list[str], make: bool = False) -> Iterator[int]:
    with ExitStack() as opened:
        for part in parts:
            held = opened.enter_context(_directory(part, held, make))
        yield held


@contextmanager
def _at(path: str) -> Iterator[int]:
    """The directory at an absolute path that git or the recorder has resolved, so a link anywhere in it is new."""
    if not os.path.isabs(path):
        raise PlaceError("a git directory is not named by a whole path")
    with _directory("/") as root, _below(root, [part for part in path.split("/") if part]) as held:
        yield held


def _pointer(name: str, within: int) -> bytes | None:
    """What a small file that names a directory holds, or None where there is none."""
    try:
        held = os.open(name, READ, dir_fd=within)
    except FileNotFoundError:
        return None
    except OSError as err:
        raise PlaceError(f"the git directory's {name} cannot be read ({type(err).__name__})") from err
    try:
        if not stat.S_ISREG(os.fstat(held).st_mode):
            raise PlaceError(f"the git directory's {name} is not a file")
        found = os.read(held, POINTER_LIMIT).rstrip(b"\r\n")  # as git ends it: a space belongs to the name
    except OSError as err:
        raise PlaceError(f"the git directory's {name} cannot be read ({type(err).__name__})") from err
    finally:
        os.close(held)
    if b"\0" in found:
        raise PlaceError(f"the git directory's {name} holds what is not a path")
    return found


@contextmanager
def common_directory(checkout: Path) -> Iterator[int]:
    """The directory the checkout keeps its refs and objects in, held open: its own `.git`, or for a linked worktree
    that of the repository whose worktree list names this checkout. Any other is refused: a session can point `.git`
    at a repository it may not write. `checkout` is its resolved path."""
    with _at(str(checkout)) as top:
        try:
            kind = os.lstat(".git", dir_fd=top).st_mode
        except OSError as err:
            raise PlaceError(f"the checkout's git directory cannot be read ({type(err).__name__})") from err
        if stat.S_ISDIR(kind):
            with _directory(".git", top) as held:
                if _pointer("commondir", held) is not None:
                    raise PlaceError("the checkout's git directory names another one")
                yield held
            return
        if not stat.S_ISREG(kind):
            raise PlaceError("the checkout's git directory is a link")
        named = _pointer(".git", top) or b""
        if not named.startswith(b"gitdir: "):
            raise PlaceError("the checkout's .git names no git directory")
        own = os.path.normpath(os.path.join(str(checkout), os.fsdecode(named[len(b"gitdir: "):])))
        with _at(own) as held, _open_up(held) as common:
            back = _pointer("gitdir", held)
            # The path itself, not where it leads: a link can stand where another repository once had a worktree.
            if back is None or os.path.normpath(os.path.join(own, os.fsdecode(back))) != str(checkout / ".git") \
                    or _pointer("commondir", held) != b"../.." or not _is_worktree(common, own, held):
                raise PlaceError("the checkout's .git names a git directory that does not name this checkout")
            yield common


@contextmanager
def _open_up(held: int) -> Iterator[int]:
    """The directory two above, as the filesystem has it, whatever path led here."""
    with _directory("..", held) as above, _directory("..", above) as common:
        yield common


def _is_worktree(common: int, own: str, held: int) -> bool:
    try:
        found = os.stat(f"worktrees/{os.path.basename(own)}", dir_fd=common, follow_symlinks=False)
    except OSError:
        return False
    return os.path.samestat(found, os.fstat(held))


def add_packs(common: int, source: Path) -> None:
    """Copy every pack git indexed in the private directory `source` into the checkout's `objects/pack`, which must be
    there already. A pack's files are all copied before the first takes its name: `git gc` removes an old `tmp_*`, but
    not a pack left without its index."""
    with _below(common, ["objects", "pack"]) as packs:
        for index in sorted(source.glob("pack-*.idx")):
            # An older git writes no .rev.
            bodies = [body for body in map(index.with_suffix, SUFFIXES) if body.exists()]
            copies = [(f"tmp_trimtab_{os.getpid()}{body.suffix}", body) for body in bodies]
            try:
                for temporary, body in copies:
                    _copy(body, temporary, packs)
                for temporary, body in copies:
                    os.rename(temporary, body.name, src_dir_fd=packs, dst_dir_fd=packs)
            except OSError as err:
                raise PlaceError(f"the checkout's objects/pack cannot be written ({type(err).__name__})") from err
            finally:
                for temporary, _ in copies:
                    _remove(temporary, packs)


def _copy(body: Path, name: str, packs: int) -> None:
    with body.open("rb") as given, open(os.open(name, CREATE, 0o444, dir_fd=packs), "wb") as out:
        shutil.copyfileobj(given, out)
        out.flush()
        os.fsync(out.fileno())


def move_ref(common: int, ref: str, head: str, unmoved: Callable[[], bool]) -> None:
    """Set `ref` to `head` under git's own lock for it, if `unmoved()` still holds once the lock is taken."""
    *parents, leaf = ref.split("/")
    lock = leaf + ".lock"
    with _below(common, parents, make=True) as held:
        try:
            out = open(os.open(lock, CREATE, 0o666, dir_fd=held), "w", encoding="ascii")
        except OSError as err:
            raise PlaceError(f"{ref}.lock cannot be made ({type(err).__name__}): another git may be at work") from err
        try:
            with out:
                if not unmoved():
                    raise PlaceError(f"{ref} was moved by something else during the fetch")
                out.write(head + "\n")
                out.flush()
                os.fsync(out.fileno())
            try:
                os.rename(lock, leaf, src_dir_fd=held, dst_dir_fd=held)  # over a link too, never through it
            except IsADirectoryError:
                os.rmdir(leaf, dir_fd=held)  # git clears an empty one too; this fails on any other
                os.rename(lock, leaf, src_dir_fd=held, dst_dir_fd=held)
        except OSError as err:
            _remove(lock, held)
            raise PlaceError(f"{ref} cannot be written ({type(err).__name__})") from err
        except BaseException:
            _remove(lock, held)
            raise


def _remove(name: str, held: int) -> None:
    try:
        os.unlink(name, dir_fd=held)
    except OSError:
        pass  # not made, or already gone; the failure that led here is the one to report
