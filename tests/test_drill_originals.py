"""每月恢复演练里的原件核对（`infrastructure/oracle-watch/check_originals.py`）：登记对原件目录，报缺的与没人认的。"""
import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "infrastructure/oracle-watch/check_originals.py"
spec = importlib.util.spec_from_file_location("check_originals", SCRIPT)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

SITE, TEST = "acme.example.com", "testerp.example.com"
DAY = 86400


def name(letter, site=SITE, kind="ERO"):
    return f"{site}/originals/{kind}-{letter * 48}.jpg"


class Originals(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.now = time.time()

    def store(self, name, days=30):
        path = self.root / "store" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        os.utime(path, (self.now - days * DAY,) * 2)

    def test_registrations_are_read_from_an_unpacked_archive(self):
        folder = self.root / "unpacked" / "private" / "files"
        folder.mkdir(parents=True)
        entry = json.dumps({"filename": "ใบกำกับ.jpg", "ref": f"oracle://{name('a')}#{'f' * 64}"}, ensure_ascii=False).encode()
        (folder / f"ERO-{'a' * 48}x1.bin").write_bytes(check.PREFIX + entry)
        (folder / "other.bin").write_bytes(b"not a registration")
        (folder / "photo.jpg").write_bytes(b"x")
        self.assertEqual(list(check.collect(self.root / "unpacked")), [(f"ERO-{'a' * 48}x1.bin", name("a"))])

    def test_missing_and_unclaimed_originals_are_told_apart(self):
        for letter in "acd":
            self.store(name(letter))
        self.store(name("e"), days=3)                 # 还没满 7 天：可能正要登记
        self.store(name("f", kind="CWS"))             # Cowork 的引用在库里，不在登记文件里
        self.store(name("a", TEST))                   # 没进备份的站不核
        registered = {"a.bin": name("a"), "b.bin": name("b"), "c.bin": name("c"), "gone.bin": name("9")}
        live = {"a.bin", "b.bin", "c.bin"}            # gone.bin：备份之后删掉的，原件跟着没了，不算缺
        found = check.compare(self.root / "store", registered, live, [name("f", kind="CWS")], self.now - DAY, self.now)
        self.assertEqual(found, (4, [name("b")], [name("d")], [SITE]))


if __name__ == "__main__":
    unittest.main()
