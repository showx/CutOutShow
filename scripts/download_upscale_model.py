"""Install pinned FP32 Real-ESRGAN models for CutOutShow."""

import argparse
import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen


MODEL_DIR = Path(__file__).resolve().parents[1] / "models"
MODELS = {
    "fast": (
        "realesr-general-x4v3.onnx",
        "CoderViking/realesr-general-x4v3-onnx/resolve/c6a971706797c7502945a2b4c4274fce4900d4ab/realesr-general-x4v3.onnx",
        "1940a93ee08283a0a7286183186357b1688fe9fa8ede74604b424586aaddf112",
    ),
    "quality": (
        "RealESRGAN_x4plus.onnx",
        "othytenk/realesrgan-x4plus/resolve/b20f3321199c8f4fd0a681642adcd3af86609c05/realesrgan_x4plus.onnx",
        "ec90f9f71386729be0d7ffb324ac4c61a55f3539c8e7ff42ab57984952005ce9",
    ),
}


def install(model="quality"):
    filename, remote_path, expected_hash = MODELS[model]
    model_file = MODEL_DIR / filename
    if model_file.exists():
        with model_file.open("rb") as existing:
            if hashlib.file_digest(existing, "sha256").hexdigest() == expected_hash:
                print(f"模型已就绪 {model_file}")
                return
        raise ValueError(f"已有不同的模型，请先移走该文件再下载：{model_file}")

    endpoint = os.environ.get("HF_ENDPOINT", "https://huggingface.co").rstrip("/")
    url = f"{endpoint}/{remote_path}"
    MODEL_DIR.mkdir(exist_ok=True)
    temp_path = None
    try:
        digest = hashlib.sha256()
        with urlopen(url, timeout=60) as source, NamedTemporaryFile(dir=MODEL_DIR, delete=False) as dest:
            temp_path = Path(dest.name)
            while chunk := source.read(1024 * 1024):
                dest.write(chunk)
                digest.update(chunk)
        if digest.hexdigest() != expected_hash:
            raise ValueError("下载文件的 SHA-256 与发布版本不符，请重新下载")
        temp_path.replace(model_file)
        print(f"已校验并安装 {model_file}")
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="下载并校验高清放大模型")
    parser.add_argument("--model", choices=[*MODELS, "all"], default="quality",
                        help="fast 为轻量模型，quality 为高质量模型（默认），all 下载两者")
    args = parser.parse_args()
    try:
        for model in MODELS if args.model == "all" else [args.model]:
            install(model)
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc))
