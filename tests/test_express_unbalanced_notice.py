"""写入时段内 Express 有别人的单存成借贷不平（CC 桌面版回执 ``notes.express_unbalanced = ["凭证号: Dr x Cr y", …]``）：
（12-04 扩：``notes.express_no_lines`` 有头无行一并认，同一句。）
服务端留下这一项，ERP / Cowork 所有展示写入结果的地方照实说同一句「Express 单 <号> 分录缺失或借贷不平，请在 Express 打开该单重新保存」。

断言应有状态：
- 净化回执留下 ``express_unbalanced``（限长限量、只收字符串），别的照旧；不带时净化结果不变；
- 取凭证号：净化后的顶层、或原样回执的 ``notes`` 里都认，取冒号前、去重保序，认不出回空；
- 那一句按凭证号拼、翻成当前语言；没有凭证号回空；
- ERP 写账件视图带凭证号；写成了在来源单据时间线记一句（同一句只记一次）；对话回执、引导卡结果、LINE、收款各入口用它；
- Cowork 推送记录的回执 → 那一句；列表 / 详情钩子只给推送成功的票补 ``push_unbalanced``；各入口用它；
- 两产品的对话补一句带上凭证号。

    python3 tests/test_express_unbalanced_notice.py
"""
import json
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_cowork", "pearnly_erp_portal"):
    sys.path.insert(0, str(ROOT / "apps" / app))

ZH = {"Express voucher {0} has missing or unbalanced journal lines. Open it in Express and save it again.":
      "Express 单 {0} 分录缺失或借贷不平，请在 Express 打开该单重新保存。"}
RECORDS = {}
COMMENTS = []


def _get_all(doctype, filters=None, fields=None, limit_page_length=None, **kwargs):
    rows = [{"name": name, **row} for name, row in RECORDS.items()]
    names = (filters or {}).get("name")
    if names:
        rows = [row for row in rows if row["name"] in names[1]]
    if "status" in (filters or {}):
        rows = [row for row in rows if row.get("status") == filters["status"]]
    return [types.SimpleNamespace(**row) for row in rows]


frappe = types.ModuleType("frappe")
frappe._ = lambda text: ZH.get(text, text)
frappe.get_all = _get_all
sys.modules["frappe"] = frappe

from pearnly_core.assistant import direct_push  # noqa: E402
from pearnly_core.express_rules.push import common  # noqa: E402
from pearnly_cowork.push import unbalanced  # noqa: E402

_guard = types.ModuleType("pearnly_erp_portal.access.guard")
sys.modules.setdefault("pearnly_erp_portal.access", types.ModuleType("pearnly_erp_portal.access")).guard = _guard
sys.modules["pearnly_erp_portal.access.guard"] = _guard

CORE = ROOT / "apps/pearnly_core/pearnly_core"
ERP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"
COWORK = ROOT / "apps/pearnly_cowork/pearnly_cowork"
NOTES = ["JV6912-0007: Dr 1500.00 Cr 1000.00", "RE6912-0003: Dr 0.00 Cr 250.00", "JV6912-0007: Dr 1500.00 Cr 1000.00"]


def source(path) -> str:
    return path.read_text(encoding="utf-8")


