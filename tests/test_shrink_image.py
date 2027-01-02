"""服务端缩照片（`pearnly_core.desk.upload.shrink_image`，CC 里交的物料图片用）：只缩不放大、按 EXIF 转正、透明铺白底、读不出报人话。

要 Pillow：在生产镜像里跑（`scripts/run-offline-tests.py --image`）。

    python3 tests/test_shrink_image.py
"""
import io
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/pearnly_core"))


def _throw(message, *_args):
    raise ValueError(message)


sys.modules["frappe"] = types.SimpleNamespace(_=lambda text: text, throw=_throw)

from PIL import Image  # noqa: E402

from pearnly_core.desk.upload import ITEM_PHOTO_EDGE, item_photo, shrink_image  # noqa: E402


def picture(size, mode="RGB", kind="PNG", color=0, **save):
    out = io.BytesIO()
    Image.new(mode, size, color).save(out, kind, **save)
    return out.getvalue()


def read(content):
    return Image.open(io.BytesIO(content))


class Shrink(unittest.TestCase):
    def test_a_large_photo_is_scaled_to_the_long_edge_as_jpeg(self):
        content, name = shrink_image(picture((3000, 2000)), "a.b.png", 1024)
        self.assertEqual((read(content).size, read(content).format, name), ((1024, 683), "JPEG", "a.b.jpg"))

    def test_a_small_one_is_returned_as_it_is(self):
        given = picture((300, 200))
        self.assertEqual(shrink_image(given, "q.png", 1024), (given, "q.png"))

    def test_item_pictures_all_become_small_jpegs(self):
        for given, name, size in ((picture((3000, 2000)), "a.png", (ITEM_PHOTO_EDGE, 683)), (picture((640, 480)), "capture.png", (640, 480)),
                                  (picture((640, 480), kind="TIFF"), "scan.tif", (640, 480))):
            content, filename = item_photo(given, name)
            self.assertEqual((read(content).format, read(content).size, filename.rpartition(".")[2]), ("JPEG", size, "jpg"))

    def test_a_photo_taken_sideways_is_turned(self):
        exif = Image.Exif()
        exif[0x0112] = 6
        content, _name = shrink_image(picture((3000, 2000), kind="JPEG", exif=exif), "a.jpg", 1024)
        self.assertEqual(read(content).size, (683, 1024))

    def test_transparent_becomes_white(self):
        content, _name = shrink_image(picture((2000, 2000), "RGBA", color=(0, 0, 0, 0)), "a.png", 1024)
        self.assertEqual(read(content).getpixel((5, 5)), (255, 255, 255))

    def test_what_cannot_be_read_is_said_plainly(self):
        with self.assertRaisesRegex(ValueError, "This photo could not be read"):
            shrink_image(b"not an image", "a.png", 1024)


if __name__ == "__main__":
    unittest.main()
