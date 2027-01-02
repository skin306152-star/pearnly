"""ERP 的写账前置判定（开始前确认卡片 W3，`express.precheck`；评估 docs/work/2026-11-04-precheck-card.md 7.2）：不连库的检查。

- 一次收齐：同期两份账套 + 服务类费用科目一遍列出（写入那条准备仍在第一道「选账套」就停，判定不改它、也不记任何值）；
- 收银三项：增值税登记户没有把握时照样往下判出收款科目，登记户答「是」才多出免税商品写法、预选「拆开写」；
- 每项的选项：预选排第一、标 ``recommended`` 带依据 ``note``；大列表只给预选那一个和搜索类型，搜索服务端分页、存货第一条是新建；
- 记住：答案按单据页同一套核对（不是这一项能选的值整批拒），记下后写入那条准备照记住的写，载荷与直接记住时逐字相同；
- 权限：别家公司、没有开单权、员工不是本人录入的单不回；记别人的单拒；待处理里要人选的行带判定单号。
"""
import copy
import datetime
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import test_erp_express_direct as base  # noqa: E402  共用替身与账套样本（同时装好 frappe 替身）

from pearnly_core.express_rules.push import choices as C  # noqa: E402
from pearnly_core.write_precheck import contracts as card  # noqa: E402
from pearnly_erp_portal.express import choices, contracts as E, facts, pos_day, prepare  # noqa: E402

fake, frappe = base.fake, base.frappe
COPY = r"C:\PearnlyExpress\70EXP\T9COPY"
# 写不了的单带单据页同一句（`precheck._said`，12-14 拼车补验 P2）；替身的翻译回词条键
DETACHED = "express.state.detached"
SERVICE = [{"name": "ค่าขนส่ง", "code": "", "unit": "", "qty": "1", "price": "300", "amount": "300.00", "loccod": "",
            "stock": False}]


def kept() -> dict:
    """这家公司此刻记着的全部答案 ``{类: {对象: 值}}``，不管记在哪一本名下。"""
    found = {}
    for row in fake.STATE.db.table(choices.CHOICE).values():
        if row["company"] == "CO-1":
            found.setdefault(row["kind"], {})[row["subject"]] = row["value"]
    return found


class Precheck(base.PushModule):
    def setUp(self):
        super().setUp()
        sys.modules.pop("pearnly_erp_portal.express.precheck", None)
        self.addCleanup(sys.modules.pop, "pearnly_erp_portal.express.precheck", None)
        from pearnly_erp_portal.express import precheck
        self.precheck = precheck
        fake.STATE.db.table("ERP Company")["CO-1"].update(company_name="นิภา", tax_id=base.OWN, branch="00012")
        self.row = {"name": "CO-1", "company_name": "นิภา", "tax_id": base.OWN, "branch": "00012"}
        for patch in (mock.patch.object(self.push, "_company", lambda name: dict(self.row)),
                      mock.patch.dict(sys.modules, {"pearnly_erp_portal.express.masters":
                                                    types.SimpleNamespace(ensure=lambda company, chosen: None)})):
            patch.start()
            self.addCleanup(patch.stop)

    def two_books(self):
        first, second = self.computer([base.book(), base.book(path=COPY, uid="vsn:1/9")])
        for key in (first, second):
            self.masters(key)
        return first, second

    def write_prepare(self, body):
        """写入那条准备（`push.send` 调的），不经判定。"""
        return prepare.prepare(copy.deepcopy(body), self.row, lambda company, chosen: None)

    def collect(self, body, given=None):
        return self.precheck.collect(self.push.PURCHASE, "CO-1", lambda: copy.deepcopy(body), given)


class Fillable(Precheck):
    """A10（12-28）：写不了只是因为票面缺了几项的收单记录，标上补哪几格；补不了的、已提交成单据的不标。"""

    def fill(self, reason, record=None, result=None, books=True):
        view = {"doc_id": "I:LI-1", "state": card.NOT_WRITABLE, "reason": reason}
        with mock.patch.object(base.frappe.db, "get_value", lambda *a, **k: json.dumps(result or {})), \
                mock.patch.object(self.precheck, "_has_books", lambda company: books):
            found = self.precheck._fillable(view, {"name": "LI-1", **(record or {})}, "CO-1")
        return found["reason"], found.get("cells")

    def test_which_cells_to_fill(self):
        none = self.precheck.NO_ACCOUNT_SET
        for reason, given, wanted in (
                ("low_confidence:supplier_missing,invoice_no_missing", {}, ("low_confidence:supplier_missing,invoice_no_missing", ["party_name", "doc_no"])),
                ("bad_or_missing_date", {}, ("bad_or_missing_date", ["date"])),
                (none, {"result": {"doc_date": ""}}, ("bad_or_missing_date", ["date"])),       # 没日期挑不出账套：缺的是日期
                (none, {"result": {"doc_date": "2026-01-02"}}, (none, None)),
                (none, {"result": {"doc_date": ""}, "books": False}, (none, None)),   # 一本账套都没有：补了日期也写不了
                ("low_confidence:vendor_missing", {}, ("low_confidence:vendor_missing", None)),  # 存量旧码分不出缺哪一项
                ("amounts_not_consistent", {}, ("amounts_not_consistent", None)),
                ("low_confidence:supplier_missing", {"record": {"purchase": "PUR-1"}}, ("low_confidence:supplier_missing", None))):
            self.assertEqual(self.fill(reason, **given), wanted, (reason, given))


class Waited(Precheck):
    def test_waiting_documents_say_what_they_wait_for(self):
        """12-03 B 下半截：停下原因码 → 共用判定等待事实的 ``wait``；会自己好的与要人处理的分开，不是等待的不带。"""
        from pearnly_core.write_precheck import contracts as card

        for hold, wait in ((E.READING, "reading"), (E.REFUND_WAITING, "refund_waiting"), (E.NO_WRITER, "no_writer"),
                           (E.MASTERS_OFFLINE, "offline"), (E.MASTERS_UPDATE, "update_needed"),
                           (E.MASTERS_FAILED, "failed"), ("collection.mrerp_reading", "reading")):
            state, reason = self.precheck._state({"hold": hold})
            self.assertEqual(state, card.WAITING, hold)
            self.assertEqual(self.precheck.waited(state, reason), {"wait": wait}, hold)
            self.assertEqual(card.waits_by_itself(wait), hold in E.SELF_HEALING or hold == "collection.mrerp_reading", hold)
        self.assertEqual(self.precheck.waited(card.NOT_WRITABLE, E.NO_BOOK), {})


class LineBasis(Precheck):
    """已有物料的单位对不上、出库没有成本（`line_basis`，12-22）：只在 CC 对话的开始前判定里问，答了写进载荷；别处照旧写、不停。"""

    ITEM = {"code": "ICE-01", "name": "น้ำแข็งแพ็ค", "kind": "stock", "unit": "ชน", "balance": "0", "std_cost": "0", "negallow": "Y"}

    def setUp(self):
        super().setUp()
        pruned = mock.patch.object(choices, "_prune_per_document", lambda *args, **more: None)  # 清 90 天前的旧答案：替身没有日期函数
        pruned.start()
        self.addCleanup(pruned.stop)
        self.key = self.computer([base.book()])[0]
        self.masters(self.key, products=[self.ITEM], units=[{"code": "ชน", "name": "ชิ้น"}, {"code": "ถง", "name": "ถุง"}],
                     settings={"negallow": "Y", "negauth": "", "chkneglev": "0"})
        self.sale = base.doc(direction="sales", ticket="LI-1", party={"code": "C1", "name": "Buyer", "tax_id": "", "branch": "00000"},
                             items=[{"name": "น้ำแข็งแพ็ค", "code": "ICE-01", "unit": "ถุง", "qty": "10", "price": "30", "amount": "300.00",
                                     "loccod": "", "stock": True}])

    def judged(self, given=None, talking=True, operator=False):
        with mock.patch.object(prepare.assistant_guided, "active", lambda: talking), \
                mock.patch.object(prepare.conversation, "operating", lambda: operator):
            return self.precheck.collect(self.push.SALES, "CO-1", lambda: copy.deepcopy(self.sale), given)

    def written(self, operator=False):
        with mock.patch.object(prepare.assistant_guided, "active", lambda: False), \
                mock.patch.object(prepare.conversation, "operating", lambda: operator):
            return self.write_prepare(self.sale)

    def kinds(self, found):
        return [item["kind"] for item in found["items"] if item["kind"] in ("unit", "cost_basis")]

    def test_only_a_cc_conversation_is_asked_and_operator_tasks_only_the_unit(self):
        self.assertEqual(self.kinds(self.judged()), ["unit", "cost_basis"])
        self.assertEqual(self.kinds(self.judged(operator=True)), ["unit"])
        self.assertEqual(self.kinds(self.judged(talking=False)), ["unit"])   # 单位对不上：哪个入口都问；成本只在对话里问
        self.assertEqual(self.written().get("hold"), "choice_needed:unit")      # 真正写的那条：没答就停，不照票面数写（用户 12-30）

    def test_a_document_with_nothing_left_to_ask_says_how_it_will_be_written(self):
        """会怎么写进 Express（12-24）：从写账准备出的写账件里取，与真正写的那条同一份；还有题没答的不给。"""
        choices.remember("CO-1", "unit", next(item["subject"] for item in self.judged()["items"] if item["kind"] == "unit"), "factor:6", book=base.the_book())
        written = self.written()
        payload = written["payload"]
        found = self.precheck.effect_of({"result": written, "items": [], "data": None})["effect"]
        self.assertEqual((found["direction"], found["payment"]), ("sales", {"HS": "cash", "IV": "credit"}[payload["doctype"]]))
        self.assertEqual(found["lines"][0]["item"], {"code": "ICE-01", "name": "น้ำแข็งแพ็ค"})   # 名称从账套主档带
        self.assertNotIn("account", found)   # 库存行的收入科目由电脑按物料的科目组记：不说
        self.assertEqual(self.precheck.effect_of({"result": written, "items": [{"kind": "party"}]}), {})
        self.assertEqual(self.precheck.effect_of({"result": {"hold": "x"}, "items": []}), {})

    def test_answers_reach_the_payload_and_the_cost_is_for_this_record_only(self):
        found = self.judged()
        asked = {item["kind"]: item for item in found["items"]}
        for item in found["items"]:
            if item["kind"] not in ("unit", "cost_basis"):
                choices.remember("CO-1", item["kind"], item["subject"], item["value"] or item["options"][0]["code"], book=base.the_book())
        answers = [{"kind": "unit", "subject": asked["unit"]["subject"], "value": "factor:6"},
                   {"kind": "cost_basis", "subject": asked["cost_basis"]["subject"], "value": "7.5"}]
        with self.assertRaises(frappe.ValidationError):               # 要填数的只答编码：整批拒
            self.precheck.save("CO-1", self.judged(), [{**answers[0], "value": "factor"}])
        self.assertEqual(self.precheck.save("CO-1", self.judged(self.precheck.given_of(answers)), answers), 2)
        line = self.written()["payload"]["items"][0]
        self.assertEqual({key: line.get(key) for key in ("factor", "cost_choice", "cost", "unit_code")},
                         {"factor": "6", "cost_choice": "given", "cost": "7.5", "unit_code": None})
        self.assertNotIn("cost_choice", self.written(operator=True)["payload"]["items"][0])  # 代录单带成本键会被整单拒收
        self.assertEqual(self.kinds(self.judged()), [])
        with mock.patch.object(self.push, "_face", lambda doctype, name: ("CO-1", "sales", {"ticket_key": "SI-9"}, self.key)):
            self.assertEqual(self.push.carry_cost_answers("LI-2", self.push.SALES, "SAL-1"), 0)
            self.assertEqual(self.push.carry_cost_answers("LI-1", self.push.PURCHASE, "PD-1"), 0)
            self.assertEqual(self.push.carry_cost_answers("LI-1", self.push.SALES, "SAL-1"), 1)
        self.sale["ticket"] = "SI-9"                                   # 提交成销售单：同一张票，不再问，照答的写
        self.assertEqual(self.kinds(self.judged()), [])
        self.assertEqual(self.written()["payload"]["items"][0].get("cost"), "7.5")
        self.sale["ticket"] = "LI-2"
        self.assertEqual(self.kinds(self.judged()), ["cost_basis"])

    def test_questions_bound_to_an_item_nobody_picked_are_not_shown(self):
        """物料题没答时判定拿第一件试着往下看：那一件的单位、成本不能当题出；答了是哪一件才出。"""
        self.sale["items"][0].update(name="ของอื่น", code="")
        found = self.judged()
        item = next(row for row in found["items"] if row["kind"] == "item")
        self.assertTrue(all(row["when"]["value"] == choice_rules_new() for row in found["items"] if row.get("when")))
        picked = self.judged({"item": {item["subject"]: "ICE-01"}})
        self.assertEqual([row["when"]["value"] for row in picked["items"] if row["kind"] == "unit"], ["ICE-01"])


def choice_rules_new():
    from pearnly_core.express_rules.push import choices as rules

    return rules.NEW