class Server(unittest.TestCase):
    def test_the_receipt_keeps_the_unbalanced_vouchers(self):
        kept = common.sanitize_push_meta({"docnum": "RR001", "notes": {"express_unbalanced": NOTES + [7, " "]}})
        self.assertEqual(kept["express_unbalanced"], NOTES)
        many = common.sanitize_push_meta({"notes": {"express_unbalanced": [f"JV{i}: Dr 1 Cr 2" + "x" * 90 for i in range(60)]}})
        self.assertEqual(len(many["express_unbalanced"]), 40)
        self.assertTrue(all(len(item) <= 80 for item in many["express_unbalanced"]))
        # 不带、或不是列表：与以前逐字节相同
        self.assertEqual(common.sanitize_push_meta({"docnum": "RR001", "notes": {"pos_vouchers": ["JV1"]}}),
                         {"docnum": "RR001", "pos_vouchers": ["JV1"]})
        self.assertNotIn("express_unbalanced", common.sanitize_push_meta({"notes": {"express_unbalanced": "JV1"}}))
        # 有头无行（Express 抢不到分录表锁、整张单分录丢了）：同样留下
        both = common.sanitize_push_meta({"notes": {"express_unbalanced": NOTES[:1], "express_no_lines": ["HS0000065", 3]}})
        self.assertEqual(both, {"express_unbalanced": NOTES[:1], "express_no_lines": ["HS0000065"]})

    def test_the_voucher_numbers_come_from_either_shape(self):
        self.assertEqual(common.unbalanced_vouchers({"express_unbalanced": NOTES}), ["JV6912-0007", "RE6912-0003"])
        self.assertEqual(common.unbalanced_vouchers({"notes": {"express_unbalanced": NOTES}}), ["JV6912-0007", "RE6912-0003"])
        # 分录缺失与借贷不平合并去重；两类各在顶层或 notes 里都认
        self.assertEqual(common.unbalanced_vouchers({"express_unbalanced": NOTES,
                                                     "notes": {"express_no_lines": ["HS0000065", "JV6912-0007: no lines"]}}),
                         ["JV6912-0007", "RE6912-0003", "HS0000065"])
        self.assertEqual(common.unbalanced_vouchers({"notes": {"express_no_lines": ["HS0000066: no lines"]}}), ["HS0000066"])
        # A 层的两种（12-04 定稿）：凭证头没有分录 / 分录没有凭证头；服务端不看冒号后的字样，净化留原文，取号去重，同一句
        three = ["HS0000066: no lines", "RR690115-006: no head", "HS0000067: no lines", "HS0000066: no head"]
        kept = common.sanitize_push_meta({"notes": {"express_no_lines": three}})
        self.assertEqual(kept, {"express_no_lines": three})
        self.assertEqual(common.unbalanced_vouchers(kept), ["HS0000066", "RR690115-006", "HS0000067"])
        self.assertEqual(direct_push.unbalanced_note(common.unbalanced_vouchers(kept)),
                         "Express 单 HS0000066, RR690115-006, HS0000067 分录缺失或借贷不平，请在 Express 打开该单重新保存。")
        for junk in (None, [], {}, {"notes": "x"}, {"express_unbalanced": "JV1"}, {"express_unbalanced": [1, ": Dr 1"]},
                     {"express_no_lines": "HS1"}):
            self.assertEqual(common.unbalanced_vouchers(junk), [])

    def test_the_sentence(self):
        self.assertEqual(direct_push.unbalanced_note(["JV6912-0007", "RE6912-0003"]),
                         "Express 单 JV6912-0007, RE6912-0003 分录缺失或借贷不平，请在 Express 打开该单重新保存。")
        self.assertEqual(direct_push.unbalanced_note([]), "")
        self.assertEqual(direct_push.unbalanced_note(None), "")
        rows = [line.split("\t") for line in source(CORE / "i18n/messages.tsv").splitlines()]
        found = [row for row in rows if row and row[0] == direct_push.UNBALANCED_TEXT]
        self.assertEqual(len(found), 1)
        self.assertTrue(all(cell.strip() for cell in found[0][1:4]), "zh / th / ja 都要有")

    def test_the_conversation_follow_up_carries_it(self):
        tell = source(CORE / "assistant/push_followup.py")
        self.assertIn("direct_push.unbalanced_note(unbalanced)", tell)
        self.assertIn('_follow_up(doctype, name, state, values, view.get("unbalanced") or ())', source(ERP / "express/push.py"))
        self.assertIn("unbalanced=unbalanced)", source(ERP / "express/push.py"))
        self.assertIn("unbalanced=unbalanced_vouchers(meta)", source(COWORK / "companion/transport.py"))
        self.assertIn("_follow_up(row, result, request.get('meta'))", source(COWORK / "companion/transport.py"))


