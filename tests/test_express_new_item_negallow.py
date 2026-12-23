"""新建库存物料的「允许负库存」（12-17，评估 docs/work/2026-12-17-allow-negative-stock.md）：共用写账规则。

不连库、不依赖 Frappe：
- 只有随单新建的库存物料带值（选了「新建」，或没对照、名字对不上库存品）；选已有物料、名字对得上、服务行、行上带码的都不带；
- 勾了（Y）才写 Y；没勾（N）、没答、无人在场都不写（留空跟账套，用户 12-17 定；无人在场连记住的 Y 也不用，12-18）；
- 同名几行只算一件，载荷里同名的新建行都带同一值；
- 映射器出的载荷行带 ``negallow``、盖 21；不带值的载荷与以前一样。
"""
import pathlib
import sys
import unittest
from datetime import date

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.cc_desktop.wire import report_rules  # noqa: E402
from pearnly_core.express_rules.push import choices, new_item_negallow as neg, written_check  # noqa: E402
from pearnly_core.express_rules.push.mapper import build_express_payload  # noqa: E402

TAX = "0105550000001"
PRODUCTS = [{"code": "ICE01", "name": "Ice", "kind": "stock"}, {"code": "FRT01", "name": "Freight", "kind": "service"}]
CONFIG = {"reported_products": PRODUCTS, "reported_accounts": [{"code": "53-01"}]}


def _fields(*names):
    return {"seller_name": "Synthetic Supplier", "seller_tax": TAX,
            "items": [{"name": name, "qty": "1", "subtotal": "10"} for name in names]}


def _key(name):
    return choices.item_subject("purchase", TAX, "Synthetic Supplier", name)


def _resolve(fields, remembered=None, config=CONFIG, posting_kind="stock", unattended=False):
    return choices.resolve(fields, direction="purchase", posting_kind=posting_kind, config=config,
                           remembered=remembered or {}, unattended=unattended)


class ValueTest(unittest.TestCase):
    def test_only_a_ticked_answer_is_written(self):
        self.assertEqual([neg.answered(v) for v in ("y", "N", "", "A", None, "x")], ["Y", "N", "", "", "", ""])
        self.assertEqual([neg.value_for(v) for v in ("Y", "y", "N", "", None, "A")], ["Y", "Y", "", "", "", ""])


class SplitTest(unittest.TestCase):
    def test_a_tick_is_taken_only_next_to_a_new_item_answer(self):
        answers = [{"kind": "item", "subject": "s1", "value": "__new__"}, {"kind": "negallow", "subject": "s1", "value": "y", "label": "Box"},
                   {"kind": "payment", "subject": "p", "value": "cash"}]
        rest, ticks = neg.split_answers(answers)
        self.assertEqual([row["kind"] for row in rest], ["item", "payment"])
        self.assertEqual(ticks, [("s1", "Y", "Box")])
        for wrong in ([{"kind": "negallow", "subject": "s1", "value": "Y"}],  # 没配上「新建」
                      [{"kind": "item", "subject": "s1", "value": "ICE01"}, {"kind": "negallow", "subject": "s1", "value": "Y"}],
                      [{"kind": "item", "subject": "s1", "value": "__new__"}, {"kind": "negallow", "subject": "s1", "value": "A"}]):
            with self.assertRaises(neg.Unpaired):
                neg.split_answers(wrong)


