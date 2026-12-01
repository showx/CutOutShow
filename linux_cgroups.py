"""Locate resource controllers visible to the current process on Linux."""

import os
import re
from pathlib import Path, PurePosixPath


def _unescape_mount_path(field):
    # proc_pid_mountinfo(5) escapes spaces, tabs, newlines and backslashes.
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), field)


def _contains_self(directory, version):
    # When the namespace and mount expose different roots, confirm a possible
    # mapping before using limits from what could be an unrelated bind mount.
    own_pid = str(os.getpid())
    for filename in ("cgroup.procs", "cgroup.threads" if version == 2 else "tasks"):
        try:
            with (directory / filename).open(encoding="ascii") as tasks:
                if any(line.strip() == own_pid for line in tasks):
                    return True
        except OSError:
            continue
    return False


def cgroup_directories(controller, *, proc_self=Path("/proc/self")):
    """Yield a snapshot of (version, directory) from leaf to visible mount root."""
    try:
        membership = (proc_self / "cgroup").read_text(encoding="utf-8", errors="surrogateescape")
        mounts = (proc_self / "mountinfo").read_text(encoding="utf-8", errors="surrogateescape")
    except FileNotFoundError:
        return ()

    groups = {}
    for line in membership.splitlines():
        fields = line.split(":", 2)
        if len(fields) != 3 or not fields[2].startswith("/"):
            continue
        if fields[:2] == ["0", ""]:
            groups[2] = PurePosixPath(fields[2])
        elif controller in fields[1].split(","):
            groups[1] = PurePosixPath(fields[2])

    directories = {}
    for line in mounts.splitlines():
        before, _, after = line.partition(" - ")
        fields, filesystem = before.split(), after.split()
        if len(fields) < 6 or len(filesystem) < 3:
            continue
        if filesystem[0] == "cgroup2":
            version = 2
        elif filesystem[0] == "cgroup" and controller in filesystem[2].split(","):
            version = 1
        else:
            continue
        member = groups.get(version)
        if member is None:
            continue
        root = PurePosixPath(_unescape_mount_path(fields[3]))
        mount = Path(_unescape_mount_path(fields[4]))
        if member.is_relative_to(root) and ".." not in (relative := member.relative_to(root)).parts:
            directory = mount.joinpath(*relative.parts)
        elif ".." not in member.parts and _contains_self(mount.joinpath(*member.parts[1:]), version):
            directory = mount.joinpath(*member.parts[1:])
        elif _contains_self(mount, version):
            directory = mount
        else:
            continue

        while True:
            directories[version, directory] = None
            if directory == mount:
                break
            directory = directory.parent
    return tuple(directories)


def memory_headroom_bytes(host_available):
    """Bound MemAvailable by the remaining memory at each visible hard limit."""
    available = host_available
    for version, directory in cgroup_directories("memory"):
        if version == 2:
            limit_file, usage_file = "memory.max", "memory.current"
        else:
            limit_file, usage_file = "memory.limit_in_bytes", "memory.usage_in_bytes"
        try:
            raw_limit = (directory / limit_file).read_text(encoding="ascii").strip()
        except FileNotFoundError:
            # Root cgroups and subtrees without a memory controller have no limit file.
            continue
        if raw_limit == "max":
            continue
        limit = int(raw_limit)
        # v1 reports unlimited as a page-aligned LONG_MAX (or -1).
        if version == 1 and (limit == -1 or limit >= 1 << 60):
            continue
        usage = int((directory / usage_file).read_text(encoding="ascii"))
        if min(limit, usage) < 0:
            raise ValueError("invalid cgroup memory counters")
        available = min(available, max(0, limit - usage))
    return available
