# -*- coding: utf-8 -*-
"""小票税额抵不抵进项的历史口径串（``input_vat``，12-03）：按供应商数 APTRN 里有税额的进货单，价格类型 1 / 2 算抵；
没有税额的、作废的、Pearnly 写的、不是现购 / 赊购的不算；随两条主档上报（心跳目录、ERP 主档）。合成账套。"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import dbf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import _synth_account  # noqa: E402

from companion import catalog_probe, cdx_reindex, express_masters, input_vat  # noqa: E402
from companion import dbf_schema as S  # noqa: E402


class InputVatHistoryTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(cdx_reindex, "runner_available", lambda: False)
        patcher.start()
        self.addCleanup(patcher.stop)
        input_vat._cache.clear()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.acct = _synth_account.build(self.tmp / "70EXP" / "test")

    def _bills(self, *rows):
        """APTRN 里放几张 Express 人录的单：(供应商, 价格类型, 税额[, 单别 RECTYP, 录入人, 状态])。"""
        t = dbf.Table(str(self.acct / "APTRN.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        try:
            for index, row in enumerate(rows):
                supcod, flgvat, vat, rectyp, userid, stat = (*row, "1", "ACC", "N")[:6] if len(row) == 3 else row
                t.append({"RECTYP": rectyp, "DOCNUM": f"HP000{index:04d}", "SUPCOD": supcod, "FLGVAT": flgvat,
                          "VATAMT": vat, "USERID": userid, "DOCSTAT": stat})
        finally:
            t.close()

    def test_each_supplier_gets_its_claim_history(self):
        self._bills(("S001", "1", 65.85), ("S001", "1", 43.90), ("S001", "1", 0),  # 一贯抵；无税额的那张不算
                    ("S002", "0", 7.00), ("S002", "0", 0),                         # 有税额却按无税录 → 不抵
                    ("S003", "1", 7.00), ("S003", "0", 3.50),                      # 两种都有
                    ("S004", "0", 0), ("S004", "1", 0))                            # 全是没税额的 → 没有历史
        self.assertEqual(input_vat.history(self.acct), {"S001": "Y", "S002": "N", "S003": "NY"})

    def test_cancelled_pearnly_and_other_document_types_do_not_count(self):
        self._bills(("S001", "1", 7.00),
                    ("S001", "0", 7.00, "1", "ACC", "C"),           # 作废
                    ("S001", "0", 7.00, "1", S.PEARNLY_USERID, "N"),  # Pearnly 写的
                    ("S001", "0", 7.00, "5", "ACC", "N"))            # 退货 / 减项等别的单别
        self.assertEqual(input_vat.history(self.acct), {"S001": "Y"})

    def test_new_rows_are_read_incrementally(self):
        self._bills(("S001", "1", 7.00))
        self.assertEqual(input_vat.history(self.acct), {"S001": "Y"})
        self._bills(("S001", "0", 7.00))
        self.assertEqual(input_vat.history(self.acct), {"S001": "NY"})

    def test_both_supplier_reports_carry_the_history(self):
        self._bills(("S001", "1", 7.00))
        t = dbf.Table(str(self.acct / "APMAS.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        try:
            for code in ("S001", "S009"):
                t.append({"SUPCOD": code, "SUPNAM": "ผู้ขาย " + code})
        finally:
            t.close()
        rows = {row["code"]: row for row in catalog_probe.probe_suppliers(self.acct)}
        self.assertEqual((rows["S001"][input_vat.KEY], rows["S009"][input_vat.KEY]), ("Y", input_vat.NO_HISTORY))
        masters = {row["code"]: row for row in express_masters._service_vat(
            [{"code": "S001"}, {"code": "S009"}], self.acct)}
        self.assertEqual((masters["S001"][input_vat.KEY], masters["S009"][input_vat.KEY]), ("Y", input_vat.NO_HISTORY))

    def test_a_book_without_aptrn_reports_no_history_and_a_broken_read_reports_nothing(self):
        (self.acct / "APTRN.DBF").unlink()
        self.assertEqual(input_vat.supplier_report(self.acct), ({}, True))
        with mock.patch.object(input_vat, "_table", lambda *_a: self.acct / "APMAS.DBF"), \
                mock.patch.object(input_vat, "history", side_effect=RuntimeError("bad")):
            self.assertEqual(input_vat.supplier_report(self.acct), ({}, False))


if __name__ == "__main__":
    unittest.main()