class Collect(Precheck):
    def test_two_books_and_the_expense_account_come_in_one_pass_without_remembering(self):
        first, _second = self.two_books()
        body = base.doc(items=SERVICE)
        held = self.write_prepare(body)
        self.assertEqual(held["hold"], "choice_needed:account_set")  # 写入那条：仍在第一道停
        found = self.collect(body)
        self.assertEqual([item["kind"] for item in found["items"]], ["account_set", "account"])
        book, account = found["items"]
        # 账套：预选这一天有电脑能写的那份，排第一、标推荐、带依据
        self.assertEqual((book["value"], book["source"]), (first, card.RULE))
        self.assertEqual(book["options"][0]["code"], first)
        self.assertTrue(book["options"][0]["note"])
        self.assertNotIn("note", book["options"][1])  # 「推荐」由共用层按预选值标（W2 `contracts.normalize_item`）
        # 费用科目：没有把握，未定；科目表 10 条直接给
        self.assertEqual(account["value"], "")
        self.assertEqual(len(account["options"]), len(base.ACCOUNTS))
        self.assertNotIn("search", account)
        # 判定什么都不记，写入那条结论不变
        self.assertEqual(kept(), {})
        self.assertEqual(self.write_prepare(body), held)
        merged = card.merge([{"doc_id": "P:PI-1", "items": found["items"]}])
        self.assertEqual(merged["counts"], {"open": 1, "proposed": 1, "decided": 0})
        self.assertEqual(card.held_back(merged), ["P:PI-1"])

    def test_answers_are_remembered_and_the_payload_is_the_same_as_remembering_directly(self):
        first, second = self.two_books()
        body = base.doc(items=SERVICE)
        found = self.collect(body)
        answers = [{"kind": item["kind"], "subject": item["subject"],
                    "value": second if item["kind"] == "account_set" else "52-08-00-00"} for item in found["items"]]
        with self.assertRaises(frappe.ValidationError):  # 不是这一项能选的值：整批拒、什么都不记
            self.precheck.save("CO-1", self.collect(body, self.precheck.given_of(answers)),
                               [answers[0], {**answers[1], "value": "99-99-99-99"}])
        self.assertEqual(kept(), {})
        saved = self.precheck.save("CO-1", self.collect(body, self.precheck.given_of(answers)), answers)
        self.assertEqual(saved, 2)
        via_card = self.write_prepare(body)
        self.assertEqual(via_card["book"]["key"], second)
        self.assertEqual(self.collect(body)["items"], [])  # 记住的不再出题
        # 同样两项直接按单据页「选一次」的记法记：载荷逐字相同
        fake.STATE.db.table(choices.CHOICE).clear()
        for answer in answers:
            choices.remember("CO-1", answer["kind"], answer["subject"], answer["value"], book=second)
        self.assertEqual(self.write_prepare(body)["payload"], via_card["payload"])
        self.assertIn("52-08-00-00", [line["acc"] for line in via_card["payload"]["lines"] if line["side"] == "D"])

    def test_an_answer_to_a_question_this_judgment_does_not_ask_is_refused_not_skipped(self):
        # 11-17 回归：卡上出了这一题（另一口径判的），这里重判没有——以前静默跳过、回「记了 0 项」，写入计划仍判未定；
        # 现在整批拒、说没记下哪一题，同批答对的也不记
        first, second = self.two_books()
        body = base.doc(items=SERVICE)
        found = self.collect(body)
        answers = [{"kind": item["kind"], "subject": item["subject"],
                    "value": second if item["kind"] == "account_set" else "52-08-00-00"} for item in found["items"]]
        ghost = {"kind": "account", "subject": "revenue", "value": "41-01-00-00", "label": "Revenue"}
        with self.assertRaises(frappe.ValidationError) as caught:
            self.precheck.save("CO-1", self.collect(body, self.precheck.given_of(answers)), [*answers, ghost])
        self.assertIn("Revenue", str(caught.exception))
        self.assertEqual(kept(), {})

    def test_a_remembered_expense_account_is_listed_as_decided_and_can_be_changed(self):
        """12-04 对齐 Cowork（`precheck_source.decided_items`）：按公司记住的费用科目照写，卡上列进「已定」（来源记住的），改了照记。"""
        key, = self.computer([base.book()])
        self.masters(key)
        body = base.doc(items=SERVICE)
        found = self.collect(body)
        [account] = [item for item in found["items"] if item["kind"] == "account"]
        choices.remember("CO-1", "account", account["subject"], "52-08-00-00", book=base.the_book())
        found = self.collect(body)
        self.assertEqual(found["items"], [])  # 记住的不再出题
        [shown] = self.precheck.decided_items("CO-1", found["result"], found["data"], "purchase", "ร้าน")
        self.assertEqual((shown["kind"], shown["subject"], shown["value"], shown["source"]),
                         ("account", account["subject"], "52-08-00-00", card.REMEMBERED))
        self.assertEqual(card.state_of(card.normalize_item(shown)), card.DECIDED)
        other = next(row["code"] for row in shown["options"] if row["code"] != "52-08-00-00")
        self.assertEqual(self.precheck.save("CO-1", found, [{"kind": "account", "subject": account["subject"], "value": other}]), 1)
        self.assertEqual(choices.chosen("CO-1", "account", account["subject"], base.the_book()), other)
        # 科目表多（「已定」项只给搜索、不带选项）且一遍就准备完（收齐没载账套资料）时改值也照记，不报请求无效（code-review 12-04）
        found = self.collect(body)
        with mock.patch.object(self.precheck, "SMALL", 1):
            self.assertEqual(self.precheck.save("CO-1", found, [{"kind": "account", "subject": account["subject"],
                                                                 "value": "52-08-00-00"}]), 1)
        self.assertEqual(choices.chosen("CO-1", "account", account["subject"], base.the_book()), "52-08-00-00")
        # 判定时临时当作选过的值（预选、人刚答的）不算已定
        fake.STATE.db.table(choices.CHOICE).clear()
        assumed = self.collect(body, {"account": {account["subject"]: other}})
        self.assertEqual(self.precheck.decided_items("CO-1", assumed["result"], assumed["data"]), [])

    def test_a_record_already_remembered_is_not_asked_and_a_ready_document_has_no_items(self):
        key, = self.computer([base.book()])
        self.masters(key)
        self.assertEqual(self.collect(base.doc())["items"], [])
        self.assertIn("payload", self.collect(base.doc())["result"])

    def test_party_with_several_records_is_not_preselected(self):
        key, = self.computer([base.book()])
        suppliers = [{"code": "B004", "name": "BANGCHAK", "tax_id": base.SUPPLIER, "branch": "00000"},
                     {"code": "B007", "name": "BANGCHAK สาขา 7", "tax_id": base.SUPPLIER, "branch": "00007"}]
        self.masters(key, suppliers=suppliers)
        body = base.doc(party={"code": "", "name": "BANGCHAK", "tax_id": base.SUPPLIER, "branch": "00007"})
        party, = [item for item in self.collect(body)["items"] if item["kind"] == "party"]
        # 同税号几个档每批必选、不预选（12-14）：同分店那条也不替人挑
        self.assertEqual(party["value"], "")
        self.assertEqual(sorted(row["code"] for row in party["options"] if row["code"] != C.NEW), ["B004", "B007"])
        self.assertIn(C.NEW, [row["code"] for row in party["options"]])

    def _several_answer_lands_on_this_document(self, direction):
        """同税号几个档（12-14 每批必选、不记忆）：人选的那一档记在这张单自己的键（``record_subject``，``|doc:``）上，
        公司那条通用的对方键不记；同一张单再判照用这个答案、不再问，换一张同税号的单照样要问。两个方向同一套。"""
        key, = self.computer([base.book()])
        rows = [{"code": "B004", "name": "BANGCHAK", "tax_id": base.SUPPLIER, "branch": "00000"},
                {"code": "B007", "name": "BANGCHAK สาขา 7", "tax_id": base.SUPPLIER, "branch": "00007"}]
        self.masters(key, **({"customers": rows} if direction == "sales" else {"suppliers": rows}))
        party = {"code": "", "name": "BANGCHAK", "tax_id": base.SUPPLIER, "branch": "00007"}
        doctype = self.push.SALES if direction == "sales" else self.push.PURCHASE
        body = base.doc(direction=direction, party=party)
        other = base.doc(direction=direction, party=party, number="IV-890",
                         ref="PUR-2026-00013@20261023101010000000")
        collect = lambda doc, given=None: self.precheck.collect(doctype, "CO-1", lambda: copy.deepcopy(doc), given)
        item, = [entry for entry in collect(body)["items"] if entry["kind"] == "party"]
        self.assertTrue(item.get("record_subject"))
        self.assertNotEqual(item["record_subject"], item["subject"])
        self.assertTrue(item["record_subject"].startswith(direction + "|"))
        answer = [{"kind": "party", "subject": item["subject"], "value": "B007", "label": "BANGCHAK สาขา 7"}]
        pruning = mock.patch.object(choices, "_prune_per_document", lambda *a: None)  # 按天清旧单答案（替身库没有日期函数）：这里只测记在哪个键上
        pruning.start()
        self.addCleanup(pruning.stop)
        self.assertEqual(self.precheck.save("CO-1", collect(body, self.precheck.given_of(answer)), answer), 1)
        party_memory = kept().get("party", {})
        self.assertEqual(party_memory, {item["record_subject"]: "B007"})  # 只这张单自己的键，不进公司记忆
        self.assertNotIn(item["subject"], party_memory)
        self.assertEqual([entry for entry in collect(body)["items"] if entry["kind"] == "party"], [])  # 这张不再问
        again, = [entry for entry in collect(other)["items"] if entry["kind"] == "party"]  # 同税号的另一张照样要问
        self.assertEqual(again["value"], "")

    def test_the_dialog_gets_every_field_the_question_carries(self):
        """交网页弹窗 / 代录预检的「要人选的项」（`operator.legacy_needed` / `legacy_row`，单据页 Express 按钮、提交前弹窗、代录预检
        同一个出口 `contracts.asked`）带出题上的每一格（12-19 真机 1-6：只抄了 7 格，``context`` / ``record_subject`` 丢了，弹窗标题
        退回「Express」）。按题自己带的字段集合比，不按一份字段清单：以后题上再加格，漏了照样在这里失败。"""
        from pearnly_erp_portal.express import operator

        key, = self.computer([base.book()])
        rows = [{"code": "B004", "name": "BANGCHAK", "tax_id": base.SUPPLIER, "branch": "00000"},
                {"code": "B007", "name": "BANGCHAK สาขา 7", "tax_id": base.SUPPLIER, "branch": "00007"}]
        self.masters(key, suppliers=rows)
        found = self.collect(base.doc(items=SERVICE, party={"code": "", "name": "BANGCHAK", "tax_id": base.SUPPLIER,
                                                            "branch": "00007"}))
        party, = [item for item in found["items"] if item["kind"] == "party"]
        self.assertTrue(party.get("record_subject"))
        self.assertTrue(party.get("context", {}).get("why"))  # 描述句（弹窗标题）在题上
        for needed in (operator.legacy_needed(found), operator.legacy_row("P:PI-1", found)["needed"]):
            self.assertEqual([need["subject"] for need in needed], [item["subject"] for item in found["items"]])
            for item, need in zip(found["items"], needed):
                dropped = set(item) - set(need) - (set() if item.get("value") else {"value_label"})
                self.assertEqual(dropped, set(), item["kind"])
                self.assertEqual({k: need[k] for k in set(item) - {"options", "value_label"}},
                                 {k: item[k] for k in set(item) - {"options", "value_label"}})
                self.assertEqual(need["current"], item.get("value") or "")

    def test_an_item_picked_in_the_documents_dialog_brings_up_what_follows_and_both_are_saved_together(self):
        """W8（12-22）：单据页弹窗选了物料还没保存：「新建」要定的存货科目组当场补出、不记；一起答了照补题那份判定核对、记下、再写一次。"""
        sys.modules.pop("pearnly_erp_portal.express.api", None)
        self.addCleanup(sys.modules.pop, "pearnly_erp_portal.express.api", None)
        from pearnly_erp_portal.express import api

        key, = self.computer([base.book()])
        groups = [{"code": code, "desc": code, "inv_acc": "11-04-01-00", "fit": True} for code in ("DM", "P002")]
        self.masters(key, facts={"accounts": base.ACCOUNTS, "mapping": base.MAPPING, "catalog": {"isacc_candidates": groups}})
        body = base.doc(items=[{"name": "LED 9W", "code": "", "unit": "", "qty": "2", "price": "150", "amount": "300.00", "loccod": "02",
                                "stock": True}])
        held = self.write_prepare(body)
        item, = held["needed"]
        row = types.SimpleNamespace(get=lambda key, default=None: None, company="CO-1", ledger_state=E.HELD, ledger_job=None, ledger_book=key, ledger_reason=held["hold"],
                                    ledger_needed=json.dumps(held["needed"]))
        fake.STATE.db.table(self.push.PURCHASE)["PI-1"] = {"name": "PI-1", **vars(row)}  # 答完放回排队前锁内重读的那一行
        pick = [{"kind": "item", "subject": item["subject"], "value": C.NEW}]
        sent = []
        with mock.patch.object(self.precheck, "collect_document", lambda doctype, name, given=None: self.collect(body, given)), \
                mock.patch.object(api, "_document", lambda *a, **k: row), mock.patch.object(api, "_require_enabled", lambda row: None), \
                mock.patch.object(api, "doc_ledger", lambda row: "express"), mock.patch.object(api, "_party_blocked", lambda *a: []), \
                mock.patch.object(api, "_view", lambda *a: {}), mock.patch.object(self.push, "_set", lambda *a: None), \
                mock.patch.object(self.push, "send", lambda *a: sent.append(a)), \
                mock.patch.object(frappe, "parse_json", json.loads, create=True), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True):
            after = api._after_picks(self.push.PURCHASE, "PI-1", held["needed"], json.dumps(pick))
            self.assertEqual([need["kind"] for need in after], ["item", "stock_group"])
            self.assertEqual(kept(), {})
            for other in ([{**pick[0], "subject": "purchase|x|y"}], [{"kind": "party", "subject": item["subject"], "value": "B004"}]):
                self.assertIs(api._after_picks(self.push.PURCHASE, "PI-1", held["needed"], other), held["needed"])
            both = [*pick, {"kind": "stock_group", "subject": after[1]["subject"], "value": "P002"}]
            with self.assertRaises(frappe.ValidationError):  # 补出来的题也只认能选的值，整批不记
                api.answer(self.push.PURCHASE, "PI-1", [pick[0], {**both[1], "value": "ZZ"}])
            self.assertEqual((kept(), sent), ({}, []))
            api.answer(self.push.PURCHASE, "PI-1", both)
        self.assertEqual(sent, [(self.push.PURCHASE, "PI-1")])
        payload = self.write_prepare(body)["payload"]
        self.assertEqual(payload["stock_acccod"], "P002")

    def test_sales_several_customers_answer_lands_on_this_document(self):
        self._several_answer_lands_on_this_document("sales")

    def test_purchase_several_suppliers_answer_lands_on_this_document(self):
        self._several_answer_lands_on_this_document("purchase")

    def test_a_big_list_gives_only_the_recommended_option_and_a_search_kind(self):
        key, = self.computer([base.book()])
        products = [{"code": f"P{index:03d}", "name": f"สินค้า {index}", "kind": "stock"} for index in range(40)]
        self.masters(key, products=products)
        lines = [{"name": "ของใหม่", "code": "", "unit": "ชิ้น", "qty": "1", "price": "300", "amount": "300.00",
                  "loccod": "02", "stock": True}]
        item, = [entry for entry in self.collect(base.doc(items=lines))["items"] if entry["kind"] == "item"]
        self.assertEqual((item["search"], item["value"]), ("products", ""))  # 存货 / 物料题不预选（12-16 必须点一次）
        self.assertEqual(item["options"], [{"code": C.NEW, "name": ""}])  # 大列表只给固定的「新建」（同 Cowork）与搜索类型
        normalized = card.normalize_item(item)
        self.assertEqual((normalized["state"], normalized["value"]), (card.OPEN, ""))

    def test_search_pages_on_the_server_by_the_documents_book_and_new_comes_last(self):
        key, = self.computer([base.book()])
        products = [{"code": f"P{index:03d}", "name": f"สินค้า {index}", "kind": "stock"} for index in range(40)]
        self.masters(key, products=products)
        fake.STATE.db.table(self.push.PURCHASE)["PI-1"] = {"name": "PI-1", "company": "CO-1", "owner": "staff@x",
                                                           "doc_date": "2026-10-20", "ledger_book": None}
        with mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.precheck.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]):
            first = self.precheck.search("CO-1", "P:PI-1", "products", "", 0, 10)
            self.assertEqual([row["code"] for row in first["options"]][:1], ["P000"])
            self.assertTrue(first["more"])
            whole = self.precheck.search("CO-1", "P:PI-1", "products", "", 0, 100)["options"]
            self.assertEqual(whole[-1]["code"], C.NEW)  # 「新建」在已有档之后（12-16 各入口同一位置）
            found = self.precheck.search("CO-1", "P:PI-1", "products", "สินค้า 3", 0, 50)
            self.assertEqual([row["code"] for row in found["options"]], ["P003", *[f"P{n:03d}" for n in range(30, 40)], "P013", "P023"])  # 名称以打的字开头的在前
            self.assertFalse(found["more"])
            parties = self.precheck.search("CO-1", "P:PI-1", "parties", "B00", 0, 10)
            self.assertEqual([row["code"] for row in parties["options"]], ["B004", "B005"])
            accounts = self.precheck.search("CO-1", "P:PI-1", "accounts", "", 0, 50)["options"]
            self.assertEqual(accounts[0]["code"][:1], "5")  # 进项：费用类在前
            with self.assertRaises(frappe.ValidationError):
                self.precheck.search("CO-1", "P:PI-1", "departments", "", 0, 10)

    def test_a_customer_picked_by_search_in_a_large_list_can_be_saved(self):
        """12-23 流程查出：客户多时「散客记到哪个客户」只带搜索、不带选项，记答时核不到选项，整批被拒。"""
        rows = [{"code": f"B-{index:03d}", "name": f"Big {index}"} for index in range(30)]
        data = {"reported": True}
        with mock.patch.object(self.precheck.facts, "reported", lambda found: {"reported_customers": rows}):
            raw = {"kind": "party", "subject": "sales|walkin|K", "missing": True, "existing_only": True, "options": C.customer_options(rows)}
            item = self.precheck._item(raw, data, {}, {"direction": "sales"}, self.push.SALES)
            self.assertEqual((item["search"], "options" in item), ("customers_only", False))
            codes = [row["code"] for row in self.precheck.full_options(item, data)]
        self.assertEqual((len(codes), codes[-1], C.NEW in codes), (31, "เงินสด", False))
        # 按历史推荐了一个（D-199）：题上只列它，别的客户照样答得进去（独立审查 12-28：原来只收推荐的那个，等于替人选了）
        with mock.patch.object(self.precheck.facts, "reported", lambda found: {"reported_customers": rows}):
            item = self.precheck._item({**raw, "options": C.customer_options(rows, "B-007")}, data, {}, {"direction": "sales"}, self.push.SALES)
            self.assertEqual(([(row["code"], row["hint"]) for row in item["options"]], item["value"]), ([("B-007", True)], ""))
            full = self.precheck.full_options(item, data)
            self.assertEqual((len(full), full[0]["code"], full[0].get("hint"), C.NEW in [row["code"] for row in full]), (31, "B-007", True, False))
            few = self.precheck._item({**raw, "options": C.customer_options(rows[:3], "B-001")}, data, {}, {"direction": "sales"}, self.push.SALES)
            self.assertEqual([row["code"] for row in self.precheck.full_options(few, data)], ["B-001", "B-000", "B-002", "เงินสด"])  # 小账套也不混进「新建」

    def test_a_service_item_question_searches_service_items_too(self):
        """销售服务行的存货题（12-18「非库存行对不上改出题」，题上带 ``non_stock``）：搜索类型是 ``products_all``，库存品与非库存品
        一起列，选得到已有的服务物料；不带的照旧只搜库存品。"""
        key, = self.computer([base.book()])
        products = [{"code": f"P{index:03d}", "name": f"สินค้า {index}", "kind": "stock"} for index in range(40)]
        products.append({"code": "SRV01", "name": "ค่าติดตั้ง", "kind": "non_stock"})
        self.masters(key, products=products)
        fake.STATE.db.table(self.push.PURCHASE)["PI-1"] = {"name": "PI-1", "company": "CO-1", "owner": "staff@x",
                                                           "doc_date": "2026-10-20", "ledger_book": None}
        with mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.precheck.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]):
            found = self.precheck.search("CO-1", "P:PI-1", "products_all", "ค่าติดตั้ง", 0, 10)
            self.assertEqual([row["code"] for row in found["options"]], ["SRV01"])
            self.assertEqual(self.precheck.search("CO-1", "P:PI-1", "products", "ค่าติดตั้ง", 0, 10)["options"], [])
            with self.assertRaises(frappe.PermissionError):  # 别家公司的单
                self.precheck.search("CO-1", "P:PI-9", "products", "", 0, 10)
        with mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-2"]), \
                self.assertRaises(frappe.PermissionError):
            self.precheck.search("CO-1", "P:PI-1", "products", "", 0, 10)