class Erp(unittest.TestCase):
    def test_the_job_view_carries_the_numbers(self):
        jobs = source(CORE / "cc_desktop/jobs.py")
        self.assertIn('"unbalanced": unbalanced_vouchers(meta)', jobs)

    def test_a_written_job_notes_it_once_on_the_document_timeline(self):
        from pearnly_erp_portal.express import desktop

        comments = []

        class Doc:
            def add_comment(self, kind, text):
                comments.append((kind, text))

        frappe.db = types.SimpleNamespace(exists=lambda doctype, filters=None: doctype != "Comment" or bool(comments))
        frappe.get_doc = lambda doctype, name: Doc()
        view = {"status": "success", "source_doctype": "Purchase Document", "source_name": "PD-1",
                "unbalanced": ["JV6912-0007"]}
        desktop._note_unbalanced(view)
        desktop._note_unbalanced(view)  # 回执重放：同一句不再记
        self.assertEqual(comments, [("Comment", "Express 单 JV6912-0007 分录缺失或借贷不平，请在 Express 打开该单重新保存。")])
        desktop._note_unbalanced({**view, "status": "queued"})
        desktop._note_unbalanced({**view, "unbalanced": []})
        self.assertEqual(len(comments), 1)
        self.assertIn("_note_unbalanced(view)", source(ERP / "express/desktop.py").split("def job_changed", 1)[1].split("def ", 1)[0])

    def test_the_job_receipt_gives_the_sentence(self):
        from pearnly_erp_portal.express import desktop

        self.assertIn(f'JOB = "{desktop.JOB}"', source(CORE / "cc_desktop/documents.py"))
        jobs = {"J1": {"status": "success", "meta_json": json.dumps({"notes": {"express_unbalanced": NOTES}})},
                "J2": {"status": "queued", "meta_json": json.dumps({"notes": {"express_unbalanced": NOTES}})},
                "J3": {"status": "success", "meta_json": "{bad"}, "J4": {"status": "success", "meta_json": "{}"}}
        frappe.db = types.SimpleNamespace(get_value=lambda doctype, name, fields, as_dict=False: jobs.get(name))
        self.assertEqual(desktop.unbalanced_note("J1"),
                         "Express 单 JV6912-0007, RE6912-0003 分录缺失或借贷不平，请在 Express 打开该单重新保存。")
        for job in ("J2", "J3", "J4", "J9", "", None):
            self.assertEqual(desktop.unbalanced_note(job), "", job)

    def test_every_erp_entry_says_it(self):
        self.assertIn('out["express_unbalanced"] = unbalanced', source(ERP / "express/cc_tools.py"))
        self.assertIn('outcome.get("express_unbalanced")', source(ERP / "express/guide_documents.py"))
        cards = source(ERP / "integrations/line_cards.py")
        self.assertIn('desktop.unbalanced_note(row.get("ledger_job"))', cards)
        self.assertIn('"ledger_needed", "ledger_job"]', cards)
        self.assertIn('desktop.unbalanced_note(row.get("ledger_job"))', source(ERP / "inventory/stock_guide.py"))
        collection = source(ERP / "collection/service.py")
        self.assertIn("**_unbalanced(doc)}", collection)
        self.assertIn('view.get("express_unbalanced")', source(ERP / "integrations/line_collection.py"))
        self.assertIn('view["express_unbalanced"]', source(ERP / "collection/cc_tools.py"))
        self.assertIn('view["express_unbalanced"]', source(ERP / "collection/guide.py"))
        self.assertIn(": data.express_unbalanced", source(ERP / "public/desk/collections.js"))


class Cowork(unittest.TestCase):
    def setUp(self):
        RECORDS.clear()
        RECORDS.update({
            "PR1": {"status": "success", "response_json": json.dumps({"meta": {"express_unbalanced": NOTES}})},
            "PR2": {"status": "success", "response_json": json.dumps({"meta": {"docnum": "RR2"}})},
            "PR3": {"status": "manual", "response_json": json.dumps({"meta": {"express_unbalanced": NOTES}})}})

    def test_the_record_receipt_gives_the_sentence(self):
        text = "Express 单 JV6912-0007, RE6912-0003 分录缺失或借贷不平，请在 Express 打开该单重新保存。"
        self.assertEqual(unbalanced.note_of({"meta": {"express_unbalanced": NOTES}}), text)
        self.assertEqual(unbalanced.note_of("not json"), "")
        self.assertEqual(unbalanced.notes(["PR1", "PR2", "PR3", ""]), {"PR1": text})

    def test_only_entered_rows_are_marked(self):
        rows = [{"last_push_status": "success", "last_push_record": "PR1"},
                {"last_push_status": "success", "last_push_record": "PR2"},
                {"last_push_status": "manual", "last_push_record": "PR3"}]
        unbalanced.mark(rows)
        self.assertIn("JV6912-0007", rows[0]["push_unbalanced"])
        self.assertNotIn("push_unbalanced", rows[1])
        self.assertNotIn("push_unbalanced", rows[2])
        self.assertIn("pearnly_cowork.push.unbalanced.mark", source(COWORK / "hooks.py"))

    def test_every_cowork_entry_says_it(self):
        self.assertIn('item["express_unbalanced"] = direct_push.unbalanced_note(numbers)', source(COWORK / "push/application/service.py"))
        self.assertIn('item["express_unbalanced"] = outcome["written"]["express_unbalanced"]', source(COWORK / "assistant/tools.py"))
        guide = source(COWORK / "assistant/guide_documents.py")
        self.assertIn("unbalanced_notes.get(row.last_push_record", guide)
        self.assertIn('"response_json"]', guide)
        self.assertIn('{"unbalanced": note}', source(COWORK / "push/application/card_save.py"))
        self.assertIn('found.get("unbalanced")', source(COWORK / "line/save.py"))
        self.assertIn("record?.push_unbalanced", source(COWORK / "public/desk/intake-upload.js"))


if __name__ == "__main__":
    unittest.main()
