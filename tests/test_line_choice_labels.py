"""LINE「点序号选」按钮标签（`pearnly_core.line_ui.labels.choice_labels`，多产品共用；11-13 收款真机：同一家两本账套截到 20 字后一样）。

纯函数，不连库不出网。另核 ERP 的 LINE 入口里列名称让人点序号选的地方都经它出标签，不再各自 ``[:20]`` 截。保留项：识别后按行追问里的选仓库按钮
（`integrations/line_items.py`）没改——那个入口在产品地图里要真机证据（付费识别才能走到），等下一次真机排了一起改。Cowork 识别后问仓的按钮以仓库编码开头
（「01 Main」），截断后不会相同，不改；DMS 列的是客户编码，同理。
"""
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.line_ui.labels import QUICK_LABEL_MAX, choice_labels, distinguish, typed_number, zero_led  # noqa: E402


class Labels(unittest.TestCase):
    def check(self, names):
        labels = choice_labels(names)
        self.assertEqual(len(labels), len(names))
        for index, label in enumerate(labels, 1):
            self.assertTrue(label.startswith(f"{index}. "), label)
            self.assertLessEqual(len(label), QUICK_LABEL_MAX, label)
        distinct = {name for name in names}
        if len(distinct) == len(names):  # 名称互不相同 → 序号后面那段也互不相同
            self.assertEqual(len({label.split(". ", 1)[1] for label in labels}), len(labels), labels)
        return labels

    def test_two_books_of_one_company_differ_after_the_number(self):
        labels = self.check(["9.บริษัท Pearnly จำกัด TEST2 · \\\\accserver\\d$\\ACCOUNT\\69EXP\\TEST2",
                             "9.บริษัท Pearnly จำกัด · \\\\accserver\\d$\\ACCOUNT\\69EXP\\TEST"])
        self.assertTrue(labels[0].startswith("1. …TEST2"))

    def test_short_names_stay_as_they_are(self):
        self.assertEqual(self.check(["TEST2", "TEST"]), ["1. TEST2", "2. TEST"])

    def test_same_beginning_shows_where_they_differ(self):
        self.assertEqual(self.check(["Warehouse Main Bangkok North", "Warehouse Main Bangkok South", "Shop"]),
                         ["1. …North", "2. …South", "3. Shop"])
        self.check(["บริษัท ทดสอบ สาขา 00001 กรุงเทพมหานคร", "บริษัท ทดสอบ สาขา 00002 เชียงใหม่"])
        self.check(["A" * 40 + "x", "A" * 40 + "y", "A" * 40 + "z"])

    def test_twelve_numbers_still_fit(self):
        self.check([f"Company with a long name {index:02d}" for index in range(12)])

    def test_identical_names_are_left_to_the_number(self):
        self.assertEqual(self.check(["same", "same"]), ["1. same", "2. same"])


class CallSites(unittest.TestCase):
    """列名称点序号选的按钮都经 `choice_labels`（按类修，不只收款选账套这一处）。"""

    SITES = {
        "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_collection.py": 5,  # 含收款方式（11-13：同前缀的转账方式截完一样）
        "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_flow.py": 2,
    }

    def test_numbered_buttons_use_the_shared_labels(self):
        for path, count in self.SITES.items():
            source = (ROOT / path).read_text(encoding="utf-8")
            self.assertGreaterEqual(source.count("choice_labels("), count, path)
            self.assertNotRegex(source, re.compile(r'_button\(f"\{index\}\. '), path)