class SalesServiceItemAnswer(Precheck):
    """12-23 夜间真机：ERP 销售「只记账」的行问物料，选非库存品回「请求无效」。网页弹窗、CC 引导卡、LINE 出题后都经 `precheck.save`
    记答案；题上的 ``non_stock`` 没带出来，记的时候只认库存品。"""
    LABEL = "ค่าติดตั้งแอร์"

    def sale(self):
        return base.doc(direction="sales", paid=True, party={"code": "C01", "name": "ร้านป้าแดง", "tax_id": "", "branch": ""},
                        items=[{"name": self.LABEL, "code": "", "unit": "", "qty": "1", "price": "300", "amount": "300.00",
                                "loccod": "", "stock": False}])

    def sell(self, given=None):
        return self.precheck.collect(self.push.SALES, "CO-1", self.sale, given)

    def book(self, stock_items, services=1):
        key, = self.computer([base.book()])
        self.masters(key, products=[{"code": f"P{n:03d}", "name": f"สินค้า {n}", "kind": "stock"} for n in range(stock_items)]
                     + [{"code": f"SRV{n:02d}", "name": f"ค่าบริการอื่น {n}", "kind": "non_stock"} for n in range(1, services + 1)])
        return key

    def test_a_non_stock_item_can_be_chosen_and_reaches_the_payload(self):
        for services in (1, 40):  # 选项直接列出的、走搜索的两种题
            with self.subTest(services=services):
                fake.STATE.db.table(choices.CHOICE).clear()
                self.book(3, services)
                question = next(item for item in self.sell()["items"] if item["kind"] == "item")
                # ERP 的单每行都写明入库 / 只记账：只记账的行只列非库存品与新建（选了库存品也用不上，主会话 12-23）
                self.assertEqual(question.get("search"), "products_service" if services > self.precheck.SMALL else None)
                self.assertEqual([row["code"] for row in question["options"]],
                                 [C.NEW] if services > self.precheck.SMALL else ["SRV01", C.NEW])  # 「新建」固定列出（同 Cowork）
                answer = [{"kind": "item", "subject": question["subject"], "value": "SRV01"}]
                self.assertEqual(self.precheck.save("CO-1", self.sell(self.precheck.given_of(answer)), answer), 1)
                line, = self.write_prepare(self.sale())["payload"]["items"]
                self.assertEqual((line["item_mode"], line["item_choice"], line["code"]), ("non_stock_item", "code", "SRV01"))

    def test_the_web_dialog_lists_the_non_stock_item(self):
        """网页提交前弹窗、代录预检的整张选项（`operator.legacy_needed`）与服务端搜索（LINE、CC 引导卡）同一个范围。"""
        from pearnly_erp_portal.express import operator

        key = self.book(40, 30)
        question = next(item for item in operator.legacy_needed(self.sell()) if item["kind"] == "item")
        services = [f"SRV{n:02d}" for n in range(1, 31)]
        self.assertEqual([row["code"] for row in question["options"]], [*services, C.NEW])
        self.assertEqual([row["code"] for row in self.precheck.search_rows(key, "sales", question["search"], "", 0, 50)["options"]],
                         [*services, C.NEW])
        self.assertEqual(self.precheck.search_rows(key, "sales", question["search"], "P001")["options"], [])

    def test_a_batch_with_one_line_shipped_and_one_record_only_can_be_answered_together(self):
        """一批单：同一客户同一品名，一张只记账、一张出库。并成一题的话选库存品会整批被拒（`save` 按每张能选的核）；各是一题，一次答完。"""
        self.book(3)
        shipped = self.sale()
        shipped["items"][0]["stock"] = True
        collect = lambda body, given=None: self.precheck.collect(self.push.SALES, "CO-1", lambda: copy.deepcopy(body), given)  # noqa: E731
        merged = card.merge([{"doc_id": f"S:{n}", "items": collect(body)["items"]} for n, body in enumerate((self.sale(), shipped))])
        asked = [item for item in card.items_of(merged) if item["kind"] == "item"]
        self.assertEqual([item["docs"] for item in sorted(asked, key=lambda item: item["docs"])], [["S:0"], ["S:1"]])
        by_doc = {item["docs"][0]: item for item in asked}
        seen = set()
        for doc_id, body, value in (("S:0", self.sale(), "SRV01"), ("S:1", shipped, "P001")):
            answer = [{"kind": "item", "subject": by_doc[doc_id]["subject"], "value": value}]
            self.assertEqual(self.precheck.save("CO-1", collect(body, self.precheck.given_of(answer)), answer, seen), 1)
        self.assertEqual([self.write_prepare(body)["payload"]["items"][0]["code"] for body in (self.sale(), shipped)], ["SRV01", "P001"])

    def test_a_stock_item_is_refused_and_one_remembered_before_is_asked_again(self):
        self.book(3)
        question = next(item for item in self.sell()["items"] if item["kind"] == "item")
        answer = [{"kind": "item", "subject": question["subject"], "value": "P001"}]
        with self.assertRaises(frappe.ValidationError):
            self.precheck.save("CO-1", self.sell(self.precheck.given_of(answer)), answer)
        choices.remember("CO-1", "item", question["subject"], "P001", book=base.the_book())  # 12-23 以前记下的
        self.assertEqual(self.write_prepare(self.sale())["hold"], "choice_needed:item")


class VatHistory(Precheck):
    def test_the_vat_preselect_follows_the_suppliers_express_history(self):
        """12-03：这家在 Express 里有税额的单一贯抵 → 推荐「抵」、依据「按 Express 历史单据」；没有 / 两种都有 → 记费用、照旧的依据。"""
        raw = {"kind": "vat", "subject": "purchase|0105555000011", "options": [], "label": "ร้าน A"}
        cases = (("Y", ("claim", card.HISTORY, self.precheck.NOTE_VAT_HISTORY)),
                 ("NY", ("expense", card.RULE, self.precheck.NOTE_VAT_EXPENSE)),
                 (None, ("expense", card.RULE, self.precheck.NOTE_VAT_EXPENSE)))
        for history, expected in cases:
            question = {**raw, "history": history} if history else raw
            self.assertEqual(self.precheck._preselect(question, [], {}, self.row, {}), expected)


class AccountSuggest(Precheck):
    def test_the_purchase_expense_account_is_suggested_from_the_document_like_cowork(self):
        """12-04 拼车：写入计划前的题卡问科目只出「其他」——ERP 对进项费用科目没有任何预选。改用共用 `account_suggest`
        （同 Cowork）：票面品名 / 卖方名对得上的费用科目作推荐（来源 suggested，卡上标推荐、不勾选）；对不上、销项收入科目照旧不给。"""
        raw = {"kind": "account", "subject": "purchase|0105555000011", "options": [], "label": "ร้าน A"}
        chart = [{"code": "5320-01", "name": "ค่าน้ำมันเชื้อเพลิง", "type": "5"}, {"code": "5330-01", "name": "ค่าเครื่องเขียน", "type": "5"},
                 {"code": "1110-01", "name": "เงินสด", "type": "1"}]
        data = {"reported_accounts": chart}
        body = {"direction": "purchase", "party": {"name": "ปตท. สาขา 1"}, "items": [{"name": "ดีเซล"}]}
        with mock.patch.object(self.precheck.facts, "reported", lambda d: d or {}):
            self.assertEqual(self.precheck._preselect(raw, chart, data, self.row, body),
                             ("5320-01", card.SUGGESTED, self.precheck.NOTE_ACCOUNT_NAME))
            plain = {**body, "party": {"name": "ร้าน B"}, "items": [{"name": "ABC"}]}
            self.assertEqual(self.precheck._preselect(raw, chart, data, self.row, plain), ("", "", ""))
            sales = {**body, "direction": "sales"}
            self.assertEqual(self.precheck._preselect({**raw, "subject": "revenue"}, chart, data, self.row, sales), ("", "", ""))


class AccountHistory(Precheck):
    def test_the_history_is_read_once_per_supplier_in_one_judgment_and_counted_in_the_database(self):
        """code-review（12-04）：一批几张同一家供应商只查一次（:func:`_memo`，只在一次判定里有效）；按科目聚合在库里做。"""
        party = {"name": "ร้าน A", "tax_id": "0105555000011"}
        reads = []
        with mock.patch.object(self.precheck, "_read_history", lambda *a: reads.append(a) or [{"code": "5330-01", "docs": 3,
                                                                                               "last": ""}]):
            with self.precheck._hinted("ค่าเครื่องเขียน"):
                first = self.precheck._account_history("CO-1", party)
                second = self.precheck._account_history("CO-1", party)
                self.precheck._account_history("CO-1", {"name": "ร้าน B", "tax_id": ""})
                self.assertEqual(self.precheck._hint(), "ค่าเครื่องเขียน")
            self.assertEqual(first, second)
            self.assertEqual(len(reads), 2)  # 同一家一次，另一家一次
            self.precheck._account_history("CO-1", party)  # 判定之外不留缓存
            self.assertEqual((len(reads), self.precheck._hint()), (3, ""))

    def test_only_written_jobs_of_this_supplier_count_and_default_or_line_accounts_do_not(self):
        db = fake.STATE.db
        written = {"status": "success", "written_at": "2099-01-01 10:00:00"}
        # 「5330-01 」带尾空格的同一科目（载荷里的码先去空格再分组，审查 12-04）
        rows = [("J1", "5330-01", "remembered"), ("J2", "5330-01 ", "chosen"), ("J3", "5320-01", "config_default"),
                ("J4", "5310-01", "item"), ("J5", "5310-01", "remembered")]
        for job, code, source in rows:
            db.table("Pearnly CC Job")[job] = {"name": job, **written,
                                              "payload": json.dumps({"items_account": code, "account_source": source})}
            db.table("Purchase Document")["P" + job] = {"name": "P" + job, "company": "CO-1", "supplier_tax_id": "0105555000011",
                                                        "ledger_state": E.WRITTEN, "ledger_job": job}
        db.table("Purchase Document")["PX"] = {"name": "PX", "company": "CO-1", "supplier_tax_id": "0105555000099",
                                               "ledger_state": E.WRITTEN, "ledger_job": "J1"}
        found = self.precheck._account_history("CO-1", {"name": "ร้าน A", "tax_id": "0105555000011"})
        self.assertEqual([(row["code"], row["docs"]) for row in found], [("5330-01", 2), ("5310-01", 1)])


class NewPartyWritten(Precheck):
    def test_a_written_new_party_replaces_the_remembered_new_with_the_receipt_code(self):
        """12-04 审查（窗口期）：收写成回执时，这家公司记成「新建」的同一对方改记成回执带回的码（共用 `choices.written_new_party`）。"""
        tax = "0105555000011"
        key = C.party_subject("purchase", tax, "00000", "ร้าน A")
        choices.remember("CO-1", "party", key, C.NEW, book="BK")
        payload = {"direction": "purchase", "supplier": {"code": "", "confirmed_new": True, "name": "ร้าน A", "tax_id": tax,
                                                         "branch": "00000"}}
        fake.STATE.db.table("Pearnly CC Job")["J9"] = {"name": "J9", "book_key": "BK", "payload": json.dumps(payload)}
        self.push.written_new_party("CO-1", {"job": "J9", "party_code": "S77"})
        self.assertEqual(choices.chosen("CO-1", "party", key, "BK"), "S77")
        self.push.written_new_party("CO-1", {"job": "J9", "party_code": ""})  # 回执没带码：照旧
        self.assertEqual(choices.chosen("CO-1", "party", key, "BK"), "S77")
        choices.remember("CO-1", "party", key, "S01", book="BK")  # 期间有人改选了别的档：回执不覆盖（只改仍是「新建」的）
        self.push.written_new_party("CO-1", {"job": "J9", "party_code": "S88"})
        self.assertEqual(choices.chosen("CO-1", "party", key, "BK"), "S01")


class LineAccountWritten(Precheck):
    def test_a_written_purchase_remembers_each_direct_line_account_by_party_and_item(self):
        """12-10 用户定（费用科目按「对方 × 品名」记）：收写成回执时，每一条直接科目行实际记的科目按行记进这家公司的费用科目记忆
        （共用 `choices.written_line_accounts`，Cowork 收回执同调；直写、代录同一个回执）。同值不重记；任务默认定的不记。"""
        tax = "0105555000011"
        payload = {"direction": "purchase", "doctype": "RR", "account_source": "remembered", "items_account": "5320-01",
                   "supplier": {"code": "S1", "name": "ร้าน A", "tax_id": tax},
                   "items": [{"name": "ค่าขนส่ง", "item_mode": "direct_account"},
                             {"name": "ค่าซ่อม", "item_mode": "direct_account", "account": "5330-01"},
                             {"name": "ปูน", "item_mode": "stock_item", "code": "ST1"}]}
        fake.STATE.db.table("Pearnly CC Job")["J7"] = {"name": "J7", "book_key": "BK", "payload": json.dumps(payload)}
        self.push.written_line_accounts("CO-1", {"job": "J7"})
        self.assertEqual(choices.chosen("CO-1", "account", C.item_subject("purchase", tax, "ร้าน A", "ค่าขนส่ง"), "BK"), "5320-01")
        self.assertEqual(choices.chosen("CO-1", "account", C.item_subject("purchase", tax, "ร้าน A", "ค่าซ่อม"), "BK"), "5330-01")
        self.assertEqual(choices.chosen("CO-1", "account", C.item_subject("purchase", tax, "ร้าน A", "ปูน"), "BK"), "")
        fake.STATE.db.table("Pearnly CC Job")["J8"] = {"name": "J8", "book_key": "BK", "payload": json.dumps(
            {**payload, "account_source": "task_default", "items_account": "5999-01"})}
        self.push.written_line_accounts("CO-1", {"job": "J8"})  # 任务默认只管自己的票：不记
        self.assertEqual(choices.chosen("CO-1", "account", C.item_subject("purchase", tax, "ร้าน A", "ค่าขนส่ง"), "BK"), "5320-01")


class PosDay(Precheck):
    """收银日汇总：写入那条准备先停「是不是增值税登记户」，再停「免税商品怎么写」，最后才到收款科目。判定一遍列出。"""

    def pos_body(self):
        sales = base.doc(direction="sales", paid=True, party={"code": "C01", "name": "ร้านป้าแดง", "tax_id": "", "branch": ""},
                         pos={"first": "R0001", "last": "R0009", "count": 9, "payments": [["โอน", "100.00"]]})

        def body():
            registered = pos_day._registered("CO-1")
            if not registered:
                return {"ref": "x", "hold": f"{E.CHOICE}:{pos_day.VAT_REGISTERED}",
                        "needed": [{"kind": pos_day.VAT_REGISTERED, "subject": "company", "label": "",
                                    "options": [{"code": "yes", "name": ""}, {"code": "no", "name": ""}]}]}
            if registered == "yes" and not choices.chosen("CO-1", pos_day.EXEMPT_MODE, "company", base.the_book()):
                return {"ref": "x", "hold": f"{E.CHOICE}:{pos_day.EXEMPT_MODE}",
                        "needed": [{"kind": pos_day.EXEMPT_MODE, "subject": "company", "label": "",
                                    "options": [{"code": pos_day.EXEMPT_SPLIT, "name": ""},
                                                {"code": pos_day.EXEMPT_WHOLE, "name": ""}]}]}
            return copy.deepcopy(sales)
        return body

    def test_the_three_cashier_items_come_in_one_pass(self):
        key, = self.computer([base.book()])
        self.masters(key)
        with mock.patch.object(pos_day.companies, "vat_registered", lambda company, lookup=False: ""):
            found = self.precheck.collect(self.push.POS_DAY, "CO-1", self.pos_body())
            self.assertEqual([item["kind"] for item in found["items"]], [pos_day.VAT_REGISTERED, "receipt"])
            registered = found["items"][0]
            self.assertEqual(registered["value"], "")  # 没卖过带税商品：不预选，按「不是」往下判出收款科目
            answered = self.precheck.collect(self.push.POS_DAY, "CO-1", self.pos_body(),
                                             {pos_day.VAT_REGISTERED: {"company": "yes"}})
            kinds = [item["kind"] for item in answered["items"]]
            self.assertEqual(kinds, [pos_day.VAT_REGISTERED, pos_day.EXEMPT_MODE, "receipt"])
            exempt = answered["items"][1]
            self.assertEqual((exempt["value"], exempt["options"][0]["code"]), (pos_day.EXEMPT_SPLIT, pos_day.EXEMPT_SPLIT))
            # 判定之外：登记户照旧不知道，写入那条仍先停在这一问
            self.assertEqual(pos_day._registered("CO-1"), "")

    def test_the_registered_answer_is_kept_on_the_company(self):
        key, = self.computer([base.book()])
        self.masters(key)
        noted = []
        with mock.patch.object(pos_day.companies, "vat_registered", lambda company, lookup=False: ""), \
                mock.patch.object(self.precheck.companies, "set_vat_registered", lambda company, value: noted.append(value)):
            found = self.precheck.collect(self.push.POS_DAY, "CO-1", self.pos_body(),
                                          {pos_day.VAT_REGISTERED: {"company": "no"}})
            self.precheck.save("CO-1", found, [{"kind": pos_day.VAT_REGISTERED, "subject": "company", "value": "no"}])
        self.assertEqual(noted, ["no"])
        self.assertEqual(kept(), {})


