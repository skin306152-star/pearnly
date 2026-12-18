# -*- coding: utf-8 -*-
"""明细行的品名以主档为准（用户 12-18「是票面文字就照主档改」，评估 docs/work/2026-12-18-item-master-text-评估.md）：
`account_rules.localize_stcrd` 是所有写 STCRD 明细的入口（销售 / 采购库存行、非库存行、直接科目行、收银退货、调拨、出入库单）。"""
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

from companion import account_rules  # noqa: E402
from companion import cdx_reindex  # noqa: E402
from companion import dbf_schema as S  # noqa: E402
from companion import unit_code  # noqa: E402


class ItemMasterText(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(cdx_reindex, "runner_available", lambda: False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.acct = self.tmp / "70EXP" / "test"
        self.acct.mkdir(parents=True)
        for name, spec in S.TABLE_SPECS.items():
            t = dbf.Table(str(self.acct / f"{name}.DBF"), spec, codepage=S.CODEPAGE, dbf_type=S.DBF_TYPE)
            t.open(dbf.READ_WRITE)
            t.close()
        t = dbf.Table(str(self.acct / "STMAS.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        t.append({"STKCOD": "ICE01", "STKDES": "น้ำแข็งยูนิต", "STKTYP": "0", "QUCOD": "ถง", "SQUCOD": "ลง", "SFACTOR": 10.0})
        t.append({"STKCOD": "SRV01", "STKDES": "ค่าบริการ", "STKTYP": "3", "QUCOD": "คร"})
        t.close()
        # 单位表：票面写法 → 码（不依赖合成账套的 ISTAB）
        units = {"ถุง": "ถง", "ลัง": "ลง", "กิโลกรัม": "กก", "ครั้ง": "คร"}
        patcher = mock.patch.object(unit_code, "resolve", lambda _dir, unit: units.get(unit, ""))
        patcher.start()
        self.addCleanup(patcher.stop)

    def localize(self, code, name, unit, **kw):
        return account_rules.localize_stcrd(self.acct, {"STKCOD": code, "STKDES": name, "TFACTOR": 1.0}, unit, "01", **kw)

    def test_the_name_comes_from_the_master(self):
        self.assertEqual(self.localize("ICE01", "น้ำแข็ง ยูนิตก้อน", "ถุง")["STKDES"], "น้ำแข็งยูนิต")
        self.assertEqual(self.localize("SRV01", "ค่าบริการติดตั้ง 3 จุด", "ครั้ง")["STKDES"], "ค่าบริการ")

    def test_a_unit_of_the_item_is_kept(self):
        row = self.localize("ICE01", "x", "ลัง")
        self.assertEqual(row["TQUCOD"], "ลง")  # 包装单位，倍数由库存那一路（stock_units）写

    def test_the_line_unit_stays_and_an_empty_one_takes_the_stock_unit(self):
        """单位不跟主档改：非库存行原生可以用主档以外的单位（69SINCER 会计录的采购服务行 45% 是这样）；行上没单位才补库存单位、倍数 1。"""
        row = self.localize("SRV01", "x", "กิโลกรัม")
        self.assertEqual(row["TQUCOD"], "กก")
        row = self.localize("SRV01", "x", "")
        self.assertEqual((row["TQUCOD"], row["TFACTOR"]), ("คร", 1.0))

    def test_a_code_without_master_keeps_the_document_text(self):
        """只写科目码的直接科目行（主档里没有这个码）：照旧写票面。"""
        row = self.localize("51-03-01-00", "ค่าน้ำมัน", "ครั้ง")
        self.assertEqual((row["STKDES"], row["TQUCOD"]), ("ค่าน้ำมัน", "คร"))

    def test_a_header_remark_is_kept(self):
        """调拨 RL 有单头说明时品名栏写说明（原生）。"""
        self.assertEqual(self.localize("ICE01", "ย้ายไปสาขา 2", "ถุง", keep_text=True)["STKDES"], "ย้ายไปสาขา 2")


if __name__ == "__main__":
    unittest.main()
