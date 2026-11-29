"""Protect original bytes and keep late subprocesses away from reused work."""

import errno
import gzip
import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
from pathlib import Path

import pytest

from app.domain.agent import resource_cleanup as cleanup


def test_remove_readonly_cache_preserves_symlink_target(tmp_path):
    home = tmp_path / "home"
    cache = home / "go/pkg/mod/toolchain"
    cache.mkdir(parents=True)
    (cache / "compiler").write_text("cached binary")
    outside = tmp_path / "original"
    outside.mkdir()
    (outside / "source").write_text("keep this")
    (cache / "external").symlink_to(outside, target_is_directory=True)
    cache.chmod(0o555)
    cache.parent.chmod(0o555)
    outside.chmod(0o555)
    try:
        cleanup.remove_tree(home)
        assert not home.exists()
        assert (outside / "source").read_text() == "keep this"
        assert outside.stat().st_mode & 0o777 == 0o555
    finally:
        outside.chmod(0o755)


@pytest.fixture
def terminal_resource(tmp_path):
    project, resource = str(uuid.uuid4()), str(uuid.uuid4())
    home, work = cleanup.resource_paths(tmp_path, project, resource)
    for name in (".claude", ".cheese"):
        (home / name).mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="cheese-cleanup-") as runtime:
        from pathlib import Path

        socket = str(Path(runtime) / "s")
        config = Path(runtime) / "tmux.conf"
        config.write_text("set -g remain-on-exit on\n")

        def tmux(*args):
            result = subprocess.run(
                ["tmux", "-S", socket, "-f", str(config), *args],
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == 0, result.stderr
            return result.stdout.strip()

        try:
            yield home, work, socket, tmux
        finally:
            subprocess.run(["tmux", "-S", socket, "kill-server"], capture_output=True)


@pytest.mark.parametrize("connector_owned", [False, True])
def test_exited_terminal_is_closed_without_touching_prefix_neighbor(
    terminal_resource, connector_owned
):
    home, work, socket, tmux = terminal_resource
    name = (
        "screen-123"
        if connector_owned
        else "cheese_"
        + subprocess.run(
            ["cksum"], input=str(work), text=True, capture_output=True, check=True
        ).stdout.split()[0]
    )
    tmux("new-session", "-d", "-s", name, "sh", "-c", "read answer")
    tmux("new-session", "-d", "-s", name + "-neighbor", "sleep", "60")
    if connector_owned:
        tmux(
            "set-option",
            "-t",
            "=" + name + ":",
            "@cheese-screen",
            json.dumps(
                {
                    "sid": name,
                    "env": {
                        "CHEESE_PROJECT": home.parent.name,
                        "CHEESE_RESOURCE_ID": home.name,
                    },
                }
            ),
        )
    (home / ".cheese/environment-session.json").write_text(json.dumps([socket, name]))
    tmux("send-keys", "-t", "=" + name + ":", "Enter")
    wait_for(
        lambda: (
            tmux("display-message", "-p", "-t", "=" + name + ":", "#{pane_dead}") == "1"
        )
    )
    with (home / "lock").open("w") as lock:
        cleanup.request_exit(home, work, lock.fileno())
        cleanup.request_exit(home, work, lock.fileno())
    assert tmux("list-sessions", "-F", "#{session_name}") == name + "-neighbor"


def test_exit_targets_live_pane_after_the_original_pane_has_exited(terminal_resource):
    home, work, socket, tmux = terminal_resource
    name = (
        "cheese_"
        + subprocess.run(
            ["cksum"], input=str(work), text=True, capture_output=True, check=True
        ).stdout.split()[0]
    )
    tmux("new-session", "-d", "-s", name, "sh", "-c", "read answer")
    tmux("send-keys", "-t", "=" + name + ":", "Enter")
    wait_for(
        lambda: (
            tmux("display-message", "-p", "-t", "=" + name + ":", "#{pane_dead}") == "1"
        )
    )
    received = home / "received"
    # A launcher stands in for the pane's program: asked to stop, it says so
    # and leaves, the way the real one stops its runner and exits.
    tmux(
        "new-window",
        "-t",
        "=" + name + ":",
        "sh",
        "-c",
        "trap 'printf TERM > \"$1\"; exit 0' TERM; while :; do sleep 0.1; done",
        "sh",
        str(received),
    )
    (home / ".cheese/environment-session.json").write_text(json.dumps([socket, name]))
    with (home / "lock").open("w") as lock:
        with pytest.raises(RuntimeError, match="waiting for the agent"):
            cleanup.request_exit(home, work, lock.fileno())
        wait_for(lambda: received.exists() and received.read_text() == "TERM")
        wait_for(
            lambda: all(
                line == "1"
                for line in tmux(
                    "list-panes", "-s", "-t", "=" + name + ":", "-F", "#{pane_dead}"
                ).splitlines()
            )
        )
        cleanup.request_exit(home, work, lock.fileno())


def _opened(pid: int, path: str) -> bool:
    """Whether process ``pid`` has ``path`` open. A descriptor it closes while
    its list is read (Python opens and closes files as it starts) is one it
    does not hold."""
    for fd in os.scandir(f"/proc/{pid}/fd"):
        try:
            if os.readlink(fd.path) == path:
                return True
        except FileNotFoundError:
            continue
    return False


def wait_for(predicate):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("fixture did not reach the expected process state")


@pytest.mark.parametrize("task_layout", [False, True])
def test_stop_lock_survives_parent_death_and_late_retry_is_read_only(
    tmp_path, task_layout
):
    project, resource, operation = (str(uuid.uuid4()) for _ in range(3))
    home, work = cleanup.resource_paths(tmp_path, project, resource)
    for name in (".claude", ".cheese"):
        (home / name).mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True)
    socket = tmp_path / "tmux.sock"
    socket.touch()
    checksum = (
        subprocess.run(
            ["cksum"],
            input=str(home / "room" if task_layout else work).encode(),
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .split()[0]
    )
    (home / ".cheese/environment-session.json").write_text(
        json.dumps([str(socket), "cheese_" + checksum])
    )
    binary = tmp_path / "bin"
    binary.mkdir()
    tmux = binary / "tmux"
    tmux.write_text(
        f"#!{sys.executable}\n"
        + """import os, sys, time
from pathlib import Path
root = Path(os.environ["HOME"])
if "has-session" in sys.argv:
    sys.exit(1 if (root / "delivered").exists() else 0)
if "list-panes" in sys.argv:
    print("%0 0 4242")
    sys.exit(0)
"""
    )
    tmux.chmod(0o755)
    # The stop request is the signal to the pane's program, sent by a child
    # that holds the stop lock; this one takes its time about it.
    kill = binary / "kill"
    kill.write_text(
        f"#!{sys.executable}\n"
        + """import os, time
from pathlib import Path
root = Path(os.environ["HOME"])
(root / "started").write_text(str(os.getpid()))
while not (root / "release").exists():
    time.sleep(0.01)
with (root / "delivered").open("a") as output:
    output.write("stop\\n")
"""
    )
    kill.chmod(0o755)
    lsof = binary / "lsof"
    lsof.write_text("#!/bin/sh\nexit 1\n")
    lsof.chmod(0o755)
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "PATH": str(binary) + os.pathsep + os.environ["PATH"],
    }
    command = [
        sys.executable,
        cleanup.__file__,
        "prepare",
        project,
        resource,
        operation,
        "-",
    ]
    receipt = tmp_path / ".cheese/cleanup" / operation / (resource + ".ready")
    with (tmp_path / "process.log").open("wb") as log:
        first = subprocess.Popen(command, env=env, stdout=log, stderr=log)
        second = None
        try:
            wait_for(lambda: (tmp_path / "started").exists())
            first.kill()
            first.wait(timeout=5)
            second = subprocess.Popen(command, env=env, stdout=log, stderr=log)
            time.sleep(0.15)
            assert second.poll() is None and not receipt.exists()
            (tmp_path / "release").touch()
            assert second.wait(timeout=5) == 0
            assert receipt.read_text() == "ready\n"
            assert (tmp_path / "delivered").read_text() == "stop\n"
            # An old prepare arriving after a new session started must do nothing.
            subprocess.run(
                command, env=env, stdout=log, stderr=log, check=True, timeout=5
            )
            assert (tmp_path / "delivered").read_text() == "stop\n"
        finally:
            (tmp_path / "release").touch()
            for process in (first, second):
                if process is not None and process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)


