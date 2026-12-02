"""Offline image-only vision regression checks."""
import base64
import io
import sys
import unittest
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    Image = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
import vision


@unittest.skipIf(Image is None, "Pillow is optional")
class VisionTests(unittest.TestCase):
    @staticmethod
    def obs(color):
        image = Image.new("RGB", (64, 40), color)
        buf = io.BytesIO()
        image.save(buf, format="JPEG")
        return {"image_jpeg_base64": base64.b64encode(buf.getvalue()).decode()}

    def test_uniform_center_water_has_center_offset(self):
        self.assertAlmostEqual(vision.water_offset(self.obs((20, 60, 140))), 0.0, delta=0.12)
    def test_center_wood_is_log2_distinguishes_bark_colors(self):
        if vision.Image is None:
            self.skipTest("PIL not installed")
        import base64, io

        def make_obs(rgb):
            im = vision.Image.new("RGB", (80, 60), rgb)
            buf = io.BytesIO()
            im.save(buf, format="JPEG")
            return {"image_jpeg_base64": base64.b64encode(buf.getvalue()).decode("ascii")}

        # acacia (冷灰 log2) -> True；树荫下暗色普通橡木/oak/birch/spruce 绝不误拒 -> False
        self.assertTrue(vision.center_wood_is_log2(make_obs((106, 99, 89))))
        self.assertFalse(vision.center_wood_is_log2(make_obs((56, 45, 27))))
        self.assertFalse(vision.center_wood_is_log2(make_obs((102, 81, 50))))
        self.assertFalse(vision.center_wood_is_log2(make_obs((206, 206, 201))))
        self.assertFalse(vision.center_wood_is_log2(make_obs((46, 29, 12))))

    def test_birch_offset_detects_vertical_birch_trunk_and_ignores_sky(self):
        if vision.Image is None:
            self.skipTest("PIL not installed")
        import base64, io
        img = vision.Image.new("RGB", (160, 100), (40, 80, 40))
        for x in range(120, 129):
            for y in range(30, 68):
                img.putpixel((x, y), (225, 222, 212))
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        off = vision.birch_offset({"image_jpeg_base64": base64.b64encode(buf.getvalue()).decode("ascii")})
        self.assertIsNotNone(off)
        self.assertGreater(off, 0.3)

        sky = vision.Image.new("RGB", (160, 100), (135, 185, 245))
        buf2 = io.BytesIO()
        sky.save(buf2, format="JPEG")
        self.assertIsNone(vision.birch_offset({"image_jpeg_base64": base64.b64encode(buf2.getvalue()).decode("ascii")}))


if __name__ == "__main__":
    unittest.main()
