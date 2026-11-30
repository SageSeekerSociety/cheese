"""The namespace a session is entered into, where the project sits at the
executor's path (`enter`).

Claude Code prints its working directory — in what it tells the model, in a
refusal to run a command, when it resets the shell's directory — so a session
runs in a user and mount namespace of its own, with this host's view of the
project mounted where the executor holds it. Shipped beside `client.py`
(`release.sources`), which runs `enter` for its `enter` mode.
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

if __package__:
    from app.domain.agent.harness.claude_code.remote_execution.confinement import (
        seatbelt_keep_only,
    )
else:
    from confinement import seatbelt_keep_only

# The namespace the session runs in (`enter`): mount(2), umount2(2) and
# pivot_root(2) flags and numbers, which the standard library does not name.
_MS_NOSUID, _MS_NODEV = 2, 4
_MS_BIND, _MS_REC, _MS_PRIVATE = 4096, 16384, 1 << 18
_MS_RDONLY, _MS_REMOUNT = 1, 32
_CLONE_NEWNS, _CLONE_NEWUSER = 0x00020000, 0x10000000
_MNT_DETACH = 2
_SYS_PIVOT_ROOT = {"x86_64": 155, "aarch64": 41}


def enter(target_path, argv):
    """Run the session with the project at the executor's own path.

    Claude Code prints its working directory — in what it tells the model
    about the session, in a refusal to run a command, when it resets the
    shell's directory — and what it prints has to be what it prints running on
    the executor. So the session gets a user and mount namespace of its own,
    in which this host's view of the project is mounted at exactly the path
    the executor holds it at, and runs there. Nothing else in it moves: every
    other path is this host's own, bound into place. The directories made to
    lead down to the project are the session's own: what is already in them
    is this host's, and what the session creates directly in one (a socket in
    `/tmp` when the project is under it) stays in the session, as in a private
    `/tmp`.

    A path that cannot be placed so is refused, loudly: one that is not an
    absolute path, one under the kernel's own filesystems, and one that would
    cover something the session itself needs.

    A member's own Claude Code on the machine holding its subscription
    (`local`) has no view to place: it sees the project where it is. It is
    still kept to its own seat and room (`_keep_own`), since the machine may
    hold other members' seats and logins. The launch does not enter it at all
    when its session holds that machine whole (`client.prepare`).
    """
    target = json.loads(Path(target_path).read_text())
    seen = target["session_workspace"]
    # Where the session itself starts: a task's checkout, which is not where
    # the project is mounted, so it is made here as an empty directory — what
    # the session reads of it, it reads on the machine by that path.
    start = target.get("start_directory") or seen
    view = target["central_workspace"]
    program = shutil.which(argv[0])
    if not program:
        raise SystemExit(f"{argv[0]}: not found")
    program = os.path.abspath(program)
    needed = [
        str(Path(target_path).parent),
        target["central_config"],
        target["central_tmp"],
        os.environ.get("HOME", ""),
        str(Path(__file__).resolve().parent),
        sys.executable,
        program,
        view,
    ]
    narrowed = _entries(target.get("seat_only") or [])
    problem = _unnarrowable(narrowed, [*needed, seen, start])
    if problem:
        # i18n-exempt: runner bundle: execution machine, stdlib only, no catalog
        raise SystemExit(f"This session cannot be kept to its own seat: {problem}")
    if target.get("local"):
        _keep_own(narrowed, start, program, argv)
    problem = _unplaceable(seen, needed)
    if problem:
        raise SystemExit(
            f"This session cannot see its project at {seen!r}, the executor's "
            f"path: {problem}"
        )
    if start != seen and _unplaceable(start, needed):
        # i18n-exempt: runner bundle: execution machine, stdlib only, no catalog
        raise SystemExit(f"This session cannot start at {start!r}")
    _place(seen, view, Path(target_path).parent / "namespace-root")
    for cover, keeps, read_only in narrowed:
        _keep_only(cover, keeps, read_only)
    if start != seen:
        try:
            os.makedirs(start, exist_ok=True)
        except OSError:
            # A session host that cannot make the directory still starts where
            # it sees the project; `$T` names the checkout on the machine, and
            # that is where its commands go.
            start = seen
    os.chdir(start)
    os.environ["PWD"] = start
    os.execv(program, argv)


def _keep_own(narrowed, start, program, argv):
    """Run a member's own Claude Code at `start`, leaving it nothing of each
    `cover` but its `keeps`, as `_keep_only` leaves a central session; every
    other path is the machine's own.

    The build replaces this process, as in `enter`, so the runner signals and
    waits on the build itself. On macOS a Seatbelt profile does the keeping
    (`confinement.seatbelt_keep_only`); everything else stays allowed, the
    login Keychain `security` reads and renews among it. On Linux the user
    and mount namespaces are made by the bubblewrap cheesehost placed
    (`CHEESE_SESSION_BWRAP`): Ubuntu lets only a program an AppArmor profile
    names make one, and `cheesehost sandbox allow` names that bwrap. It holds
    them open with a process that waits, this process joins them and the
    waiting one ends. Where that bwrap cannot make them the session does not
    start, as a room is refused its sandbox there
    (`bootstrap.enrolled_bubblewrap`), rather than run seeing every seat.
    """
    narrowed = [
        (
            cover,
            [keep for keep in keeps if os.path.exists(keep)],
            [keep for keep in read_only if os.path.exists(keep)],
        )
        for cover, keeps, read_only in narrowed
        if os.path.isdir(cover)
    ]
    if narrowed and sys.platform == "darwin":
        profile = "\n".join(
            ["(version 1)", "(allow default)", *seatbelt_keep_only(narrowed)]
        )
        program, argv = (
            "/usr/bin/sandbox-exec",
            ["/usr/bin/sandbox-exec", "-p", profile, program, *argv[1:]],
        )
    elif narrowed:
        _join_kept(narrowed)
    os.chdir(start)
    os.environ["PWD"] = start
    os.execv(program, argv)


def _join_kept(narrowed):
    """Join a user and mount namespace bubblewrap made with each `cover`
    an empty, read-only directory but for its `keeps`, bound back in place,
    and its `read_only` keeps, bound back unwritable."""
    command = [os.environ.get("CHEESE_SESSION_BWRAP", ""), "--unshare-user"]
    # Devices as the machine has them: the build runs as it would outside.
    command += ["--dev-bind", "/", "/"]
    for cover, keeps, read_only in narrowed:
        command += ["--tmpfs", cover]
        for keep in keeps:
            command += ["--bind", keep, keep]
        for keep in read_only:
            command += ["--ro-bind", keep, keep]
        command += ["--remount-ro", cover]
    wait = "import os, sys; print(os.getpid(), flush=True); sys.stdin.read()"
    try:
        holder = subprocess.Popen(
            [*command, "--", sys.executable, "-c", wait],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except OSError as error:
        # i18n-exempt: runner bundle: execution machine, stdlib only, no catalog
        raise SystemExit(
            f"This session cannot be kept to its own seat: {error}. "
            "cheesehost places bubblewrap when it starts."
        ) from None
    assert holder.stdin is not None and holder.stdout is not None
    held = holder.stdout.readline().strip()
    if not held.isdigit():
        _, said = holder.communicate()
        # The enrollment's own profile, or `sandbox allow` writes the profile
        # for another enrollment's bwrap (`config.Root` sets this variable).
        root = Path(os.environ.get("CHEESE_PROFILE_ROOT", ".cheese"))
        profile = f" --profile {root.name}" if root.parent.name == "profiles" else ""
        # i18n-exempt: runner bundle: execution machine, stdlib only, no catalog
        raise SystemExit(
            "This session cannot be kept to its own seat: bubblewrap could not "
            f"make its namespaces ({said.strip()}). On Ubuntu, run "
            f'`sudo "$(command -v cheesehost)"{profile} sandbox allow` once.'
        )
    libc, check, _ = _syscalls()
    for name, kind in (("user", _CLONE_NEWUSER), ("mnt", _CLONE_NEWNS)):
        descriptor = os.open(f"/proc/{held}/ns/{name}", os.O_RDONLY)
        try:
            check(libc.setns(descriptor, kind), f"setns {name}")
        finally:
            os.close(descriptor)
    holder.stdin.close()
    holder.wait()


def _unplaceable(seen, needed):
    """Why `seen` cannot hold the project in the session's namespace, or None."""
    if sys.platform != "linux":
        return "the session host must be Linux, for its user and mount namespaces"
    if not seen.startswith("/") or seen.startswith("//"):
        return "it is not an absolute path"
    if os.path.normpath(seen) != seen or seen == "/":
        return "it is not a normalized path below /"
    if seen.split("/")[1] in ("proc", "sys", "dev"):
        return "it is under a kernel filesystem"
    for path in needed:
        for spelled in {path, os.path.realpath(path)} if path else ():
            if spelled == seen or spelled.startswith(seen + "/"):
                return f"it would cover {spelled}, which the session needs"
    return None