def test_a_room_that_will_not_leave_is_ended_once_the_grace_has_run_out(tmp_path):
    """An archived room whose processes ignore the polite request is ended.

    Before the grace, prepare refuses with the same "still has processes"
    it always did, and the process lives on. After it, prepare ends the
    process and completes — the process here has a cwd inside the room and
    handles nothing, the way a dev server an agent left behind does.
    """
    project, resource, operation = (str(uuid.uuid4()) for _ in range(3))
    home, work = cleanup.resource_paths(tmp_path, project, resource)
    for name in (".claude", ".cheese"):
        (home / name).mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True)
    squatter = subprocess.Popen(["sleep", "300"], cwd=work)
    command = [
        sys.executable,
        cleanup.__file__,
        "prepare",
        project,
        resource,
        operation,
        "-",
    ]
    receipt = tmp_path / ".cheese/cleanup" / operation / (resource + ".ready")
    try:
        refused = subprocess.run(
            command,
            env={
                **os.environ,
                "HOME": str(tmp_path),
                "CHEESE_CLEANUP_FORCE_AFTER_S": "3600",
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert refused.returncode != 0 and "still has processes" in refused.stderr
        assert squatter.poll() is None and not receipt.exists()
        ended = subprocess.run(
            command,
            env={
                **os.environ,
                "HOME": str(tmp_path),
                "CHEESE_CLEANUP_FORCE_AFTER_S": "0",
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert ended.returncode == 0, ended.stderr
        assert receipt.read_text() == "ready\n"
        assert squatter.wait(timeout=5) != 0
    finally:
        if squatter.poll() is None:
            squatter.kill()
            squatter.wait(timeout=5)


def _sleeper(cwd, *args):
    return subprocess.Popen([sys.executable, "-c", *args], cwd=cwd)


def _stop(*processes):
    for process in processes:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=5)


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="reads /proc")
def test_a_room_is_ended_on_a_machine_without_lsof(tmp_path, monkeypatch):
    """A Linux machine need not have lsof (the Debian cloud image behind the VM
    offering has none), and what still holds a room is found and ended all the
    same: a process working inside it, one holding a file of it open, and one
    that only has a file of it mapped. A process in the room's neighbour, whose
    name merely starts the same, is left alone."""
    project, resource = str(uuid.uuid4()), str(uuid.uuid4())
    home, work = cleanup.resource_paths(tmp_path, project, resource)
    home.mkdir(parents=True)
    work.mkdir(parents=True)
    (home / "log").write_text("")
    (home / "lib").write_bytes(b"x" * 4096)
    neighbour = home.parent / (home.name + "-other")
    neighbour.mkdir()
    sleep = "import time; time.sleep(300)"
    working = _sleeper(work, sleep)
    holding = _sleeper(tmp_path, f"f = open({str(home / 'log')!r}); {sleep}")
    mapping = _sleeper(
        tmp_path,
        "import mmap, time\n"
        f"with open({str(home / 'lib')!r}, 'rb') as f:\n"
        # trackfd=False: the mapping alone holds the file, no descriptor.
        "    m = mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ, trackfd=False)\n"
        "time.sleep(300)",
    )
    beside = _sleeper(neighbour, sleep)
    empty = tmp_path / "bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    room = [home, work]
    try:
        wait_for(
            lambda: (
                {working.pid, holding.pid, mapping.pid} <= set(cleanup.holders(room))
            )
        )
        assert beside.pid not in cleanup.holders(room)
        with pytest.raises(cleanup.StillRunning):
            cleanup.check_no_writers(room)

        cleanup.end_holders(room)

        for process in (working, holding, mapping):
            assert process.wait(timeout=15) != 0
        assert beside.poll() is None, "the neighbour's process was ended"
        cleanup.check_no_writers(room)
    finally:
        _stop(working, holding, mapping, beside)


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="reads /proc")
def test_a_process_that_sees_the_room_elsewhere_still_holds_it(tmp_path):
    """A process in a mount namespace of its own can see the room under another
    name (a private session works in it as `/work`); it holds the room all the
    same."""
    home, work = cleanup.resource_paths(tmp_path, str(uuid.uuid4()), str(uuid.uuid4()))
    work.mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.mkdir()
    probe = subprocess.run(["unshare", "-rm", "true"], capture_output=True, text=True)
    if probe.returncode != 0:
        pytest.skip("no unprivileged mount namespaces here")
    elsewhere = subprocess.Popen(
        [
            "unshare",
            "-rm",
            "sh",
            "-c",
            f"mount --bind {work} {alias} && cd {alias} && exec sleep 300",
        ]
    )
    try:
        # unshare and sh both exec, so the sleep keeps the pid started here.
        wait_for(lambda: elsewhere.pid in cleanup.holders([home, work]))
    finally:
        _stop(elsewhere)


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="reads /proc")
def test_a_directory_the_room_swaps_for_a_link_leads_nowhere(tmp_path, monkeypatch):
    """What is inside the room is the room's to change while it is walked. A
    directory swapped for a link to somewhere else once its parent was listed
    must not make whatever is there part of the room — or every process with
    something of it open one to end."""
    home, work = cleanup.resource_paths(tmp_path, str(uuid.uuid4()), str(uuid.uuid4()))
    (work / "a").mkdir(parents=True)
    outside = tmp_path / "outside"
    (outside / "inner").mkdir(parents=True)
    bystander = _sleeper(outside / "inner", "import time; time.sleep(300)")
    listed = os.scandir

    def swapping(path):
        entries = list(listed(path))
        if (work / "a").is_dir() and not (work / "a").is_symlink():
            (work / "a").rename(work / "a.moved")
            (work / "a").symlink_to(outside)
        return iter(entries)

    try:
        monkeypatch.setattr(os, "scandir", swapping)
        index = cleanup.proc_index([work])
        monkeypatch.setattr(os, "scandir", listed)
        place = (outside / "inner").stat()
        assert (place.st_dev, place.st_ino) not in index
        assert bystander.pid not in cleanup.proc_holders([work], index)
    finally:
        _stop(bystander)


