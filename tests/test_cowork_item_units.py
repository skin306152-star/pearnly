"""Cowork：已有物料的票面单位对不上（D-44，12-23）。判定核心 `push.express.decide` 与共用规则，不连库。

- 桌面版报了物料自己的单位才判：旧版没报的、单位表有而物料没带单位的（1.12.63）都不问，载荷与以前逐字节相同；
- 有人没人在场都问，没人在场的由推送那一层停下这一张（用户 12-30）；记过的照用；答案按这一题的选项核。
"""
import pathlib
import sys
import unittest
from decimal import Decimal

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps/pearnly_core"), str(ROOT / "apps/pearnly_cowork")]

from pearnly_core.express_rules.push import book_questions, choices, common, desktop_units, line_basis  # noqa: E402
from pearnly_cowork.push.express import decide  # noqa: E402

UNITS = [{"code": "ชน", "name": "ชิ้น"}, {"code": "หล", "name": "โหล"}, {"code": "พค", "name": "แพ็ค"}]
PLAIN = {"code": "P1", "name": "Tea", "kind": "stock"}
KNOWN = {**PLAIN, "unit": "ชน", "sale_unit": "พค", "sale_factor": "7"}
SUBJECT = {"sales": "unit|sales|P1|โหล", "purchase": "unit|purchase|P1|โหล"}


def config(*products, units=UNITS):
    reported = {"reported_products": list(products), **({"reported_units": units} if units else {}), "reported_accounts": [{"code": "4100"}]}
    return {**reported, "book_facts": book_questions.facts_of_catalog(reported)}


def judge(cfg, unit="โหล", direction="sales", remembered=None, unattended=False, said="P1", **more):
    side = "buyer" if direction == "sales" else "seller"
    fields = {f"{side}_name": "ก", f"{side}_tax": "0105551000001", "payment_status": "unpaid", "items": [
        {"name": "Tea", "code": said, "qty": "2", "price": "120", "subtotal": "240", "unit": unit, "posting_kind": "stock"}]}
    decision, _sources = decide.decide(fields, direction=direction, posting_kind="stock", config=cfg,
                                       remembered={"unit": remembered or {}, **more.pop("kept", {})}, unattended=unattended, **more)
    asked = [(item["subject"], [row["code"] for row in item["options"]]) for item in decision["needed"] if item["kind"] == "unit"]
    lines = common.extract_line_items(fields, common._d("240"), item_mode="stock_sale" if direction == "sales" else "stock_item")["items"]
    payload = choices.apply_to_payload({"direction": direction, "payload_version": 1, "items": lines}, decision["applied"])
    return asked, common.finalize_payload(desktop_units.mark(payload, cfg["book_facts"]))


