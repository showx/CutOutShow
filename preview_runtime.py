"""Machine-local defaults for the loopback cutout server."""

import json
import os
import sys
from pathlib import Path


def runtime_directory():
    """Keep mutable data and model weights beside the installed executable."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def external_environment(**overrides):
    """Run system programs against their own libraries outside a frozen app."""
    env = dict(os.environ, **overrides)
    if getattr(sys, "frozen", False) and sys.platform.startswith("linux"):
        if "LD_LIBRARY_PATH_ORIG" in env:
            env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
        else:
            env.pop("LD_LIBRARY_PATH", None)
    return env


def load_preview_defaults(model_dir):
    """Return argparse defaults; explicit command-line options still win."""
    model_dir = Path(model_dir)
    config_path = model_dir / "preview.local.json"
    defaults = {}
    if config_path.is_file():
        try:
            values = json.loads(config_path.read_text(encoding="utf-8-sig"))
            if not isinstance(values, dict):
                raise ValueError("需要一个 JSON 对象")
        except (OSError, ValueError) as exc:
            print(f"无法读取本机抠图配置 {config_path}: {exc}", file=sys.stderr)
            values = {}
        for name in ("cpu_threads", "max_waiting", "wait_timeout", "min_free_mb", "max_source_pixels", "max_output_pixels"):
            if name in values:
                if type(values[name]) is not int:
                    raise ValueError(f"本机配置 {name} 需要使用整数")
                defaults[name] = values[name]
        for name in ("model", "portrait_model", "vitmatte_python"):
            value = values.get(name)
            if not isinstance(value, str) or not value.strip():
                continue
            path = model_dir / Path(value).expanduser()
            if not path.is_file():
                print(f"本机抠图配置 {name} 的文件不存在: {path}", file=sys.stderr)
                continue
            defaults[name] = str(path) if name == "vitmatte_python" else path
    if python := os.environ.get("CUTOUT_VITMATTE_PYTHON", "").strip():
        defaults["vitmatte_python"] = python
    return defaults