def _short_room():
    """A room whose path leaves a socket inside it within the 108 bytes a
    unix socket's name may have; `tmp_path` alone is longer than that."""
    return Path(tempfile.mkdtemp(prefix="r", dir="/tmp"))


_LISTEN = (
    "import os, socket, sys, time\n"
    "s = socket.socket(socket.AF_UNIX)\n"
    "s.bind(sys.argv[1])\n"
    "s.listen()\n"
    "os.chdir('/')\n"
    "time.sleep(300)\n"
)


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="reads /proc")
def test_a_process_whose_only_hold_is_a_socket_it_listens_on_holds_the_room():
    """gpg-agent with its home in the room works from `/` and holds nothing of
    the room but the socket it listens on there; it holds the room, and is
    ended with it, as lsof had it."""
    room = _short_room()
    listening = subprocess.Popen(
        [sys.executable, "-c", _LISTEN, str(room / "S.agent")], cwd="/"
    )
    try:
        wait_for(lambda: (room / "S.agent").exists())
        wait_for(lambda: listening.pid in cleanup.holders([room]))
        with pytest.raises(cleanup.StillRunning):
            cleanup.check_no_writers([room])
        cleanup.end_holders([room])
        assert listening.wait(timeout=15) != 0
        cleanup.check_no_writers([room])
    finally:
        _stop(listening)
        shutil.rmtree(room, ignore_errors=True)


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="reads /proc")
def test_a_sandboxed_process_listening_in_the_room_under_another_name_holds_it():
    """A sandbox has its own network and mount namespaces and names the room
    differently; a socket it listens on in the room holds the room all the
    same."""
    probe = subprocess.run(["unshare", "-rmn", "true"], capture_output=True)
    if probe.returncode != 0:
        pytest.skip("no unprivileged namespaces here")
    room = _short_room()
    alias = _short_room()
    sandboxed = subprocess.Popen(
        [
            "unshare",
            "-rmn",
            "sh",
            "-c",
            f'mount --bind {room} {alias} && exec "$0" -c "$1" {alias}/S',
            sys.executable,
            _LISTEN,
        ],
        cwd="/",
    )
    try:
        wait_for(lambda: (room / "S").exists())
        wait_for(lambda: sandboxed.pid in cleanup.holders([room]))
    finally:
        _stop(sandboxed)
        shutil.rmtree(room, ignore_errors=True)
        shutil.rmtree(alias, ignore_errors=True)


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="reads /proc")
def test_a_room_too_deep_to_walk_is_never_taken_for_one_nothing_holds(tmp_path):
    """A room nested deeper than the walk has descriptors for is refused, not
    reported free while a process holds a file at its bottom."""
    import resource

    home, work = cleanup.resource_paths(tmp_path, str(uuid.uuid4()), str(uuid.uuid4()))
    work.mkdir(parents=True)
    depth = 300
    descriptor = os.open(work, os.O_RDONLY)
    for _ in range(depth):
        os.mkdir("d", dir_fd=descriptor)
        inner = os.open("d", os.O_RDONLY, dir_fd=descriptor)
        os.close(descriptor)
        descriptor = inner
    os.close(descriptor)
    leaf = str(work / "/".join(["d"] * depth) / "leaf")
    Path(leaf).write_text("")
    holding = _sleeper(tmp_path, f"f = open({leaf!r}); import time; time.sleep(300)")
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    try:
        wait_for(lambda: _opened(holding.pid, leaf))
        resource.setrlimit(
            resource.RLIMIT_NOFILE, (len(os.listdir("/proc/self/fd")) + 100, hard)
        )
        try:
            found = cleanup.holders([home, work])
        except RuntimeError:
            found = None
        finally:
            resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
        assert found is None or holding.pid in found
    finally:
        _stop(holding)