class Access(Precheck):
    def rows(self):
        table = fake.STATE.db.table(self.push.PURCHASE)
        table["PI-1"] = {"name": "PI-1", "company": "CO-1", "owner": "staff@x", "system_no": "PE-1", "supplier_name": "S"}
        table["PI-2"] = {"name": "PI-2", "company": "CO-2", "owner": "staff@x"}
        table["PI-3"] = {"name": "PI-3", "company": "CO-1", "owner": "other@x"}

    def test_in_an_operator_conversation_documents_with_unit_numbers_say_why_and_direct_ones_do_not(self):
        """12-22 代录对照直写 G-07：代录对话里带按台号码的单给「写不了」加原因码；直写对话、网页照旧判、能写。"""
        from pearnly_core.express_operator import limits

        self.rows()
        with mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: capability == "purchase.write"), \
                mock.patch.object(self.precheck.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]), \
                mock.patch.object(self.precheck, "_state", lambda result: ("ready", "")), \
                mock.patch.object(self.precheck, "collect_document", lambda *a, **k: {"result": {}, "items": [], "data": None}), \
                mock.patch.object(frappe.db, "sql_list", lambda query, values: ["PI-1"]):
            for operator, expected in ((True, ("not_writable", limits.SERIAL_UNITS)), (False, ("ready", ""))):
                with mock.patch.object(self.precheck, "_operator_conversation", lambda record=None, operator=operator: operator):
                    doc = self.precheck.check("CO-1", ["P:PI-1"])["documents"][0]
                self.assertEqual((doc["state"], doc["reason"]), expected)
                self.assertEqual(doc["ref"], "PE-1")

    def test_only_the_users_own_writable_documents_are_judged(self):
        self.rows()
        seen = []
        with mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: capability == "purchase.write"), \
                mock.patch.object(self.precheck.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {"owner": "staff@x"}), \
                mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]), \
                mock.patch.object(self.precheck, "document_view",
                                  lambda doc_id, doctype, name, found=None, stored=None: seen.append(doc_id) or {"doc_id": doc_id}), \
                mock.patch.object(frappe, "log_error", lambda title=None, message=None, **kw: None, create=True):
            out = self.precheck.check("CO-1", ["P:PI-1", "P:PI-2", "P:PI-3", "S:SI-1", "X:1"])
            self.assertEqual(out["company_title"], "นิภา")
            self.assertEqual(seen, ["P:PI-1"])  # 别家公司、别人录入的、没有开单权的：不回、不报存在与否
            # 认不得的编号种类（契约缺口）单独报码，不混进「不回」（11-16 H3，见下一条测试）
            self.assertEqual([doc["doc_id"] for doc in out["documents"]], ["P:PI-1", "X:1"])
            with self.assertRaises(frappe.PermissionError):
                self.precheck.remember("CO-1", {"P:PI-3": [{"kind": "account", "subject": "x", "value": "1"}]})
        with mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-2"]):
            self.assertEqual(self.precheck.check("CO-1", ["P:PI-1"]), {"company_title": "", "documents": []})

    def test_a_colleagues_stock_entry_count_or_day_summary_cannot_be_answered_either(self):
        """12-23：待处理卡交进来的 T: / C: / D: 同采购一条判据——按人分时同事的单不判、不能答（编号写对了也不行）。"""
        db = fake.STATE.db
        for doctype in (self.push.STOCK, self.push.COUNT, self.push.POS_DAY):
            db.table(doctype)["X-1"] = {"name": "X-1", "owner": "staff@x"}
            db.table(doctype)["X-2"] = {"name": "X-2", "owner": "other@x"}
        with mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.precheck.push, "company_of", lambda doctype, name: "CO-1"), \
                mock.patch.object(self.precheck.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {"owner": "staff@x"}):
            for prefix, doctype in (("T", self.push.STOCK), ("C", self.push.COUNT), ("D", self.push.POS_DAY)):
                self.assertEqual(self.precheck.resolve_target("CO-1", f"{prefix}:X-1"), (doctype, "X-1"))
                self.assertIsNone(self.precheck.resolve_target("CO-1", f"{prefix}:X-2"))
                self.assertIsNone(self.precheck.resolve_target("CO-2", f"{prefix}:X-1"))

    def test_dropped_tickets_are_judged_and_remembered_like_documents(self):
        # 11-16 H3：CC 代录放进来、还没提交的收单记录（I:）只接进了代录钩子；写账判定不认它——作答报「没有权限」（403）、
        # 写入计划判 not_found。现在 check 与代录预检同一份判定，remember 交给收单记录自己的记法
        from pearnly_erp_portal.express import operator

        self.rows()
        row = types.SimpleNamespace(name="LI-1")
        remembered = []
        with mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.precheck.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]), \
                mock.patch.object(self.push, "enabled", lambda company: True), \
                mock.patch.object(operator, "_intake", lambda company, doc_id: row if doc_id == "I:LI-1" else None), \
                mock.patch.object(operator, "intake_view", lambda company, doc_id: {
                    "doc_id": doc_id, "state": card.CHECK, "direction": "purchase", "items": []}), \
                mock.patch.object(operator, "remember_intake", lambda company, found, given, seen=None:
                                  remembered.append((company, found.name, given)) or 1), \
                mock.patch.object(self.precheck, "document_view",
                                  lambda doc_id, doctype, name, found=None, stored=None: {"doc_id": doc_id}):
            out = self.precheck.check("CO-1", ["I:LI-1", "I:LI-2", "P:PI-1"])
            self.assertEqual([doc["doc_id"] for doc in out["documents"]], ["I:LI-1", "P:PI-1"])  # 别人的记录不回
            self.assertEqual(out["documents"][0]["direction"], "purchase")
            answer = [{"kind": "payment", "subject": "erp-intake-pay:purchase|1", "value": "cash"}]
            self.assertEqual(self.precheck.remember("CO-1", {"I:LI-1": answer}), {"saved": 1})
            self.assertEqual(remembered, [("CO-1", "LI-1", answer)])
            with self.assertRaises(frappe.PermissionError):
                self.precheck.remember("CO-1", {"I:LI-2": answer})  # 不是本人的：照旧没有权限
        with mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]), \
                mock.patch.object(self.push, "enabled", lambda company: False), \
                mock.patch.object(self.precheck, "_operator_conversation", lambda record=None: True):
            # 代录对话、这家没接 Express（也不是 MR.ERP）：没有账本可写（判据按账本 + 对话方式，11-24）
            with mock.patch.object(operator, "_intake", lambda company, doc_id: row):
                out = self.precheck.check("CO-1", ["I:LI-1"])
        self.assertEqual(out["documents"], [{"doc_id": "I:LI-1", "state": card.NOT_WRITABLE, "reason": E.DISCONNECTED, "reason_text": DETACHED}])

    def test_an_operator_conversation_on_mr_erp_refuses_erp_documents_like_intake_records(self):
        # 12-22：已经是 ERP 单据的（待处理交来的 P: / S:）原来按直写判成能写，代录对话里照样录不了
        doc = lambda company, doc_id: ("document", ("Purchase Document", doc_id.partition(":")[2]))  # noqa: E731
        for operator, state in ((True, card.NOT_WRITABLE), (False, card.CHECK)):
            with mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]), \
                    mock.patch.object(self.push, "enabled", lambda company: False), \
                    mock.patch.object(self.precheck.mrerp_push, "handles", lambda company: True), \
                    mock.patch.object(self.precheck, "target_of", doc), \
                    mock.patch.object(self.precheck, "mrerp_view", lambda doc_id, *found: {"doc_id": doc_id, "state": card.CHECK}), \
                    mock.patch.object(self.precheck, "_operator_conversation", lambda record=None, on=operator: on):
                [found] = self.precheck.check("CO-1", ["P:PI-1"])["documents"]
            self.assertEqual(found["state"], state)
            self.assertEqual(found.get("reason"), "operator_mrerp" if operator else None)

    def test_an_unwritable_ticket_carries_the_documents_page_sentence_unless_the_shared_table_has_one(self):
        # 12-14 拼车补验 P2：缺单号（low_confidence:invoice_no_missing）共用原因表里没有，复核卡只剩「无法写入」
        from pearnly_erp_portal.express import pending

        words = {"express.fail.low_confidence": "部分字段无法确认", "guide.reason.missing": "缺少{0}", "guide_missing_number": "单号", "guide.reason.period_outside": "期间不符"}
        with mock.patch.object(pending, "_", lambda text: words.get(text, text)), \
                mock.patch.object(frappe, "_", lambda text, *a, **k: words.get(text, text)):
            said = self.precheck._said({"doc_id": "I:1", "state": card.NOT_WRITABLE, "reason": "low_confidence:invoice_no_missing"})
            self.assertEqual(said["reason_text"], "缺少单号")
            old = self.precheck._said({"doc_id": "I:9", "state": card.NOT_WRITABLE, "reason": "low_confidence:vendor_missing"})
            self.assertEqual(old["reason_text"], "部分字段无法确认")   # 存量旧码分不出采购 / 销售：照原来那句
            self.assertEqual(said["reason"], "low_confidence:invoice_no_missing")   # 码照留
            kept = {"doc_id": "I:2", "state": card.NOT_WRITABLE, "reason": "express.period_outside"}
            self.assertEqual(self.precheck._said(kept), kept)   # 共用表里有的照表那一句
            ready = {"doc_id": "I:3", "state": card.CHECK, "reason": "low_confidence"}
            self.assertEqual(self.precheck._said(ready), ready)

    def test_a_document_kind_this_product_does_not_know_is_reported_and_logged_not_refused(self):
        # 「找不到就报没有权限」盖住了真因（H3）：编号种类本产品不认是契约缺口，回 unknown_document、记错误日志，作答回「请求无效」
        logged = []
        with mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]), \
                mock.patch.object(frappe, "log_error", lambda title=None, message=None, **kw: logged.append(title), create=True):
            out = self.precheck.check("CO-1", ["X:1"])
            self.assertEqual(out["documents"], [{"doc_id": "X:1", "state": card.NOT_WRITABLE,
                                                 "reason": self.precheck.UNKNOWN_DOCUMENT}])
            with self.assertRaises(frappe.ValidationError) as raised:
                self.precheck.remember("CO-1", {"X:1": [{"kind": "account", "subject": "x", "value": "1"}]})
            self.assertNotIsInstance(raised.exception, frappe.PermissionError)
            with self.assertRaises(frappe.ValidationError):
                self.precheck.search("CO-1", "X:1", "accounts")
        self.assertEqual(logged, [self.precheck.UNKNOWN_LOG] * 3)

    def test_the_guard_needs_the_company_and_any_ledger_write_capability(self):
        with mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]):
            with mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: capability == "cashier.write"):
                self.assertTrue(self.precheck.allowed("staff@x", "CO-1"))
                self.assertFalse(self.precheck.allowed("staff@x", "CO-2"))
                self.assertFalse(self.precheck.allowed("Guest", "CO-1"))
            with mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: capability == "purchase.read"):
                self.assertFalse(self.precheck.allowed("staff@x", "CO-1"))

    def test_collections_go_to_the_collection_plan_and_collectors_may_plan(self):
        # 收款第 4 步：CC 里录的收款（R:<记录>@<版本>）进写入计划，由 `collection.plan` 判；只有收款岗位的人也能建计划
        from pearnly_erp_portal.collection import plan

        self.rows()
        seen = []
        with mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.precheck.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]), \
                mock.patch.object(plan, "check", lambda company, ids: seen.append((company, ids)) or {
                    "documents": [{"doc_id": ids[0], "state": "check", "items": []}]}), \
                mock.patch.object(self.precheck, "document_view",
                                  lambda doc_id, doctype, name, found=None, stored=None: {"doc_id": doc_id}):
            out = self.precheck.check("CO-1", ["R:COL261111-AB12@2", "P:PI-1"])
        self.assertEqual(seen, [("CO-1", ["R:COL261111-AB12@2"])])
        self.assertEqual([doc["doc_id"] for doc in out["documents"]], ["R:COL261111-AB12@2", "P:PI-1"])
        with mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]), \
                mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: capability == "collection.write"):
            self.assertTrue(self.precheck.allowed("collector@x", "CO-1"))
            self.assertFalse(self.precheck.allowed("collector@x", "CO-2"))

    def test_a_disconnected_company_writes_nothing(self):
        self.rows()
        fake.STATE.db.table("ERP Company")["CO-1"]["express_enabled"] = 0
        with mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.precheck.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]):
            out = self.precheck.check("CO-1", ["P:PI-1"])
        self.assertEqual(out["documents"], [{"doc_id": "P:PI-1", "state": card.NOT_WRITABLE, "reason": E.DISCONNECTED, "reason_text": DETACHED}])

    def test_a_result_left_unknown_in_mrerp_is_never_offered_for_express(self):
        """D-182（12-28）：结果停在 MR.ERP「结果不明」，公司后来改接 Express、或断开了：判定照样说结果不明，不当成能写进 Express。"""
        self.rows()
        fake.STATE.db.table(self.push.PURCHASE)["PI-1"].update(ledger_state=E.HELD, ledger_job=None, ledger_target="mrerp",
                                                               ledger_reason="mrerp.result_unknown: ERR_TECHNICAL")
        for linked in (1, 0):
            fake.STATE.db.table("ERP Company")["CO-1"]["express_enabled"] = linked
            with mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: True), \
                    mock.patch.object(self.precheck.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                    mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]):
                found, = self.precheck.check("CO-1", ["P:PI-1"])["documents"]
            self.assertEqual((found["state"], found["reason"]), (card.UNKNOWN, "mrerp.result_unknown"), linked)

    def test_document_states_for_written_queued_and_unknown(self):
        self.rows()
        docs = fake.STATE.db.table(self.push.PURCHASE)
        jobs_by_name = {"J1": {"status": "manual", "reason": self.precheck.jobs.LOST, "outlet": "ask"},
                        "J3": {"status": "manual", "reason": self.precheck.jobs.LOST, "outlet": "recheck"},
                        "J2": {"status": "queued", "reason": ""}}
        with mock.patch.object(self.precheck.jobs, "find_by_name", lambda name: jobs_by_name.get(name)):
            docs["PI-1"].update(ledger_state=E.WRITTEN, ledger_job=None)
            self.assertEqual(self.precheck.document_view("P:PI-1", self.push.PURCHASE, "PI-1")["reason"],
                             self.precheck.WRITTEN)
            docs["PI-1"].update(ledger_state=E.HELD, ledger_job="J1")
            view = self.precheck.document_view("P:PI-1", self.push.PURCHASE, "PI-1")
            self.assertEqual((view["state"], view["reason"]), (card.UNKNOWN, "push.result_unknown"))  # 原来那台核不了：问人
            docs["PI-1"].update(ledger_job="J3")  # 它能核：照常交，没有要选的
            view = self.precheck.document_view("P:PI-1", self.push.PURCHASE, "PI-1")
            self.assertEqual((view["state"], view["items"]), (card.CHECK, []))
            docs["PI-1"].update(ledger_job="J2")
            view = self.precheck.document_view("P:PI-1", self.push.PURCHASE, "PI-1")
            self.assertEqual((view["state"], view["reason"], view["ref"], view["party"]),
                             (card.NOT_WRITABLE, self.precheck.ALREADY_QUEUED, "PE-1", "S"))

    def test_resume_sends_again_only_documents_held_on_a_choice(self):
        self.rows()
        docs = fake.STATE.db.table(self.push.PURCHASE)
        docs["PI-1"].update(ledger_state=E.HELD, ledger_reason="choice_needed:account", ledger_job=None)
        docs["PI-4"] = {"name": "PI-4", "company": "CO-1", "owner": "staff@x", "ledger_state": E.HELD,
                        "ledger_reason": E.NO_WRITER, "ledger_job": None}
        docs["PI-5"] = {"name": "PI-5", "company": "CO-1", "owner": "staff@x", "ledger_state": E.HELD,
                        "ledger_reason": "choice_needed:party", "ledger_job": "J5"}
        sent = []
        with mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.precheck.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]), \
                mock.patch.object(self.push, "operator_owned", lambda doctype, name: False), \
                mock.patch.object(self.push, "_set", lambda doctype, name, values: docs[name].update(values)), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True), \
                mock.patch.object(self.push, "send", lambda doctype, name, operator=None, **kw: sent.append(name)
                                  or {"status": "sent"}):
            out = self.precheck.resume("CO-1", ["P:PI-1", "P:PI-2", "P:PI-4", "P:PI-5"])
        self.assertEqual(out, [{"doc_id": "P:PI-1", "status": "sent", "reason": ""}])
        self.assertEqual(sent, ["PI-1"])  # 别家公司的、停在别的原因的、已交写账件的不动
        self.assertEqual((docs["PI-1"]["ledger_reason"], docs["PI-1"]["ledger_needed"]), ("", None))

    def test_a_document_whose_write_broke_after_the_answer_stays_in_the_queue(self):
        """答完重写时撞锁 / 出错：单留在「排队中」，每分钟巡检接走；不会停在没有原因的「停下」上没人再管。"""
        self.rows()
        docs = fake.STATE.db.table(self.push.PURCHASE)
        docs["PI-1"].update(ledger_state=E.HELD, ledger_reason="choice_needed:party", ledger_job=None)

        def broken(doctype, name, operator=None, **kw):
            raise RuntimeError("deadlock")

        with mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.precheck.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]), \
                mock.patch.object(self.push, "operator_owned", lambda doctype, name: False), \
                mock.patch.object(self.push, "_set", lambda doctype, name, values: docs[name].update(values)), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True), \
                mock.patch.object(self.push, "send", broken):
            with self.assertRaises(RuntimeError):
                self.precheck.resume("CO-1", ["P:PI-1"])
        self.assertEqual((docs["PI-1"]["ledger_state"], docs["PI-1"]["ledger_reason"]), (E.QUEUED, ""))
        self.assertTrue(self.push._polled(types.SimpleNamespace(**docs["PI-1"])))

    def test_after_one_document_ran_out_of_retries_the_rest_only_go_back_to_the_queue(self):
        docs, tried = fake.STATE.db.table(self.push.PURCHASE), []
        for name in ("PI-1", "PI-2", "PI-3"):
            docs[name] = {**docs.get("PI-1", {}), "name": name, "ledger_state": E.HELD, "ledger_reason": "choice_needed:party", "ledger_job": None}

        def stuck(doctype, name):
            tried.append(name)
            return {"status": E.QUEUED if name == "PI-2" else "sent"}

        with mock.patch.object(self.precheck, "_company_ok", lambda company: True), \
                mock.patch.object(self.precheck, "_resumable", lambda company, doc_id: (self.push.PURCHASE, doc_id[2:])), \
                mock.patch.object(self.precheck.mrerp_push, "handles", lambda company: False), \
                mock.patch.object(self.push, "enabled", lambda company: True), \
                mock.patch.object(self.push, "operator_owned", lambda doctype, name: False), \
                mock.patch.object(self.push, "_set", lambda doctype, name, values: docs[name].update(values)), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True), \
                mock.patch.object(self.push, "send_answered", stuck):
            got = self.precheck.resume("CO-1", ["P:PI-1", "P:PI-2", "P:PI-3"])
        self.assertEqual(tried, ["PI-1", "PI-2"])
        self.assertEqual([row["status"] for row in got], ["sent", E.QUEUED, E.QUEUED])
        self.assertEqual({docs[name]["ledger_state"] for name in ("PI-1", "PI-2", "PI-3")}, {E.QUEUED})

    def test_an_answer_never_puts_a_voided_or_written_document_back_in_the_queue(self):
        docs = fake.STATE.db.table(self.push.PURCHASE)
        with mock.patch.object(self.push, "_set", lambda doctype, name, values: docs[name].update(values)):
            for state, job, queued in ((E.HELD, None, True), (E.QUEUED, None, True), (None, None, False),
                                       (E.WRITTEN, "J1", False), (E.QUEUED, "J1", False)):
                docs["PI-1"] = {"name": "PI-1", "ledger_state": state, "ledger_job": job, "ledger_reason": "choice_needed:party"}
                self.assertEqual(self.push.requeue_answered(self.push.PURCHASE, "PI-1"), queued, (state, job))
                self.assertEqual((docs["PI-1"]["ledger_state"], docs["PI-1"]["ledger_reason"]),
                                 (E.QUEUED, "") if queued else (state, "choice_needed:party"))

    def test_an_answer_does_not_bring_back_what_someone_took_back_meanwhile(self):
        """D-172：答题途中别人答完排了件、又有人撤回：这时答完不许把撤回的放回去写。"""
        docs = fake.STATE.db.table(self.push.PURCHASE)
        with mock.patch.object(self.push, "_set", lambda doctype, name, values: docs[name].update(values)):
            for reason in (E.WITHDRAWN, E.PRINTED_TOTAL_MISMATCH, "[OPERATOR_STOPPED]", ""):
                docs["PI-1"] = {"name": "PI-1", "ledger_state": E.HELD, "ledger_job": None, "ledger_reason": reason}
                self.assertFalse(self.push.requeue_answered(self.push.PURCHASE, "PI-1"), reason)
                self.assertEqual((docs["PI-1"]["ledger_state"], docs["PI-1"]["ledger_reason"]), (E.HELD, reason))

    def test_a_document_of_the_ledger_the_company_left_is_not_put_in_the_queue(self):
        """D-171：单据账本是 MR.ERP、公司已改接 Express：答完不放回排队（两边巡检都不接，一直「录入中」），标「已断开」，也不再出题。"""
        docs = fake.STATE.db.table(self.push.PURCHASE)
        docs["PI-1"] = {"name": "PI-1", "company": "CO-1", "status": "submitted", "ledger_state": E.HELD, "ledger_job": None,
                        "ledger_reason": "choice_needed:mrerp", "ledger_target": "mrerp"}
        fake.STATE.db.table("ERP Company")["CO-1"].update(express_enabled=1, mrerp_enabled=0)
        with mock.patch.object(self.push, "operator_owned", lambda *a: False), \
                mock.patch.object(self.push.mrerp_push, "_set", lambda doctype, name, values: docs[name].update(values)):
            self.assertFalse(self.precheck.held_for_choice(self.push.PURCHASE, "PI-1"))
            with mock.patch.object(self.precheck, "_company_ok", lambda company: True), \
                    mock.patch.object(self.precheck, "_resumable", lambda company, doc_id: (self.push.PURCHASE, doc_id[2:])):
                self.assertEqual(self.precheck.resume("CO-1", ["P:PI-1"]), [])
        self.assertEqual((docs["PI-1"]["ledger_state"], docs["PI-1"]["ledger_reason"]), (E.DETACHED, "mrerp.disconnected"))

    def test_a_pending_row_that_waits_for_a_choice_carries_its_precheck_id(self):
        from pearnly_erp_portal.express import pending

        row = {"name": "PI-1", "company": "CO-1", "doctype": self.push.PURCHASE, "ledger_state": E.HELD,
               "ledger_reason": "choice_needed:account", "number": "PE-1", "party": "S", "total": None,
               "date": "2026-10-20", "direction": ""}
        self.assertEqual(pending._item(row)["doc_id"], "P:PI-1")
        self.assertEqual(pending._item(row)["action"], "open")
        self.assertNotIn("doc_id", pending._item({**row, "ledger_reason": E.NO_WRITER}))
        self.assertEqual(self.precheck.doc_id_of(self.push.POS_DAY, "D1"), "D:D1")
        # 12-05：对话里停在「未选账套」的单也是要人选——带单号，对话里交给单据引导时卡上问本对话账套（原来只能开单据页）
        both = (self.push.PURCHASE, self.push.SALES)
        held = pending._item({**row, "ledger_reason": "ledger_needed"}, writable=both)
        self.assertEqual((held["reason_code"], held["doc_id"]), ("choice_needed", "P:PI-1"))
        self.assertEqual(pending.reason_code(E.FAILED, "ledger_needed"), "failed")
        # 带单据引导的业务：对话末尾的框里点它在这段对话开单据引导、出共用账套题；单据页地址照旧（对话外仍打开单据页）
        self.assertEqual((held["guide"], held["action"]), ("purchase", "open"))
        self.assertTrue(held["url"])
        sale = pending._item({**row, "name": "SI-1", "doctype": self.push.SALES, "ledger_reason": "ledger_needed"}, writable=both)
        self.assertEqual((sale["doc_id"], sale["guide"]), ("S:SI-1", "sales"))
        # 12-22：全部「要人选」都在对话里出题；没有开单权的、不是要人选的照旧打开单据页
        asked = pending._item(row, writable=both)
        self.assertEqual((asked["guide"], bool(asked["url"])), ("purchase", True))
        self.assertNotIn("guide", pending._item(row, writable=(self.push.SALES,)))
        self.assertNotIn("guide", pending._item({**row, "ledger_reason": E.NO_WRITER}, writable=both))
        self.assertNotIn("guide", pending._item({**row, "ledger_state": E.FAILED, "ledger_reason": "ledger_needed"}, writable=both))
        # 收银日汇总、出入库、盘点同一条（用户 12-22：待处理都在对话里答）：交「待处理的单」那项引导；没有开单权的照旧
        for doctype, doc_id in ((self.push.POS_DAY, "D:X1"), (self.push.STOCK, "T:X1"), (self.push.COUNT, "C:X1")):
            other = {**row, "name": "X1", "doctype": doctype, "direction": "in"}
            found = pending._item(other, writable=(doctype,))
            self.assertEqual((found["doc_id"], found["guide"], bool(found["url"])), (doc_id, "posted", True))
            self.assertNotIn("guide", pending._item(other, writable=both))
            self.assertNotIn("guide", pending._item({**other, "ledger_state": E.FAILED}, writable=(doctype,)))
        self.assertEqual([pending.guide_of(doc) for doc in ("P:1", "S:1", "D:1", "T:1", "C:1", "I:1", "M:1", "T:", "")],
                         ["purchase", "sales", "posted", "posted", "posted", "", "", "", ""])

    def test_the_stock_book_question_is_a_card_question(self):
        """12-22：「写进哪本单据簿」漏登记在共用题类里，出入库单停在这一题时整张卡判不出来。"""
        from pearnly_core.write_precheck import contracts as card, guide
        from pearnly_erp_portal.express import stock_entry

        raw = {"kind": stock_entry.STOCK_BOOK, "subject": "stock_book:sample", "label": "IS-1", "current": "",
               "options": [{"code": "IS", "name": "เบิกใช้"}, {"code": "IU", "name": "เบิกอื่น"}]}
        item = self.precheck._item(raw, None, {"name": "CO-1"}, {}, self.push.STOCK, "T1")
        built = guide.build(card.merge([{"doc_id": "T:T1", "ref": "IS-1", "direction": "purchase", "state": card.CHECK, "items": [item]}]))
        question, = built["questions"]
        self.assertEqual((question["title_key"], [row["code"] for row in question["options"]], question["preselected"]),
                         ("trade.kind", ["IS", "IU"], ""))

    def test_only_documents_the_person_may_enter_are_offered_in_place(self):
        from pearnly_erp_portal.express import pending

        with mock.patch.object(pending.guard, "has", lambda capability, user=None: capability == "sales.write"):
            self.assertEqual(pending.writable(), (self.push.SALES,))
        self.assertEqual({doctype: capability for doctype, (_business, capability) in pending.GUIDED.items()}, self.precheck.WRITE)
        source = (Path(base.__file__).resolve().parents[1] / "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/intake.py").read_text("utf-8")
        self.assertIn(f"DIRECTION_CAPABILITY = {json.dumps({business: capability for business, capability in pending.GUIDED.values() if business != pending.POSTED})}", source)