class Asked(unittest.TestCase):
    def test_someone_present_is_asked_once_with_the_items_units_and_a_conversion(self):
        for direction in ("sales", "purchase"):
            self.assertEqual(judge(config(KNOWN), direction=direction)[0], [(SUBJECT[direction], ["ชน", "พค", "per", "factor"])])

    def test_the_items_own_units_another_spelling_and_no_unit_are_not_asked(self):
        for unit in ("ชิ้น", "pcs", "แพ็ค", "พค", ""):
            asked, payload = judge(config(KNOWN), unit)
            self.assertEqual(asked, [], unit)
            self.assertNotIn("factor", payload["items"][0])

    def test_nobody_present_is_asked_too_and_a_remembered_answer_is_used(self):
        for direction in ("sales", "purchase"):
            self.assertEqual(judge(config(KNOWN), direction=direction, unattended=True)[0], judge(config(KNOWN), direction=direction)[0])
            self.assertEqual(judge(config(KNOWN), "ชิ้น", direction, unattended=True)[0], [])
        for alone in (True, False):
            asked, payload = judge(config(KNOWN), remembered={SUBJECT["sales"]: "factor:12"}, unattended=alone)
            line = payload["items"][0]
            self.assertEqual((asked, line["qty"], line["factor"], line["amount"], line["unit_price"]), ([], "2.00", "12", "240.00", "120.00"))
            self.assertEqual(desktop_units.for_desktop(payload, 26)["items"][0]["qty"], "24")
            asked, payload = judge(config(KNOWN), remembered={SUBJECT["sales"]: "พค"}, unattended=alone)
            self.assertEqual((asked, payload["items"][0]["unit_code"], payload["payload_version"]), ([], "พค", 21))

    def test_new_said_of_a_name_the_book_already_has_is_asked_by_that_items_unit(self):
        """任务默认「新建」、或这个品名上次答过「新建」：账本里已有同名那件，电脑会写进它，单位对不上照样要问，不把 2 โหล 写成 2 ชิ้น。"""
        for direction in ("sales", "purchase"):
            key = choices.item_subject(direction, "0105551000001", "ก", "Tea")
            for more in ({"kept": {"item": {key: choices.NEW}}}, {"fixed": {"item": choices.NEW}}):
                with self.subTest(direction=direction, more=more):
                    self.assertEqual([subject for subject, _options in judge(config(KNOWN), direction=direction, unattended=True, said="", **dict(more))[0]], [SUBJECT[direction]])
                    asked, payload = judge(config(KNOWN), direction=direction, unattended=True, said="", remembered={SUBJECT[direction]: "factor:12"}, **dict(more))
                    self.assertEqual((asked, payload["items"][0]["factor"]), ([], "12"))
                    self.assertEqual(judge(config(KNOWN), "ชิ้น", direction, unattended=True, said="", **dict(more))[0], [])

    def test_pieces_of_an_item_kept_in_boxes_become_whole_boxes_for_every_desktop(self):
        """票面 2 โหล、物料按กล่อง记，填「1 กล่อง = 2 โหล」：直写、代录、新旧电脑拿到的都是 1 กล่อง（D-97 × D-45）。"""
        boxes = {**PLAIN, "unit": "กล"}
        cfg = config(boxes, units=[*UNITS, {"code": "กล", "name": "กล่อง"}])
        for direction in ("sales", "purchase"):
            for answer, unit in (("per:2", "โหล"), ("factor:0.5", "โหล")):  # 2 โหล：两种问法说的是同一个换算
                asked, payload = judge(cfg, unit, direction, {f"unit|{direction}|P1|{unit}": answer})
                self.assertEqual(asked, [])
                for mode in ("direct", "operator"):
                    for version in (26, 30):
                        line = desktop_units.for_desktop({**payload, "entry_mode": mode}, version)["items"][0]
                        with self.subTest(direction=direction, answer=answer, mode=mode, version=version):
                            boxes_written = Decimal(line["qty"]) * Decimal(line.get("factor") or 1)
                            self.assertEqual((boxes_written, line["amount"], "base_unit" in line), (Decimal(1), "240.00", False))
                            if "factor" not in line:
                                self.assertEqual((line["unit"], Decimal(line["unit_price"]), "price_exact" in line), ("กล", Decimal(240), False))

    def test_an_answer_the_item_no_longer_has_is_asked_again(self):
        self.assertEqual(len(judge(config({**KNOWN, "sale_unit": ""}), remembered={SUBJECT["sales"]: "พค"})[0]), 1)

    def test_a_desktop_that_does_not_report_item_units_changes_nothing(self):
        before = judge(config(PLAIN, units=None))
        self.assertEqual(before[0], [])
        for cfg in (config(PLAIN), config(PLAIN, {**KNOWN, "code": "P2", "name": "Other"})):
            for unit in ("โหล", "ชิ้น"):
                self.assertEqual(judge(cfg, unit), judge(config(PLAIN, units=None), unit))


class Answer(unittest.TestCase):
    def test_an_answer_must_be_one_of_the_items_units_or_a_conversion(self):
        facts, subject = config(KNOWN)["book_facts"], SUBJECT["sales"]
        answer = lambda value, key=subject: line_basis.unit_answer(facts, key, value)  # noqa: E731
        self.assertEqual([answer(value) for value in ("พค", "ชน", "factor:12", "factor: 12.50")], ["พค", "ชน", "factor:12", "factor:12.5"])
        for bad in ("หล", "factor", "factor:0", "factor:-1", "factor:x", "", "พค:3"):
            self.assertEqual(answer(bad), "", bad)
        self.assertEqual(answer("พค", "BOOK|" + subject), "พค")                # ERP 的键前面带账套
        self.assertEqual(answer("พค", "unit|sales|GONE|โหล"), "")
        for other in ("purchase|0105551000001|tea", "sales|unit", "unit", ""):  # 新物料的单位题是存货题那一个键：照单位表核
            self.assertIsNone(answer("พค", other), other)


if __name__ == "__main__":
    unittest.main()
