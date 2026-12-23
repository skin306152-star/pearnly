"""直写 vs Express 原生的逐栏比对（``scripts/express-native-parity.py``）：判法抓得住 CMPLAPP 那类错、登记表写不全就不过、
缺语料报「没跑」而不是通过、基准里没有客户内容。真的比对要语料，在本机全闸门里跑。

    python3 tests/test_express_native_parity.py
"""
import contextlib
import copy
import importlib.util
import io
import os
import re
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("express_native_parity", ROOT / "scripts" / "express-native-parity.py")
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)

PAID, OWING = ("付清", "含税", "不按商品"), ("未付", "含税", "不按商品")


def cell(docs, tables=None, **cells):
    return {"docs": docs, "tables": Counter(tables or {"ARTRN": docs}), "cells": {f"ARTRN.{k}": Counter(v) for k, v in cells.items()}}


def baseline(states, touches=None):
    return {"kinds": {"IV": {"|".join(s): {"small": c} for s, c in states.items()}}, "touches": touches or {}}


NATIVE = baseline({PAID: cell(1739, CMPLAPP={"「Y」": 1739}), OWING: cell(20, CMPLAPP={"「N」": 20})})
ENTRY = {"id": "x", "cells": ["IV ARTRN.CMPLAPP"], "native": "N", "direct": "Y", "reason": "写错", "consequence": "未清报表里没有",
         "evidence": "实测：12-23", "decided": "主会话 12-23", "status": "待补"}


class JudgeTest(unittest.TestCase):
    def test_an_unpaid_document_marked_complete_is_caught_because_states_are_kept_apart(self):
        found = P.compare(NATIVE, {"IV": {OWING: cell(10, CMPLAPP={"「Y」": 10})}}, {})
        self.assertEqual(set(found), {("IV", "ARTRN.CMPLAPP")})
        self.assertIn("未付", found["IV", "ARTRN.CMPLAPP"][0])

    def test_mixing_the_states_is_exactly_what_hid_it(self):
        mixed = baseline({PAID: cell(1741, CMPLAPP={"「Y」": 1739, "「N」": 2})})
        self.assertEqual(P.compare(mixed, {"IV": {PAID: cell(10, CMPLAPP={"「Y」": 10})}}, {}), {})

    def test_a_document_written_like_express_is_quiet(self):
        self.assertEqual(P.compare(NATIVE, {"IV": {OWING: cell(3, CMPLAPP={"「N」": 3})}}, {}), {})

    def test_a_state_with_too_few_native_documents_drops_only_the_last_step_and_says_so(self):
        found = P.compare(NATIVE, {"IV": {("未付", "含税", "按商品"): cell(2, CMPLAPP={"「Y」": 2})}}, {})
        self.assertIn("按 未付|含税 比", found["IV", "ARTRN.CMPLAPP"][0])
        found = P.compare(NATIVE, {"IV": {("未付", "整单免税", "按商品"): cell(2, CMPLAPP={"「Y」": 2})}}, {})   # 税种不同不顶替
        self.assertEqual(set(found), {("IV", "<无原生样本>")})

    def test_no_native_document_at_all_is_reported_instead_of_passing(self):
        few = baseline({PAID: cell(P.MIN_DOCS - 1)})   # 一两张说明不了什么，也算没有
        self.assertEqual(set(P.compare(few, {"IV": {PAID: cell(1)}}, {})), {("IV", "<无原生样本>")})
        found = P.compare(NATIVE, {"RR": {OWING: cell(1)}, "IV": {("部分", "含税", "不按商品"): cell(1)}}, {})
        self.assertEqual(set(found), {("RR", "<无原生样本>"), ("IV", "<无原生样本>")})

    def test_a_table_express_always_writes_and_we_never_do(self):
        native = baseline({OWING: cell(9, {"ARTRN": 9, "STTAK": 9})})
        self.assertEqual(set(P.compare(native, {"IV": {OWING: cell(4)}}, {})), {("IV", "STTAK.<行>")})
        self.assertEqual(set(P.compare(native, {"IV": {OWING: cell(4, {"ARTRN": 4, "STTAK": 3})}}, {})), {("IV", "STTAK.<行>")})  # 缺一张也算
        self.assertEqual(P.compare(native, {"IV": {OWING: cell(4, {"ARTRN": 4, "STTAK": 4})}}, {}), {})

    def test_a_master_column_express_moves_and_we_never_do(self):
        native = baseline({OWING: cell(9)}, {"IV": {"docs": 2, "columns": {"ARMAS.LASIVC": 1, "ARMAS.BALANCE": 2}}})
        found = P.compare(native, {}, {"IV": {"docs": 5, "columns": Counter({"ARMAS.BALANCE": 5})}})
        self.assertEqual(set(found), {("IV", "ARMAS.LASIVC<会改>")})

    def test_a_converted_quantity_with_the_printed_price_is_caught(self):
        """D-45：2 打 × 120 写成 24 个 × 120、行金额 240，每一栏的形状都像原生，要核数。"""
        def row(qty, price, amount, disc=""):
            return {"TRNQTY": qty, "UNITPR": price, "TRNVAL": amount, "DISC": disc}
        self.assertTrue(P.price_problem(row(24.0, 120.0, 240.0), 2))
        for fine in (row(24.0, 10.0, 240.0), row(2.0, 120.0, 240.0), row(12.0, 8.33, 100.0), row(2.0, 120.0, 230.0, "10.00"), row(0.0, 0.0, 50.0)):
            self.assertEqual(P.price_problem(fine, 2), "")
        self.assertTrue(P.price_problem(row(12.0, 8.33, 100.0), 4))   # 设 4 位的账套应当写 8.3333

    def test_one_small_group_is_not_drowned_by_a_large_one(self):
        """大账本 15 万张、测试账套 80 张各一种写法：写成任何一种都算照原生。"""
        native = {"kinds": {"IV": {"|".join(OWING): {"large": cell(150000, FLGVAT={"「2」": 150000}), "small": cell(80, FLGVAT={"「1」": 80})}}},
                  "touches": {}}
        for mark in ("「1」", "「2」"):
            self.assertEqual(P.compare(native, {"IV": {OWING: cell(5, FLGVAT={mark: 5})}}, {}), {}, mark)
        self.assertTrue(P.compare(native, {"IV": {OWING: cell(5, FLGVAT={"「0」": 5})}}, {}))


