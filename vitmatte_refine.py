"""Local ViTMatte-S refinement using a kept-alive, optionally separate Python runtime."""
import argparse
import json
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

if __name__ == "__main__":
    # Embedded Python distributions may omit the script's own directory.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_cpu
from material import validate_material_regions
from preview_runtime import external_environment


def _weights_complete(model_dir):
    model_dir = Path(model_dir)
    try:
        if json.loads((model_dir / "config.json").read_text())["model_type"] != "vitmatte":
            return False
        if not json.loads((model_dir / "preprocessor_config.json").read_text()):
            return False
        path = model_dir / "model.safetensors"
        with path.open("rb") as handle:
            length = int.from_bytes(handle.read(8), "little")
            if not 0 < length < 16 << 20:
                return False
            header = json.loads(handle.read(length))
        end = max(info["data_offsets"][1] for name, info in header.items() if name != "__metadata__")
        return end > 0 and 8 + length + end == path.stat().st_size
    except (OSError, KeyError, TypeError, ValueError, IndexError):
        return False


def _offline_env():
    return external_environment(PYTHONIOENCODING="utf-8", HF_HUB_OFFLINE="1", HF_HUB_DISABLE_PROGRESS_BARS="1",
                                TRANSFORMERS_OFFLINE="1", TOKENIZERS_PARALLELISM="false")