def _syscalls():
    """libc, and `check` / `mount` over it: what `_place` and `_keep_only` call."""
    libc = ctypes.CDLL(None, use_errno=True)

    def check(result, what):
        if result != 0:
            number = ctypes.get_errno()
            # OSError(errno, ...) is the subclass the errno names, so a source
            # that vanished is a FileNotFoundError.
            raise OSError(number, f"{what}: {os.strerror(number)}")

    def mount(source, place, kind, flags, data=None):
        check(
            libc.mount(
                source.encode() if source else None,
                place.encode(),
                kind.encode() if kind else None,
                flags,
                data.encode() if data else None,
            ),
            f"mount {place}",
        )

    return libc, check, mount


def _entries(raw):
    """``[cover, keeps]`` or ``[cover, keeps, read_only]`` entries
    (`client._seat_only`), each as ``(cover, keeps, read_only)``."""
    return [(cover, keeps, rest[0] if rest else []) for cover, keeps, *rest in raw]


def _unnarrowable(narrowed, needed):
    """Why the session cannot be left only the `keeps` of each `cover`, or
    None: a path it needs would be hidden with the rest."""

    def within(path, directory):
        return path == directory or path.startswith(directory.rstrip("/") + "/")

    for cover, writable, read_only in narrowed:
        keeps = [*writable, *read_only]
        for keep in keeps:
            if keep == cover or not within(keep, cover):
                return f"{keep!r} is not below {cover!r}"
        for path in needed:
            for spelled in {path, os.path.realpath(path)} if path else ():
                if within(spelled, cover) and not any(
                    within(spelled, keep) for keep in keeps
                ):
                    return f"it needs {spelled}, which {cover!r} does not keep"
    return None