#: A FUSE mount whose daemon never answers: this process mounts it, holds a
#: descriptor on it, and never reads a request off /dev/fuse. Run inside a
#: user and mount namespace of its own, so no privilege is needed.
_HUNG_MOUNT = (
    "import ctypes, os, sys, time\n"
    "device = os.open('/dev/fuse', os.O_RDWR)\n"
    "options = f'fd={device},rootmode=40000,user_id=0,group_id=0'.encode()\n"
    "libc = ctypes.CDLL(None, use_errno=True)\n"
    "if libc.mount(b'hung', sys.argv[1].encode(), b'fuse', 0, options):\n"
    "    sys.exit(ctypes.get_errno())\n"
    "print(os.open(sys.argv[1], os.O_PATH), flush=True)\n"
    "time.sleep(300)\n"
)


@pytest.mark.skipif(
    not os.path.isdir("/proc") or not os.access("/dev/fuse", os.R_OK | os.W_OK),
    reason="mounts a FUSE filesystem",
)
def test_a_mount_that_stopped_answering_does_not_hold_up_the_scan(tmp_path):
    """Some process on the machine has a file open on a mount whose server has
    stopped answering (a FUSE daemon that is stuck). Finding what holds a room
    elsewhere still finishes."""
    probe = subprocess.run(["unshare", "-rm", "true"], capture_output=True)
    if probe.returncode != 0:
        pytest.skip("no unprivileged namespaces here")
    room = tmp_path / "room"
    room.mkdir()
    mount = tmp_path / "hung"
    mount.mkdir()
    stuck = subprocess.Popen(
        ["unshare", "-rm", sys.executable, "-c", _HUNG_MOUNT, str(mount)],
        stdout=subprocess.PIPE,
        text=True,
    )
    answers = []
    try:
        held = stuck.stdout.readline().strip()
        assert held, f"the mount failed: exit {stuck.wait(timeout=5)}"
        scan = threading.Thread(
            target=lambda: answers.append(cleanup.holders([room])), daemon=True
        )
        scan.start()
        scan.join(timeout=10)
        assert answers == [[]], "the scan waited on the mount that stopped answering"
    finally:
        # Ending the daemon aborts its mount, releasing anything waiting on it.
        _stop(stuck)


#: The seccomp filter some container runtimes install: statx refused with
#: EPERM, everything else allowed. Installed after the imports, which stat.
_REFUSE_STATX = (
    "import ctypes, json, os, sys, struct\n"
    "from pathlib import Path\n"
    "from app.domain.agent import resource_cleanup as cleanup\n"
    "number = int(sys.argv[2])\n"
    "program = b''.join(struct.pack('=HBBI', *op) for op in (\n"
    "    (0x20, 0, 0, 0), (0x15, 0, 1, number),\n"
    "    (0x06, 0, 0, 0x00050000 | 1), (0x06, 0, 0, 0x7FFF0000)))\n"
    "code = ctypes.create_string_buffer(program)\n"
    "class Program(ctypes.Structure):\n"
    "    _fields_ = [('len', ctypes.c_ushort), ('filter', ctypes.c_void_p)]\n"
    "fprog = Program(4, ctypes.addressof(code))\n"
    "libc = ctypes.CDLL(None, use_errno=True)\n"
    "assert libc.prctl(38, 1, 0, 0, 0) == 0\n"
    "assert libc.prctl(22, 2, ctypes.byref(fprog), 0, 0) == 0\n"
    "try:\n"
    "    print(json.dumps(cleanup.holders([Path(sys.argv[1])])))\n"
    "except RuntimeError as refusal:\n"
    "    print(json.dumps(str(refusal)))\n"
)
_STATX_CALL = {"x86_64": 332, "aarch64": 291}


@pytest.mark.skipif(
    not os.path.isdir("/proc") or os.uname().machine not in _STATX_CALL,
    reason="installs a seccomp filter by syscall number",
)
def test_a_machine_that_refuses_the_lookup_is_never_told_the_room_is_free(tmp_path):
    """Where every lookup of a process's files is refused (a seccomp profile
    that answers statx with EPERM), the scan refuses too: a room with a process
    working in it is never reported as held by nothing."""
    room = tmp_path / "room"
    room.mkdir()
    working = _sleeper(room, "import time; time.sleep(300)")
    try:
        wait_for(lambda: os.path.samefile(f"/proc/{working.pid}/cwd", room))
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                _REFUSE_STATX,
                str(room),
                str(_STATX_CALL[os.uname().machine]),
            ],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": str(Path(cleanup.__file__).parents[3])},
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        answer = json.loads(result.stdout)
        assert answer != [], "the room was reported free"
        assert isinstance(answer, str) or working.pid in answer
    finally:
        _stop(working)


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="reads /proc")
def test_a_link_the_room_holds_to_a_file_elsewhere_leads_nowhere(tmp_path):
    """A file of the room swapped for a link to a file elsewhere does not make
    that file part of the room, nor the process that has it open a holder."""
    home, work = cleanup.resource_paths(tmp_path, str(uuid.uuid4()), str(uuid.uuid4()))
    work.mkdir(parents=True)
    outside = tmp_path / "outside.log"
    outside.write_text("")
    (work / "log").write_text("")
    (work / "log").unlink()
    (work / "log").symlink_to(outside)
    bystander = _sleeper(
        tmp_path, f"f = open({str(outside)!r}); import time; time.sleep(300)"
    )
    try:
        wait_for(
            lambda: any(
                os.readlink(fd.path) == str(outside)
                for fd in os.scandir(f"/proc/{bystander.pid}/fd")
            )
        )
        index = cleanup.proc_index([work])
        place = outside.stat()
        assert (place.st_dev, place.st_ino) not in index
        assert bystander.pid not in cleanup.proc_holders([work], index)
    finally:
        _stop(bystander)


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="reads /proc")
def test_a_directory_two_levels_down_swapped_for_a_link_leads_nowhere(
    tmp_path, monkeypatch
):
    """The same holds below the room's first level: a directory inside one of
    its directories, swapped for a link once its parent was listed, leads
    nowhere."""
    home, work = cleanup.resource_paths(tmp_path, str(uuid.uuid4()), str(uuid.uuid4()))
    (work / "a" / "b").mkdir(parents=True)
    outside = tmp_path / "outside"
    (outside / "inner").mkdir(parents=True)
    bystander = _sleeper(outside / "inner", "import time; time.sleep(300)")
    listed = os.scandir
    first = (work / "a").stat()

    def swapping(path):
        entries = list(listed(path))
        here = os.stat(path)
        if (here.st_dev, here.st_ino) == (first.st_dev, first.st_ino):
            (work / "a" / "b").rename(work / "a" / "b.moved")
            (work / "a" / "b").symlink_to(outside)
        return iter(entries)

    try:
        monkeypatch.setattr(os, "scandir", swapping)
        index = cleanup.proc_index([work])
        monkeypatch.setattr(os, "scandir", listed)
        assert (work / "a" / "b").is_symlink(), "the swap did not happen"
        place = (outside / "inner").stat()
        assert (place.st_dev, place.st_ino) not in index
        assert bystander.pid not in cleanup.proc_holders([work], index)
    finally:
        _stop(bystander)


