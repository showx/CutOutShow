import tempfile
from pathlib import Path
import unittest
import json
from unittest.mock import Mock

import numpy as np
from PIL import Image, ImageDraw

from vitmatte_refine import _detail_prediction, _guidance, _weights_complete, refine_with, ViTMatteWorker


class VitMatteTests(unittest.TestCase):
    def setUp(self):
        self.source = Image.new("RGBA", (120,80), (120,90,75,255))
        self.base = Image.new("RGBA", self.source.size, (154,32,173,0))
        ImageDraw.Draw(self.base).rectangle((24,8,96,72), fill=(200,100,75,255))

    def test_only_uncertain_pixels_change_and_transparency_is_capped(self):
        self.source.putpixel((24,21), (200,120,31,77))
        original = np.asarray(self.base).copy()
        out = refine_with(self.source,self.base,[],lambda rgb, tri: Image.new("L",rgb.size,117))
        self.assertEqual(out.size, self.source.size)
        self.assertEqual(out.getpixel((0,0)), self.base.getpixel((0,0)))
        self.assertEqual(out.getpixel((50,40)), self.base.getpixel((50,40)))
        self.assertEqual(out.getpixel((24,21))[3], 77)
        self.assertEqual(out.getpixel((24,22))[3], 117)
        np.testing.assert_array_equal(original,np.asarray(self.base))

    def test_manual_region_refines_even_opaque_interior_at_chosen_strength(self):
        region = {"kind":"material","strength":.5,"points":[{"x":.37,"y":.36},{"x":.73,"y":.36},
                                                              {"x":.73,"y":.68},{"x":.37,"y":.68}]}
        tri, strength = _guidance(self.source,self.base,[region])
        self.assertEqual(tri.getpixel((60,40)),128)
        self.assertEqual(strength.getpixel((60,40)),128)
        def prediction(image, trimap):
            self.assertEqual(trimap.getpixel((60,40)),128)
            return Image.new("L",image.size,55)
        result = refine_with(self.source,self.base,[region],prediction)
        self.assertIn(result.getpixel((60,40))[3],(154,155))
        self.assertEqual(result.getpixel((32,40)),self.base.getpixel((32,40)))
        self.assertEqual(_guidance(self.source,self.base,[dict(region,strength=0)])[0].getpixel((60,40)),255)

    def test_worker_rejects_unsuitable_base_before_starting_runtime(self):
        worker = ViTMatteWorker("unused","unused")
        with self.assertRaises(ValueError):
            worker.refine(self.source,Image.new("RGBA",(2,2)),[])
        with self.assertRaises(ValueError):
            refine_with(self.source,self.source,[],Mock(side_effect=AssertionError()))
        worker.close()

    def test_detail_tiles_keep_uniform_prediction_consistent_at_boundaries(self):
        photo = Image.new("RGB",(1500,1050),"grey")
        tri = Image.new("L", photo.size, 128)
        paint = ImageDraw.Draw(tri)
        for x in (18,399,900,1450):
            paint.line((x,0,x,1049),fill=0)
            paint.line((x+1,0,x+1,1049),fill=255)
        predict = Mock(side_effect=lambda rgb, mask: Image.new("L", rgb.size, 43))
        tiled = _detail_prediction(photo,tri,predict,2048)
        self.assertEqual(tiled.getextrema(),(43,43))
        self.assertGreater(predict.call_count,1)

    def test_readiness_checks_safetensors_tail_with_no_model_load(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/"config.json").write_text('{"model_type":"vitmatte"}')
            (root/"preprocessor_config.json").write_text('{"image_mean":[0.5]}')
            head = json.dumps({"x":{"data_offsets":[0,11]}}).encode()
            weights = root / "model.safetensors"
            data = len(head).to_bytes(8,"little")+head+bytes(11)
            weights.write_bytes(data[:-1])
            self.assertFalse(_weights_complete(root))
            weights.write_bytes(data)
            self.assertTrue(_weights_complete(root))
