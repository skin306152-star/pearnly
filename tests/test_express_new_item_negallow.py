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
        self.assertEqual(decide.count("unattended=unattended)"), 2)  # `decide` 两次 `resolve` 都带上

if __name__ == "__main__":
    unittest.main()