class ShapeTest(unittest.TestCase):
    HEAD = {"DOCNUM": "IV0000001", "DOCDAT": "20261223", "YOUREF": "A-1", "DUEDAT": "20270101"}

    def test_content_never_leaves_the_corpus(self):
        for name, got, want in (("CUSNAM", "บริษัท ลูกค้า จำกัด", "有值"), ("CUSCOD", "ก1", "有值"), ("TAXID", "0105500000000", "有值"),
                                ("NETAMT", 1234.5, "正"), ("NETAMT", 0.0, "0"), ("DISC", -3.0, "负"), ("DEPCOD", "", "空"),
                                ("REFNUM", "IV0000001", "=DOCNUM"), ("REFNUM", "A-1", "=YOUREF"), ("VATDAT", "20261223", "=DOCDAT"),
                                ("CMPLAPP", "N", "「N」"), ("BILNUM", "BL69/001", "有值")):
            self.assertEqual(P.shape(name, got, self.HEAD), want, name)

    def test_a_cell_is_not_compared_with_itself(self):
        head = {k: v for k, v in self.HEAD.items() if k != "DOCNUM"}
        self.assertEqual(P.shape("DOCNUM", "IV0000001", head), "有值")

    def test_columns_that_follow_the_header_or_the_party(self):
        head, party = {**self.HEAD, "DEPCOD": "CPI", "ORGNUM": 0.0}, {"ORGNUM": None, "TAXID": "0105", "AREACOD": "10"}
        self.assertEqual(P.shape("DEPCOD", "CPI", head, beside=head, party=party), "同单头")
        self.assertEqual(P.shape("DEPCOD", "", head, beside=head, party=party), "不同单头")  # 12-15 税记录漏写部门就是这种
        self.assertEqual(P.shape("ORGNUM", 0.0, head, party=party), "同主档")
        self.assertEqual(P.shape("AREACOD", "", head, party=party), "不同主档")
        self.assertEqual(P.shape("TAXID", "0199", head, beside=head, party=party), "不同主档")
        self.assertEqual(P.shape("CHGDAT", "20261223", head), "有值")

    def test_states(self):
        head = {"VATAMT": 7.0, "FLGVAT": "2", "REMAMT": 107.0, "RCVAMT": 0.0}
        self.assertEqual(P.state("IV", head, True), ("未付", "含税", "按商品"))
        self.assertEqual(P.state("IV", {**head, "RCVAMT": 7.0, "REMAMT": 100.0}, False), ("部分", "含税", "不按商品"))
        self.assertEqual(P.state("HP", {"VATAMT": 7.0, "REMAMT": 0.0, "CHQPAY": 107.0}, False), ("付清", "其他方式", "含税", "不按商品"))
        self.assertEqual(P.state("RR", {"VATAMT": 0.0, "FLGVAT": "2", "REMAMT": 5.0}, False)[1], "整单免税")
        self.assertEqual(P.state("RR", {"VATAMT": 0.0, "FLGVAT": "0", "REMAMT": 5.0}, False)[1], "无税")
        self.assertEqual(P.state("TK", {"DOCSTAT": "C"}, True), ("作废",))
        self.assertEqual(P.state("RL", {}, True, True), ("有效", "分仓计价"))
        self.assertEqual(P.state("SR", {**head, "CNTYP": "3", "REMAMT": 0.0}, False)[0], "退现金")


