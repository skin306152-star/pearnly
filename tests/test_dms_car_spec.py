"""DMS LINE 订车预览卡摊开车型规格（11-23 读代码发现：一直为空）。

规格卡读车型行的第 4–16 列，可会话快照的车型行只留前 3 列（`master_contract._compact`，够比对与按钮），所以永远取不到。
修法：选车时从本地完整主档存下那一行（`booking_qa_sync.car_spec`，进 `answers.car.spec`），规格卡先读它。不连库、不出网。
"""
import importlib
import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_dms"))


class _MasterSyncError(Exception):
    pass


def _stub(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


ROW = ["C1", "Yaris", "x", "y", "Toyota", "", "Sedan", "", "1.2 Smart", "", "G", "", "AT", "2026", "", "1.2", "599000", "extra"]


class CarSpec(unittest.TestCase):
    """只载两个被测模块：卡片文案（`line.cards`，要 Frappe）、主档读取（`snapshots.directory` 等）换成替身。"""

    def setUp(self):
        guard = mock.patch.dict(sys.modules)
        guard.start()
        self.addCleanup(guard.stop)
        for name in list(sys.modules):
            if name == "frappe" or name.startswith(("frappe.", "pearnly_core", "pearnly_dms")):
                del sys.modules[name]
        _stub("pearnly_dms.line.cards", _t=lambda key, *a, **k: key, _kv_row=lambda label, value: (label, value))
        _stub("pearnly_dms.snapshots.directory", Directory=object)
        _stub("pearnly_dms.contracts.client_base", DmsClientError=Exception)
        _stub("pearnly_dms.masters.master_contract", MasterSyncError=_MasterSyncError, build_paint_snapshot=None,
              build_snapshot=None, snapshot_rows=None)
        global booking_car_details, booking_qa_sync
        booking_car_details = importlib.import_module("pearnly_dms.booking.booking_car_details")
        booking_qa_sync = importlib.import_module("pearnly_dms.booking.conversation.booking_qa_sync")

    def test_the_spec_stored_at_pick_time_is_shown(self):
        qa = {"answers": {"car": {"id": "C1", "spec": ROW[:17]}},
              "master_snapshot": {"rows": {"cars": [ROW[:3]]}}}            # 快照只有前 3 列
        self.assertEqual(booking_car_details.rows(qa)[:3],
                         [("car.brand", "Toyota"), ("car.type", "Sedan"), ("car.desc", "1.2 Smart")])
        self.assertEqual(booking_car_details.rows(qa)[-1], ("car.price", "599000"))

    def test_an_old_session_without_the_spec_still_reads_the_snapshot(self):
        qa = {"answers": {"car": {"id": "C1"}}, "master_snapshot": {"rows": {"cars": [ROW]}}}
        self.assertEqual(booking_car_details.rows(qa)[0], ("car.brand", "Toyota"))
        self.assertEqual(booking_car_details.rows({"answers": {"car": {"id": "C1"}},
                                                   "master_snapshot": {"rows": {"cars": [ROW[:3]]}}}), [])

    def test_car_spec_reads_the_full_local_master_row(self):
        with mock.patch.object(booking_qa_sync, "get_masters", return_value={"cars": [["C0"], ROW, None]}):
            self.assertEqual(booking_qa_sync.car_spec({"endpoint_id": "E1"}, "C1"), ROW[:17])
            self.assertEqual(booking_qa_sync.car_spec({"endpoint_id": "E1"}, "C9"), [])
        with mock.patch.object(booking_qa_sync, "get_masters",
                               side_effect=_MasterSyncError("ERR_DMS_MASTER_UNAVAILABLE", "snapshot")):
            self.assertEqual(booking_qa_sync.car_spec({"endpoint_id": "E1"}, "C1"), [])


if __name__ == "__main__":
    unittest.main()
