"""网页选择弹窗的长选项到服务端按页取（`pearnly_core.write_precheck.choice_pages` + `public/desk/choice-dialog.js` 的 ``long``）：
「新建」不被筛掉、只认本人、重开同一题不越攒越多、过期后页面自己重新取一次接着搜。不起 Frappe、不跑浏览器；页面另由流程
`erp.express.choice-search`、`cowork.intake.submit-choice-search` 断言。

    python3 tests/test_choice_pages.py
"""
import json
import shutil
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.express_rules.push.choices import EXPENSE, NEW  # noqa: E402


class Cache:
    def __init__(self):
        self.kept = {}

    def get_value(self, key):
        return self.kept.get(key)

    def set_value(self, key, value, expires_in_sec=None):
        assert expires_in_sec, "弹窗选项一定要会过期"
        self.kept[key] = value

    def delete_value(self, key):
        self.kept.pop(key, None)


def rows(count, start=1):
    return [{"code": f"P{i:05d}", "name": f"สินค้า ทดสอบ {i:05d}"} for i in range(start, start + count)]


def question(options, **more):
    return {"kind": "item", "subject": "s", "options": [*options, {"code": NEW, "name": ""}], **more}


class ChoicePages(unittest.TestCase):
    def setUp(self):
        self.allowed = True

        def guard():
            if not self.allowed:
                raise PermissionError
        frappe = types.ModuleType("frappe")
        frappe.cache = Cache()
        frappe.session = types.SimpleNamespace(user="a@x")
        frappe.utils = types.SimpleNamespace(cint=lambda value: int(value or 0))
        frappe.whitelist = lambda *a, **k: (lambda function: function)
        frappe.get_attr = lambda path: guard
        self.enterContext(mock.patch.dict(sys.modules, {"frappe": frappe}))
        sys.modules.pop("pearnly_core.write_precheck.choice_pages", None)
        self.addCleanup(sys.modules.pop, "pearnly_core.write_precheck.choice_pages", None)
        from pearnly_core.write_precheck import choice_pages
        self.frappe, self.pages = frappe, choice_pages

    def one(self, item, scope="doc-1"):
        return self.pages.paged([item], scope, "app.guard")[0]

    def data(self):
        return [key for key in self.frappe.cache.kept if ":choice-rows:" in key]

    def test_a_short_list_is_handed_over_whole(self):
        item = question(rows(19))
        self.assertIs(self.one(item), item)
        self.assertEqual(self.frappe.cache.kept, {})

    def test_a_long_list_hands_over_the_current_the_suggested_and_the_actions_only(self):
        item = question(rows(900), current="P00500", preselect={"value": "P00500"}, suggested=[{"code": "P00700"}, {"code": "GONE"}])
        item["options"].append({"code": EXPENSE, "name": ""})
        found = self.one(item)
        self.assertEqual([row["code"] for row in found["options"]], ["P00500", "P00700", NEW, EXPENSE])
        self.assertTrue(found["choice_token"])

    def test_a_long_unit_table_is_searched_by_code_and_name(self):
        """新物料的单位题（12-22）：单位表长的账套同样只带令牌，按码、按名称都搜得到，没有「新建」这类动作项。"""
        units = [{"code": f"U{i:02d}", "name": f"หน่วย {i:02d}"} for i in range(1, 80)] + [{"code": "กล", "name": "กล่อง"}]
        found = self.one({"kind": "unit", "subject": "s", "current": "", "options": units})
        self.assertEqual(found["options"], [])
        for text in ("กล่อง", "กล", "กล · กล่อง"):
            self.assertIn("กล", [row["code"] for row in self.pages.options(found["choice_token"], text)["options"]])
        self.assertEqual([row["code"] for row in self.pages.options(found["choice_token"], "u79")["options"]], ["U79"])

    def test_every_row_can_be_found_and_actions_are_not_rows(self):
        token = self.one(question(rows(6000)))["choice_token"]
        first = self.pages.options(token)
        self.assertEqual((len(first["options"]), first["more"]), (self.pages.PAGE, True))
        self.assertEqual([row["code"] for row in self.pages.options(token, "p05990")["options"]], ["P05990"])   # 5000 以后的也搜得到
        self.assertEqual([row["code"] for row in self.pages.options(token, "ทดสอบ 00130")["options"]], ["P00130"])
        # 在选好的「编码 · 名称」上改几个字再找
        self.assertEqual([row["code"] for row in self.pages.options(token, "P00130 · สินค้า ทดสอบ 0013")["options"]], ["P00130"])
        self.assertEqual(self.pages.options(token, "zzz"), {"options": [], "more": False})
        self.assertNotIn(NEW, [row["code"] for row in first["options"]])
        self.assertEqual(self.pages.options(token, "", 20)["options"][0]["code"], "P00021")

    def test_the_code_typed_from_its_start_comes_first(self):
        listed = [{"code": "11-05-01", "name": "cash"}, {"code": "55-01", "name": "rent 5"}, *rows(30)]
        token = self.one(question(listed))["choice_token"]
        self.assertEqual(self.pages.options(token, "5")["options"][0]["code"], "55-01")

    def test_what_counts_as_found_is_the_shared_rule_of_the_guide_card_and_line(self):
        """12-22 同类只许一套规则：怎么算对上与引导卡「其他」、LINE 打字找同一个函数，一页条数也相同。"""
        listed = [{"code": f"V{i:03d}", "name": f"บริษัท {i:03d}", "tax_id": f"01055{i:08d}", "branch": "00001"} for i in range(30)]
        party = {"kind": "party", "subject": "s", "options": listed}
        token = self.one(party)["choice_token"]
        self.assertEqual([row["code"] for row in self.pages.options(token, "00001 0105500000012")["options"]], ["V012"])   # 对方：税号、几个词不论先后
        goods = self.one(question(rows(30)), "doc-2")["choice_token"]
        self.assertEqual([row["code"] for row in self.pages.options(goods, "00012 สินค้า")["options"]], ["P00012"])   # 物料、科目也一样（12-22 S2）
        self.assertEqual(self.pages.options(goods, "00012 zzz")["options"], [])
        self.assertEqual(self.pages.PAGE, 20)
        guide = (ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/precheck_source.py").read_text(encoding="utf-8")
        self.assertIn('card.searched_similar(', guide)

    def test_reopening_the_same_question_replaces_what_was_kept(self):
        token = self.one(question(rows(900)))["choice_token"]
        self.assertEqual(self.one(question(rows(900)))["choice_token"], token)
        self.assertEqual(len(self.data()), 1)
        for start in range(2, 12):
            newer = self.one(question(rows(900, start)))["choice_token"]
            self.assertEqual(len(self.data()), 1)
        self.assertEqual(self.pages.options(token), {"expired": True})
        self.assertTrue(self.pages.options(newer)["options"])

    def test_the_same_list_on_many_questions_and_documents_is_kept_once(self):
        listed = rows(900)
        for ticket in range(20):
            self.pages.paged([question(listed), {**question(listed), "subject": "other"}], f"doc-{ticket}", "app.guard")
        self.assertEqual(len(self.data()), 1)

    def test_only_the_person_it_was_made_for_can_read_it(self):
        token = self.one(question(rows(900)))["choice_token"]
        self.frappe.session.user = "b@x"
        self.assertEqual(self.pages.options(token), {"expired": True})
        self.frappe.session.user = "a@x"
        self.allowed = False   # 弹窗开着时权限被收回
        with self.assertRaises(PermissionError):
            self.pages.options(token)

    def test_what_is_kept_stays_small(self):
        for count, limit in ((900, 20_000), (5000, 100_000)):
            self.frappe.cache.kept.clear()
            self.one(question(rows(count)))
            self.assertLess(len(self.frappe.cache.kept[self.data()[0]]), limit)


NODE = """
const calls = [];
globalThis.__ = text => text;
globalThis.format_number = String;
globalThis.frappe = {pearnly: {call: async (method, args) => { calls.push([args.token, args.txt]); return answer(args); }}};
let answer = () => ({options: []});
%s
const long = (item, renew) => frappe.pearnly.choice_dialog.long(item, row => row.code + (row.name ? " " + row.name : ""), renew);
const item = token => ({kind: "item", subject: "s", choice_token: token, options: [{code: "B", name: "b"}, {code: "__new__", name: ""}]});
const out = {};
(async () => {
	out.short = long({kind: "item", options: []});
	answer = () => ({options: [{code: "A", name: "a"}, {code: "B", name: "b"}]});
	const field = long(item("T1"), async () => { throw new Error("no renew"); });
	out.type = field.fieldtype;
	out.opened = (await field.search_rows("")).map(row => row.value);
	out.typed = (await field.search_rows("a")).map(row => row.value);
	// 令牌过期：自己重取一次、同样的字再搜，之后用新令牌
	let renewed = 0;
	answer = ({token}) => token === "T2" ? {options: [{code: "C", name: "c"}]} : {expired: true};
	calls.length = 0;
	const old = long(item("T1"), async () => { renewed++; return [{kind: "party", subject: "s"}, item("T2")]; });
	out.renewed = (await old.search_rows("c")).map(row => row.value);
	out.after = (await old.search_rows("cc")).map(row => row.value);
	out.renews = renewed;
	out.calls = [...calls];
	// 重取后这题已经不用选了（别处答了）：不报错，「新建」还在
	const gone = long(item("T1"), async () => []);
	out.gone = (await gone.search_rows("c")).map(row => row.value);
	// 重取后选项变少、整张给回来
	const few = long(item("T1"), async () => [{kind: "item", subject: "s", options: [{code: "D", name: "d"}, {code: "__new__", name: ""}]}]);
	out.few = (await few.search_rows("")).map(row => row.value);
	console.log(JSON.stringify(out));
})();
"""


class ChoiceDialog(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_dialog_searches_on_the_server_and_renews_by_itself(self):
        source = (ROOT / "apps/pearnly_core/pearnly_core/public/desk/choice-dialog.js").read_text(encoding="utf-8")
        ran = subprocess.run(["node", "-e", NODE % source], capture_output=True, text=True, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        out = json.loads(ran.stdout)
        self.assertIsNone(out["short"])
        self.assertEqual(out["type"], "Autocomplete")
        self.assertEqual(out["opened"], ["B", "A", "__new__"])   # 预选在最前、不重复；「新建」在末尾
        self.assertEqual(out["typed"], ["A", "B", "__new__"])
        self.assertEqual((out["renewed"], out["after"], out["renews"]), (["C", "__new__"], ["C", "__new__"], 1))
        self.assertEqual(out["calls"], [["T1", "c"], ["T2", "c"], ["T2", "cc"]])
        self.assertEqual((out["gone"], out["few"]), (["__new__"], ["D", "__new__"]))

    def test_both_products_use_the_one_long_field(self):
        for path in ("pearnly_erp_portal/pearnly_erp_portal/public/desk/transactions.js", "pearnly_cowork/pearnly_cowork/public/desk/targets.js"):
            self.assertIn("p.choice_dialog.long(item,", (ROOT / "apps" / path).read_text(encoding="utf-8"), path)
        service = (ROOT / "apps/pearnly_cowork/pearnly_cowork/push/application/service.py").read_text(encoding="utf-8")
        self.assertNotIn("[:5000]", service)   # 物料 / 科目不再悄悄截断
        self.assertNotIn("[:2000]", service)


if __name__ == "__main__":
    unittest.main()