def test_a_safety_refusal_is_never_overruled_by_time(tmp_path):
    """Only "still running" ages into force; a socket of another user does not."""
    project, resource, operation = (str(uuid.uuid4()) for _ in range(3))
    home, work = cleanup.resource_paths(tmp_path, project, resource)
    for name in (".claude", ".cheese"):
        (home / name).mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True)
    (home / ".cheese/environment-session.json").write_text(
        json.dumps(["/dev/null", "cheese_0"])
    )
    refused = subprocess.run(
        [
            sys.executable,
            cleanup.__file__,
            "prepare",
            project,
            resource,
            operation,
            "-",
        ],
        env={**os.environ, "HOME": str(tmp_path), "CHEESE_CLEANUP_FORCE_AFTER_S": "0"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert refused.returncode != 0
    assert "owned by another user" in refused.stderr
    assert not (
        tmp_path / ".cheese/cleanup" / operation / (resource + ".ready")
    ).exists()


def run_cleanup(machine_home, action, project, resource, room="-"):
    return subprocess.run(
        [
            sys.executable,
            cleanup.__file__,
            action,
            project,
            resource,
            str(uuid.uuid4()),
            room,
        ],
        env={**os.environ, "HOME": str(machine_home)},
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.fixture
def room_home(tmp_path):
    """A room's home on the session host, with a main and a subagent transcript."""
    project, resource, room = (str(uuid.uuid4()) for _ in range(3))
    home, _work = cleanup.resource_paths(tmp_path, project, resource)
    sessions = home / ".claude/projects/-room"
    (sessions / "77d3f6bc/subagents").mkdir(parents=True)
    (sessions / "77d3f6bc.jsonl").write_bytes(b'{"main":1}\n')
    (sessions / "77d3f6bc/subagents/agent-a.jsonl").write_bytes(b'{"sub":1}\n')
    archive = cleanup.retained_transcripts(tmp_path, project, room, resource)
    return project, resource, room, home, archive


def archived_files(archive):
    with tarfile.open(archive) as bundle:
        return {
            member.name: bundle.extractfile(member).read()
            for member in bundle.getmembers()
            if member.isfile()
        }


def test_removal_keeps_the_rooms_transcripts_compressed_on_the_host(
    tmp_path, room_home
):
    project, resource, room, home, archive = room_home
    removed = run_cleanup(tmp_path, "remove", project, resource, room)
    assert removed.returncode == 0, removed.stderr
    assert not home.exists()
    assert archive.stat().st_mode & 0o777 == 0o600
    assert archived_files(archive) == {
        "projects/-room/77d3f6bc.jsonl": b'{"main":1}\n',
        "projects/-room/77d3f6bc/subagents/agent-a.jsonl": b'{"sub":1}\n',
    }


def test_a_retried_removal_keeps_the_transcripts_the_first_attempt_archived(
    tmp_path, room_home
):
    """A removal that died partway, after `.claude` was gone but before the
    rest of the home was, is tried again; the archive the first attempt wrote
    is the only copy of the Claude Code sessions, and it stays."""
    project, resource, room, home, archive = room_home
    pi = tmp_path / ".cheese/harness" / project / resource / "pi/seat-b/sessions"
    pi.mkdir(parents=True)
    (pi / "s2.jsonl").write_bytes(b'{"pi":1}\n')
    assert run_cleanup(tmp_path, "remove", project, resource, room).returncode == 0
    first = archived_files(archive)
    # What the first attempt left behind had it stopped inside the home's
    # removal: the home without its `.claude`, the harness state untouched.
    (home / ".cache").mkdir(parents=True)
    (home / ".cache/left.txt").write_bytes(b"x")

    retried = run_cleanup(tmp_path, "remove", project, resource, room)
    assert retried.returncode == 0, retried.stderr
    assert archived_files(archive) == first
    assert "projects/-room/77d3f6bc.jsonl" in first


def test_a_room_with_no_home_on_the_session_host_keeps_its_harness_sessions(
    tmp_path,
):
    """A Codex or pi room's seats leave no room home on the session host, only
    their harness state; their sessions are archived all the same."""
    project, resource, room = (str(uuid.uuid4()) for _ in range(3))
    codex = tmp_path / ".cheese/harness" / project / resource / "codex/seat-a/codex"
    (codex / "sessions/2026/10/19").mkdir(parents=True)
    (codex / "sessions/2026/10/19/rollout-1.jsonl").write_bytes(b'{"codex":1}\n')
    removed = run_cleanup(tmp_path, "remove", project, resource, room)
    assert removed.returncode == 0, removed.stderr
    archive = cleanup.retained_transcripts(tmp_path, project, room, resource)
    assert archived_files(archive) == {
        "codex/seat-a/codex/sessions/2026/10/19/rollout-1.jsonl": b'{"codex":1}\n'
    }


def test_a_link_in_the_transcripts_is_kept_as_a_link_and_never_followed(
    tmp_path, room_home
):
    project, resource, room, home, archive = room_home
    outside = tmp_path / "elsewhere/secret.jsonl"
    outside.parent.mkdir()
    outside.write_bytes(b"SECRET-OUTSIDE-THE-HOME\n")
    (home / ".claude/projects/-room/linked.jsonl").symlink_to(outside)
    removed = run_cleanup(tmp_path, "remove", project, resource, room)
    assert removed.returncode == 0, removed.stderr
    assert b"SECRET-OUTSIDE-THE-HOME" not in gzip.decompress(archive.read_bytes())
    assert outside.read_bytes() == b"SECRET-OUTSIDE-THE-HOME\n"


def test_removal_on_a_device_that_keeps_no_transcripts_keeps_nothing(
    tmp_path, room_home
):
    project, resource, _room, home, _archive = room_home
    removed = run_cleanup(tmp_path, "remove", project, resource)
    assert removed.returncode == 0, removed.stderr
    assert not home.exists()
    assert not list(tmp_path.rglob("*.tar.gz"))


def test_expiry_deletes_only_that_generations_transcripts(tmp_path, room_home):
    project, resource, room, _home, archive = room_home
    assert run_cleanup(tmp_path, "remove", project, resource, room).returncode == 0
    # The same room, reopened and archived again: a second generation beside it.
    later = str(uuid.uuid4())
    later_home, _work = cleanup.resource_paths(tmp_path, project, later)
    (later_home / ".claude/projects/-room").mkdir(parents=True)
    (later_home / ".claude/projects/-room/new.jsonl").write_bytes(b"{}\n")
    assert run_cleanup(tmp_path, "remove", project, later, room).returncode == 0
    second = archive.with_name(later + ".tar.gz")
    assert second.exists()

    expired = run_cleanup(tmp_path, "expire", project, resource, room)
    assert expired.returncode == 0, expired.stderr
    assert not archive.exists()
    assert second.exists()
    assert run_cleanup(tmp_path, "expire", project, later, room).returncode == 0
    assert not archive.parent.parent.exists()
    # Expiring again, as a retried sweep would, finds nothing and succeeds.
    assert run_cleanup(tmp_path, "expire", project, later, room).returncode == 0


def test_transcripts_the_release_before_kept_are_expired_where_it_kept_them(
    tmp_path,
):
    """The release before kept an archived room's transcripts beside the
    rooms' homes. A cleanup still retaining them sends and expires them as
    ever: expiry leaves nothing of them on the machine."""
    project, resource, room = (str(uuid.uuid4()) for _ in range(3))
    former = tmp_path / ".cheese/transcripts" / project / room / f"{resource}.tar.gz"
    former.parent.mkdir(parents=True)
    former.write_bytes(b"kept by the release before")

    expired = run_cleanup(tmp_path, "expire", project, resource, room)

    assert expired.returncode == 0, expired.stderr
    assert not list(tmp_path.rglob("*.tar.gz"))


class _Killed(BaseException):
    """The process ended where it stood: nothing after it runs."""


def test_an_archive_moved_across_disks_arrives_whole_after_a_move_that_stopped(
    tmp_path, monkeypatch
):
    """The release before kept an archive under the machine's footprint, and
    the rooms' homes, where archives are kept now, are on another disk. The
    move is killed midway through copying; the next action that reads the
    archive finds all of it, and the former copy gone."""
    project, resource, room = (str(uuid.uuid4()) for _ in range(3))
    former = cleanup.retained_transcripts(
        tmp_path, project, room, resource, cleanup.FORMER_TRANSCRIPTS_ROOT
    )
    former.parent.mkdir(parents=True)
    kept = os.urandom(100_000)
    former.write_bytes(kept)
    rename, copyfile = os.rename, shutil.copyfile

    def across_disks(source, destination, *args, **kwargs):
        if Path(source) == former:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return rename(source, destination, *args, **kwargs)

    def killed_midway(source, destination, *args, **kwargs):
        Path(destination).write_bytes(Path(source).read_bytes()[:30_000])
        raise _Killed

    monkeypatch.setattr(os, "rename", across_disks)
    monkeypatch.setattr(shutil, "copyfile", killed_midway)
    with pytest.raises(_Killed):
        cleanup.kept_transcripts(tmp_path, project, room, resource)
    monkeypatch.setattr(shutil, "copyfile", copyfile)

    archive = cleanup.kept_transcripts(tmp_path, project, room, resource)

    assert archive.read_bytes() == kept
    assert not former.exists()


@pytest.mark.parametrize("name", ["cheese-preview", "cheese-tunnel"])
@pytest.mark.parametrize("has_executor", [False, True])
def test_resource_helpers_stop_even_without_an_executor(tmp_path, name, has_executor):
    resource = str(uuid.uuid4())
    home = tmp_path / resource
    directory = home / ".cheese"
    directory.mkdir(parents=True)
    helper = directory / (name + ".py")
    ready = directory / "ready"
    helper.write_text(
        "import sys, time\nfrom pathlib import Path\n"
        "Path(sys.argv[1]).touch()\ntime.sleep(60)\n"
    )
    if has_executor:
        (directory / "execution-owner.json").write_text(
            json.dumps({"resource": resource})
        )
        runtime = directory / "remote-execution/runtime.py"
        runtime.parent.mkdir()
        runtime.write_text("def socket_path(state):\n    return state / 'absent'\n")
    process = subprocess.Popen([sys.executable, str(helper), str(ready)])
    unrelated = subprocess.Popen(["sleep", "60"])
    try:
        wait_for(ready.exists)
        marker = directory / (name + ".pid")
        marker.write_text(str(unrelated.pid))
        cleanup.stop_executor(home, resource)
        assert unrelated.poll() is None
        assert process.poll() is None
        marker.write_text(str(process.pid))
        cleanup.stop_executor(home, resource)
        assert process.wait(timeout=5) != 0
        assert unrelated.poll() is None
        cleanup.stop_executor(home, resource)
    finally:
        for child in (process, unrelated):
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)


def test_a_home_restored_onto_a_fresh_host_stops_with_nothing_running(tmp_path):
    """A sandbox's home comes back from its archive with its links into the
    release it last ran from, but the fresh host never staged that release and
    the room has not been prepared there yet. Putting it to sleep must succeed:
    no executor of it can be running on this host."""
    resource = str(uuid.uuid4())
    home = tmp_path / resource
    directory = home / ".cheese"
    (directory / "remote-execution").mkdir(parents=True)
    (directory / "execution-owner.json").write_text(json.dumps({"resource": resource}))
    gone = tmp_path / ".cheese/executor-releases" / ("0" * 64)
    (directory / "remote-execution/runtime.py").symlink_to(
        gone / "remote-execution/runtime.py"
    )

    cleanup.stop_executor(home, resource)


def test_each_seats_tunnel_helper_stops_with_its_room(tmp_path):
    """A room seats several agents, each with its own tunnel helper whose pid
    file is in that seat's directory. Closing the room stops every one."""
    resource = str(uuid.uuid4())
    home = tmp_path / resource
    directory = home / ".cheese"
    directory.mkdir(parents=True)
    helper = directory / "cheese-tunnel.py"
    helper.write_text(
        "import sys, time\nfrom pathlib import Path\n"
        "Path(sys.argv[1]).touch()\ntime.sleep(60)\n"
    )
    processes = []
    try:
        for seat in ("aaaa", "bbbb"):
            seat_dir = directory / "seats" / seat
            seat_dir.mkdir(parents=True)
            ready = seat_dir / "ready"
            process = subprocess.Popen([sys.executable, str(helper), str(ready)])
            processes.append(process)
            wait_for(ready.exists)
            (seat_dir / "cheese-tunnel.pid").write_text(str(process.pid))

        cleanup.stop_executor(home, resource)

        for process in processes:
            assert process.wait(timeout=5) != 0
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)


def test_teardown_stops_the_executor_a_previous_root_installed(tmp_path):
    """Closing a room reads what preparing it wrote.

    A room prepared before the platform moved its own files still has its
    executor, and every marker describing it, where that launcher put them —
    nothing moves them until the room is prepared again, and a room being torn
    down never will be. Reading only the current root answers "this room never
    had an executor", and that answer is acted on: the detached daemon is left
    running under a home that is then deleted out from under it, and the private
    seat it holds is never released.
    """
    resource = str(uuid.uuid4())
    home = tmp_path / resource
    previous = home / ".claude"
    (previous / "remote-execution").mkdir(parents=True)
    (previous / "executor").mkdir()
    (previous / "executor/socket").touch()
    (previous / "execution-owner.json").write_text(json.dumps({"resource": resource}))
    (previous / "remote-target.json").write_text(
        json.dumps({"kind": "device", "resource_id": resource})
    )
    asked = tmp_path / "asked-to-stop.json"
    (previous / "remote-execution/runtime.py").write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "def socket_path(state):\n"
        "    return Path(state) / 'socket'\n"
        "if __name__ == '__main__':\n"
        f"    json.dump(sys.argv[1:], open({str(asked)!r}, 'w'))\n"
    )

    # Not a room that never had one — which is what decides three branches.
    assert cleanup.session_target(home, resource)["kind"] == "device"
    cleanup.stop_executor(home, resource)

    assert json.loads(asked.read_text()) == [
        "stop",
        "--state",
        str(previous / "executor"),
    ]


