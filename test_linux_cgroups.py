import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from linux_cgroups import cgroup_directories, memory_headroom_bytes


class LinuxCgroupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.proc = self.root / "proc"
        self.proc.mkdir()
        self.mount = self.root / "cgroup mount"
        self.mount.mkdir()

    def mountinfo(self, root="/", mount=None, fs="cgroup2", opts="rw"):
        path = (mount or self.mount).as_posix().replace(" ", r"\040")
        return f"9 8 0:25 {root} {path} ro,nosuid shared:5 - {fs} cgroup {opts}\n"

    def configure(self, membership, mounts):
        (self.proc / "cgroup").write_text(membership)
        (self.proc / "mountinfo").write_text(mounts)

    def groups(self, controller="memory"):
        return cgroup_directories(controller, proc_self=self.proc)

    def available(self, host=1000000):
        with patch("linux_cgroups.cgroup_directories", side_effect=self.groups):
            return memory_headroom_bytes(host)

    def test_v2_ancestor_with_sibling_usage_limits_leaf_and_host_can_be_tighter(self):
        self.configure("0::/docker/ci/build/job", self.mountinfo(root="/docker/ci"))
        parent, leaf = self.mount / "build", self.mount / "build/job"
        leaf.mkdir(parents=True)
        self.assertEqual(self.groups(), ((2, leaf), (2, parent), (2, self.mount)))
        (leaf / "memory.max").write_text("max")
        (parent / "memory.max").write_text("1000")
        (parent / "memory.current").write_text("920")
        (self.mount / "memory.max").write_text("1500")
        (self.mount / "memory.current").write_text("1100")
        self.assertEqual(self.available(), 80)
        self.assertEqual(self.available(host=60), 60)
        (parent / "memory.current").write_text("1001")
        self.assertEqual(self.available(), 0)

    def test_v1_hybrid_and_controller_specific_mounts(self):
        cpu, unified = self.root / "cpu", self.root / "unified"
        for directory in (cpu / "runner", unified):
            directory.mkdir(parents=True)
        self.configure("8:cpu,cpuacct:/runner\n9:memory:/runner\n0::/\n",
                       self.mountinfo(fs="cgroup", opts="rw,memory") +
                       self.mountinfo(fs="cgroup", mount=cpu, opts="rw,cpu,cpuacct") +
                       self.mountinfo(mount=unified))
        leaf = self.mount / "runner"
        leaf.mkdir()
        (leaf / "memory.limit_in_bytes").write_text("9223372036854771712")
        (self.mount / "memory.limit_in_bytes").write_text("500")
        (self.mount / "memory.usage_in_bytes").write_text("350")
        self.assertEqual(self.available(), 150)
        self.assertEqual(self.groups("cpu"), ((1, cpu / "runner"), (1, cpu), (2, unified)))
        self.assertNotIn((1, cpu), self.groups("memory"))

    def test_namespace_relative_member_and_unrelated_bind_mount(self):
        unrelated = self.root / "sibling"
        for mount in (self.mount, unrelated):
            group = mount / "service"
            group.mkdir(parents=True)
            (group / "cgroup.procs").write_text(str(os.getpid() if mount == self.mount else 0))
        self.configure("0::/service\n", self.mountinfo(root="/ci/job") +
                       self.mountinfo(root="/ci/sibling", mount=unrelated))
        self.assertEqual(self.groups(), ((2, self.mount / "service"), (2, self.mount)))
        self.configure("0::/\n", self.mountinfo(root="/ci/job"))
        (self.mount / "cgroup.procs").write_text(str(os.getpid()))
        self.assertEqual(self.groups(), ((2, self.mount),))

    def test_relative_parent_components_remain_within_mount(self):
        self.configure("0::/../../ci/task", self.mountinfo())
        (self.mount / "cgroup.procs").write_text(str(os.getpid()))
        self.assertEqual(self.groups(), ((2, self.mount),))

    def test_known_limit_missing_usage_does_not_fall_back_to_host(self):
        self.configure("0::/", self.mountinfo())
        (self.mount / "memory.max").write_text("500")
        with self.assertRaises(FileNotFoundError):
            self.available()
        (self.mount / "memory.current").write_text("bad")
        with self.assertRaises(ValueError):
            self.available()

    def test_host_only_when_no_matching_controller(self):
        self.assertEqual(self.available(host=99), 99)
        self.configure("8:cpu:/task", self.mountinfo(fs="cgroup", opts="rw,cpu"))
        self.assertEqual(self.available(host=99), 99)