class ResolveTest(unittest.TestCase):
    def test_without_an_answer_nothing_is_added(self):
        out = _resolve(_fields("Box", "Mug"), {"item": {_key("Box"): choices.NEW}})
        self.assertNotIn(neg.KIND, out["applied"])

    def test_a_tick_rides_only_on_new_items_and_an_unticked_answer_writes_nothing(self):
        memory = {"item": {_key("Box"): choices.NEW, _key("Cup"): "ICE01"},
                  neg.KIND: {_key("Box"): "Y", _key("Cup"): "Y", _key("Ice"): "Y", _key("Mug"): "Y"}}
        out = _resolve(_fields("Box", "Cup", "Ice", "Box", "Mug"), memory)
        # Cup 选了已有、Ice 对得上库存品；Mug 没对照、名字对不上：CC 照名新建，答过就带
        self.assertEqual(out["applied"][neg.KIND], {"box": "Y", "mug": "Y"})
        out = _resolve(_fields("Box"), {"item": {_key("Box"): choices.NEW}, neg.KIND: {_key("Box"): "N"}})
        self.assertNotIn(neg.KIND, out["applied"])
        out = _resolve(_fields("Mug"), {neg.KIND: {_key("Mug"): "Y"}}, posting_kind="service")
        self.assertNotIn(neg.KIND, out["applied"])
        out = _resolve(_fields("Mug"), {neg.KIND: {_key("Mug"): "Y"}}, config={**CONFIG, "reported_products": []})
        self.assertNotIn(neg.KIND, out["applied"])  # 目录没报：判不出新不新

    def test_unattended_writes_nothing_even_with_a_remembered_yes(self):
        # 用户口径「无人在场不写」（12-18 主会话按字面定）：文件夹 / 定时任务连账套里人答过的 Y 也不用，载荷不带 negallow
        memory = {"item": {_key("Box"): choices.NEW}, neg.KIND: {_key("Box"): "Y", _key("Mug"): "Y"}}
        out = _resolve(_fields("Box", "Mug"), memory, unattended=True)
        self.assertNotIn(neg.KIND, out["applied"])
        self.assertEqual(_resolve(_fields("Box", "Mug"), memory)["applied"][neg.KIND], {"box": "Y", "mug": "Y"})

    def test_a_line_with_its_own_code_is_left_alone(self):
        fields = _fields("Box")
        fields["items"][0]["code"] = "BOX01"
        out = _resolve(fields, {"item": {_key("Box"): choices.NEW}, neg.KIND: {_key("Box"): "Y"}})
        self.assertNotIn(neg.KIND, out["applied"])


class QuestionMarkTest(unittest.TestCase):
    """「新建」下面出不出「允许负库存」与写入同一个判据（12-19 真机 B6：销售服务行那一题答新建建出非库存服务品，卡上却出了勾选框、
    勾了白勾）：每一道存货题，答「新建」并勾上后，载荷带不带 ``negallow`` 恰好等于这道题没标 ``no_negallow``。"""

    CATALOG = PRODUCTS + [{"code": "ICE02", "name": "Ice", "kind": "service"},  # 同名几件（库存 + 非库存）
                          {"code": "SRV01", "name": "Install", "kind": "service"}]

    def _questions(self, direction, posting_kind, undeclared, names):
        side = "buyer" if direction == "sales" else "seller"
        fields = {f"{side}_name": "Synthetic Party", f"{side}_tax": TAX,
                  "items": [{"name": name, "qty": "1", "subtotal": "10"} for name in names]}
        config = {**CONFIG, "reported_products": self.CATALOG}

        def run(remembered):
            return choices.resolve(fields, direction=direction, posting_kind=posting_kind, config=config,
                                   remembered=remembered, undeclared_lines=undeclared)

        return run, [q for q in run({})["needed"] if q["kind"] == "item"]

    def test_the_tick_is_offered_exactly_where_a_new_item_is_a_stock_item(self):
        seen = {"marked": 0, "offered": 0}
        for direction in ("sales", "purchase"):
            for posting_kind in (None, "stock", "service"):
                for undeclared in (False, True):
                    run, questions = self._questions(direction, posting_kind, undeclared, ["Box", "Ice", "Install fee"])
                    for question in questions:
                        with self.subTest(direction=direction, posting_kind=posting_kind, undeclared=undeclared,
                                          label=question["label"]):
                            out = run({"item": {question["subject"]: choices.NEW}, neg.KIND: {question["subject"]: "Y"}})
                            written = choices.norm_name(question["label"]) in (out["applied"].get(neg.KIND) or {})
                            marked = bool(question.get(neg.QUESTION_FLAG))
                            self.assertEqual(written, not marked)
                            seen["marked" if marked else "offered"] += 1
        self.assertTrue(seen["marked"] and seen["offered"], seen)  # 两种题都出现过，断言不是空转

    def test_the_sales_service_line_question_is_marked(self):
        """B6 那一题：周期制账套（不按行问）的销售服务行对不上，出存货题，答新建 = 新建非库存服务品。"""
        run, questions = self._questions("sales", None, False, ["Install fee"])
        self.assertEqual([bool(q.get(neg.QUESTION_FLAG)) for q in questions], [True])
        from pearnly_core.write_precheck import contracts

        self.assertEqual(contracts.NO_NEGALLOW, neg.QUESTION_FLAG)  # 卡片层认的是同一个键