class DroppedTicket(Precheck):
    """CC 代录放进来、还没提交的收单记录（I:，`express.operator`）在写账判定里（11-16 H3 / H4）。"""

    def setUp(self):
        super().setUp()
        from pearnly_erp_portal.express import operator
        self.operator = operator

    def test_own_questions_come_first_while_a_line_or_the_warehouse_is_open(self):
        # 仓库没定时写入那条准备先报「请选择仓库」：先问记录自己的几项（定了再判 Express 那几项），不当成整张单出错
        doc = types.SimpleNamespace(direction="purchase", name="LI-1")

        def refuse(*args, **kwargs):
            raise frappe.ValidationError("Pick a warehouse")

        with mock.patch.object(self.precheck, "collect_form", refuse), \
                mock.patch.object(frappe, "clear_messages", lambda: None, create=True), \
                mock.patch.object(self.operator, "intake_payload", lambda doc: {}):
            self.assertIsNone(self.operator.intake_found("CO-1", doc, [{"kind": "location", "subject": "erp-intake:LI-1:warehouse"}]))
            with self.assertRaises(frappe.ValidationError):  # 记录自己的都定了还报：照常是这张单的问题
                self.operator.intake_found("CO-1", doc, [{"kind": "payment", "subject": "erp-intake-pay:purchase|1"}])

    def test_express_questions_that_no_line_answer_can_change_come_with_the_first_card(self):
        # 12-19 真机：先问仓库、付款，提交后又补出一张只有「收入科目」的卡。与行、仓无关的几题在第一张卡上一起问
        chat = types.SimpleNamespace(DOCTYPE="ERP LINE Intake")
        trial = types.SimpleNamespace(name="LI-1", direction="sales")
        seen = {}

        def assume(company, doc, answers):
            seen["answers"] = answers
            return {"x": 1}, set(), set()

        found = [{"kind": "account", "subject": "revenue"}, {"kind": "party", "subject": "sales|1"},
                 {"kind": "item", "subject": "sales|1|a"}, {"kind": "account", "subject": "purchase|1"}]
        asked = [{"kind": "location", "subject": "erp-intake:LI-1:warehouse", "options": [{"code": "WH-1"}, {"code": "WH-2"}]},
                 {"kind": "payment", "subject": "erp-intake-pay:sales|1", "value": "unpaid"}]
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.integrations.intake": chat}), \
                mock.patch("pearnly_erp_portal.integrations.intake", chat, create=True), \
                mock.patch.object(frappe, "get_doc", lambda doctype, name: trial, create=True), \
                mock.patch.object(self.operator, "assume_on", assume), \
                mock.patch.object(self.operator, "intake_found", lambda company, doc, asked, given=None: {"items": found}):
            early = self.operator.early_items("CO-1", "LI-1", asked)
        self.assertEqual([(item["kind"], item["subject"]) for item in early], [("account", "revenue"), ("party", "sales|1")])
        self.assertEqual([answer["value"] for answer in seen["answers"]], ["WH-1", "unpaid"])

    def test_a_payment_preselect_nobody_clicked_is_asked_even_when_express_is_ready(self):
        # 主会话 11-16「卡上没点过的预选不生效」：Express 那边可写，记录自己的付款只有票面推出的预选（rule）——卡上照样出这题；
        # 对这个对方点过一次、记住了（remembered）的不再问，这张可写
        from pearnly_core.write_precheck import contracts as card
        row = types.SimpleNamespace(name="LI-1", direction="purchase", status="ready", purchase=None, sales_document=None)
        intake = types.SimpleNamespace(DOCTYPE="ERP LINE Intake", READY="ready")
        pay = {"kind": "payment", "subject": "erp-intake-pay:purchase|1", "label": "ISUZU", "value": "cash",
               "source": card.RULE, "options": [{"code": "cash"}, {"code": "credit"}]}
        asked = [pay]
        # 开始前现算按账套认行物料（`line_items.refresh`，11-30）：这张没有要认的行，替身回空
        line_items = types.SimpleNamespace(refresh=lambda doc: "")
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.integrations.intake": intake,
                                           "pearnly_erp_portal.integrations.line_items": line_items}), \
                mock.patch("pearnly_erp_portal.integrations.intake", intake, create=True), \
                mock.patch("pearnly_erp_portal.integrations.line_items", line_items, create=True), \
                mock.patch.object(self.operator, "_intake", lambda company, doc_id: row), \
                mock.patch.object(self.operator, "_submitted", lambda row: None), \
                mock.patch.object(frappe, "get_doc", lambda doctype, name: types.SimpleNamespace(
                    name=name, direction="purchase", result='{"supplier_name": "ISUZU"}'), create=True), \
                mock.patch.object(self.operator, "intake_items", lambda company, doc, result: list(asked)), \
                mock.patch.object(self.operator, "intake_found", lambda company, doc, asked, given=None: {
                    "result": {"book": {}}, "items": []}), \
                mock.patch.object(self.precheck, "_state", lambda result: ("ready", "")), \
                mock.patch.object(self.operator, "legacy_row", lambda doc_id, found: {"doc_id": doc_id, "state": "ready"}):
            view = self.operator.intake_view("CO-1", "I:LI-1")
            self.assertEqual(view["state"], "check")
            self.assertEqual([item["kind"] for item in view["items"]], ["payment"])
            asked[:] = [{**pay, "source": card.REMEMBERED}]
            self.assertEqual(self.operator.intake_view("CO-1", "I:LI-1")["state"], "ready")
            asked[:] = [pay]   # 账套是系统摆上的、这张的日期该用的不是它（D-315）：先只问账套，别的题等账套定了再出
            with mock.patch.object(self.operator, "_book_unsure", lambda company, result: True):
                view = self.operator.intake_view("CO-1", "I:LI-1")
            self.assertEqual((view["state"], view["reason"], view.get("items")), ("not_writable", "ledger_needed", None))

    def judge_with(self, answers, implied=(), names=("WH-1", "WH-2")):
        """收单记录 LI-1（一行 Paper、付款预选现金、两个仓的仓库题）按卡上的暂答判一次（`intake_view`，CC 引导卡）：回
        ``(交 Express 那侧判时记录上那一行, 已付, given, 卡上的 (kind, subject))``。``implied``：这一行 ERP 物料答了以后账本那边同一行
        「物料」随之定的值（`line_items.express_item_codes` 的替身）。"""
        import json as _json
        from pearnly_core.write_precheck import contracts as card
        row = types.SimpleNamespace(name="LI-1", direction="purchase", status="ready", purchase=None, sales_document=None)
        intake = types.SimpleNamespace(DOCTYPE="ERP LINE Intake", READY="ready")
        record = types.SimpleNamespace(name="LI-1", direction="purchase", company="CO-1", is_paid=1, payment_method="cash",
                                       result='{"supplier_name": "ISUZU", "lines": [{"description": "Paper"}]}',
                                       line_choices='{"lines": [{"description": "Paper"}]}')
        record.update = lambda values: record.__dict__.update(values)
        line = {"kind": "item", "subject": "erp-intake:LI-1:0", "label": "Paper", "value": "", "source": "",
                "options": [{"code": "@record"}]}
        pay = {"kind": "payment", "subject": "erp-intake-pay:purchase|1", "label": "ISUZU", "value": "cash",
               "source": card.RULE, "options": [{"code": "cash"}, {"code": "credit"}]}
        place = {"kind": "location", "subject": "erp-intake:LI-1:warehouse", "label": "Warehouse", "value": "", "source": "",
                 "options": [{"code": "WH-1"}, {"code": "WH-2"}]}
        seen, codes = [], []

        def found(company, doc, asked, given=None):
            seen.append((_json.loads(doc.line_choices)["lines"][0], _json.loads(doc.line_choices).get("warehouse"),
                         doc.is_paid, given))
            return {"result": {"book": {}}, "items": [{"kind": "item", "subject": "purchase|paper", "label": "Paper"},
                                                       {"kind": "account", "subject": "purchase|paper", "label": "Paper"}]}

        def express_item_codes(doc, indexes):
            codes.append(list(indexes))
            return [(0, "purchase|paper", value, "Paper") for value in implied]

        line_items = types.SimpleNamespace(refresh=lambda doc: "", place=lambda doc, chosen: None,
                                           express_item_codes=express_item_codes)
        warehouses = types.SimpleNamespace(names_of=lambda company, include_inactive=False: list(names))
        product = mock.MagicMock(return_value=True)
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.integrations.intake": intake,
                                           "pearnly_erp_portal.integrations.line_items": line_items,
                                           "pearnly_erp_portal.inventory.warehouses": warehouses}), \
                mock.patch("pearnly_erp_portal.integrations.intake", intake, create=True), \
                mock.patch("pearnly_erp_portal.integrations.line_items", line_items, create=True), \
                mock.patch("pearnly_erp_portal.inventory.warehouses", warehouses, create=True), \
                mock.patch.object(frappe.db, "exists", product, create=True), \
                mock.patch.object(self.operator, "_intake", lambda company, doc_id: row), \
                mock.patch.object(self.operator, "judged_intake", lambda company, doc_id: row), \
                mock.patch.object(self.operator, "_submitted", lambda row: None), \
                mock.patch.object(self.operator, "payment_subject", lambda direction, result, ticket="": "erp-intake-pay:purchase|1"), \
                mock.patch.object(self.operator, "_slip_item", lambda company, doc, result: []), \
                mock.patch.object(frappe, "get_doc", lambda doctype, name: record, create=True), \
                mock.patch.object(self.operator, "intake_items", lambda company, doc, result: [dict(line), dict(pay), dict(place)]), \
                mock.patch.object(self.operator, "intake_found", found), \
                mock.patch.object(self.precheck, "_state", lambda result: ("check", "")), \
                mock.patch.object(self.operator, "legacy_row", lambda doc_id, found: {"doc_id": doc_id, "state": "choose"}), \
                self.precheck._hinted(None, {"I:LI-1": answers}):
            view = self.operator.intake_view("CO-1", "I:LI-1")
        self.assertEqual(getattr(frappe.local, self.precheck.ASSUME_KEY, None) or {}, {})  # 判完不留
        self.assertEqual(codes, [[0]])  # 只按答了的那一行取账本那边的值
        return (*seen[0], [(item["kind"], item["subject"]) for item in view["items"]])

    def test_answers_on_the_card_not_yet_given_judge_the_express_side_in_memory(self):
        # 车 2（12-18）：卡上点了「这一行只记账」、付款「赊」还没交：记录自己的题照旧是题（按原记录出），暂答只放到内存里的记录上
        # 交 Express 那侧判（given 带 Express 那几项的暂答）；记录不写、不存。只记账的行账本那边的「物料」随之定成记费用（交了以后
        # `remember_express_items` 记的也是它，12-10「答一次两份都写」）：一并放进 given、卡上不出那一题，同交了以后下一轮
        line_seen, _place, paid, given, kinds = self.judge_with(
            [{"kind": "item", "subject": "erp-intake:LI-1:0", "value": "@record"},
             {"kind": "payment", "subject": "erp-intake-pay:purchase|1", "value": "credit"},
             {"kind": "account", "subject": "purchase|paper", "value": "51-01"}], implied=[C.EXPENSE])
        self.assertEqual((line_seen["item_type"], line_seen["decided"], paid), ("service", True, 0))
        self.assertEqual(given, {"account": {"purchase|paper": "51-01"}, "item": {"purchase|paper": C.EXPENSE}})
        self.assertIn(("item", "erp-intake:LI-1:0"), kinds)            # 源题照旧在卡上
        self.assertIn(("payment", "erp-intake-pay:purchase|1"), kinds)
        self.assertNotIn(("item", "purchase|paper"), kinds)            # 同一行账本那边的物料已随只记账定了
        self.assertIn(("account", "purchase|paper"), kinds)            # 定了才判得出的费用科目同卡出
        # 12-19 真机：各行按暂答都定成只记账，按原记录出的仓库题这一轮不再问（没有要入库的行）
        self.assertNotIn(("location", "erp-intake:LI-1:warehouse"), kinds)

    def test_a_new_stocked_line_answered_on_the_card_settles_the_express_item_too(self):
        # 12-20 真机（e2eerp 直写采购 CA-6912-2001）：ERP 物料「新建并入库」+ 入库仓第 1 项都还没交，卡就地补出账本那边的物料题，
        # 只有「其他」、搜不出、下一步一直灰。新建的行账本那边按「新建」定（交了以后也是它）：不出那一题，given 带新建往下判
        line_seen, place, _paid, given, kinds = self.judge_with(
            [{"kind": "item", "subject": "erp-intake:LI-1:0", "value": self.operator.card_new()},
             {"kind": "location", "subject": "erp-intake:LI-1:warehouse", "value": "WH-1"}], implied=[C.NEW])
        self.assertEqual((line_seen["item_type"], line_seen["new"], line_seen["decided"], place), ("goods", True, True, "WH-1"))
        self.assertEqual(given, {"item": {"purchase|paper": C.NEW}})
        self.assertNotIn(("item", "purchase|paper"), kinds)
        self.assertIn(("account", "purchase|paper"), kinds)
        self.assertIn(("location", "erp-intake:LI-1:warehouse"), kinds)  # 记录自己的题照旧按原记录出（还是题，不当已定）

    def test_an_existing_product_without_an_express_code_still_asks_which_express_item_on_the_same_card(self):
        # 选了没挂 Express 码的已有物料：账本那边定不了（交了以后也照问对应哪件），同一张卡上接着问
        _line, _place, _paid, given, kinds = self.judge_with(
            [{"kind": "item", "subject": "erp-intake:LI-1:0", "value": "P-1"},
             {"kind": "location", "subject": "erp-intake:LI-1:warehouse", "value": "WH-2"}], implied=[])
        self.assertIsNone(given)
        self.assertIn(("item", "purchase|paper"), kinds)

    def book_of(self, collect, session="sess-1"):
        """`operator.intake_book` 在替身下跑一次：``collect`` 是 `precheck.collect_form` 的替身；回 (账套键, 准备时的对话, 选账套时的
        (日期, 对话))。"""
        from pearnly_erp_portal.express import conversation, target
        doc = types.SimpleNamespace(name="LI-1", direction="purchase", session_id=session)
        during, picked = [], []

        def pick(company_row, day, wanted=None):
            picked.append((day, conversation.session(), wanted))
            return {"book": {"key": "KEY-PINNED"}, "reason": ""}

        def collect_form(doctype, payload, company, given=None):
            during.append(conversation.session())
            return collect()

        with mock.patch.object(self.precheck, "collect_form", collect_form), \
                mock.patch.object(frappe, "clear_messages", lambda: None, create=True), \
                mock.patch.object(self.operator, "intake_payload", lambda doc: {"doc_date": "2026-12-20"}), \
                mock.patch.object(target, "pick", pick), \
                mock.patch.object(conversation, "wanted_for", lambda company_row, recorded_key="", task=None:
                                  "W:" + conversation.session()):
            key = self.operator.intake_book("CO-1", doc)
        self.assertEqual(conversation.session(), "")  # 范围外不留
        return key, during, picked

    def test_the_express_search_of_an_open_record_uses_the_conversation_book_even_while_its_own_warehouse_is_open(self):
        # 12-20 真机：卡上「新建并入库」+ 仓库答了还没交，按暂答补出的账本那边的题点开 / 打字都是空的——搜索按记录现状准备，先报
        # 「请选择仓库」整个失败。账套不随记录自己的题变：按同一选法（单据日期 + 记录那段对话的本对话账套）取，搜索照常
        def refuse():
            raise frappe.ValidationError("Pick a warehouse")

        key, during, picked = self.book_of(refuse)
        self.assertEqual((key, during, picked), ("KEY-PINNED", ["sess-1"], [("2026-12-20", "sess-1", "W:sess-1")]))
        # 准备得出来的照旧按准备认的那本（几份账套时同判定一样试探），也在记录那段对话里准备（页面直接调搜索，不在对话里）
        key, during, picked = self.book_of(lambda: {"result": {"book": {"key": "KEY-PREPARED"}}})
        self.assertEqual((key, during, picked), ("KEY-PREPARED", ["sess-1"], []))
        key, _during, _picked = self.book_of(lambda: {"result": {"hold": "ledger_needed"}}, session="")
        self.assertEqual(key, "")

    @staticmethod
    def decided(direction):
        # 付款已有人定的收单记录：判定不再按记住的套（`operator.pending_payment`），这里只看单号
        return types.SimpleNamespace(name="LI-1", company="CO-1", direction=direction, source="cc",
                                     line_choices='{"payment_decided": true}')

    def test_an_unsubmitted_sales_ticket_is_judged_with_the_number_it_will_get(self):
        # H4：销售单号提交时才分配，判定时载荷没有号，含税销售票一律判「缺票号」；用将分配的那个号（不占号的预览）判
        previews = []
        intake = types.SimpleNamespace(build_payload=lambda doc: {"doc_date": "2026-11-16", "buyer_name": "B"})
        numbering = types.SimpleNamespace(preview=lambda direction, on=None: previews.append((direction, on)) or "SI2569-000007")
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.integrations.intake": intake,
                                           "pearnly_erp_portal.numbering.service": numbering}), \
                mock.patch("pearnly_erp_portal.integrations.intake", intake, create=True), \
                mock.patch("pearnly_erp_portal.numbering.service", numbering, create=True):
            sales = self.operator.intake_payload(self.decided("sales"))
            purchase = self.operator.intake_payload(self.decided("purchase"))
        self.assertEqual((sales["system_no"], sales["intake"]), ("SI2569-000007", "LI-1"))  # 只管这一张的答案按收单记（12-22）
        self.assertEqual(purchase["intake"], "LI-1")  # 采购同一套
        intake.build_payload = lambda doc: {"doc_date": "2026-11-16", "doc_no": "INV-1"}
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.integrations.intake": intake}), \
                mock.patch("pearnly_erp_portal.integrations.intake", intake, create=True):
            numbered = self.operator.intake_payload(self.decided("purchase"))
        self.assertEqual(numbered["intake"], "LI-1")  # 有票号也按收单记：同一张票再传一次照样再问（用户 12-14 每批必选、不记忆）
        self.assertEqual(previews, [("sales", "2026-11-16")])
        self.assertNotIn("system_no", purchase)  # 采购按票面号判（同网页）

    def test_answers_go_back_onto_the_record_and_express_items_are_checked_like_a_document(self):
        row = types.SimpleNamespace(name="LI-1", direction="purchase", purchase=None, sales_document=None)
        own = [{"kind": "payment", "subject": "erp-intake-pay:purchase|1", "value": "cash"}]
        express = [{"kind": "account", "subject": "purchase|x", "value": "51-01"}]
        written, saved = [], []
        intake = types.SimpleNamespace(DOCTYPE="ERP LINE Intake")
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.integrations.intake": intake}), \
                mock.patch("pearnly_erp_portal.integrations.intake", intake, create=True), \
                mock.patch.object(self.operator, "apply_intake_answers",
                                  lambda company, name, answers: written.append((name, answers)) or
                                  [a for a in answers if a["kind"] != "payment"]), \
                mock.patch.object(frappe, "get_doc", lambda doctype, name: types.SimpleNamespace(
                    name=name, direction="purchase", result="{}"), create=True), \
                mock.patch.object(self.operator, "intake_items", lambda company, doc, result: []), \
                mock.patch.object(self.operator, "intake_found", lambda company, doc, asked, given=None: {"given": given}), \
                mock.patch.object(self.precheck, "save", lambda company, found, answers, seen=None:
                                  saved.append((found, answers)) or len(answers)):
            self.assertEqual(self.operator.remember_intake("CO-1", row, own + express), 1)
            self.assertEqual(written, [("LI-1", own + express)])
            self.assertEqual(saved, [({"given": {"account": {"purchase|x": "51-01"}}}, express)])
            written.clear()
            self.assertEqual(self.operator.remember_intake("CO-1", row, own), 0)  # 只有记录自己的：不判 Express
            self.assertEqual(written, [("LI-1", own)])
        # 已提交的：记在提交出的单据上，记录自己的那几项不再写回
        done = types.SimpleNamespace(name="LI-1", direction="purchase", purchase="PI-7", sales_document=None)
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.integrations.intake": intake}), \
                mock.patch("pearnly_erp_portal.integrations.intake", intake, create=True), \
                mock.patch.object(self.precheck, "save_answers", lambda company, doctype, name, answers, seen=None:
                                  saved.append((doctype, name, answers)) or len(answers)):
            saved.clear()
            self.assertEqual(self.operator.remember_intake("CO-1", done, own + express), 1)
        self.assertEqual(saved, [(self.push.PURCHASE, "PI-7", express)])


    def test_a_question_asked_before_the_warehouse_is_chosen_can_be_answered_before_it(self):
        # 12-28 三星 LINE：客户两个档、公司两个仓。先问客户，仓库还没定就记答，回「请求无效」，同一题反复问
        row = types.SimpleNamespace(name="LI-1", direction="sales", purchase=None, sales_document=None)
        warehouse = {"kind": "location", "subject": "erp-intake:LI-1:warehouse", "options": [{"code": "WH-1"}, {"code": "WH-2"}]}
        party = {"kind": "party", "subject": "sales|0105550000001", "label": "ABC", "options": [{"code": "C1", "name": "A"}, {"code": "C2", "name": "B"}]}
        account = {"kind": "account", "subject": "sales|x", "options": [{"code": "41-01", "name": "S"}]}
        intake = types.SimpleNamespace(DOCTYPE="ERP LINE Intake")
        trials, kept, settled = [], [], {}

        def found(company, doc, asked, given=None):
            if not getattr(doc, "assumed", False):
                return None                                      # 真的那份：仓库没定，整张判不出
            trials.append(given)
            return {"items": [item for item in (party, account) if item["subject"] not in settled], "data": {"x": 1}, "result": {"book": {"key": "BK"}, "decided": {"account": {"subject": "s", "value": "v"}}}}

        def assume(company, doc, answers):
            doc.assumed = True
            return {"party": {a["subject"]: a["value"] for a in answers if a["kind"] == "party"}}, set(), set()

        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.integrations.intake": intake}), \
                mock.patch("pearnly_erp_portal.integrations.intake", intake, create=True), \
                mock.patch.object(self.operator, "apply_intake_answers", lambda company, name, answers: list(answers)), \
                mock.patch.object(frappe, "get_doc", lambda doctype, name: types.SimpleNamespace(
                    name=name, direction="sales", result="{}"), create=True), \
                mock.patch.object(frappe, "clear_messages", lambda: None, create=True), \
                mock.patch.object(self.operator, "intake_items", lambda company, doc, result: [warehouse]), \
                mock.patch.object(self.operator, "assume_on", assume), \
                mock.patch.object(self.operator, "intake_found", found), \
                mock.patch.object(self.precheck.choices, "remember", lambda company, kind, subject, value, label="", book=None: kept.append((kind, subject, value))), \
                mock.patch.object(self.precheck.choices, "chosen", lambda company, kind, subject, book=None: settled.get(subject, ""), create=True), \
                mock.patch.object(self.precheck, "full_options", lambda item, data: item["options"]):
            answer = {"kind": "party", "subject": party["subject"], "value": "C2"}
            self.assertEqual(self.operator.remember_intake("CO-1", row, [answer]), 1)
            self.assertEqual((kept, trials), ([("party", party["subject"], "C2")], [{"party": {party["subject"]: "C2"}}]))
            for wrong in ({**answer, "value": "C9"},                                                     # 不在选项里
                          {"kind": "account", "subject": "sales|x", "value": "41-01"}):                  # 要等仓库定了才问的
                kept.clear()
                with self.assertRaises(frappe.ValidationError):
                    self.operator.remember_intake("CO-1", row, [wrong])
                self.assertEqual(kept, [])
            settled[party["subject"]] = "C2"                 # 一个答案管两张票：前一张刚记下，这一张不再问，不当成出错
            self.assertEqual(self.operator.remember_intake("CO-1", row, [answer]), 0)
            with self.assertRaises(frappe.ValidationError):
                self.operator.remember_intake("CO-1", row, [{**answer, "value": "C1"}])   # 与记下的不同：照旧拒

    def test_where_walk_in_sales_go_is_not_asked_while_the_ticket_itself_has_no_customer(self):
        # 12-28 独立审查：没读到客户的销售票，账本那边按「空客户」推出「散客记到哪个档」，和这张自己的「选客户」同名同时出；
        # 选了就按账套长期记成散客档，以后的散客票都写到那个客户
        flow = types.SimpleNamespace(FROM_DOCUMENT="@doc", FALLBACK="@any")
        own = {"kind": "party", "subject": "erp-intake:LI-1:customer", "options": [{"code": "@any"}]}
        warehouse = {"kind": "location", "subject": "erp-intake:LI-1:warehouse", "options": [{"code": "WH-1"}]}
        walkin = {"kind": "party", "subject": "sales|walkin|BK", "options": [{"code": "C1", "name": "A"}]}
        account = {"kind": "account", "subject": "revenue"}
        chat = types.SimpleNamespace(DOCTYPE="ERP LINE Intake")
        tried = []
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.integrations.line_flow": flow, "pearnly_erp_portal.integrations.intake": chat}), \
                mock.patch("pearnly_erp_portal.integrations.line_flow", flow, create=True), \
                mock.patch("pearnly_erp_portal.integrations.intake", chat, create=True), \
                mock.patch.object(self.operator, "intake_payload", lambda doc: {}), \
                mock.patch.object(frappe, "get_doc", lambda doctype, name: types.SimpleNamespace(name=name, direction="sales", party="@doc"), create=True), \
                mock.patch.object(self.operator, "assume_on", lambda company, doc, answers: tried.append([a["subject"] for a in answers]) or (None, set(), set())), \
                mock.patch.object(self.precheck, "collect_form", lambda *a: {"items": [walkin, account], "result": {}}):
            def items(party, asked):
                doc = types.SimpleNamespace(name="LI-1", direction="sales", party=party)
                return [item["subject"] for item in self.operator.intake_found("CO-1", doc, asked)["items"]]

            self.assertEqual(items("@doc", [own, warehouse]), ["revenue"])                        # 自己的客户还没选
            self.assertEqual(items("@any", [own, warehouse]), ["sales|walkin|BK", "revenue"])     # 人点了「散客」：这时才问
            self.assertEqual(items("@doc", [warehouse]), ["sales|walkin|BK", "revenue"])          # 本来就不问客户的收据：照旧
            early = self.operator.early_items("CO-1", "LI-1", [own, warehouse])
        self.assertEqual([item["subject"] for item in early], ["revenue"])
        self.assertEqual(tried, [["erp-intake:LI-1:warehouse"]])                                  # 不替人把客户试成「散客」

    def test_an_express_question_made_moot_by_an_own_answer_on_the_same_card_is_skipped(self):
        # 12-04 真机：手工新建采购的新物料行，同一张卡答「只记账」（记录自己的题）又答了这一行的 Express 物料对应——写回后
        # 那一行不再要对应，这一题跳过，不整批回「没有记下」；别的照旧交 `precheck.save` 核
        row = types.SimpleNamespace(name="LI-1", direction="purchase", purchase=None, sales_document=None)
        own = [{"kind": "item", "subject": "erp-intake:LI-1:0", "value": "@record"}]
        mapping = {"kind": "product", "subject": "purchase|SERVICE NEW1", "value": "PN00036"}
        account = {"kind": "account", "subject": "purchase|x", "value": "51-01"}
        state = {"applied": False}
        saved = []
        intake = types.SimpleNamespace(DOCTYPE="ERP LINE Intake")

        def found(company, doc, asked, given=None):
            items = [{"kind": "account", "subject": "purchase|x"}]
            if not state["applied"]:
                items.append({"kind": "product", "subject": "purchase|SERVICE NEW1"})
            return {"items": items}

        def apply(company, name, answers):
            state["applied"] = True
            return [a for a in answers if a["kind"] != "item"]

        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.integrations.intake": intake}), \
                mock.patch("pearnly_erp_portal.integrations.intake", intake, create=True), \
                mock.patch.object(self.operator, "apply_intake_answers", apply), \
                mock.patch.object(frappe, "get_doc", lambda doctype, name: types.SimpleNamespace(
                    name=name, direction="purchase", result="{}"), create=True), \
                mock.patch.object(self.operator, "intake_items", lambda company, doc, result: []), \
                mock.patch.object(self.operator, "intake_found", found), \
                mock.patch.object(self.precheck, "save", lambda company, found, answers, seen=None:
                                  saved.append(answers) or len(answers)):
            self.assertEqual(self.operator.remember_intake("CO-1", row, own + [mapping, account]), 1)
            self.assertEqual(saved, [[account]])
            saved.clear()
            state["applied"] = False
            self.assertEqual(self.operator.remember_intake("CO-1", row, own + [mapping]), 0)  # 只剩被作废的那题：不判
            self.assertEqual(saved, [])
            # 交之前也没问过的题照旧交去核（核不上由 `precheck.save` 回「没有记下」）
            state["applied"] = False
            stray = {"kind": "warehouse", "subject": "purchase|w", "value": "01"}
            self.operator.remember_intake("CO-1", row, own + [stray])
            self.assertEqual(saved, [[stray]])


