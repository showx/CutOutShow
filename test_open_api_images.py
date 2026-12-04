import io
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

from PIL import Image

from accounts import AccountStore
from open_api_store import OpenApiStore
from preview_queue import JobQueue
from test_account_http import request
from test_history_store import QuietPreview, make_png
from upscale import RealEsrganUpscaler


class OpenApiImageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = cls.enterClassContext(tempfile.TemporaryDirectory())
        path = Path(directory) / "data.sqlite3"
        cls.server = cls.enterClassContext(ThreadingHTTPServer(("127.0.0.1", 0), QuietPreview))
        cls.server.accounts = AccountStore(path)
        user = cls.server.accounts.create_user("integration", "test-password")
        store = cls.server.open_api = OpenApiStore(path)
        store.configure({"enabled": True})
        cls.key = store.create_key("images", user["id"], ["cutout", "upscale"])["key"]
        cls.server.job_queue = JobQueue(max_waiting=0, min_free_mb=0)
        cls.image = make_png((12, 37, 29, 128))
        thread = threading.Thread(target=cls.server.serve_forever, args=(.01,))
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(cls.server.shutdown)

    def post(self, path, *, data=None, **headers):
        return request(self.server.server_address, "POST", "/api/v1/" + path,
                       body=self.image if data is None else data,
                       headers={"Content-Type": "application/octet-stream", "Authorization": "Bearer " + self.key,
                                **headers})

    def test_raw_cutout_modes_return_png(self):
        for query in ("", "?mode=glow", "?mode=manual", "?mode=emission"):
            with self.subTest(query=query):
                status, headers, body = self.post("cutout" + query)
                self.assertEqual(status, 200, body)
                self.assertEqual(headers.get_content_type(), "image/png")
                with Image.open(io.BytesIO(body)) as result:
                    self.assertEqual((result.format, result.size), ("PNG", (12, 10)))
                    if query == "?mode=manual":
                        self.assertEqual(result.getpixel((0, 0)), (12, 37, 29, 128))
        for mode in ("subject", "portrait", "modnet"):
            self.assertEqual(self.post("cutout?mode=" + mode)[0], 503)

    def test_image_validation_and_queue_are_shared(self):
        for path in ("cutout?mode=", "cutout?mode=typo", "cutout?mode=auto&mode=manual", "cutout?typo=auto"):
            status, headers, _ = self.post(path)
            self.assertEqual((status, headers.get_content_type()), (400, "text/plain"))
        self.assertEqual(self.post("cutout", data=b"not an image")[0], 400)
        self.assertEqual(self.post("cutout", **{"Content-Type": "text/plain"})[0], 415)
        with self.server.job_queue.slot():
            status, headers, _ = self.post("cutout")
            self.assertEqual((status, headers.get("Retry-After")), (429, "1"))

    def test_raw_upscale_uses_selected_engine_and_limits(self):
        fast = RealEsrganUpscaler("test.onnx")
        fast._predict = lambda tile: tile.resize((tile.width * 4, tile.height * 4))
        quality = Mock()
        self.server.upscalers = {"fast": fast, "quality": quality}
        self.addCleanup(delattr, self.server, "upscalers")
        for scale in (2, 4, 8):
            status, headers, body = self.post(f"upscale/{scale}", **{"X-Upscale-Model": "fast"})
            self.assertEqual((status, headers.get_content_type()), (200, "image/png"))
            with Image.open(io.BytesIO(body)) as result:
                self.assertEqual(result.size, (12 * scale, 10 * scale))
        quality.upscale.assert_not_called()
        self.assertEqual(self.post("upscale/2", **{"X-Upscale-Model": "unknown"})[0], 400)
        large = io.BytesIO()
        Image.new("L", (800, 800)).save(large, "PNG")
        self.assertEqual(self.post("upscale/8", data=large.getvalue(), **{"X-Upscale-Model": "fast"})[0], 400)
        self.server.upscalers = {}
        self.assertEqual(self.post("upscale/4")[0], 503)


if __name__ == "__main__":
    unittest.main()