def _keep_only(cover, keeps, read_only=()):
    """Leave the session nothing of `cover` but the `keeps` below it, and the
    `read_only` ones unwritable.

    The seats of a room share the room's home, and the rooms on a session host
    share the host: each seat's memory tree holds the private memory of the
    person its turn answers (`runner.memory_root`), and the session's own file
    tools are not the only thing that runs in it. So beside its own seat and
    its own room it sees an empty directory, and no process it starts can open
    another seat's tree by any path. Each `keep` is bound aside first, `cover`
    is then covered with an empty tmpfs, and each `keep` is bound back at its
    place. A `keep` that is not there is not kept; one may be a file.
    """
    if not os.path.isdir(cover):
        return
    kept = [(keep, False) for keep in keeps if os.path.exists(keep)]
    kept += [(keep, True) for keep in read_only if os.path.exists(keep)]
    libc, check, mount = _syscalls()

    def stand_in(path, like):
        if os.path.isdir(like):
            os.makedirs(path, exist_ok=True)
        else:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "a").close()

    for number, (keep, _) in enumerate(kept):
        stand_in(f"/.cheese-kept-{number}", keep)
        mount(keep, f"/.cheese-kept-{number}", None, _MS_BIND | _MS_REC)
    mount("tmpfs", cover, "tmpfs", _MS_NOSUID | _MS_NODEV, "mode=755,size=1m")
    for number, (keep, unwritable) in enumerate(kept):
        aside = f"/.cheese-kept-{number}"
        place = os.path.join(cover, os.path.relpath(keep, cover))
        stand_in(place, aside)
        mount(aside, place, None, _MS_BIND | _MS_REC)
        if unwritable:
            mount(None, place, None, _MS_BIND | _MS_REMOUNT | _MS_RDONLY)
        check(libc.umount2(aside.encode(), _MNT_DETACH), f"umount {aside}")
        if os.path.isdir(aside):
            os.rmdir(aside)
        else:
            os.remove(aside)