def vitmatte_available(python, model_dir):
    if not python or not model_dir or not shutil.which(str(python)) or not _weights_complete(model_dir):
        return False
    probe = "import torch; from transformers import VitMatteForImageMatting, VitMatteImageProcessor"
    try:
        check = subprocess.run([str(python), "-B", "-c", probe], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, env=_offline_env(), timeout=45,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return check.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _fit(size, limit):
    scale = min(1, limit / max(size))
    return tuple(max(1, round(dim * scale)) for dim in size)


def _neighbors(mask, radius):
    # Count occupied pixels in a square window, including partial windows at
    # the image boundary. Replication preserves subjects touching the canvas.
    padded = np.pad(mask, radius, mode="edge")
    integral = np.pad(padded, ((1, 0), (1, 0))).cumsum(0, dtype=np.int32).cumsum(1, dtype=np.int32)
    width = 2 * radius + 1
    return integral[width:, width:] - integral[:-width, width:] - integral[width:, :-width] + integral[:-width, :-width]


def _guidance(source, base, regions):
    validate_material_regions(regions)
    size = _fit(base.size, 1024)
    old = np.asarray(base.getchannel("A").resize(size, Image.Resampling.BOX), dtype=np.float32)
    cap = np.asarray(source.getchannel("A").resize(size, Image.Resampling.BOX), dtype=np.float32)
    coverage = np.minimum(1, old / np.maximum(1, cap))
    radius = max(1, round(max(size) / 64))
    inside = _neighbors(coverage < .975, radius) == 0
    outside = _neighbors(coverage > .015, radius) == 0
    tri = np.full(coverage.shape, 128, np.uint8)
    tri[outside] = 0
    tri[inside] = 255
    trust = Image.fromarray(np.where(tri == 128, 255, 0).astype("uint8"))
    for region in regions or ():
        if region.get("kind", "material") != "material":
            raise ValueError("请用半透明区标记需要精修的材质")
        strength = round(255 * region.get("strength", 1))
        if strength:
            marked = Image.new("L", size)
            points = [(round(p["x"] * (size[0]-1)), round(p["y"] * (size[1]-1))) for p in region["points"]]
            ImageDraw.Draw(marked).polygon(points, fill=strength)
            trust = ImageChops.lighter(trust, marked)
            tri[np.asarray(marked) > 0] = 128
    return Image.fromarray(tri), trust


def _rgb_for_model(source):
    rgb = Image.new("RGB", source.size, (127, 127, 127))
    rgb.paste(source, mask=source.getchannel("A"))
    return rgb


def _predict(model, processor, torch, device, rgb, trimap):
    inputs = processor(images=rgb, trimaps=trimap, return_tensors="pt").to(device)
    with torch.inference_mode():
        values = model(**inputs).alphas[0, 0, :rgb.height, :rgb.width].float().cpu().numpy()
    if not np.isfinite(values).all():
        raise ValueError("精修模型输出异常")
    return Image.fromarray(np.rint(np.clip(values, 0, 1) * 255).astype("uint8"))


def _detail_prediction(rgb, trimap, predict, limit):
    size = _fit(rgb.size, limit)
    rgb = rgb.resize(size, Image.Resampling.LANCZOS) if size != rgb.size else rgb
    trimap = trimap.resize(size, Image.Resampling.NEAREST)
    small = _fit(size, 1024)
    if small == size:
        return predict(rgb, trimap)
    overview = predict(rgb.resize(small, Image.Resampling.LANCZOS), trimap.resize(small, Image.Resampling.NEAREST))
    guide = np.asarray(overview.resize(size, Image.Resampling.BILINEAR), dtype=np.float32)
    combined = guide * .20
    weights = np.full(guide.shape, .20, dtype=np.float32)
    # Every unknown pixel gets native (or capped high-resolution) context.
    # Tiles with no foreground/background anchors use the whole-scene estimate.
    for y in range(0, size[1], 640):
        for x in range(0, size[0], 640):
            box = max(0,x-96), max(0,y-96), min(size[0],x+736), min(size[1],y+736)
            local = trimap.crop(box)
            counts = local.histogram()
            if not counts[128] or not counts[0] or not counts[255]:
                continue
            pred = np.asarray(predict(rgb.crop(box), local))
            dx = np.arange(local.width, dtype=np.float32)
            dy = np.arange(local.height, dtype=np.float32)
            horizontal = np.minimum(dx + 1 if box[0] else 96, local.width - dx if box[2] < size[0] else 96)
            vertical = np.minimum(dy + 1 if box[1] else 96, local.height - dy if box[3] < size[1] else 96)
            weight = np.clip(np.minimum(np.broadcast_to(horizontal, dx.shape)[None,:],
                                        np.broadcast_to(vertical, dy.shape)[:,None]) / 96, 0, 1)
            part = np.s_[box[1]:box[3],box[0]:box[2]]
            combined[part] += weight * pred
            weights[part] += weight
    return Image.fromarray(np.rint(combined / weights).astype("uint8"))


def _apply(source, base, matte, trimap, strength):
    # Smooth local background samples help remove colour spill from flattened
    # source pixels. Already extracted straight RGB (especially hair) is kept.
    ref = source.resize(trimap.size, Image.Resampling.BOX)
    samples = (np.asarray(trimap) == 0) & (np.asarray(ref.getchannel("A")) == 255)
    support = Image.fromarray(samples.astype("uint8") * 255)
    ref.putalpha(support)
    blur = ImageFilter.GaussianBlur(max(1, max(ref.size) / 28))
    background = ref.convert("RGBa").filter(blur).convert("RGBA")
    rgb = np.asarray(ref.convert("RGB"), dtype=np.int16)
    difference = np.max(np.abs(rgb - np.asarray(background.convert("RGB"), dtype=np.int16)), axis=2)
    residual = Image.fromarray(difference.astype("uint8")).convert("RGBA")
    residual.putalpha(support)
    residual = residual.convert("RGBa").filter(blur).convert("RGBA").getchannel("R")
    # Colour unmixing assumes a smooth backing plate. Leave straight RGB alone
    # when known background samples disagree (e.g. foliage or patterned walls).
    flatness = np.clip((24 - np.asarray(residual, dtype=np.float32)) / 16, 0, 1)
    background.putalpha(Image.fromarray(np.rint(flatness * np.asarray(background.getchannel("A"))).astype("uint8")))
    ref = background
    width, height = source.size
    matte = matte.resize(source.size, Image.Resampling.BILINEAR)
    strength = strength.resize(source.size, Image.Resampling.BILINEAR)
    output = Image.new("RGBA", source.size)
    rows = max(1, 262144 // width)
    for top in range(0, height, rows):
        bottom = min(height, top + rows)
        box = (0, top, width, bottom)
        src = np.asarray(source.crop(box))
        prior = np.asarray(base.crop(box))
        mix = np.asarray(strength.crop(box), dtype=np.float32) / 255
        estimate = np.asarray(matte.crop(box), dtype=np.float32)
        old_a = prior[:,:,3].astype(np.float32)
        new_a = np.minimum(src[:,:,3], np.rint(old_a + mix * (estimate - old_a))).astype(np.uint8)
        source_rgb = src[:,:,:3].astype(np.float32)
        old_rgb = prior[:,:,:3].astype(np.float32)
        back_ref = np.asarray(ref.resize((width, bottom-top), Image.Resampling.BILINEAR,
                              box=(0, top * ref.height / height, ref.width, bottom * ref.height / height)), dtype=np.float32)
        alpha = new_a.astype(np.float32) / 255
        confidence = np.clip((back_ref[:,:,3] - 16) / 130, 0, 1)
        already_clean = (old_a > 0) & (np.max(abs(old_rgb - source_rgb), axis=2) > 2)
        confidence *= (src[:,:,3] == 255) & ~already_clean
        correction = (source_rgb - back_ref[:,:,:3]) * ((1 - alpha) / np.maximum(.10, alpha))[:,:,None]
        foreground = np.where(already_clean[:,:,None], old_rgb, source_rgb)
        updated = np.clip(foreground + confidence[:,:,None] * np.clip(correction, -114, 114), 0, 255)
        # When reviving pixels the former fully transparent RGB may be arbitrary.
        blend = np.where((old_a == 0) & (new_a > 0), 1, mix)
        rgb = np.rint(old_rgb + blend[:,:,None] * (updated - old_rgb))
        rgba = np.dstack([rgb.astype(np.uint8), new_a])
        output.paste(Image.fromarray(rgba), box)
    return output


def refine_with(source, base, regions, predict, limit=2048):
    if source.size != base.size or source.mode != "RGBA" or base.mode != "RGBA":
        raise ValueError("精修需要同尺寸的原图和透明抠图结果")
    tri, strength = _guidance(source, base, regions)
    if not strength.getbbox():
        raise ValueError("请先选出对象，或圈出需要精修的半透明区域")
    pred = _detail_prediction(_rgb_for_model(source), tri, predict, limit)
    return _apply(source, base, pred, tri, strength)


class ViTMatteWorker:
    def __init__(self, python, model_dir, timeout=240):
        self.python = str(python)
        self.model_dir = str(Path(model_dir).resolve())
        self.timeout = timeout
        self._proc = None
        self._lock = threading.Lock()

    def _start(self):
        if self._proc is not None and self._proc.poll() is None:
            return
        self._stop()
        script = Path(__file__).resolve().with_name("vitmatte_refine.py")
        command = [self.python, "-B", "-u", str(script), "--worker", self.model_dir,
                   "--cpu-threads", str(model_cpu.cpu_threads)]
        proc = subprocess.Popen(command,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, encoding="utf-8", env=_offline_env(),
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        replies = queue.Queue()
        def read():
            try:
                for line in proc.stdout:
                    replies.put(line)
            finally:
                replies.put(None)
        self._proc, self._replies = proc, replies
        threading.Thread(target=read, daemon=True).start()

    def _stop(self):
        proc, self._proc = self._proc, None
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
            proc.stdout.close()

    def close(self):
        with self._lock:
            self._stop()

    def refine(self, source, base, regions=()):
        if source.size != base.size or source.mode != "RGBA" or base.mode != "RGBA":
            raise ValueError("精修需要同尺寸的原图和透明抠图结果")
        validate_material_regions(regions)
        with self._lock, tempfile.TemporaryDirectory(prefix="vitmatte-") as tmp:
            work = Path(tmp)
            source.save(work / "source.png", compress_level=1)
            base.save(work / "base.png", compress_level=1)
            try:
                self._start()
                self._proc.stdin.write(json.dumps({"work":tmp, "regions":regions}, ensure_ascii=True) + "\n")
                self._proc.stdin.flush()
                reply = self._replies.get(timeout=self.timeout)
                if reply is None:
                    raise OSError("worker closed")
                result = json.loads(reply)
            except queue.Empty as exc:
                self._stop()
                raise RuntimeError("精修超时，请稍后重试") from exc
            except (OSError, ValueError) as exc:
                self._stop()
                raise RuntimeError("精修进程未就绪，请检查本机运行环境") from exc
            if result.get("error"):
                if result.get("input_error"):
                    raise ValueError(result["error"])
                raise RuntimeError(result["error"])
            with Image.open(work / "result.png") as out:
                out.load()
                return out.convert("RGBA")


def serve(model_dir):
    try:
        import torch
        torch.set_num_threads(model_cpu.cpu_threads)
        torch.set_num_interop_threads(1)
        from transformers import VitMatteForImageMatting, VitMatteImageProcessor
        device = "cuda" if torch.cuda.is_available() else "cpu"
        processor = VitMatteImageProcessor.from_pretrained(model_dir, local_files_only=True)
        model = VitMatteForImageMatting.from_pretrained(model_dir, local_files_only=True).eval()
        try:
            model.to(device)
        except torch.cuda.OutOfMemoryError:
            device = "cpu"
            model.to(device)
            torch.cuda.empty_cache()
    except Exception:
        print(json.dumps({"error":"本机无法加载 ViTMatte-S，请检查运行环境和本地权重"}), flush=True)
        return
    for line in sys.stdin:
        try:
            request = json.loads(line)
            work = Path(request["work"])
            with Image.open(work / "source.png") as source, Image.open(work / "base.png") as base:
                def predict(rgb, tri):
                    return _predict(model, processor, torch, device, rgb, tri)
                def refine():
                    return refine_with(source, base, request["regions"], predict, limit=2560 if device == "cuda" else 1536)
                try:
                    result = refine()
                except torch.cuda.OutOfMemoryError:
                    device = "cpu"
                    model.to(device)
                    result = None
                if result is None:
                    torch.cuda.empty_cache()
                    result = refine()
                result.save(work / "result.png", compress_level=1)
            reply = {"ok":True}
        except ValueError as exc:
            reply = {"error":str(exc), "input_error":True}
        except Exception:
            reply = {"error":"ViTMatte-S 边缘精修失败，请检查可用内存或显存"}
        print(json.dumps(reply, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", required=True)
    parser.add_argument("--cpu-threads", type=int, default=model_cpu.default_cpu_threads())
    args = parser.parse_args()
    model_cpu.configure_cpu_threads(args.cpu_threads)
    serve(args.worker)