class PayloadTest(unittest.TestCase):
    def _payload(self, applied):
        fields = {"seller_name": "Synthetic Supplier", "seller_tax": TAX, "subtotal": "100.00", "vat": "7.00",
                  "invoice_number": "SYN-9", "posting_item_type_manual": "goods",
                  "items": [{"name": "Box", "qty": "1", "subtotal": "60.00"}, {"name": "Box", "qty": "2", "subtotal": "40.00"}]}
        history = {"id": "h9", "invoice_date": "2026-09-28", "invoice_no": "SYN-9", "total_amount": "107.00", "fields": fields}
        config = {"account_set": "TEST", "fallback_acc": "51-01", "vat_input_acc": "11-05", "ap_acc": "21-02",
                  "catalog_fingerprint": {"stock_master_count": 5, "stcrd_lines": 10, "stcrd_lines_moving_stock": 0},
                  "choices": applied}
        result = build_express_payload(history, config=config, posting_kind="stock", today=date(2026, 9, 28))
        self.assertTrue(result.ok, result.reason)
        return result.payload

    def test_same_name_lines_carry_one_value_and_the_payload_goes_to_21(self):
        payload = self._payload({"items": {"box": choices.NEW}, neg.KIND: {"box": "Y"}})
        self.assertEqual([item.get("negallow") for item in payload["items"]], ["Y", "Y"])
        self.assertEqual(payload["payload_version"], 21)

    def test_without_a_value_the_payload_is_as_before(self):
        payload = self._payload({"items": {"box": choices.NEW}})
        self.assertTrue(all("negallow" not in item for item in payload["items"]))
        self.assertLess(payload["payload_version"], 21)


class ReadbackTest(unittest.TestCase):
    PAYLOAD = {"items": [{"code": "", "name": "Box", "negallow": "Y"}, {"code": "", "name": "Cup", "negallow": "N"},
                         {"code": "ICE01", "name": "Ice", "negallow": "Y"}, {"code": "", "name": "Mug"}]}

    def test_only_reported_new_rows_that_differ_count(self):
        masters = report_rules.sanitize_new_masters({"products": [
            {"code": "P1", "name": "Box", "kind": "stock", "negallow": "Y"},
            {"code": "P2", "name": "Cup", "kind": "stock", "negallow": ""},  # 净化去掉空值：当没带，不判
            {"code": "P3", "name": "Ice", "kind": "stock", "negallow": "N"},  # 行上带码：已有物料，不比
            {"code": "P4", "name": "Mug", "kind": "stock", "negallow": "N"}]})  # 载荷没要值，不比
        self.assertEqual(masters["products"][0]["negallow"], "Y")
        self.assertEqual(neg.readback(self.PAYLOAD, masters), [])
        masters["products"][0]["negallow"] = "N"
        self.assertEqual(neg.readback(self.PAYLOAD, masters), ["Box"])

    def test_mark_verify_adds_the_field_and_leaves_old_cc_alone(self):
        masters = {"products": [{"code": "P1", "name": "Box", "kind": "stock", "negallow": "N"}]}
        marked = neg.mark_verify({"state": "ok", "fields": [], "party": {}}, self.PAYLOAD, masters)
        self.assertEqual((marked["state"], marked["fields"]), ("mismatch", ["negallow"]))
        self.assertIsNone(neg.mark_verify(None, self.PAYLOAD, masters))  # 旧版没回 verify：照旧当没核过
        ok = {"state": "ok", "fields": [], "party": {}}
        self.assertIs(neg.mark_verify(ok, self.PAYLOAD, {"products": []}), ok)
        found = written_check.outcome(marked, None)
        self.assertEqual((found["state"], found["fields"]), ("mismatch", ["negallow"]))