def _place(seen, view, root):
    """Enter a user and mount namespace whose root is this host's, with `view`
    mounted at `seen`.

    The new root is a tmpfs holding this host's top-level entries, each bound
    into place. Every directory on the way down to `seen` is rebuilt the same
    way, with its other entries bound in and the next one made anew, since an
    unprivileged namespace can mount over a directory but not create one in a
    directory it does not own. The user namespace maps this user to itself,
    so files keep their owner, and the capabilities it grants end at exec.
    """

    libc, check, mount = _syscalls()

    uid, gid = os.getuid(), os.getgid()
    root = str(root)
    os.makedirs(root, exist_ok=True)
    check(libc.unshare(_CLONE_NEWUSER | _CLONE_NEWNS), "unshare")
    for name, value in (
        ("setgroups", "deny"),
        ("uid_map", f"{uid} {uid} 1"),
        ("gid_map", f"{gid} {gid} 1"),
    ):
        with open(f"/proc/self/{name}", "w") as stream:
            stream.write(value)
    mount(None, "/", None, _MS_REC | _MS_PRIVATE)
    # Bounded: it is memory, on the host every session runs on.
    mount("tmpfs", root, "tmpfs", _MS_NOSUID | _MS_NODEV, "mode=755,size=64m")

    def rebuild(real, copy, skip):
        # A bind that is not recursive is refused in a user namespace when the
        # directory has mounts under it, so every bind here is recursive.
        for entry in os.scandir(real):
            if entry.name == skip:
                continue
            place = os.path.join(copy, entry.name)
            try:
                if entry.is_symlink():
                    os.symlink(os.readlink(entry.path), place)
                    continue
                if entry.is_dir(follow_symlinks=False):
                    os.mkdir(place)
                else:
                    open(place, "w").close()
                mount(entry.path, place, None, _MS_BIND | _MS_REC)
            except FileNotFoundError:
                # Gone since it was listed (a busy /tmp): not there to show.
                if os.path.isdir(place) and not os.path.islink(place):
                    os.rmdir(place)
                elif os.path.lexists(place):
                    os.unlink(place)

    names = seen.strip("/").split("/")
    real, copy = "/", root
    for name in names:
        if real is not None:
            rebuild(real, copy, name)
        copy = os.path.join(copy, name)
        os.mkdir(copy)
        below = os.path.join(real, name) if real is not None else None
        # A directory reached through a symlink (`/lib` on a merged-/usr
        # system) is rebuilt from where it leads, so nothing in it goes missing.
        real = (
            os.path.realpath(below)
            if below is not None and os.path.isdir(below)
            else None
        )
    mount(view, copy, None, _MS_BIND | _MS_REC)
    old = os.path.join(root, ".host-root")
    os.mkdir(old)
    os.chdir(root)
    number = _SYS_PIVOT_ROOT.get(os.uname().machine)
    if number is None:
        raise OSError(f"pivot_root: no syscall number for {os.uname().machine}")
    check(libc.syscall(number, b".", b".host-root"), "pivot_root")
    os.chdir("/")
    check(libc.umount2(b"/.host-root", _MNT_DETACH), "umount /.host-root")
    os.rmdir("/.host-root")