class OperatorReceipt(Precheck):
    def test_a_receipt_of_a_document_made_from_a_dropped_ticket_also_reaches_the_ticket_task_row(self):
        # 11-17 验收：写成后只把 P:<单> 交给代录回执，任务条目记的是放票时的 I:<记录>，找不到所属任务、一直「排队中」没单号
        from pearnly_erp_portal.express import operator, pending

        got = []
        feed = types.SimpleNamespace(receipt=lambda ids: got.append(list(ids)))
        intakes = {("purchase", "PI-7"): ["LI-3"]}
        def get_all(doctype, filters=None, pluck=None, **kw):
            if doctype == operator.INTAKE_DOCTYPE:
                key = next(((field, value) for field, value in (filters or {}).items() if field in ("purchase", "sales_document")))
                assert filters.get("source") == "cc"
                return intakes.get(key, [])
            return []
        with mock.patch.dict(sys.modules, {"pearnly_core.express_operator.feed": feed}), \
                mock.patch("pearnly_core.express_operator.feed", feed, create=True), \
                mock.patch.object(frappe, "get_all", get_all, create=True):
            pending._operator_receipt(self.push.PURCHASE, "PI-7")
            pending._operator_receipt(self.push.PURCHASE, "PI-8")
            pending._operator_receipt(self.push.SALES, "SD-1")
        self.assertEqual(got, [["P:PI-7", "I:LI-3"], ["P:PI-8"], ["S:SD-1"]])