class RegistryTest(unittest.TestCase):
    def test_the_registry_in_the_repository_is_complete(self):
        self.assertEqual(P.registry_problems(P.load(P.DIFFERENCES)), [])

    def test_an_existing_way_of_writing_is_not_a_reason(self):
        for word in P.EMPTY_WORDS:
            self.assertTrue(P.registry_problems({"differences": [{**ENTRY, "reason": word}]}), word)

    def test_every_field_is_needed(self):
        self.assertEqual(P.registry_problems({"differences": [ENTRY]}), [])
        for key in P.NEEDED:
            self.assertTrue(P.registry_problems({"differences": [{**ENTRY, key: ""}]}), key)
        self.assertTrue(P.registry_problems({"differences": [{**ENTRY, "evidence": "应该没事"}]}))
        self.assertTrue(P.registry_problems({"differences": [{**ENTRY, "status": "随便"}]}))
        self.assertTrue(P.registry_problems({"differences": [{**ENTRY, "reproduced": False}]}))
        self.assertTrue(P.registry_problems({"differences": [ENTRY, copy.deepcopy(ENTRY)]}))

    def test_unregistered_and_outdated_both_fail(self):
        found = {("IV", "ARTRN.CMPLAPP"): ["…"], ("RR", "APTRN.CMPLAPP"): ["…"]}
        missing, stale = P.verdict(found, {"differences": [ENTRY]})
        self.assertEqual((set(missing), stale), ({("RR", "APTRN.CMPLAPP")}, []))
        missing, stale = P.verdict({}, {"differences": [ENTRY]})
        self.assertEqual((missing, len(stale)), ({}, 1))
        self.assertEqual(P.verdict({}, {"differences": [{**ENTRY, "reproduced": False}]}), ({}, []))


class CorpusTest(unittest.TestCase):
    def run_without_corpus(self, *command, env=None):
        with tempfile.TemporaryDirectory() as empty, mock.patch.dict(os.environ, {"PEARNLY_EXPRESS_CORPUS": empty, **(env or {})}), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            if env is None:
                os.environ.pop("GITHUB_OUTPUT", None)
            return P.main(list(command)), out.getvalue()

    def test_without_the_corpus_it_says_not_run_and_does_not_pass(self):
        code, said = self.run_without_corpus("check")
        self.assertEqual(code, P.NOT_RUN)
        self.assertNotEqual(code, 0)
        self.assertIn("没跑（缺语料）", said)

    def test_github_skips_the_step_and_shows_a_warning(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            code, said = self.run_without_corpus("corpus", env={"GITHUB_OUTPUT": str(out)})
            self.assertEqual((code, out.read_text(encoding="utf-8")), (0, "present=false\n"))
            self.assertIn("::warning", said)
        flow = (ROOT / ".github" / "workflows" / "development.yml").read_text(encoding="utf-8")
        self.assertRegex(flow, r"if: steps\.express_corpus\.outputs\.present == 'true'\n\s+run: python3 scripts/express-native-parity\.py check")


class BaselineTest(unittest.TestCase):
    """基准进公开仓库：只许有形状词与两位以内的标记，不许有任何别的文字。"""

    def test_only_shapes_and_marks(self):
        allowed = re.compile(r"空|0|正|负|有值|不?同单头|不?同主档|=(" + "|".join(P.SAME_AS) + r")|「[ -~]{1,2}」")
        made = P.load(P.BASELINE)
        for kind, states in made["kinds"].items():
            for status, groups in states.items():
                for group, got in groups.items():
                    self.assertIn(group, ("large", "small"))
                    for column, shapes in got["cells"].items():
                        self.assertRegex(column, r"^[A-Z]+(/库存|/非库存|/减)?\.[A-Z0-9_]+$")
                        for name in shapes:
                            self.assertTrue(allowed.fullmatch(name), f"{kind} {status} {column} {name}")
        self.assertTrue(all(re.fullmatch(r"[A-Z]+\.[A-Z0-9_]+", c) for t in made["touches"].values() for c in t["columns"]))

    def test_the_states_that_hid_the_mistake_are_apart(self):
        made = P.load(P.BASELINE)
        for kind, column in (("IV", "ARTRN.CMPLAPP"), ("RR", "APTRN.CMPLAPP")):
            _, owing = P.native_cell(made, kind, ("未付", "含税", "不按商品"))
            _, paid = P.native_cell(made, kind, ("付清", "含税", "按商品"))
            for groups, mark in ((owing, "「N」"), (paid, "「Y」")):
                merged = sum((Counter(c["cells"][column]) for c in groups.values()), Counter())
                self.assertGreater(merged[mark] / sum(merged.values()), 0.98, (kind, mark, merged))


if __name__ == "__main__":
    unittest.main()