class Twins(unittest.TestCase):
    """12-10 走查 O3 / O4：同名供应商（同税号的 ERP 档与 Express 档）、同名公司（总部 00000 与分店 00012）在 LINE 列表和按钮上
    一模一样。同名的补上分得开的那几项（`line_ui.labels.distinguish`，ERP 的口径在 `masters.labels`），按钮仍各不相同、不超过 20 字。"""

    @staticmethod
    def masters():
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "erp_master_labels", ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/masters/labels.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_only_twins_get_a_suffix_and_only_what_tells_them_apart(self):
        names = ["นิภา เอ็กเช้นจ์ จำกัด", "นิภา เอ็กเช้นจ์ จำกัด", "บริษัท Pearnly จำกัด"]
        got = distinguish(names, [("00000", "0105"), ("00012", "0105"), ("00000", "9")])
        self.assertEqual(got, ["นิภา เอ็กเช้นจ์ จำกัด (00000)", "นิภา เอ็กเช้นจ์ จำกัด (00012)", "บริษัท Pearnly จำกัด"])
        # 分店号相同才往后补税号；全都一样的（真重复）不强分
        self.assertEqual(distinguish(["A", "A"], [("00000", "1"), ("00000", "2")]), ["A (1)", "A (2)"])
        self.assertEqual(distinguish(["A", "A"], [("x",), ("x",)]), ["A", "A"])
        self.assertEqual(distinguish(["A", "a "], [("1",), ("2",)]), ["A (1)", "a  (2)"])
        # 按短名算同名（按钮上公司类型词去掉后一样的也算）
        self.assertEqual(distinguish(["บริษัท ก จำกัด", "ก"], [("1",), ("2",)], keys=["ก", "ก"]),
                         ["บริษัท ก จำกัด (1)", "ก (2)"])

    def test_companies_and_parties_as_the_walk_saw_them(self):
        labels = self.masters()
        companies = [{"name": "CO-1", "company_name": "นิภา เอ็กเช้นจ์ จำกัด", "tax_id": "0105", "branch": "00000"},
                     {"name": "CO-2", "company_name": "นิภา เอ็กเช้นจ์ จำกัด", "tax_id": "0105", "branch": "00012"},
                     {"name": "CO-3", "company_name": "บริษัท Pearnly จำกัด", "tax_id": "9", "branch": "00000"}]
        shown = labels.company_labels(companies)
        self.assertEqual(shown, ["นิภา เอ็กเช้นจ์ จำกัด (00000)", "นิภา เอ็กเช้นจ์ จำกัด (00012)", "บริษัท Pearnly จำกัด"])
        buttons = choice_labels(shown)
        self.assertEqual(len(set(label.split(". ", 1)[1] for label in buttons)), 3, buttons)
        self.assertTrue(all(len(label) <= QUICK_LABEL_MAX for label in buttons))
        self.assertIn("00012", buttons[1])
        parties = [{"name": "SUP-1", "title": "บริษัท ทดสอบระบบ พาร์ทเนอร์ จำกัด", "tax_id": "0105566099991", "branch_type": "head"},
                   {"name": "SUP-2", "title": "บริษัท ทดสอบระบบ พาร์ทเนอร์ จำกัด", "tax_id": "0105566099991", "branch_type": "head",
                    "express_code": "S0007"},
                   {"name": "SUP-3", "title": "บริษัท ทดสอบระบบ พาร์ทเนอร์ จำกัด", "tax_id": "0105566099991", "branch_type": "branch",
                    "branch_no": "00003"},
                   {"name": "CUS-9", "title": "ร้าน ก", "tax_id": "", "branch_type": "hq"}]
        shown = labels.party_labels(parties)
        self.assertEqual(len(set(shown[:3])), 3, shown)
        self.assertIn("S0007", shown[1])
        self.assertIn("00003", shown[2])
        self.assertEqual(shown[3], "ร้าน ก")
        buttons = choice_labels(shown)
        self.assertEqual(len(set(label.split(". ", 1)[1] for label in buttons)), 4, buttons)
        self.assertTrue(all(len(label) <= QUICK_LABEL_MAX for label in buttons))
        self.assertEqual(labels.branch_code({"branch_type": "hq", "tax_id": "1"}), "00000")
        self.assertEqual(labels.branch_code({"branch_type": "branch", "branch_no": "00012", "tax_id": "1"}), "00012")

    # 列公司、供应商 / 客户让人点选的各处都经 `masters.labels`（新的同类入口加进这里）
    TWIN_SITES = {
        "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_flow.py":
            ("company_labels(rows)", "party_labels(rows)", "party_labels(rows, title)"),
        "apps/pearnly_erp_portal/pearnly_erp_portal/collection/service.py": ("master_labels.company_labels(out)",),
    }

    def test_every_company_and_party_picker_names_twins_apart(self):
        for path, needles in self.TWIN_SITES.items():
            source = (ROOT / path).read_text(encoding="utf-8")
            for needle in needles:
                self.assertIn(needle, source, path)
        flow = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_flow.py").read_text(encoding="utf-8")
        self.assertNotIn('fields=["name", "company_name"], order_by', flow, "the company buttons read tax ID and branch too")


class TypedNumber(unittest.TestCase):
    """列着序号时打数字＝选第几项（12-03 线上真机：ERP 选公司打「5」被当关键字搜）。"""

    def test_numbers_in_range_pick_that_item(self):
        for text, index in (("5", 4), (" 1 ", 0), ("12", 11), ("５", 4), ("๕", 4), ("5.", 4), ("05", 4)):
            self.assertEqual(typed_number(text, 12), index, text)

    def test_a_number_led_by_zero_is_a_code_first(self):
        """12-29：客户编码「01」被当成第 1 个。打的正好是列着的一个编码就是那一项；认不到的照旧当序号。"""
        self.assertEqual(typed_number("01", 3, ["02", "03", "01"]), 2)
        self.assertEqual(typed_number("๐๑", 2, ["02", "01"]), 1)
        self.assertEqual(typed_number("05", 12, ["A", "B"]), 4)
        self.assertEqual(typed_number("1", 3, ["02", "03", "1"]), 0)          # 没有前导 0 的始终是序号
        self.assertEqual(typed_number("01", 3, ["01", "01", "02"]), 0)        # 编码重复，定不了是哪个：照序号
        self.assertEqual([zero_led(text) for text in ("01", "10", "0", "00", "001", "", None)], ["01", "", "", "", "", "", ""])

    def test_other_text_is_not_a_number(self):
        for text in ("0", "13", "abc", "", None, "1 2", "-1", "0105569120102", "123", "5a"):
            self.assertIsNone(typed_number(text, 12), text)
        self.assertIsNone(typed_number("1", 0))

    # 列着序号、可以打字的各处都先认序号（新的同类入口加进这里）
    NUMBER_SITES = {
        "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_flow.py": 1,
        "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_collection.py": 1,
        "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_items.py": 1,
        "apps/pearnly_cowork/pearnly_cowork/line/flow.py": 1,
        "apps/pearnly_cowork/pearnly_cowork/line/items.py": 1,  # 问仓那一处撤了，仓由写账前置判定逐行问（D-300）
    }

    def test_every_numbered_list_that_takes_typing_reads_numbers_first(self):
        for path, count in self.NUMBER_SITES.items():
            self.assertGreaterEqual((ROOT / path).read_text(encoding="utf-8").count("typed_number("), count, path)


if __name__ == "__main__":
    unittest.main()
