import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import model_cpu
from cutout import open_subject_session
from interactive_sam import EfficientSam
from modnet import ModNet
from upscale import RealEsrganUpscaler
from vitmatte_refine import ViTMatteWorker


class LinuxCpuLimitTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(model_cpu.sys, "platform", "linux"))
        self.enterContext(patch.object(model_cpu.os, "process_cpu_count", return_value=16, create=True))
        self.affinity = self.enterContext(patch.object(model_cpu.os, "sched_getaffinity", return_value={1, 2, 5, 7}, create=True))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.child = self.root / "workbench"
        self.child.mkdir()

    def test_v2_uses_tightest_visible_quota_including_fractional_parent(self):
        (self.root / "cpu.max").write_text("250000 100000")
        (self.child / "cpu.max").write_text("max 100000")
        dirs = [(2, self.child), (2, self.root)]
        with patch("model_cpu.cgroup_directories", return_value=dirs):
            self.assertEqual(model_cpu._available_cpus(), 2)
            (self.child / "cpu.max").write_text("10000 100000")
            self.assertEqual(model_cpu._available_cpus(), 1)
        self.affinity.assert_called_with(0)

    def test_v1_respects_quota_and_cpuset(self):
        (self.root / "cpu.cfs_quota_us").write_text("-1")
        (self.root / "cpu.cfs_period_us").write_text("100000")
        (self.child / "cpu.cfs_quota_us").write_text("300000")
        (self.child / "cpu.cfs_period_us").write_text("100000")
        dirs = [(1, self.child), (1, self.root)]
        with patch("model_cpu.cgroup_directories", return_value=dirs):
            self.assertEqual(model_cpu._available_cpus(), 3)
            self.affinity.return_value = {3, 7}
            self.assertEqual(model_cpu._available_cpus(), 2)

    def test_unavailable_cgroup_files_preserve_affinity_and_cpu_count(self):
        with patch("model_cpu.cgroup_directories", side_effect=PermissionError):
            self.assertEqual(model_cpu._available_cpus(), 4)
        (self.child / "cpu.max").write_text("invalid")
        with patch("model_cpu.cgroup_directories", return_value=[(2, self.child), (2, self.root)]):
            self.assertEqual(model_cpu._available_cpus(), 4)
            self.affinity.side_effect = OSError
            self.assertEqual(model_cpu._available_cpus(), 16)


class CpuThreadTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        self.enterContext(patch.object(model_cpu, "cpu_threads", 4))
        self.enterContext(patch.object(model_cpu, "_available_cpus", return_value=8))

    def test_all_onnx_models_receive_thread_limit(self):
        model_cpu.configure_cpu_threads(2)
        with patch("onnxruntime.InferenceSession") as session:
            open_subject_session("subject.onnx")
            EfficientSam("encoder", "decoder")._load_sessions()
            ModNet("portrait")._load()
            RealEsrganUpscaler("upscale")._load()
        self.assertEqual(session.call_count, 5)
        for call in session.call_args_list:
            options = call.kwargs.get("sess_options") or call.args[1]
            self.assertEqual(options.intra_op_num_threads, 2)
            self.assertEqual(options.inter_op_num_threads, 1)
            self.assertEqual(options.get_session_config_entry("session.intra_op.allow_spinning"), "0")

    def test_worker_inherits_capped_thread_budget(self):
        self.assertEqual(model_cpu.configure_cpu_threads(20), 8)
        worker = ViTMatteWorker("python", "model")
        with patch("vitmatte_refine.subprocess.Popen") as popen:
            worker._start()
            worker.close()
        command, = popen.call_args.args
        self.assertEqual(command[command.index("--cpu-threads") + 1], "8")
        env = popen.call_args.kwargs["env"]
        for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            self.assertEqual(env[name], "8")

    def test_invalid_settings_leave_runtime_unchanged(self):
        for count in (0, -1, True, 2.5):
            with self.subTest(count=count), self.assertRaises(ValueError):
                model_cpu.configure_cpu_threads(count)
        self.assertEqual(model_cpu.cpu_threads, 4)
