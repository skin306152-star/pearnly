"""`cc-logs.py`（我们自己取电脑日志，NLT #9）：四个动作按产品的同一组函数走，fetch 写出文件，参数不对不动手。"""
import importlib.util
import tempfile
import unittest
from pathlib import Path

PATH = Path(__file__).resolve().parent / "cc-logs.py"
spec = importlib.util.spec_from_file_location("cc_logs", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Run(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.backend = {
            "list": lambda: self.calls.append(("list",)) or [{"id": "PC1"}],
            "start": lambda device, hours: self.calls.append(("start", device, hours)) or {"request": "r"},
            "status": lambda name: self.calls.append(("status", name)) or {"status": "done"},
            "taken": lambda name: (self.calls.append(("taken", name)) or b"PK zip", "cc-logs-PC1.zip"),
        }

    def test_each_action_goes_to_the_products_function(self):
        self.assertEqual(module.run(self.backend, ["list"]), [{"id": "PC1"}])
        self.assertEqual(module.run(self.backend, ["start", "PC1"]), {"request": "r"})
        module.run(self.backend, ["start", "PC1", "72"])
        self.assertEqual(module.run(self.backend, ["status", "r"]), {"status": "done"})
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "logs.zip"
            reply = module.run(self.backend, ["fetch", "r", str(out)])
            self.assertEqual(out.read_bytes(), b"PK zip")
        self.assertEqual(reply["bytes"], 6)
        self.assertEqual(self.calls, [("list",), ("start", "PC1", 24), ("start", "PC1", 72), ("status", "r"), ("taken", "r")])

    def test_wrong_arguments_do_nothing(self):
        for argv in ([], ["list", "x"], ["start"], ["fetch", "r"], ["drop", "r"]):
            with self.assertRaises(SystemExit):
                module.run(self.backend, argv)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
