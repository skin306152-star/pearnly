"""远程控制中转的计量与月度上限（infrastructure/remote-relay/meter.py）：重启不丢数、跨月归零、软硬两道线。"""
import importlib.util
import pathlib
import tempfile
import unittest

PATH = pathlib.Path(__file__).resolve().parents[1] / "infrastructure/remote-relay/meter.py"
spec = importlib.util.spec_from_file_location("remote_relay_meter", PATH)
meter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(meter)
GB = meter.GB


class Metering(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path, self.month = pathlib.Path(folder.name) / "usage.json", "2026-12"

    def make(self):
        return meter.Meter(self.path, 7, 9, month=lambda: self.month)

    def test_restarts_of_the_relay_or_the_meter_lose_nothing(self):
        first = self.make()
        first.seen(2 * GB)
        first.seen(3 * GB)
        first.seen(GB)  # 中转重启过，计数从 0 重来
        self.assertEqual(first.state()["sent_gb"], 4)
        again = self.make()
        again.seen(GB)
        self.assertEqual(again.state()["sent_gb"], 5)

    def test_soft_line_closes_hard_line_stops_and_a_new_month_reopens(self):
        made = self.make()
        made.seen(7 * GB)
        self.assertEqual((made.state()["open"], made.may_run()), (False, True))
        made.seen(9 * GB)
        self.assertFalse(made.may_run())
        self.month = "2027-01"
        self.assertEqual((made.state()["open"], made.may_run(), made.state()["sent_gb"]), (True, True, 0))

    def test_a_broken_record_stops_it_instead_of_starting_from_zero(self):
        self.path.write_text("{")
        with self.assertRaises(ValueError):
            self.make()


if __name__ == "__main__":
    unittest.main()