class ComputerState(Precheck):
    def test_an_operator_task_says_why_no_computer_of_the_owner_can_enter_it(self):
        # 11-16 H 组：代录排着等电脑、任务主人没有能写的电脑时，用单据页同一个原因码（`push._queued_note`）说清为什么；
        # 任一本账套有在线的不报；几本结论不同报最接近能写的那个
        from pearnly_erp_portal.express import operator

        found = {}
        books = types.SimpleNamespace(for_company=lambda tax, branch: [{"key": "BK-1"}, {"key": "BK-2"}])
        package = sys.modules["pearnly_core.cc_desktop"]
        with mock.patch.object(package, "books", books, create=True), \
                mock.patch.dict(sys.modules, {"pearnly_core.cc_desktop.books": books}), \
                mock.patch.object(operator.jobs, "writers", lambda user, key, eligible=None: {"state": found[key]}), \
                mock.patch.object(frappe.db, "get_value", lambda *a, **k: types.SimpleNamespace(tax_id=base.OWN, branch="00000")):
            found.update({"BK-1": "missing", "BK-2": "missing"})
            self.assertEqual(operator.computer_state("CO-1", "b@x"), E.NOT_CONNECTED)
            found["BK-2"] = "unreachable"
            self.assertEqual(operator.computer_state("CO-1", "b@x"), E.NO_WRITER)
            found["BK-2"] = "offline"
            self.assertEqual(operator.computer_state("CO-1", "b@x"), E.OFFLINE)
            found["BK-1"] = "ok"
            self.assertEqual(operator.computer_state("CO-1", "b@x"), "")
        # 这几个码都有单据页同一句（词条表 `pending.REASONS`），代录经 reason_text 出话
        from pearnly_erp_portal.express import pending
        self.assertTrue(all(getattr(E, name) in pending.REASONS for name in operator.COMPUTER_REASONS.values()))


def mrerp_views(menus=("purchase",), defaults=("supplier_type",)):
    """MR.ERP 菜单 / 主档视图（`mrerp.choices.views` 的形状）：``menus`` / ``defaults`` 里的要人选，其余已选好。"""
    kinds = {kind: {"options": [{"idmenu": "68", "label": "ซื้อ"}, {"idmenu": "454", "label": "ซื้อ2"}],
                    "needed": kind in menus} for kind in ("purchase", "purchase_expense", "sales_credit", "sales_cash")}
    fields = {field: {"options": [{"code": f"{field[:3]}001", "name": "A"}, {"code": f"{field[:3]}002", "name": "B"}],
                      "needed": field in defaults}
              for field in ("supplier_type", "ap_account", "customer_type", "ar_account", "bank_account")}
    return {"known": True, "kinds": kinds}, {"known": True, "fields": fields}