def test_teardown_reads_the_current_root_when_a_room_has_moved(tmp_path):
    """A migrated room has leftovers under both. What is running decides."""
    resource = str(uuid.uuid4())
    home = tmp_path / resource
    (home / ".claude/remote-execution").mkdir(parents=True)
    for name in (".cheese", ".claude"):
        (home / name / "executor").mkdir(parents=True, exist_ok=True)
    (home / ".cheese/remote-target.json").write_text(
        json.dumps({"kind": "private", "topic": resource})
    )
    (home / ".claude/remote-target.json").write_text(
        json.dumps({"kind": "private", "topic": str(uuid.uuid4())})
    )

    assert cleanup.session_target(home, resource)["topic"] == resource


def test_teardown_reads_a_target_a_seat_kept_in_its_own_directory(tmp_path):
    """A seat's target is written into the seat (`place.seat_dir`), so the
    teardown has to read there too.

    Reading only the room's own directory answers "this room never had an
    executor" for a room whose every session installed one, and that answer is
    acted on: the detached daemon is left running under a home that is then
    deleted out from under it, and the private container it holds is never
    released — the leak the room-level read exists to prevent.
    """
    resource = str(uuid.uuid4())
    home = tmp_path / resource
    seat = home / ".cheese/seats/4b9f7d802648"
    (seat / "remote-execution").mkdir(parents=True)
    (seat / "remote-target.json").write_text(
        json.dumps({"kind": "device", "resource_id": resource})
    )

    target = cleanup.session_target(home, resource)
    assert target is not None and target["kind"] == "device"
    with pytest.raises(RuntimeError, match="another resource generation"):
        cleanup.session_target(home, str(uuid.uuid4()))


