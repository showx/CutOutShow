import http.client
import io
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from preview import PREVIEW_MODULES, Preview


class QuietPreview(Preview):
    def log_message(self, *args):
        pass


def png(image):
    stream = io.BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


class SamPreviewTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietPreview)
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
                               {"Content-Type": mime, **(headers or {})})
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def upload(self, image):
        status, body = self.request("/sam/image", png(image))
        self.assertEqual(status, 200, body)
        return json.loads(body)["id"]

    def suggest(self, image_id):
        return self.request("/sam/box", json.dumps({"id": image_id, "box": self.box}), "application/json")

    def composite(self, image_id):
        mask = png(self.mask)
        header = {"id": image_id, "base": "source", "box": self.box, "action": "remove",
                  "sourceBytes": 0, "baseBytes": 0, "maskBytes": len(mask)}
        return self.request("/sam/composite", json.dumps(header).encode() + b"\n" + mask)

    def test_standalone_frontend_modules_are_served(self):
        for route in PREVIEW_MODULES:
            with self.subTest(route=route):
                status, source = self.request(route)
                self.assertEqual(status, 200)
                self.assertIn(b"export ", source)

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

    def test_no_models_and_overlapping_jobs(self):
        with Preview.slot:
            self.assertEqual(self.request("/sam/image", png(self.source))[0], 429)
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
        with Preview.slot:
            self.assertEqual(self.request("/cutout/vitmatte", b"{}\n")[0], 429)
        self.assertEqual(self.request("/cutout/vitmatte", b"{}\n")[0], 400)
        self.assertEqual(self.request("/cutout/vitmatte", b"{}\n", headers={"Origin":"https://elsewhere.invalid"})[0], 403)
        self.server.vitmatte.refine.assert_not_called()


if __name__ == "__main__":
    unittest.main()
