import http.client
import io
import json
import re
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urljoin

from PIL import Image

from accounts import AccountStore
from preview import PREVIEW_MODULES, Preview, UpscaleProgress
from preview_queue import JobQueue
from upscale import RealEsrganUpscaler


class QuietPreview(Preview):
    def log_message(self, *args):
        pass


def png(image):
    stream = io.BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


class SamPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = cls.enterClassContext(tempfile.TemporaryDirectory())
        cls.accounts = AccountStore(Path(directory) / "accounts.sqlite3")
        cls.accounts.create_user("preview-test", "test-password", ["single", "upscale"])
        _, token = cls.accounts.login("preview-test", "test-password")
        cls.cookie = f"cutout_session={token}"
        cls.accounts.create_user("other-preview", "test-password", ["single", "upscale"])
        _, other_token = cls.accounts.login("other-preview", "test-password")
        cls.other_cookie = f"cutout_session={other_token}"

    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietPreview)
        self.server.accounts = self.accounts
        self.server.job_queue = JobQueue(min_free_mb=0)
        self.server.cpu_threads = 1
        self.server.model = self.server.portrait_model = self.server.sam_image = None
        self.engine = self.server.sam_engine = Mock()
        self.mask = Image.new("L", (8, 6))
        self.mask.putpixel((2, 1), 255)
        self.engine.box.return_value = self.mask
        self.source = Image.new("RGBA", self.mask.size, (17, 83, 222, 3))
        self.box = {"x": 0, "y": 0, "width": 1, "height": 1}
        thread = threading.Thread(target=self.server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, path, data=None, mime="application/octet-stream", headers=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            connection.request("GET" if data is None else "POST", path, data,
                               {"Content-Type": mime, "Cookie": self.cookie, **(headers or {})})
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def upload(self, image):
        status, body = self.request("/sam/image", png(image))
        self.assertEqual(status, 200, body)
        return json.loads(body)["id"]

    def suggest(self, image_id, headers=None):
        return self.request("/sam/box", json.dumps({"id": image_id, "box": self.box}), "application/json", headers)

    def composite(self, image_id, headers=None):
        mask = png(self.mask)
        header = {"id": image_id, "base": "source", "box": self.box, "action": "remove",
                  "sourceBytes": 0, "baseBytes": 0, "maskBytes": len(mask)}
        return self.request("/sam/composite", json.dumps(header).encode() + b"\n" + mask, headers=headers)

    def test_standalone_frontend_modules_are_served(self):
        static = Path(__file__).with_name("static")
        for route, filename in PREVIEW_MODULES.items():
            with self.subTest(route=route):
                status, source = self.request(route, headers={"Cookie": ""})
                self.assertEqual(status, 200)
                self.assertEqual(source, (static / filename).read_bytes())
                imports = re.findall(r"""(?:\bfrom\s+|\bimport\s*\(?\s*)["']([^"']+\.js)["']""", source.decode())
                for dependency in imports:
                    self.assertIn(urljoin(route, dependency), PREVIEW_MODULES)

    def test_upscale_returns_png_and_respects_exif_orientation(self):
        self.assertFalse(json.loads(self.request("/config")[1])["upscale"])
        self.assertEqual(self.request("/upscale/4", png(self.source))[0], 503)
        self.server.upscalers = {"quality": RealEsrganUpscaler("test.onnx")}
        self.server.upscalers["quality"]._predict = lambda tile: tile.resize((tile.width * 4, tile.height * 4))
        self.assertTrue(json.loads(self.request("/config")[1])["upscale"])
        jpeg = io.BytesIO()
        orientation = Image.Exif()
        orientation[274] = 6
        self.source.convert("RGB").save(jpeg, "JPEG", exif=orientation)
        for scale in (2, 4, 8):
            status, data = self.request(f"/upscale/{scale}", jpeg.getvalue())
            self.assertEqual(status, 200, data)
            with Image.open(io.BytesIO(data)) as image:
                self.assertEqual(image.format, "PNG")
                self.assertEqual(image.size, (self.source.height * scale, self.source.width * scale))

    def test_invalid_upscale_requests_do_not_run_model(self):
        engine = RealEsrganUpscaler("test.onnx")
        self.server.upscalers = {"quality": engine}
        engine._predict = Mock()
        data = png(self.source)
        self.assertEqual(self.request("/upscale/8", png(Image.new("L", (800, 800))))[0], 400)
        self.assertEqual(self.request("/upscale/4", b"invalid image")[0], 400)
        self.assertEqual(self.request("/upscale/4", data, mime="text/plain")[0], 415)
        self.assertEqual(self.request("/upscale/4", data, headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.request("/upscale/16", data)[0], 400)
        engine._predict.assert_not_called()

    def test_active_upscale_can_be_polled_and_is_removed_when_finished(self):
        token = "a" * 32
        route = "/upscale/progress/" + token
        entered = threading.Event()
        resume = threading.Event()
        def infer(source, scale, *, on_progress):
            on_progress(0, 3)
            on_progress(1, 3)
            entered.set()
            if not resume.wait(5):
                raise RuntimeError("test timed out")
            on_progress(3, 3)
            return source.resize((source.width * scale, source.height * scale))
        fast, quality = Mock(), Mock()
        fast.upscale.side_effect = infer
        self.server.upscalers = {"fast": fast, "quality": quality}
        headers = {"X-Upscale-Model": "fast", "X-Upscale-Job": token}
        data = png(self.source)
        self.assertEqual(self.request(route)[0], 404)
        job_result = []
        worker = threading.Thread(target=lambda: job_result.append(self.request("/upscale/2", data, headers=headers)))
        worker.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertEqual(self.request(route, headers={"Cookie": self.other_cookie})[0], 404)
            status, body = self.request(route)
            self.assertEqual(status, 200)
            state = json.loads(body)
            self.assertEqual((state["stage"], state["completed"], state["total"]), ("inference", 1, 3))
            self.assertIsNotNone(state["remaining_seconds"])
            self.assertEqual(self.request("/upscale/progress/" + "b" * 32)[0], 404)
            self.assertEqual(self.request("/upscale/4", data, headers=headers)[0], 409)
        finally:
            resume.set()
            worker.join(5)
        self.assertEqual(job_result[0][0], 200)
        with Image.open(io.BytesIO(job_result[0][1])) as image:
            self.assertEqual(image.size, (self.source.width * 2, self.source.height * 2))
        self.assertEqual(self.request(route)[0], 404)
        quality.upscale.assert_not_called()
        self.assertEqual(self.request("/upscale/4", data, headers={"X-Upscale-Model": "typo"})[0], 400)
        self.assertEqual(self.request("/upscale/4", data, headers={"X-Upscale-Job": "!"})[0], 400)
        self.server.upscalers = {"fast": fast}
        self.assertEqual(self.request("/upscale/4", data, headers={"X-Upscale-Model": "quality"})[0], 503)

    def test_progress_estimate_excludes_cold_start_after_second_tile(self):
        with patch("preview.time.monotonic", side_effect=[0, 0, 12, 14, 15, 18, 19]):
            job = UpscaleProgress("test")
            job.update(0, 4)
            job.update(1, 4)
            job.update(2, 4)
            state = job.snapshot()
            self.assertEqual((state["elapsed_seconds"], state["remaining_seconds"]), (15, 3))
            job.update(4, 4)
            done = job.snapshot()
            self.assertEqual(done["stage"], "encoding")
            self.assertIsNone(done["remaining_seconds"])

    def test_general_subject_uses_the_configured_model_and_preserves_rgba(self):
        payload = b"[]\n" + png(self.source)
        self.assertEqual(self.request("/cutout/subject", payload)[0], 503)
        self.server.model = Path("subject.onnx")
        with patch("general_subject.cutout_subject", return_value=self.source) as extract:
            status, result = self.request("/cutout/subject", payload)
        self.assertEqual(status, 200)
        image, model = extract.call_args.args
        self.assertEqual(image.tobytes(), self.source.tobytes())
        self.assertEqual(model, self.server.model)
        with patch("general_subject.cutout_subject", side_effect=SystemExit(1)):
            self.assertEqual(self.request("/cutout/subject", payload)[0], 500)
        with Image.open(io.BytesIO(result)) as image:
            self.assertEqual((image.mode, image.size, image.tobytes()),
                             ("RGBA", self.source.size, self.source.tobytes()))

    def test_original_is_encoded_once_and_kept_for_multiple_boxes_and_compositions(self):
        self.assertTrue(json.loads(self.request("/config")[1])["interactive_sam"])
        key = self.upload(self.source)
        self.assertEqual(key, self.upload(self.source))
        self.engine.encode.assert_called_once()
        for _ in range(2):
            status, data = self.suggest(key)
            self.assertEqual(status, 200)
            with Image.open(io.BytesIO(data)) as mask:
                self.assertEqual(mask.mode, "L")
                self.assertEqual(mask.size, self.mask.size)
                self.assertEqual(mask.tobytes(), self.mask.tobytes())
        self.assertEqual(self.engine.box.call_count, 2)
        self.engine.box.assert_called_with(self.engine.encode.return_value, self.box)
        status, data = self.composite(key)
        self.assertEqual(status, 200, data)
        with Image.open(io.BytesIO(data)) as result:
            self.assertEqual(result.getpixel((0, 0)), self.source.getpixel((0, 0)))
            self.assertEqual(result.getpixel((2, 1)), (0, 0, 0, 0))
        self.assertEqual(self.suggest(key)[0], 200)
        self.source.putpixel((7, 5), (9, 8, 7, 6))
        self.assertNotEqual(key, self.upload(self.source))
        self.assertEqual(self.suggest(key)[0], 410)
        self.assertEqual(self.composite(key)[0], 410)

    def test_cached_sources_belong_to_the_account_that_uploaded_them(self):
        key = self.upload(self.source)
        headers = {"Cookie": self.other_cookie}
        self.assertEqual(self.suggest(key, headers)[0], 410)
        self.assertEqual(self.composite(key, headers)[0], 410)
        status, body = self.request("/sam/image", png(self.source), headers=headers)
        self.assertEqual(status, 200)
        self.assertNotEqual(json.loads(body)["id"], key)

    def test_rejected_or_failed_upload_preserves_last_image(self):
        key = self.upload(self.source)
        wide = png(Image.new("L", (8193, 1)))
        for invalid in (b"not an image", wide):
            self.assertEqual(self.request("/sam/image", invalid)[0], 400)
        self.assertEqual(self.request("/sam/box", b"{}", "application/json")[0], 400)
        self.assertEqual(self.request("/sam/box", b"x", "text/plain")[0], 415)
        self.assertEqual(self.request("/sam/image", b"x", headers={"Origin": "http://other.example"})[0], 403)
        self.engine.encode.assert_called_once()
        self.engine.encode.side_effect = RuntimeError()
        self.assertEqual(self.request("/sam/image", png(Image.new("RGB", (2, 1))))[0], 500)
        self.assertEqual(self.suggest(key)[0], 200)

    def test_candidate_switch_reuses_prompt_and_new_image_invalidates_masks(self):
        self.assertTrue(json.loads(self.request("/config")[1])["interactive_sam_points"])
        key = self.upload(self.source)
        prompts = [{"x": .25, "y": .3}]
        self.engine.point_mask.side_effect = lambda image, predictions, i: Image.new("L", self.source.size, i + 1)

        def suggest(image_id, points, candidate):
            return self.request("/sam/points", json.dumps({"id": image_id, "points": points, "candidate": candidate}),
                                "application/json")

        for index in (0, 2, 1):
            status, data = suggest(key, prompts, index)
            self.assertEqual(status, 200)
            with Image.open(io.BytesIO(data)) as mask:
                self.assertEqual((mask.mode, mask.size, mask.getpixel((0, 0))), ("L", self.source.size, index + 1))
        self.engine.point_predictions.assert_called_once_with(self.engine.encode.return_value, prompts)
        self.assertEqual(suggest(key, prompts + [{"x": 1, "y": 1}], 0)[0], 200)
        self.assertEqual(suggest(key, [], 0)[0], 400)
        self.assertEqual(suggest(key, prompts, True)[0], 400)
        self.assertEqual(self.engine.point_predictions.call_count, 2)
        self.engine.encode.assert_called_once()
        other = self.upload(Image.new("RGB", self.source.size))
        self.assertEqual(suggest(key, prompts, 0)[0], 410)
        self.assertEqual(suggest(other, prompts, 0)[0], 200)
        self.assertEqual(self.engine.point_predictions.call_count, 3)

    def test_cutout_sam_and_upscale_share_one_fifo_across_connections(self):
        self.server.job_queue = JobQueue(max_waiting=2, min_free_mb=0)
        engine = Mock()
        engine.upscale.return_value = self.source
        self.server.upscalers = {"fast": engine}
        results = {}
        workers = []
        token = "c" * 32
        def submit(name, path, data, headers=None):
            def post():
                results[name] = self.request(path, data, headers=headers)
            worker = threading.Thread(target=post)
            workers.append(worker)
            worker.start()
            deadline = time.monotonic() + 2
            while self.server.job_queue.snapshot()["waiting"] != len(workers):
                if time.monotonic() >= deadline:
                    self.fail(f"{name} did not enter queue")
                time.sleep(.005)

        with self.server.job_queue.slot():
            submit("sam", "/sam/image", png(self.source))
            submit("upscale", "/upscale/4", png(self.source), {"X-Upscale-Job": token})
            progress = json.loads(self.request("/upscale/progress/" + token)[1])
            self.assertEqual(progress, {"stage": "queued", "position": 2})
            self.assertEqual(self.request("/upscale/progress/" + token, headers={"Cookie": self.other_cookie})[0], 404)
            self.assertEqual(self.request("/cutout/manual", b"[]\n" + png(self.source))[0], 429)
            self.engine.encode.assert_not_called()
            engine.upscale.assert_not_called()
            self.assertEqual(json.loads(self.request("/config")[1])["queue"]["waiting"], 2)
        for worker in workers:
            worker.join(3)
        self.assertEqual({name: result[0] for name, result in results.items()}, {"sam": 200, "upscale": 200})
        self.assertEqual(self.request("/upscale/progress/" + token)[0], 404)

    def test_no_models(self):
        self.server.sam_engine = None
        config = json.loads(self.request("/config")[1])
        self.assertFalse(config["interactive_sam"])
        self.assertFalse(config["interactive_sam_points"])
        self.assertEqual(self.request("/sam/image", png(self.source))[0], 503)
        self.assertEqual(self.request("/cutout/manual", b"[]\n" + png(self.source))[0], 200)

    def test_selector_names_the_configured_subject_model_without_running_inference(self):
        for filename, expected in (("BiRefNet-general-lite.onnx", "BiRefNet"), ("isnet-general-use.onnx", "IS-Net"),
                                   ("my-model.onnx", "本地模型"), (None, "")):
            self.server.portrait_model = Path(filename) if filename else None
            config = json.loads(self.request("/config")[1])
            self.assertEqual(config["portrait_model_family"], expected)
            self.assertEqual(config["portrait_model"], bool(filename))
        self.engine.encode.assert_not_called()

    def test_quick_portrait_and_refine_use_committed_alpha_and_original_pixels(self):
        self.server.modnet = Mock()
        self.server.vitmatte = Mock()
        self.server.modnet.cutout.return_value = self.source
        self.server.vitmatte.refine.return_value = self.source
        config = json.loads(self.request("/config")[1])
        self.assertTrue(config["modnet"] and config["vitmatte"])
        self.server.modnet.cutout.assert_not_called()
        self.server.vitmatte.refine.assert_not_called()
        source = png(self.source.convert("RGB"))
        base = png(self.source)
        status, quick = self.request("/cutout/modnet", b"[]\n" + source)
        self.assertEqual(status, 200, quick)
        regions = [{"kind": "material", "strength": 1, "points": [
            {"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 1, "y": 1}]}]

        def send(original, applied, hints):
            header = {"sourceBytes": len(original), "baseBytes": len(applied), "regions": hints}
            return self.request("/cutout/vitmatte", json.dumps(header).encode() + b"\n" + original + applied)

        status, data = send(source, quick, regions)
        self.assertEqual(status, 200, data)
        rgb, matte, received = self.server.vitmatte.refine.call_args.args
        self.assertEqual(rgb.getpixel((0, 0)), (17, 83, 222, 255))
        self.assertEqual(matte.getpixel((0, 0)), self.source.getpixel((0, 0)))
        self.assertEqual(received, regions)
        self.assertEqual(send(base, b"", [])[0], 200)
        self.assertEqual(send(source, b"", [])[0], 400)
        self.assertEqual(send(source, png(Image.new("RGBA", (4, 4))), [])[0], 400)
        self.assertEqual(send(source, base, [{"kind": "material", "points": []}])[0], 400)
        self.assertEqual(self.server.vitmatte.refine.call_count, 2)

    def test_missing_or_busy_refiner_preserves_other_modes(self):
        status, _ = self.request("/cutout/vitmatte", b"{}\n")
        self.assertEqual(status, 503)
        self.server.vitmatte = Mock()
        self.server.job_queue = JobQueue(max_waiting=0, min_free_mb=0)
        with self.server.job_queue.slot():
            self.assertEqual(self.request("/cutout/vitmatte", b"{}\n")[0], 429)
        self.assertEqual(self.request("/cutout/vitmatte", b"{}\n")[0], 400)
        self.assertEqual(self.request("/cutout/vitmatte", b"{}\n", headers={"Origin":"https://elsewhere.invalid"})[0], 403)
        self.server.vitmatte.refine.assert_not_called()


if __name__ == "__main__":
    unittest.main()