def test_a_private_chats_container_is_released_out_of_the_seat_that_holds_it(
    tmp_path,
):
    """The helper is read out of the installation the target came from.

    A seat keeps its own copy of the release (the launcher writes it into the
    seat that owns the session) and the room level keeps none, so reading the
    room level raised FileNotFoundError, the release never ran, and the private
    container stayed on the machine holding its scratch for good — the leak
    `target_markers` reads seats to prevent.
    """
    project, resource = str(uuid.uuid4()), str(uuid.uuid4())
    home, _work = cleanup.resource_paths(tmp_path, project, resource)
    seat = home / ".cheese/seats/4b9f7d802648"
    (seat / "remote-execution").mkdir(parents=True)
    (seat / "remote-target.json").write_text(
        json.dumps({"kind": "private", "topic": resource})
    )
    asked = tmp_path / "asked-to-release.json"
    (seat / "remote-execution/private.py").write_text(
        "import json\n"
        "from pathlib import Path\n"
        "def release(config):\n"
        f"    Path({str(asked)!r}).write_text(json.dumps(config))\n"
    )

    removed = run_cleanup(tmp_path, "remove", project, resource)

    assert removed.returncode == 0, removed.stderr
    assert json.loads(asked.read_text()) == {"kind": "private", "topic": resource}
    assert not home.exists()


def test_private_cleanup_rejects_another_generation(tmp_path):
    resource = str(uuid.uuid4())
    marker = tmp_path / ".cheese/remote-target.json"
    marker.parent.mkdir()
    marker.write_text(json.dumps({"kind": "private", "topic": resource}))
    assert cleanup.session_target(tmp_path, resource)["topic"] == resource
    with pytest.raises(RuntimeError, match="another resource generation"):
        cleanup.session_target(tmp_path, str(uuid.uuid4()))


