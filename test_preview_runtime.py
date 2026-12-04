import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from preview_runtime import external_environment, load_preview_defaults, runtime_directory


class PreviewRuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.models = Path(tmp.name)
        self.config = self.models / "preview.local.json"
        self.env = patch.dict("os.environ", {"CUTOUT_VITMATTE_PYTHON": ""})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_no_config_keeps_portable_defaults(self):
        self.assertEqual(load_preview_defaults(self.models), {})

    def test_frozen_service_keeps_data_beside_installed_executable(self):
        executable = self.models.parent / "backend" / "cutoutshow-server"
        with patch("sys.frozen", True, create=True), patch("sys.executable", str(executable)):
            self.assertEqual(runtime_directory(), executable.parent.resolve())

    def test_external_linux_tools_use_original_library_path(self):
        with patch("sys.frozen", True, create=True), patch("sys.platform", "linux"):
            with patch.dict("os.environ", {"LD_LIBRARY_PATH": "/bundle"}, clear=True):
                self.assertNotIn("LD_LIBRARY_PATH", external_environment())
            with patch.dict("os.environ", {"LD_LIBRARY_PATH": "/bundle", "LD_LIBRARY_PATH_ORIG": "/host"}):
                self.assertEqual(external_environment()["LD_LIBRARY_PATH"], "/host")

    def test_resource_settings_preserve_zero_and_reject_invalid_types(self):
        settings = {"cpu_threads": 2, "max_waiting": 0, "wait_timeout": 60, "min_free_mb": 0,
                    "max_source_pixels": 1_000_000, "max_output_pixels": 4_000_000}
        self.config.write_text(json.dumps(settings))
        self.assertEqual(load_preview_defaults(self.models), settings)
        self.config.write_text('{"cpu_threads": true}')
        with self.assertRaisesRegex(ValueError, "cpu_threads"):
            load_preview_defaults(self.models)

    def test_paths_are_relative_to_models_and_cli_overrides_environment(self):
        model = self.models / "general-lite.onnx"
        python = self.models / "worker python.exe"
        model.touch()
        python.touch()
        self.config.write_text(json.dumps({"portrait_model": model.name, "vitmatte_python": str(python)}))
        self.assertEqual(load_preview_defaults(self.models), {"portrait_model": model, "vitmatte_python": str(python)})
        with patch.dict("os.environ", {"CUTOUT_VITMATTE_PYTHON": "environment-python"}):
            parser = argparse.ArgumentParser()
            parser.add_argument("--vitmatte-python")
            parser.set_defaults(**load_preview_defaults(self.models))
            self.assertEqual(parser.parse_args([]).vitmatte_python, "environment-python")
            self.assertEqual(parser.parse_args(["--vitmatte-python", "cli-python"]).vitmatte_python, "cli-python")

    def test_missing_optional_path_or_malformed_file_keeps_other_modes_available(self):
        model = self.models / "hr.onnx"
        model.touch()
        self.config.write_text(json.dumps({"model": model.name, "vitmatte_python": "missing/worker"}))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(load_preview_defaults(self.models), {"model": model})
            self.config.write_text("[")
            self.assertEqual(load_preview_defaults(self.models), {})
