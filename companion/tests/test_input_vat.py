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

    def test_cc_written_documents_are_asked_only_for_the_new_candidates(self):
        """CC 写的单不算历史：只拿新读到的候选单号问 ``writer_id.cc_written``（几张按索引读凭证头），不整读 GLJNL 认全部 CC 凭证
        （12-11：以前 APTRN 一有新增行就整读 GLJNL）；结论同以前（CC 写的那张不算）。"""
        from companion import writer_id

        asked = []
        with mock.patch.object(writer_id, "cc_vouchers", side_effect=AssertionError("whole GLJNL read")), \
                mock.patch.object(writer_id, "cc_written",
                                  side_effect=lambda _d, docnums: asked.append(set(docnums)) or {"HP0000001"} & set(docnums)):
            self._bills(("S001", "1", 7.00), ("S002", "0", 7.00), ("S003", "0", 0))
            self.assertEqual(input_vat.history(self.acct), {"S001": "Y"})   # HP0000001（S002）是 CC 写的
            self.assertEqual(asked, [{"HP0000000", "HP0000001"}])          # 没税额的那张不是候选
            self.assertEqual(input_vat.history(self.acct), {"S001": "Y"})   # 没有新增行：不问
            self.assertEqual(len(asked), 1)

    def test_rows_are_read_in_four_megabyte_blocks_whole_rows_even_on_short_reads(self):
        import io

        from companion import service_vat

        rlen, hlen, count = 1000, 64, 10000
        body = bytes(hlen) + b"".join(bytes([65 + i % 26]) * rlen for i in range(count))

        class Short(io.BytesIO):
            def read(self, size=-1):   # 网络盘上不缓冲的句柄一次可能只回一部分
                return super().read(min(size, 70001) if size and size > 0 else size)

        got = list(service_vat.blocks(Short(body), 0, count, hlen, rlen))
        self.assertEqual(b"".join(got), body[hlen:])
        self.assertEqual({len(block) % rlen for block in got}, {0})
        self.assertEqual(len(got), -(-count * rlen // (service_vat.BLOCK_BYTES // rlen * rlen)))
        self.assertTrue(all(len(block) <= service_vat.BLOCK_BYTES for block in got) and service_vat.BLOCK_BYTES == 4 * 1024 * 1024)
        self.assertEqual(b"".join(service_vat.blocks(Short(body), 9990, count, hlen, rlen)), body[hlen + 9990 * rlen:])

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