def test_removal_deletes_a_home_whatever_was_not_pushed(tmp_path):
    """A room's cleanup gives its sessions one checkpoint before it gets here,
    and every turn left a snapshot: nothing on the machine holds the home."""
    project, resource = str(uuid.uuid4()), str(uuid.uuid4())
    home, _work = cleanup.resource_paths(tmp_path, project, resource)
    task = home / ".cheese/tasks" / str(uuid.uuid4())
    task.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(task)], check=True)
    (task / "source.py").write_text("work in progress")
    subprocess.run(["git", "init", "-q", str(home / "room")], check=True)
    (home / "room/notes.md").write_text("unfinished research")

    removed = run_cleanup(tmp_path, "remove", project, resource)

    assert removed.returncode == 0, removed.stderr
    assert not home.exists()


def test_removal_deletes_a_rooms_home_on_a_windows_machine(tmp_path):
    """Windows is a platform people enrol their machines on, and its Python
    has no uids: a room archived off such a machine is removed there all the
    same. Run as that Python would run it."""
    project, resource = str(uuid.uuid4()), str(uuid.uuid4())
    home, work = cleanup.resource_paths(tmp_path, project, resource)
    (home / ".claude").mkdir(parents=True)
    (home / ".claude/settings.json").write_text("{}")
    work.mkdir(parents=True)
    as_windows = (
        # The standard library it imports is loaded as this system's first:
        # only the script itself is to see Windows.
        "import os, runpy, shutil, subprocess, sys, tarfile, urllib.request\n"
        "for name in ('getuid', 'geteuid', 'getgid', 'getegid'):\n"
        "    delattr(os, name)\n"
        "sys.platform = 'win32'\n"
        "sys.argv = sys.argv[1:]\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )

    removed = subprocess.run(
        [
            sys.executable,
            "-c",
            as_windows,
            cleanup.__file__,
            "remove",
            project,
            resource,
            str(uuid.uuid4()),
            "-",
        ],
        env={**os.environ, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert removed.returncode == 0, removed.stderr
    assert not home.exists() and not work.exists()


class _Bucket:
    """A presigned PUT URL's other end: what it was sent, and its answer."""

    def __init__(self, status=200):
        received = self.received = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_PUT(self):
                length = int(self.headers["Content-Length"])
                received.append(self.rfile.read(length))
                self.send_response(status)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/kept.tar.gz?sig=x"

    def close(self):
        self.server.shutdown()


@pytest.fixture
def bucket():
    answering = _Bucket()
    yield answering
    answering.close()


def keep_room(machine_home, project, resource, url):
    return subprocess.run(
        [sys.executable, cleanup.__file__, "keep-room", project, resource, "-", "-"],
        # The bucket here is on loopback, past any proxy the environment names.
        env={
            **os.environ,
            "HOME": str(machine_home),
            "CHEESE_KEEP_URL": url,
            "no_proxy": "*",
        },
        capture_output=True,
        text=True,
        timeout=60,
    )


def _old_room(tmp_path):
    project, resource = str(uuid.uuid4()), str(uuid.uuid4())
    home, _work = cleanup.resource_paths(tmp_path, project, resource)
    (home / "room/memory").mkdir(parents=True)
    (home / "room/memory/notes.md").write_text("365 notes")
    (home / "room/deck.pptx").write_bytes(b"PK slides")
    return project, resource, home


def test_an_old_rooms_files_are_sent_to_the_bucket_as_they_are(tmp_path, bucket):
    project, resource, home = _old_room(tmp_path)

    kept = keep_room(tmp_path, project, resource, bucket.url)

    assert kept.returncode == 0, kept.stderr
    [sent] = bucket.received
    answer = json.loads(kept.stdout)["kept"]
    assert answer == {"size": len(sent), "md5": hashlib.md5(sent).hexdigest()}
    with tarfile.open(fileobj=io.BytesIO(sent)) as bundle:
        files = {
            member.name: bundle.extractfile(member).read()
            for member in bundle.getmembers()
            if member.isfile()
        }
    assert files == {
        "room/memory/notes.md": b"365 notes",
        "room/deck.pptx": b"PK slides",
    }
    # Sending is not deleting: the room's cleanup does that afterwards.
    assert (home / "room/deck.pptx").exists()
    assert not list((tmp_path / ".cheese/cleanup").glob("*.tar.gz"))


@pytest.mark.parametrize("room", ["git checkout", "empty", "has an executor", "none"])
def test_a_home_with_nothing_off_the_forge_sends_nothing(tmp_path, bucket, room):
    project, resource = str(uuid.uuid4()), str(uuid.uuid4())
    home, _work = cleanup.resource_paths(tmp_path, project, resource)
    home.mkdir(parents=True)
    if room != "none":
        (home / "room").mkdir()
    if room == "git checkout":
        subprocess.run(["git", "init", "-q", str(home / "room")], check=True)
        (home / "room/source.py").write_text("committed or not, it has a forge")
    if room == "has an executor":
        (home / "room/out.txt").write_text("made in a sandbox")
        (home / ".cheese").mkdir()
        (home / ".cheese/remote-target.json").write_text(
            json.dumps({"kind": "device", "resource_id": resource})
        )

    kept = keep_room(tmp_path, project, resource, bucket.url)

    assert kept.returncode == 0, kept.stderr
    assert json.loads(kept.stdout) == {"kept": None}
    assert bucket.received == []


def test_an_old_rooms_files_are_not_dropped_when_there_is_no_bucket(tmp_path):
    project, resource, _home = _old_room(tmp_path)

    kept = keep_room(tmp_path, project, resource, "")

    assert kept.returncode != 0
    assert "no bucket" in kept.stderr


def test_a_refused_upload_is_a_failure(tmp_path):
    project, resource, _home = _old_room(tmp_path)
    refusing = _Bucket(status=403)
    try:
        kept = keep_room(tmp_path, project, resource, refusing.url)
    finally:
        refusing.close()

    assert kept.returncode != 0