class MrErp(Precheck):
    """ERP 公司选了 MR.ERP 账套（主会话 11-05：旧工具 erp_push_choices / erp_save_push_choices 删掉后，MR.ERP 的导入菜单与主档默认值
    也经共用卡片问）：总开关开着才出这两类题；答了记在公司上（`mrerp.choices.choose`），停在要选的单记下后排一次导入。"""

    def setUp(self):
        super().setUp()
        fake.STATE.db.table("ERP Company")["CO-1"].update(mrerp_enabled=1, express_enabled=0, mrerp_connection="MR1",
                                                          mrerp_account_set="12:3")
        docs = fake.STATE.db.table(self.push.PURCHASE)
        docs["PI-1"] = {"name": "PI-1", "company": "CO-1", "owner": "staff@x", "system_no": "PE-1", "supplier_name": "S",
                        "ledger_state": E.HELD, "ledger_reason": self.precheck.mrerp_contracts.CHOICE, "ledger_job": None}
        self.chosen, self.sent, self.viewed, self.remembered = [], [], [], []
        self.body, self.observed = base.doc(), None  # 写账单据；这本账套读回的主档（没读过不问单位）
        # 这张单写进哪本（`mrerp.push.picked` → 公司接入 `catalog.pick`，规则在那边测）：默认是公司上那一本
        self.picked = {"book": {"key": "12:3", "connection": "MR1"}, "reason": "", "options": [], "subject": ""}
        for patch in (
                mock.patch.object(self.precheck.mrerp_push, "picked", lambda doctype, name: self.picked),
                mock.patch.object(self.precheck.choices, "remember",
                                  lambda company, kind, subject, value, label="", book=None:
                                  self.remembered.append((company, kind, subject, value))),
                mock.patch.object(self.precheck.guard, "has", lambda capability, user=None: True),
                mock.patch.object(self.precheck.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}),
                mock.patch.object(self.precheck.companies, "allowed_companies", lambda user=None: ["CO-1"]),
                mock.patch.object(self.push, "operator_owned", lambda doctype, name: False),
                mock.patch.object(self.precheck.mrerp_choices, "views",
                                  lambda row, book=None: self.viewed.append((book or {}).get("key")) or mrerp_views()),
                mock.patch.object(self.precheck.mrerp_choices, "choose",
                                  lambda company, kind, subject, value, book=None:
                                  self.chosen.append((company, kind, subject, value, (book or {}).get("key")))
                                  or {"picked": value}),
                mock.patch.object(self.push, "document", lambda doctype, name: self.body),
                mock.patch.object(self.precheck.mrerp_choices, "observed", lambda row, book=None: self.observed),
                mock.patch.object(self.precheck.mrerp_push, "_ledger_codes", lambda company, body: {"SM-1"}),
                mock.patch.object(self.precheck.mrerp_push, "send",
                                  lambda doctype, name: self.sent.append(name) or {"status": "sent"})):
            patch.start()
            self.addCleanup(patch.stop)

    def switch(self, on):
        # 打在判定实际用的那个模块上（别的测试可能重载过 `pearnly_erp_portal.mrerp`）
        patch = mock.patch.object(self.precheck.mrerp_push.mrerp, "MRERP_LEDGER_ENABLED", on)
        patch.start()
        self.addCleanup(patch.stop)

    def test_menus_and_defaults_are_asked_answered_remembered_and_the_import_queued(self):
        self.switch(True)
        out = self.precheck.check("CO-1", ["P:PI-1"])
        found, = out["documents"]
        self.assertEqual(found["state"], card.CHECK)
        self.assertEqual([(item["kind"], item["subject"], [o["code"] for o in item["options"]]) for item in found["items"]],
                         [("mrerp_menu", "purchase", ["68", "454"]), ("mrerp_default", "supplier_type", ["sup001", "sup002"])])
        # 11-24：题目是单据弹窗同一套项目名（原来直接放了键 purchase，卡上就显示 purchase），选项「代码 · 名称」
        from pearnly_erp_portal.express import api
        self.assertEqual([item["label"] for item in found["items"]],
                         ["mrerp.menu.purchase", "mrerp.default.supplier_type"])
        self.assertEqual([o["name"] for o in found["items"][0]["options"]], ["68 · ซื้อ", "454 · ซื้อ2"])
        merged = card.merge(out["documents"])
        self.assertTrue(card.needs_card(merged))
        self.assertEqual([group["group"] for group in merged["groups"]], ["book"])
        # 选的值不在读到的候选里：整批不记
        with self.assertRaises(Exception):
            self.precheck.remember("CO-1", {"P:PI-1": [{"kind": "mrerp_menu", "subject": "purchase", "value": "999"}]})
        self.assertEqual(self.chosen, [])
        answers = [{"kind": "mrerp_menu", "subject": "purchase", "value": "454", "label": "ซื้อ2", "remember": True},
                   {"kind": "mrerp_default", "subject": "supplier_type", "value": "sup002", "label": "B", "remember": True}]
        self.assertEqual(self.precheck.remember("CO-1", {"P:PI-1": answers}), {"saved": 2})
        self.assertEqual(self.chosen, [("CO-1", "mrerp_menu", "purchase", "454", "12:3"),
                                       ("CO-1", "mrerp_default", "supplier_type", "sup002", "12:3")])
        # 停在要选导入菜单的单：记下后排一次导入（同单据上「选一次」）；别的原因停下的不动
        fake.STATE.db.table(self.push.PURCHASE)["PI-2"] = {
            "name": "PI-2", "company": "CO-1", "owner": "staff@x", "ledger_state": E.HELD,
            "ledger_reason": self.precheck.mrerp_contracts.NOT_CONFIGURED, "ledger_job": None}
        self.assertEqual(self.precheck.resume("CO-1", ["P:PI-1", "P:PI-2"]),
                         [{"doc_id": "P:PI-1", "status": "sent", "reason": ""}])
        self.assertEqual(self.sent, ["PI-1"])

    def test_an_item_mrerp_keeps_in_another_unit_is_asked_once_and_the_conversion_goes_with_the_import(self):
        """D-80：MR.ERP 已有的物料、票面单位换不过去的问一次，两个方向都能填；ERP 单位表换得过去的不问。单位取推送时读过的，没读过的按
        同步来的物料；答案按公司记，随载荷带走。"""
        from pearnly_core.mrerp import item_units

        self.switch(True)
        table = [{"code": "PCS", "name": "ชิ้น"}, {"code": "BOX", "name": "กล่อง"}]
        read = {"std": "BOX", "buy": "BOX", "buy_factor": "1", "sell": "BOX", "sell_factor": "1", "names": {"BOX": "กล่อง"}, "name": "Mug"}
        line = {"code": "", "qty": "24", "price": "10", "amount": "240", "loccod": "", "stock": True, "name": "Mug", "unit": "ชิ้น"}
        units = lambda: [item for item in self.precheck.check("CO-1", ["P:PI-1"])["documents"][0]["items"] if item["kind"] == "unit"]  # noqa: E731
        fake.STATE.db.table("ERP Product")["PRD-M"] = {"name": "PRD-M", "product_name": "Mug", "express_code": "A1", "express_company": "CO-1",
                                                       "ledger": "mrerp", "is_active": 1, "base_unit": "กล่อง", "unit": "กล่อง"}
        for observed in ({"unit": table, item_units.ITEM_UNITS: {"A1": read}}, {"unit": table}):
            with self.subTest(read=item_units.ITEM_UNITS in observed):
                self.observed, self.body["items"] = observed, [dict(line)]
                asked, = units()
                self.assertEqual((asked["label"], asked["value"], [o["name"] for o in asked["options"]], asked["context"]["why"]),
                                 ("Mug", "", ["กล่อง", "1 กล่อง = ? ชิ้น", "1 ชิ้น = ? กล่อง"], "choice.why.unit_existing"))
        for bad in ("per", "per:0", "per:x", "BOX:2", "XX"):
            with self.subTest(bad=bad), self.assertRaises(Exception):
                self.precheck.remember("CO-1", {"P:PI-1": [{"kind": "unit", "subject": asked["subject"], "value": bad}]})
        self.assertEqual(self.precheck.remember("CO-1", {"P:PI-1": [{"kind": "unit", "subject": asked["subject"], "value": "per:12"}]}), {"saved": 1})
        self.assertEqual(self.remembered[-1], ("CO-1", "unit", asked["subject"], "per:12"))
        with mock.patch.object(self.precheck.choices, "chosen_many", lambda company, kind, subjects, book: {asked["subject"]: "per:12"}):
            self.assertEqual(units(), [])
            row, book = self.precheck.mrerp_choices.company_row("CO-1"), self.picked["book"]
            self.assertEqual(self.precheck.mrerp_push.units_of(row, book, self.body, "purchase_invoice")["answers"], {asked["subject"]: "per:12"})
        self.body["items"] = [{**line, "unit_table": [["ชิ้น", "1"], ["กล่อง", "12"]]}]
        self.assertEqual(units(), [])

    def test_the_unit_of_a_new_item_is_asked_with_the_rest_and_items_mrerp_already_has_are_not(self):
        """12-23：随单新建到 MR.ERP 的物料，票面单位不在单位表里就问一次、不预选，记在公司的选择里；票面单位认得出的、MR.ERP 已有的
        （同名、以前自动建过、对着代码的）不问；费用采购不问。"""
        from pearnly_core.mrerp import new_units

        self.switch(True)
        payload = {"inpdupdata": [[1, "X-9", "Known"], [2, new_units.product_code("Renamed"), "Other name"]]}
        self.observed = {"unit": [{"code": "PCS", "name": "ชิ้น"}, {"code": "BOX", "name": "กล่อง"}], "items": new_units.item_marks(payload)}
        line = {"code": "", "qty": "1", "price": "10", "amount": "10", "loccod": "", "stock": True}
        self.body["items"] = [{**line, "name": name, "unit": unit, **more} for name, unit, more in (
            ("Mug", "โหล", {}), ("Cup", "กล่อง", {}), ("KNOWN", "", {}), ("Renamed", "", {}), ("Linked", "", {"code": "SM-1"}))]
        units = lambda: [item for item in self.precheck.check("CO-1", ["P:PI-1"])["documents"][0]["items"] if item["kind"] == "unit"]  # noqa: E731
        asked, = units()
        self.assertEqual((asked["label"], asked["value"], [o["code"] for o in asked["options"]], asked["context"]["ask"]),
                         ("Mug", "", ["PCS", "BOX"], "unit"))
        with self.assertRaises(Exception):
            self.precheck.remember("CO-1", {"P:PI-1": [{"kind": "unit", "subject": asked["subject"], "value": "XX"}]})
        self.assertEqual(self.precheck.remember("CO-1", {"P:PI-1": [{"kind": "unit", "subject": asked["subject"], "value": "BOX"}]}), {"saved": 1})
        self.assertEqual(self.remembered, [("CO-1", "unit", asked["subject"], "BOX")])
        with mock.patch.object(self.precheck.choices, "chosen_many", lambda company, kind, subjects, book: {asked["subject"]: "BOX"}):
            follow, = units()   # 选的是 กล่อง、票面写 โหล：1 โหล = 几 กล่อง 要人填，不照票面数写（用户 12-30）；MR.ERP 的导入建不了单位
            self.assertEqual([option["code"] for option in follow["options"]], ["BOX", "per", "factor"])
            row, book = self.precheck.mrerp_choices.company_row("CO-1"), self.picked["book"]
            self.assertEqual(self.precheck.mrerp_push.units_of(row, book, self.body, "purchase_invoice")["units"],
                             {new_units.product_code("Mug"): "BOX", new_units.product_code("Cup"): "BOX"})
        told = {asked["subject"]: "BOX", follow["subject"]: "factor:2"}
        with mock.patch.object(self.precheck.choices, "chosen_many", lambda company, kind, subjects, book: {key: told[key] for key in subjects if key in told}):
            self.assertEqual(units(), [])
            self.assertEqual(self.precheck.mrerp_push.units_of(row, book, self.body, "purchase_invoice")["answers"], {follow["subject"]: "factor:2"})
        self.assertEqual(self.precheck.mrerp_push.units_of(row, book, self.body, "expense"), {"units": {}, "answers": {}, "needed": []})
        from pearnly_erp_portal.express import api

        # 停在要人选、却没有要选的了（别处选过、主档刚读回）：能再推，不留成死路
        stuck = types.SimpleNamespace(ledger_state=E.HELD, ledger_reason=self.precheck.mrerp_contracts.CHOICE, ledger_needed="[]")
        self.assertTrue(api._mrerp_retryable(stuck))
        stuck.ledger_needed = json.dumps([asked])
        self.assertFalse(api._mrerp_retryable(stuck))
        self.observed = {key: value for key, value in self.observed.items() if key != "items"}   # 旧的读回没有物料清单：判不了，不问
        self.assertEqual(units(), [])

    def test_several_mrerp_records_of_the_supplier_are_asked_on_the_card_for_this_document_only(self):
        """D-104：同步来的 MR.ERP 供应商里同税号有两个档，开始前的卡片就问（同 Express 那一题，不预选），答案只记在这张单上；
        只有一个档的不问、码随载荷交给导入。"""
        self.switch(True)
        tax = self.body["party"]["tax_id"]
        suppliers = fake.STATE.db.table("ERP Supplier")
        for code in ("M-1", "M-2"):
            suppliers[code] = {"name": code, "express_company": "CO-1", "ledger": "mrerp", "is_active": 1, "express_code": code,
                               "supplier_name": "BANGCHAK", "tax_id": tax, "branch_no": "00000"}
        parties = lambda: [item for item in self.precheck.check("CO-1", ["P:PI-1"])["documents"][0]["items"] if item["kind"] == "party"]  # noqa: E731
        asked, = parties()
        self.assertEqual(([o["code"] for o in asked["options"]], asked["value"]), (["M-1", "M-2"], ""))
        with self.assertRaises(Exception):
            self.precheck.remember("CO-1", {"P:PI-1": [{"kind": "party", "subject": asked["subject"], "value": "M-9"}]})
        self.assertEqual(self.precheck.remember("CO-1", {"P:PI-1": [{"kind": "party", "subject": asked["subject"], "value": "M-2"}]}), {"saved": 1})
        self.assertEqual(self.remembered, [("CO-1", "party", asked["record_subject"], "M-2")])
        with mock.patch.object(self.precheck.choices, "chosen_many", lambda company, kind, subjects, book: {asked["record_subject"]: "M-2"}):
            self.assertEqual(parties(), [])
        # 网页表单提交时人在供应商栏选的档：MR.ERP 公司同样记成这张单的答案（原来只认接 Express 的公司）
        self.remembered.clear()
        self.body["party"] = {**self.body["party"], "code": "M-2", "picked": True}
        self.assertTrue(self.push.remember_picked_party(self.push.PURCHASE, "PI-1"))
        self.assertEqual(self.remembered, [("CO-1", "party", asked["record_subject"], "M-2")])
        del suppliers["M-2"]
        self.assertEqual(parties(), [])
        row = self.precheck.mrerp_choices.company_row("CO-1")
        self.assertEqual(self.precheck.mrerp_push.party_of(row, self.body)["frozen"]["code"], "M-1")

    def test_a_document_stopped_on_the_party_is_asked_the_question_it_stopped_on(self):
        """D-149：同步来的主档还认着旧税号的 M-1，导入现读后停下、单上存了题：LINE、待处理与 CC 重判也问存着的那一题、收得下答案，不回空题。
        存回的候选比它旧（别的单留下的 V8 / V9）也不拿来改题；答过的不再问，答的已不在选项里的照问。没停在这一题上的照旧按主档判。"""
        self.switch(True)
        tax = self.body["party"]["tax_id"]
        fake.STATE.db.table("ERP Supplier")["M-1"] = {"name": "M-1", "express_company": "CO-1", "ledger": "mrerp", "is_active": 1, "express_code": "M-1",
                                                      "supplier_name": "BANGCHAK", "tax_id": tax, "branch_no": "00000"}
        self.observed = {"parties": {"suppliers": [{"code": code, "name": "BANGCHAK", "tax_id": tax, "branch": "00000",
                                                    "at": datetime.datetime.now().isoformat()} for code in ("V8", "V9")]}}
        subject, own = f"purchase|tax|{tax}", "purchase|doc|PI-1"
        stored = {"kind": "party", "subject": subject, "record_subject": own, "label": "BANGCHAK", "options": [{"code": code, "name": code} for code in ("V1", "V2")]}
        document = fake.STATE.db.table(self.push.PURCHASE)["PI-1"]
        parties = lambda: [item for item in self.precheck.check("CO-1", ["P:PI-1"])["documents"][0].get("items") or [] if item["kind"] == "party"]  # noqa: E731
        for other in (None, "[]", '[{"kind": "mrerp_menu"}]'):
            document["ledger_needed"] = other
            self.assertEqual(parties(), [], other)
        document["ledger_needed"] = json.dumps([stored])
        asked, = parties()
        self.assertEqual((asked["subject"], [option["code"] for option in asked["options"]]), (subject, ["V1", "V2"]))
        with self.assertRaises(Exception):
            self.precheck.remember("CO-1", {"P:PI-1": [{"kind": "party", "subject": subject, "value": "V8"}]})
        self.assertEqual(self.precheck.remember("CO-1", {"P:PI-1": [{"kind": "party", "subject": subject, "value": "V2"}]}), {"saved": 1})
        self.assertEqual(self.remembered, [("CO-1", "party", own, "V2")])
        for told, left in (("V2", 0), ("GONE", 1)):
            with mock.patch.object(self.precheck.choices, "chosen_many", lambda company, kind, subjects, book: {own: told}):
                self.assertEqual(len(parties()), left, told)

    def test_the_party_block_takes_the_address_written_on_the_document_then_the_record(self):
        """D-112：交给写账规则的对方带地址、电话：单头写的地址优先，没有用对方档的；都没有不放。"""
        Row = fake._Row
        supplier = Row({"express_code": "", "supplier_name": "S", "tax_id": "0105561000046", "branch_no": "00000", "address": "档上地址", "phone": "081"})
        found = self.push.party_of(self.push.PURCHASE, supplier, "S", address="单头地址")
        self.assertEqual((found["address"], found["phone"]), ("单头地址", "081"))
        self.assertEqual(self.push.party_of(self.push.PURCHASE, supplier, "S")["address"], "档上地址")
        customer = Row({"express_code": "", "customer_name": "C", "tax_id": "", "branch_no": "", "address": "", "contact_phone": "", "contact_email": ""})
        self.assertFalse({"address", "phone", "email"} & set(self.push.party_of(self.push.SALES, customer, "C")))
        self.assertEqual(self.push.party_of(self.push.SALES, Row({**customer, "contact_email": "a@b.co"}), "C")["email"], "a@b.co")
        self.assertEqual(self.push.party_of(self.push.SALES, customer, "C", address="ที่อยู่")["address"], "ที่อยู่")

    def test_the_card_names_the_account_set_the_document_goes_into(self):
        """MR.ERP 单的判定带上按日期选出的那本（同 Express 单的 target）：写入计划不再说「没有指定账套」（11-16 testerp T11）。"""
        self.switch(True)
        self.picked = {"book": {"key": "12:3", "label": "DEMO-A", "connection": "MR1"}, "reason": "", "options": [],
                       "subject": ""}
        found, = self.precheck.check("CO-1", ["P:PI-1"])["documents"]
        self.assertEqual({key: found["target"][key] for key in ("account_set", "account_set_title", "connection")},
                         {"account_set": "12:3", "account_set_title": "DEMO-A", "connection": "MR1"})
        self.assertEqual([(t["account_set"], t["account_set_title"]) for t in card.merge([found])["targets"]],
                         [("12:3", "DEMO-A")])
        # 没有覆盖单据日期的那本：不编一本出来
        self.picked = {"book": None, "reason": E.NO_BOOK, "options": [], "subject": ""}
        found, = self.precheck.check("CO-1", ["P:PI-1"])["documents"]
        self.assertNotIn("target", found)

    def test_two_account_sets_for_the_date_ask_which_one_first_and_no_set_is_not_writable(self):
        """一家公司挂多本年度账套：同期两本没选过，卡片只问选哪本（同 Express 那项、记在同一个记忆）；没有覆盖单据日期的写不了。"""
        self.switch(True)
        self.picked = {"book": None, "reason": E.SEVERAL_BOOKS, "subject": "year:2026-01-01",
                       "options": [{"code": "12:3", "name": "TEST2026"}, {"code": "13:3", "name": "TEST2026 copy"}]}
        found, = self.precheck.check("CO-1", ["P:PI-1"])["documents"]
        self.assertEqual([(item["kind"], item["subject"], [o["code"] for o in item["options"]]) for item in found["items"]],
                         [("account_set", "year:2026-01-01", ["12:3", "13:3"])])
        self.assertEqual(self.precheck.remember("CO-1", {"P:PI-1": [{"kind": "account_set", "subject": "year:2026-01-01",
                                                                     "value": "13:3", "remember": True}]}), {"saved": 1})
        self.assertEqual((self.remembered, self.chosen), ([("CO-1", "account_set", "year:2026-01-01", "13:3")], []))
        self.picked = {"book": None, "reason": E.NO_BOOK, "options": [], "subject": ""}
        found, = self.precheck.check("CO-1", ["P:PI-1"])["documents"]
        self.assertEqual((found["state"], found["reason"]), (card.NOT_WRITABLE, self.precheck.NO_ACCOUNT_SET))

    def test_the_switch_off_asks_nothing_about_mrerp(self):
        self.switch(False)
        out = self.precheck.check("CO-1", ["P:PI-1"])
        self.assertEqual(out["documents"], [{"doc_id": "P:PI-1", "state": card.NOT_WRITABLE, "reason": E.DISCONNECTED, "reason_text": DETACHED}])
        self.assertEqual(self.viewed, [])  # 关着时不读 MR.ERP 的菜单
        self.assertEqual(self.precheck.resume("CO-1", ["P:PI-1"]), [])
        self.assertEqual(self.sent, [])

    def test_a_book_never_read_is_read_before_anything_is_asked(self):
        """D-301：这本账套还没从 MR.ERP 读到过导入菜单与主档：排一次读取、判「在读」，不当没有题；读到后照常问；刚读失败的不再等。"""
        from datetime import datetime, timedelta

        self.switch(True)
        now, queued = datetime(2027, 1, 2, 12), []
        view = {"menus": {"known": False, "kinds": {}}, "masters": {"known": False, "fields": {}}}
        with mock.patch.object(self.precheck.mrerp_choices, "views", lambda row, book=None: (view["menus"], view["masters"])), \
                mock.patch.object(self.precheck.mrerp_choices, "now_datetime", lambda: now), \
                mock.patch.object(self.precheck.mrerp_choices, "read_soon", lambda *book: queued.append(book)):
            found, = self.precheck.check("CO-1", ["P:PI-1"])["documents"]
            self.assertEqual((found["state"], found["reason"], found["wait"]), (card.WAITING, "collection.mrerp_reading", card.WAIT_READING))
            self.assertEqual(queued, [("MR1", "12:3")])
            view["masters"].update(error="ERR_LOGIN", error_at=(now - timedelta(minutes=1)).isoformat())
            self.assertEqual(self.precheck.check("CO-1", ["P:PI-1"])["documents"][0]["state"], card.CHECK)
            self.assertEqual(len(queued), 1)
            view["menus"], view["masters"] = mrerp_views()
            self.assertEqual(len(self.precheck.check("CO-1", ["P:PI-1"])["documents"][0]["items"]), 2)
            self.assertEqual(len(queued), 1)

    def test_imported_queued_unknown_and_unsupported_documents(self):
        self.switch(True)
        docs = fake.STATE.db.table(self.push.PURCHASE)
        docs["PI-1"].update(ledger_state=E.WRITTEN)
        self.assertEqual(self.precheck.mrerp_view("P:PI-1", self.push.PURCHASE, "PI-1")["reason"], self.precheck.WRITTEN)
        docs["PI-1"].update(ledger_state=E.QUEUED, ledger_reason="")
        self.assertEqual(self.precheck.mrerp_view("P:PI-1", self.push.PURCHASE, "PI-1")["reason"],
                         self.precheck.ALREADY_QUEUED)
        docs["PI-1"].update(ledger_state=E.HELD, ledger_reason=self.precheck.mrerp_contracts.UNKNOWN)
        self.assertEqual(self.precheck.mrerp_view("P:PI-1", self.push.PURCHASE, "PI-1")["state"], card.UNKNOWN)
        # MR.ERP 不导的单据（收银日汇总、出入库、盘点）写不了，不问菜单
        self.assertIsNone(self.precheck.mrerp_needed("CO-1", self.push.POS_DAY))


class NewStockGroup(unittest.TestCase):
    """新建库存品挂哪个存货科目组（`prepare.new_stock_group`，11-19 真机 69EXP\\TEST：账套已有库存品、挂得最多的 ST01 不是存货科目，
    写账时电脑才停下 STOCK_ACC_GROUP_UNFIT）。服务端只有合格的组（带挂了几件）与库存品总数。"""

    NEW = {"items": [{"item_mode": "stock_item", "code": "", "name": "Box"}]}

    @staticmethod
    def config(groups, total=None, chosen=""):
        out = {"reported_stock_acc_groups": [{"acccod": code, "fit": True, "used_by": used} for code, used in groups]}
        if total is not None:
            out["catalog_fingerprint"] = {"stock_master_count": total}
        return {**out, **({"stock_acccod": chosen} if chosen else {})}

    def test_nothing_to_decide_without_a_new_stock_item_or_with_a_chosen_group(self):
        known = {"items": [{"item_mode": "stock_item", "code": "P-1"}, {"item_mode": "non_stock_item", "code": ""}]}
        self.assertEqual(prepare.new_stock_group(known, self.config([])), ("", ""))
        self.assertEqual(prepare.new_stock_group(self.NEW, self.config([("ST10", 1)], chosen="ST10")), ("", ""))
        self.assertEqual(prepare.new_stock_group({**self.NEW, "stock_acccod": "ST10"}, self.config([("ST10", 1)])), ("", ""))
        unknown = {"stock_acccod": "ST10"}  # 这份账套还没读到候选：记住的照用
        self.assertEqual(prepare.new_stock_group(self.NEW, unknown), ("", ""))

    def test_a_remembered_group_that_is_no_longer_fit_counts_as_never_chosen(self):
        """11-22 69EXP\\TEST：记住的 P002 判据收紧后不在合格名单里 → 当没记住，照「没定组」重新定 / 问，不静默用也不静默换。"""
        self.assertEqual(prepare.new_stock_group(self.NEW, self.config([("DM", 17)], chosen="P002")), ("DM", ""))
        self.assertEqual(prepare.new_stock_group(self.NEW, self.config([("DM", 17), ("ST10", 1)], chosen="P002")),
                         ("", E.CHOICE + ":" + choices.STOCK_GROUP))
        self.assertEqual(prepare.new_stock_group({**self.NEW, "stock_acccod": "P002"}, self.config([])),
                         ("", prepare.stock_acc_group.REASON_ACC_GROUP_MISSING))

    def test_a_fit_group_that_provably_holds_the_most_items_is_left_to_the_computer(self):
        self.assertEqual(prepare.new_stock_group(self.NEW, self.config([("ST10", 146)], total=162)), ("", ""))

    def test_an_unfit_most_used_group_is_never_cloned(self):
        # 69SINCER：37 件里 ST01（办公设备）挂 19 件、合格的 DM 17 件 → 证明不了众数合格：唯一合格组直接带上
        self.assertEqual(prepare.new_stock_group(self.NEW, self.config([("DM", 17)], total=37)), ("DM", ""))
        self.assertEqual(prepare.new_stock_group(self.NEW, self.config([("DM", 17), ("ST10", 1)], total=37)),
                         ("", E.CHOICE + ":" + choices.STOCK_GROUP))  # 几个合格的：问一次
        self.assertEqual(prepare.new_stock_group(self.NEW, self.config([], total=37)),
                         ("", prepare.stock_acc_group.REASON_ACC_GROUP_MISSING))  # 一个合格的都没有：要在 Express 里配
        self.assertEqual(prepare.new_stock_group(self.NEW, self.config([("DM", 17)])), ("DM", ""))  # 没报总数：同样不赌众数


    def test_a_new_stock_item_on_a_sale_is_decided_the_same_way(self):
        """12-01：销售「全部新建并出库」的行（``stock_sale``）同样新建库存品，与进货同一判据（以前只认 ``stock_item``，永远不问）。"""
        sale = {"items": [{"item_mode": "stock_sale", "code": "", "name": "Box"}]}
        self.assertEqual(prepare.new_stock_group(sale, self.config([("DM", 17)], total=37)), ("DM", ""))
        self.assertEqual(prepare.new_stock_group(sale, self.config([("DM", 17), ("ST10", 1)], total=37)),
                         ("", E.CHOICE + ":" + choices.STOCK_GROUP))
        self.assertEqual(prepare.new_stock_group(sale, self.config([("DM", 17), ("ST10", 1)], total=37, chosen="ST10")),
                         ("", ""))  # 选过一次：下一张不再问（记住的组由准备带进载荷）
        self.assertEqual(prepare.new_stock_group(sale, self.config([("ST10", 146)], total=162)), ("", ""))

class Declared(unittest.TestCase):
    def test_the_product_declares_the_precheck_hook(self):
        source = (base.ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/hooks.py").read_text(encoding="utf-8")
        for key in ("allowed", "check", "remember", "search", "resume"):
            self.assertIn(f'"{key}": "pearnly_erp_portal.express.precheck.{key}"', source)


if __name__ == "__main__":
    unittest.main()