class UnattendedWiringTest(unittest.TestCase):
    """Cowork 无人在场写账的唯一入口（文件夹 / 定时任务 `folder_intake.push` 交 ``unattended=True``；自动推扫描只出提议、不推）
    一路把标记交到判定核心，「允许负库存」在那里不写（12-18）。源码契约：这几处都是框架里的取数，离线不起 Frappe。"""

    def test_the_folder_push_flag_reaches_the_rule(self):
        cowork = ROOT / "apps/pearnly_cowork/pearnly_cowork"
        self.assertIn("unattended=True", (cowork / "folder_intake/push.py").read_text(encoding="utf-8"))
        service = (cowork / "push/application/service.py").read_text(encoding="utf-8")
        prepare = service[service.index("def prepare("):service.index("def _decisions(")]
        self.assertIn("unattended=unattended))", prepare)  # 准备推送把标记交给 `_decisions`
        decisions = service[service.index("def _decisions("):]
        decisions = decisions[:decisions.index("\ndef ")]
        self.assertIn("unattended=unattended,", decisions)  # `_decisions` 交给 `decide`
        decide = (cowork / "push/express/decide.py").read_text(encoding="utf-8")
        self.assertEqual(decide.count("unattended=unattended,\n"), 2)  # `decide` 两次 `resolve` 都带上

class QuestionMarkWiringTest(unittest.TestCase):
    """题上的 ``no_negallow`` 一路带到每个出「允许负库存」的入口（12-19 真机 B6）。源码契约：这几处是框架里的取数 / 浏览器脚本，
    离线不起 Frappe、不跑浏览器；行为另由 `cowork.intake.submit-service-new` 流程在页面上断言。"""

    def read(self, path):
        return (ROOT / path).read_text(encoding="utf-8")

    def test_every_entry_hands_on_or_reads_the_mark(self):
        cowork, erp = "apps/pearnly_cowork/pearnly_cowork", "apps/pearnly_erp_portal/pearnly_erp_portal"
        # 卡片项（CC 引导卡、代录开始卡、定时任务预选卡）：两产品各自转成卡片项时带上
        self.assertIn("entry[card.NO_NEGALLOW] = True", self.read(f"{cowork}/assistant/precheck_source.py"))
        self.assertIn("{card.NO_NEGALLOW: True} if raw.get(card.NO_NEGALLOW)", self.read(f"{erp}/express/precheck.py"))
        # 共用卡片层照带、CC 卡按它不出勾选
        self.assertIn("item[NO_NEGALLOW] = True", self.read("apps/pearnly_core/pearnly_core/write_precheck/contracts.py"))
        self.assertIn("!question.no_negallow", self.read("frontend/assistant/src/components/tool-uis/guide-card.tsx"))
        # 网页弹窗：Cowork 提交 / 复核页、ERP 单据
        targets = self.read(f"{cowork}/public/desk/targets.js")
        self.assertIn('item.kind === "item" && !item.no_negallow', targets)
        self.assertEqual(targets.count("offers_negallow(item)"), 2)  # 出勾选框、记答案两处同一个判断
        self.assertIn("!item.no_negallow", self.read(f"{erp}/public/desk/transactions.js"))
        # Cowork LINE：推送侧交出的行带上，选了新建按它不追问
        self.assertIn("{NO_NEGALLOW: True} if item.get(NO_NEGALLOW)", self.read(f"{cowork}/push/application/line_items.py"))
        self.assertEqual(self.read(f"{cowork}/line/items.py").count("if _negallow_after_new(row)"), 2)  # 「全部新建」、逐行「新建」两处


class CatalogSize(unittest.TestCase):
    """12-22 限制整改 M1：大账套（超过 2 万个商品 / 对方）的目录整份收下，回执新建的行照样并进去。"""

    def test_a_catalog_of_any_length_is_kept_and_new_rows_are_still_merged(self):
        rows = [{"code": f"C{index:05d}", "name": "x", "junk": 1} for index in range(25_000)]
        kept = report_rules.sanitize_catalog(rows, ("code", "name"))
        self.assertEqual((len(kept), kept[-1]), (25_000, {"code": "C24999", "name": "x"}))
        merged = report_rules.merge_new_rows(kept, [{"code": "NEW-1", "name": "y"}])
        self.assertEqual((len(merged), merged[-1]["code"]), (25_001, "NEW-1"))


if __name__ == "__main__":
    unittest.main()
