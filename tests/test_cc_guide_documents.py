"""引导的 documents 出题源（``pearnly_core.assistant.guide.documents``，约定「引导式-documents源-约定-11-16」）：按单据办的业务
用共用引擎 ``guide.run`` 真实现走一遍，产品函数、写账判定、写入计划用替身。

断言的是应有状态（两产品、直写 / 代录同一套）：
- 点「采购」开一次：第一张卡只有交文件一题（标题是开场那一句）；交了文件经 ``files.commit(via="guide")`` 交给产品识别；
- 识别中：卡上只有等待（页面过一会儿再取），不出题；识别出票后出题卡（第 1 期那张卡：三档、已定 N 项、带 ``input``）；
- 同一对方几张票的付款并成一题（题上带张数），点一次覆盖这几张；答案按引导口径记（``record(guided=True)``）；
- 记录自己的题定了以后冒出来的账本那边的题（第二轮新题）接着问；问过、没点的那几张这次留下，不再追问；
- 复核：每张一行票面（产品给），改一格版本 +1、产品写回；算出来的格不让改；
- 确定 = 页面上这一下（``guide:<运行>:<版本>``）：写入计划放行（只写可写的），直写调产品 ``confirm``、代录交 ``hand_in``；
  复核后票在别处改过（指纹对不上）不办、回到复核；同一确定再来一次不办第二次；
- 选了采购交了销售票：一道「做不做」题，答不写入的那几张留下；
- 声明没点名 documents 源要的产品函数的，页面上开不了。

替身 frappe 与内存里的记录，不连库。

    python3 tests/test_cc_guide_documents.py
"""
import datetime
import inspect
import json
import sys
import types
import pathlib
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

HOOKS, ATTRS, LOGGED = {}, {}, []
frappe = types.ModuleType("frappe")
frappe._ = lambda text: text
frappe.get_hooks = lambda name: HOOKS.get(name, [])
frappe.get_attr = lambda path: ATTRS[path]
frappe.log_error = lambda title="", message="": LOGGED.append(title)
frappe.clear_messages = lambda: None
frappe.session = types.SimpleNamespace(user="u@example.com")
frappe.local = types.SimpleNamespace(pearnly_assistant=None)
frappe.DoesNotExistError = LookupError
frappe.PermissionError = PermissionError
frappe.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})
frappe.whitelist = lambda **kw: (lambda fn: fn)
frappe.parse_json = json.loads


def _throw(message, exc=ValueError):
    raise exc(message)


frappe.throw = _throw
frappe.db = types.SimpleNamespace(commit=lambda: None, rollback=lambda: None, after_commit=types.SimpleNamespace(add=lambda job: job()))
frappe.utils = types.SimpleNamespace(get_datetime=lambda value: value, now_datetime=lambda: datetime.datetime(2026, 11, 16, 10, 5))  # 放太久失效（run._idle）：同测试里的时钟
frappe.publish_realtime = lambda *a, **kw: None
sys.modules["frappe"] = frappe


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


_module("pearnly_core.assistant.contracts", REALTIME_EVENT="pearnly_assistant_event")
COMMITTED, HANDED, PLANS, STARTED, QUEUED = [], [], [], [], []
ROOM = {"left": 50}      # 识别队列还剩几个名额
_module("pearnly_core.execution.work", room=lambda: ROOM["left"], limited=lambda: ROOM.get("limited", True))
frappe.enqueue = lambda job, **kw: QUEUED.append((job, kw))
sys.modules.setdefault("frappe.utils.background_jobs", types.SimpleNamespace(get_job=lambda job_id: None))
UPLOADS = []   # 代录任务上传行：("refuse" / "forget", 任务, 文件)
_module("pearnly_core.assistant.files", commit=lambda row, ids, via, guided=(): COMMITTED.append((row, list(ids), via)),
        start_handed=lambda row, ids: STARTED.append(list(ids)))
_module("pearnly_core.assistant.sessions", owned=lambda session_id: {"session_id": session_id})
LEDGER = {"view": {"current": "B1", "options": []}}
_module("pearnly_core.assistant.ledger", SET="set", view=lambda session: LEDGER["view"],
        choose=lambda session, ledger_id, by="page": {"status": "set"}, operator_refusal_of=lambda session_id="", task="": "")
_plan = _module("pearnly_core.assistant.write_plan", STARTED="started", _iso=lambda moment: moment.isoformat() + "Z")
_module("pearnly_core.express_operator", __path__=[str(ROOT / "apps/pearnly_core/pearnly_core/express_operator")])
UNAVAILABLE = {}   # {公司: 原因码}：代录此刻承接不了的账本（`express_operator.products.unavailable`）
_module("pearnly_core.express_operator.products", unavailable=lambda company, user: UNAVAILABLE.get(company, ""))
sys.modules["pearnly_core.express_operator"].products = sys.modules["pearnly_core.express_operator.products"]
SEEN = {}   # {单据: 任务单据行此刻的结论}（`express_operator.feed.outcomes`，它自己的用例在 test_express_operator_feed）
_module("pearnly_core.express_operator.feed", outcomes=lambda session_id, ids: {d: dict(SEEN[d]) for d in ids if d in SEEN})
sys.modules["pearnly_core.express_operator"].feed = sys.modules["pearnly_core.express_operator.feed"]
_module("pearnly_core.express_operator.api",
        hand_in=lambda company, task, doc_ids, again=None, book=None, since=None: HANDED.append((company, task, list(doc_ids))) or {"handed": len(doc_ids)})

import pearnly_core.assistant as _assistant  # noqa: E402
for _name in ("files", "sessions", "ledger", "write_plan", "contracts"):
    setattr(_assistant, _name, sys.modules[f"pearnly_core.assistant.{_name}"])
from pearnly_core.assistant.guide import declaration, documents, run  # noqa: E402
from pearnly_core.write_precheck import api as precheck_api  # noqa: E402
from pearnly_core.write_precheck import contracts as c  # noqa: E402

PURCHASE = {"id": "purchase", "label_key": "guide.business.purchase", "icon": "shopping-cart", "order": 20,
            "modes": ["chat", "operator"], "ledgers": ["express_local"], "opening_key": "guide.open.purchase",
            "source": "documents", "writes": True, "steps": [{"key": "documents", "input": "file", "rule": "always"}],
            "expires": ["ledger", "company"], "intake": "app.intake", "uploads": "app.uploads", "review": "app.review",
            "edit": "app.edit", "confirm": "app.confirm", "result": "app.result"}
PAY = {"kind": "payment", "subject": "erp-intake-pay:purchase|0105", "label": "ISUZU",
       "options": [{"code": "cash"}, {"code": "credit"}], "value": "cash", "source": c.RULE}
ACCOUNT = {"kind": "account", "subject": "purchase|paper", "label": "Paper", "options": [{"code": "51-01"}, {"code": "52-01"}]}


class Doc(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value

    def db_set(self, field, value, update_modified=True):
        self[field] = value


class Base(unittest.TestCase):
    def setUp(self):
        self.docs, self.clock = {}, [0]
        self.now = {"session_id": "S1", "mode": "chat", "company": "CO1", "ledger": "B1", "period": "2026-11", "stopped_at": None}
        self.reading, self.doc_ids, self.second_round = True, ["I:1", "I:2"], False
        self.waiting = {}   # 单 → 原因句：这几张在等电脑读账套（科目表还没读到）
        self.items = {"I:1": [dict(PAY)], "I:2": [dict(PAY)]}     # 每张票此刻要问的（判定替身）
        self.directions = {"I:1": "purchase", "I:2": "purchase"}
        self.recorded, self.confirmed, self.edits, self.asked_results = [], [], [], []
        self.faces = {doc_id: {"doc_no": f"IV{doc_id[-1]}", "total": "107.00"} for doc_id in self.doc_ids}
        self.row_version = {doc_id: 1 for doc_id in self.doc_ids}
        COMMITTED.clear(), HANDED.clear(), PLANS.clear(), LOGGED.clear(), STARTED.clear(), QUEUED.clear()
        ROOM["left"] = 50
        HOOKS["pearnly_guides"] = ["app.GUIDES"]
        ATTRS.clear()
        ATTRS.update({
            "app.GUIDES": [PURCHASE],
            "app.intake": lambda ctx, files: {"batches": [f"B-{f}" for f in files]},
            "app.uploads": lambda ctx, batches: {"files": [{"batch": b, "state": "reading" if self.reading else "done"}
                                                           for b in batches],
                                                 "doc_ids": [] if self.reading else list(self.doc_ids), "wait": self.reading},
            "app.review": lambda ctx, doc_ids: {"rows": [{"doc_id": d, "version": self.row_version[d], "face": self.faces[d],
                                                          "marks": [], "cells": {}, "blocking": []} for d in doc_ids]},
            "app.edit": self.edit,
            "app.confirm": lambda ctx, doc_ids, consent: self.confirmed.append((list(doc_ids), consent)) or {
                "status": "done", "docs": [{"doc_id": d, "status": "queued"} for d in doc_ids]},
            "app.result": self.result,
        })
        run._read_own = lambda name: self.docs[name]
        run._insert, run._locked, run._save, run._open_runs, run._conversation = (
            self.insert, lambda name: self.docs.get(name), self.save,
            lambda sid: [d.name for d in self.docs.values() if d.session_id == sid and d.status in run.OPEN],
            lambda session_id: dict(self.now))
        self.saved_api = (precheck_api.card, precheck_api.record, precheck_api.search)
        precheck_api.card = self.card
        precheck_api.record = self.record
        _plan._judge = lambda company, ids: ({}, {d: f"v{self.row_version.get(d)}" for d in ids})
        _plan.from_page = self.from_page

    def tearDown(self):
        precheck_api.card, precheck_api.record, precheck_api.search = self.saved_api

    # ── 替身 ──
    def card(self, company, doc_ids, hint="", assume=None):
        if self.second_round and any(i["kind"] == "payment" and i.get("source") == c.REMEMBERED for i in self.items["I:1"]) \
                and not any(i["kind"] == "account" for i in self.items["I:1"]):
            self.items["I:1"].append(dict(ACCOUNT))  # 付款定了以后账本那边才判得出科目（ERP 收单记录的第二轮）
        self.assumed = getattr(self, "assumed", [])
        self.assumed.append(assume)
        paid = {doc_id for doc_id, rows in (assume or {}).items() if any(r["kind"] == "payment" for r in rows)}
        stopped = getattr(self, "not_writable", {})   # 单 → 写不了的原因码（没有账套 / 未选账套…）
        docs = [{"doc_id": d, "state": c.NOT_WRITABLE, "reason": stopped[d], "ref": f"IV{d[-1]}",
                 **({"fix": c.FIX_DOC_TYPE} if d in getattr(self, "retype", ()) else {}),
                 **({"fix": c.FIX_FACE, "cells": self.lacks[d]} if d in getattr(self, "lacks", ()) else {})} if d in stopped
                else {"doc_id": d, "direction": self.directions[d], "items": [dict(i) for i in self.items[d]] + (
                    [dict(ACCOUNT)] if self.second_round and d in paid and not any(i["kind"] == "account" for i in self.items[d])
                    else [])}
                if d not in self.waiting else {"doc_id": d, "state": c.WAITING, **self._waited(self.waiting[d])}
                for d in doc_ids if d in self.items]  # 产品只回本人能写、这家公司的单；等电脑读账套的回 waiting 与原因
        return {**c.merge(docs), "company": company, "company_title": "Co",
                "directions": {d: self.directions[d] for d in doc_ids if d in self.items
                               and not (d in stopped and d in getattr(self, "retype", ()))},  # 产品判成借 / 贷项的不给方向
                "effects": getattr(self, "effects", {})}

    @staticmethod
    def _waited(value):
        """等待替身：原因句，或（原因句, 等待状态码）。"""
        reason, wait = value if isinstance(value, tuple) else (value, "")
        return {"reason": reason, **({"wait": wait} if wait else {})}

    def record(self, company, doc_ids, answers, resume=False, guided=False, assume=None):
        self.recorded.append({"answers": answers, "guided": guided})
        answered = {a["key"] for a in answers}
        held = []
        for doc_id in doc_ids:
            open_items = [i for i in self.items[doc_id] if c.item_key(i["kind"], i["subject"]) not in answered
                          and i.get("source") != c.REMEMBERED]
            if open_items or doc_id in getattr(self, "not_writable", {}):
                held.append(doc_id)
            # 点过的记住了：下次判定算已定
            self.items[doc_id] = [{**i, "source": c.REMEMBERED, "value": next(
                a["value"] for a in answers if a["key"] == c.item_key(i["kind"], i["subject"]))}
                if c.item_key(i["kind"], i["subject"]) in answered else i for i in self.items[doc_id]]
        return {"writable": [d for d in doc_ids if d not in held], "held": held}

    def result(self, ctx, doc_ids):
        self.asked_results.append(list(doc_ids))
        return {"rows": [{"doc_id": d, "status": "queued"} for d in doc_ids], "wait": True}

    def from_page(self, session_id, company, doc_ids, consent):
        PLANS.append((session_id, company, list(doc_ids), consent))
        return {"status": "started", "plan": "PLAN1", "mode": "operator" if self.now["mode"] == "operator" else "direct",
                "operator_task": "TK1" if self.now["mode"] == "operator" else "", "documents": list(doc_ids), "skipped": []}

    def edit(self, ctx, doc_id, field, value):
        if field == "total":
            return {"refused": "computed"}
        self.edits.append((doc_id, field, value))
        self.faces[doc_id] = {**self.faces[doc_id], field: value}
        self.row_version[doc_id] += 1
        return {"doc_id": doc_id, "face": self.faces[doc_id]}

    def tick(self):
        self.clock[0] += 1
        return datetime.datetime(2026, 11, 16, 10, 0, self.clock[0])

    def insert(self, values):
        doc = Doc(values, name=f"RUN{len(self.docs) + 1}", modified=self.tick())
        self.docs[doc.name] = doc
        return doc

    def save(self, doc):
        doc.modified = self.tick()

    # ── 走到哪 ──
    def to_card(self):
        name = run.start("S1", "purchase")["run"]
        run.answer(name, {"documents": ["F1"]})
        self.reading = False
        return name, run.view(self.docs[name])

    def answer_card(self, name, answers):
        found = run.view(self.docs[name])
        return run.answer(name, {"answers": answers}, found["version"])

    def to_review(self):
        name, found = self.to_card()
        pay = found["card"]["questions"][0]
        return name, self.answer_card(name, [{"key": pay["key"], "value": "credit"}])


class BookChangedOnTheWay(Base):
    """第六轮独立审查（D-201）：开卡时账套还没定的引导，之后换了账套判不出失效，A 本的选择会按 B 本收下。"""

    def opened(self):
        self.now["ledger"] = ""
        name = run.start("S1", "purchase")["run"]
        run.answer(name, {"documents": ["F1"]})
        self.reading = False
        return name

    def test_a_card_seen_for_one_book_is_not_taken_for_another(self):
        name = self.opened()
        self.now["ledger"] = "A"  # 右栏选了 A：卡按 A 画，记录里还没有
        self.docs[name].ledger = "A"
        found = run.view(self.docs[name])   # `view_of` 只在回包里补、不存
        self.assertEqual(found["ledger"], "A")
        self.docs[name].ledger = ""
        self.now["ledger"] = "B"
        answers = {"answers": [{"key": found["card"]["questions"][0]["key"], "value": "credit"}]}
        out = run.answer(name, answers, found["version"], found["ledger"])
        self.assertEqual((out["outcome"], out["ledger"], out["version"]), ("changed", "B", found["version"] + 1))
        self.assertNotEqual(run.answer(name, answers, out["version"], out["ledger"]).get("outcome"), "changed")  # 按 B 重答：收

    def test_the_book_in_force_when_an_answer_is_taken_is_noted_so_a_later_change_ends_the_run(self):
        name = self.opened()
        self.docs[name].ledger = ""
        self.now["ledger"] = "A"
        found = run.view(self.docs[name])
        run.answer(name, {"answers": [{"key": found["card"]["questions"][0]["key"], "value": "credit"}]}, found["version"])
        self.assertEqual(self.docs[name].ledger, "A")
        self.now["ledger"] = "B"
        self.assertEqual(run._stale(run._guide(self.docs[name]), self.docs[name], self.now), "ledger")


class Walk(Base):
    def test_failed_reading_comes_to_cc_with_the_reason_the_card_shows(self):
        """12-03 拼车：空白页 PDF 识别失败，卡上有原因、模型看不到，用户问「这个文件怎么了」时只能叫人看卡片或凭文件名猜。
        开着的单据引导里识别失败的文件按原因交给模型（与卡片同一份：产品 uploads），原因码按共用原因表翻，句子照用；
        还在读、读完的不算；没交文件的不查。"""
        frappe.get_doc = lambda doctype, name: self.docs[name]
        name = run.start("S1", "purchase")["run"]
        self.assertEqual(documents.reading_failures("S1"), [])   # 还没交文件
        run.answer(name, {"documents": ["F1", "F2", "F3"]})
        states = {"B-F1": ("failed", "This is not a purchase or sales document"), "B-F2": ("failed", "not_available"),
                  "B-F3": ("reading", "")}
        ATTRS["app.uploads"] = lambda ctx, batches: {"files": [
            {"batch": b, "state": states[b][0], **({"reason": states[b][1]} if states[b][1] else {})} for b in batches],
            "doc_ids": [], "wait": True}
        found = documents.reading_failures("S1")
        self.assertEqual([(g["reason"], g["text"], g["count"], g["of"]) for g in found], [
            ("This is not a purchase or sales document", "This is not a purchase or sales document", 1, 3),
            ("not_available", documents.reason_text("not_available"), 1, 3)])
        self.assertEqual({g["business"] for g in found}, {"purchase"})
        # 产品给了原因句（reason_text，卡上照它显示）：交给模型的也是这一句，不是码翻出的那句（12-03 窗口 5 复测）
        ATTRS["app.uploads"] = lambda ctx, batches: {"files": [
            {"batch": b, "state": "failed", "reason": "failed", "reason_text": "该文件不是采购或销售单据"} for b in batches],
            "doc_ids": [], "wait": False}
        [group] = documents.reading_failures("S1")
        self.assertEqual((group["reason"], group["text"], group["count"]), ("failed", "该文件不是采购或销售单据", 3))
        ATTRS["app.uploads"] = lambda ctx, batches: {"files": [
            {"batch": b, "state": states[b][0], **({"reason": states[b][1]} if states[b][1] else {})} for b in batches],
            "doc_ids": [], "wait": True}
        states.update({"B-F1": ("done", ""), "B-F2": ("done", ""), "B-F3": ("done", "")})
        self.assertEqual(documents.reading_failures("S1"), [])
        self.assertEqual(documents.reading_failures("S2"), [])   # 别的对话

    def test_the_first_card_only_asks_for_the_files_and_they_go_to_the_product_through_the_one_entry(self):
        found = run.start("S1", "purchase")
        self.assertEqual((found["source"], found["stage"]), ("documents", documents.FILES))
        [question] = found["card"]["questions"]
        self.assertEqual((question["key"], question["input"], question["title_key"]), ("documents", "file", "guide.open.purchase"))
        found = run.answer(found["run"], {"documents": ["F1", "F2"]}, found["version"])
        self.assertEqual(COMMITTED, [({"session_id": "S1"}, ["F1", "F2"], "guide")])
        self.assertEqual(found["stage"], documents.READING)
        self.assertEqual((found["card"]["questions"], found["card"]["wait"]), ([], True))  # 识别中不出题，页面过一会儿再取
        self.assertEqual(json.loads(self.docs[found["run"]].documents)["batches"], ["B-F1", "B-F2"])
        again = run.answer(found["run"], {"documents": ["F3"]}, found["version"])  # 交过了不再交
        self.assertEqual(again["outcome"], run.REFUSED)

    def test_a_conversation_without_a_company_does_not_send_files_to_be_read(self):
        # 12-03 #2：从单据页返回后新对话丢了公司；原来产品按站点当前公司兜底，照常识别扣费、可能收进别的公司
        self.now["company"] = ""
        read = []
        ATTRS["app.intake"] = lambda ctx, files: read.append(list(files)) or {"batches": ["B-x"]}
        found = run.start("S1", "purchase")
        self.assertEqual(found["refused"]["documents"]["code"], "company_needed")   # 卡上先说（输入框交的在后台被拒也看得到）
        found = run.answer(found["run"], {"documents": ["F1"]}, found["version"])
        self.assertEqual(found["outcome"], run.REFUSED)
        self.assertEqual(found["refused"]["documents"]["code"], "company_needed")
        self.assertEqual((read, COMMITTED), ([], []))   # 没交识别、文件也没记成已交
        self.assertEqual(found["stage"], documents.FILES)
        self.now["company"] = "CO1"                      # 对话后来挂上公司：取卡就不再说「未选公司」，交文件照常收
        saved = (frappe.db.get_value, getattr(frappe, "get_doc", None))
        frappe.db.get_value = lambda doctype, filters, field=None, **kw: filters["name"]
        frappe.get_doc = lambda doctype, name: self.docs[name]
        try:
            self.assertNotIn("refused", run.view_of(found["run"]))
        finally:
            frappe.db.get_value, frappe.get_doc = saved
        found = run.answer(found["run"], {"documents": ["F1"]}, found["version"])
        self.assertEqual((found["stage"], read), (documents.READING, [["F1"]]))

    def test_when_no_file_is_taken_the_card_says_the_products_reason(self):
        # 12-03 窗口 5：坏 PDF 一份都没收下，卡上原来只有通用的「出了点问题」
        ATTRS["app.intake"] = lambda ctx, files: {"batches": [], "refused": {f: "This file cannot be read" for f in files}}
        found = run.start("S1", "purchase")
        found = run.answer(found["run"], {"documents": ["F1"]}, found["version"])
        self.assertEqual(found["outcome"], run.REFUSED)
        self.assertEqual(found["refused"]["documents"], {"code": "not accepted", "text": "This file cannot be read"})

    def test_a_failed_reading_line_says_why(self):
        # 12-03 #2：识别行失败只给码，卡上只剩「失败」
        ATTRS["app.uploads"] = lambda ctx, batches: {"files": [{"batch": b, "state": "failed", "reason": "not_available"}
                                                               for b in batches], "doc_ids": [], "wait": False}
        saved = frappe._
        frappe._ = lambda text: {"guide.reason.not_available": "不可用"}.get(text, text)
        try:
            found = run.start("S1", "purchase")
            found = run.answer(found["run"], {"documents": ["F1"]}, found["version"])
        finally:
            frappe._ = saved
        [line] = found["uploads"]["files"]
        self.assertEqual((line["reason"], line["reason_text"]), ("not_available", "不可用"))

    def test_when_nothing_was_read_the_card_goes_back_to_taking_files_with_each_reason(self):
        # 12-14 实验栈：识别失败后卡片停在「识别中」，没有出口。交的都识别完了、一张能往下走的票都没有：回到交文件，原因照旧列，
        # 可以换一份再交（换的那份替掉上次那几份）；还在读的照旧不收
        ATTRS["app.uploads"] = lambda ctx, batches: {
            "files": [{"batch": b, "state": "failed" if b == "B-F1" else "reading"} for b in batches],
            "doc_ids": [], "wait": any(b != "B-F1" for b in batches)}
        found = run.start("S1", "purchase")
        found = run.answer(found["run"], {"documents": ["F1"]}, found["version"])
        self.assertEqual(found["stage"], documents.FILES)
        self.assertEqual([line["state"] for line in found["uploads"]["files"]], ["failed"])
        self.assertEqual(found["card"]["questions"][0]["input"], "file")
        found = run.answer(found["run"], {"documents": ["F2"]}, found["version"])
        self.assertEqual(found["stage"], documents.READING)
        self.assertEqual(json.loads(self.docs[found["run"]].documents)["batches"], ["B-F2"])
        self.assertEqual(run.answer(found["run"], {"documents": ["F3"]}, found["version"])["outcome"], run.REFUSED)

    def test_a_long_list_question_shows_the_recommended_item_first_without_choosing_it(self):
        # 12-03 测试机：带搜索的大列表题（物料、科目）options 空，卡上只画「其他」，推荐的「新建」/ 推荐科目看不见
        self.items["I:1"] = [{"kind": "account", "subject": "purchase|fuel", "label": "Fuel", "options": [], "search": "accounts",
                              "value": "5370-01", "value_label": "ค่าน้ำมัน", "source": c.RULE}]
        self.items["I:2"] = []
        _name, found = self.to_card()
        [question] = found["card"]["questions"]
        self.assertEqual(question["search"], "accounts")
        self.assertEqual([(o["code"], o.get("name"), o.get("recommended")) for o in question["options"]],
                         [("5370-01", "ค่าน้ำมัน", True)])
        self.assertEqual(question["preselected"], "5370-01")   # 推荐项排第一、标推荐，引导卡不默认勾选（12-03 测试机实测付款题同样），要用户点

    def _guessed_card(self):
        ATTRS["app.GUIDES"] = [PURCHASE, {**PURCHASE, "id": "sales", "label_key": "guide.business.sales", "order": 30,
                                          "opening_key": "guide.open.sales"}]
        seen = []
        ATTRS["app.intake"] = lambda ctx, files: seen.append(ctx.get("guessed")) or {"batches": [f"B-{f}" for f in files]}
        name = run.start("S1", "purchase", guessed=True)["run"]
        run.answer(name, {"documents": ["F1"]})
        self.assertEqual(seen, [True])   # 交识别不定方向（产品按票面读）
        self.reading = False
        return name

    def test_tickets_sent_without_a_business_that_are_all_sales_turn_the_card_into_sales(self):
        # 12-03 用户：直接传票也开引导卡、按票面判采购 / 销售
        self.directions = {"I:1": "sales", "I:2": "sales"}
        name = self._guessed_card()
        found = run.view(self.docs[name])
        self.assertTrue(found["reroute"])                        # 页面见到随即调一次改投（GET 不写库）
        self.assertFalse(any(q["key"].startswith(documents.MISMATCH_PREFIX) for q in found["card"]["questions"]))
        dropped = []
        sessions = sys.modules["pearnly_core.assistant.sessions"]
        with mock.patch.object(sessions, "drop_waiting_cards",
                               lambda session_id, only_tool="": dropped.append((session_id, only_tool)) or True, create=True):
            found = run.reroute(name)
            self.assertEqual((found["business"], found.get("reroute")), ("sales", None))
            # 12-04 B2：改投了，这段对话里模型先前挂着的提问卡（「采购还是销售」）以卡为准作废
            self.assertEqual(dropped, [("S1", "ask_user")])                    # 只收提问卡
            self.assertEqual(run.reroute(name)["version"], found["version"])   # 改投过不再动
            self.assertEqual(dropped, [("S1", "ask_user")])                    # 没改投就不动提问卡

    def test_a_mixed_batch_keeps_purchases_on_this_card_and_opens_the_sales_card_after_it(self):
        self.directions = {"I:1": "purchase", "I:2": "sales"}
        name = self._guessed_card()
        found = run.reroute(name)
        self.assertEqual((found["business"], self.doc_ids), ("purchase", ["I:1", "I:2"]))
        self.assertEqual(json.loads(self.docs[name].documents)["only"], ["I:1"])
        self.assertEqual(found["card"]["questions"][0]["docs"], ["I:1"])   # 这张卡只问采购那张
        run.cancel(name)                                                   # 办完 / 取消后接着开销售那张
        [after] = [d for d in self.docs.values() if d.name != name]
        self.assertEqual((after.business, json.loads(after.documents)["doc_ids"]), ("sales", ["I:2"]))

    def test_no_reroute_while_a_ticket_waits_for_the_chart_and_answering_reroutes_first(self):
        # 审查 12-03：等读账套的票判定还没给方向，那时判会把销售票永远留在采购卡；页面那次没请成时作答前服务端补改投
        self.directions = {"I:1": "purchase", "I:2": "sales"}
        self.waiting = {"I:2": "reading chart"}
        name = self._guessed_card()
        self.assertNotIn("reroute", run.view(self.docs[name]))
        self.assertNotIn("routed", json.loads(self.docs[name].documents))
        self.waiting = {}
        self.assertTrue(run.view(self.docs[name])["reroute"])
        found = run.answer(name, {"answers": []}, run.view(self.docs[name])["version"])
        self.assertEqual(found["outcome"], run.CHANGED)
        self.assertEqual(json.loads(self.docs[name].documents)["only"], ["I:1"])

    def test_tickets_of_the_opened_direction_stay_and_a_card_with_a_chosen_business_is_never_rerouted(self):
        self.directions = {"I:1": "purchase", "I:2": "purchase"}
        name = self._guessed_card()
        self.assertEqual(run.reroute(name)["business"], "purchase")
        self.assertTrue(json.loads(self.docs[name].documents)["routed"])
        self.directions = {"I:1": "sales", "I:2": "sales"}
        plain = run.start("S1", "purchase")["run"]                        # 点了业务的卡：照旧问「业务对不上」，不改投
        run.answer(plain, {"documents": ["F2"]})
        self.assertNotIn("reroute", run.view(self.docs[plain]))
        self.assertEqual(run.reroute(plain)["business"], "purchase")

    def test_a_payment_of_one_party_on_two_tickets_is_one_question_and_answers_go_through_the_guided_record(self):
        name, found = self.to_card()
        self.assertEqual(found["stage"], documents.ASKING)
        [pay] = found["card"]["questions"]
        self.assertEqual((pay["kind"], pay["count"], sorted(pay["docs"]), pay["input"]), ("payment", 2, ["I:1", "I:2"], "choice"))
        self.assertEqual((pay["tier"], pay["preselected"]), ("how", "cash"))  # 推荐预选，点了才算
        found = self.answer_card(name, [{"key": pay["key"], "value": "credit"}])
        self.assertEqual(self.recorded[-1], {"answers": [{"key": pay["key"], "value": "credit"}], "guided": True})
        self.assertEqual(found["stage"], documents.REVIEW)
        self.assertEqual([row["doc_id"] for row in found["review"]["rows"]], ["I:1", "I:2"])

    def test_a_ledger_no_computer_can_enter_opens_no_operator_card_and_takes_no_files(self):
        # 12-22：账本是 MR.ERP 的公司，代录入口全开着，单子排了队没有一台电脑会来领。没有承接的：开不了卡，早先开着的卡不收文件
        # （不交识别、不扣费），都说同一句原因；直写不受影响
        saved = frappe._
        frappe._ = lambda text: {"guide.reason.operator_mrerp": "MR.ERP 账套暂不支持代录"}.get(text, text)
        self.addCleanup(lambda: (setattr(frappe, "_", saved), UNAVAILABLE.clear()))
        self.now["mode"] = "operator"
        sessions = sys.modules["pearnly_core.assistant.sessions"]
        self.addCleanup(setattr, sessions, "owned", sessions.owned)
        sessions.owned = lambda session_id: {"session_id": session_id, "operator_task": "TK1"}
        name = run.start("S1", "purchase")["run"]
        UNAVAILABLE["CO1"] = "operator_mrerp"
        given = run.answer(name, {"documents": ["f1"]})
        self.assertEqual(given["outcome"], run.REFUSED)
        self.assertEqual(given["refused"], {"documents": {"code": "operator_mrerp", "text": "MR.ERP 账套暂不支持代录"}})
        self.assertFalse(json.loads(self.docs[name].documents or "{}").get("batches"))
        with self.assertRaises(Exception) as caught:
            run.start("S1", "purchase")
        self.assertEqual(str(caught.exception), "MR.ERP 账套暂不支持代录")
        self.assertFalse(run._can_open("purchase", "S1"))
        self.now["mode"] = "chat"
        self.assertEqual(run.start("S1", "purchase")["status"], "asking")

    def test_direct_write_and_operator_ask_the_same_card_from_the_same_precheck(self):
        # 写账判定与推送同一判据（ERP 直写放开，主会话 11-23）：题卡不分模式，直写与代录同一张卡（题键、档、选项、推荐一样）
        _name, chat = self.to_card()
        self.now["mode"] = "operator"
        _name, operator = self.to_card()
        strip = lambda card: [{k: v for k, v in q.items() if k != "docs"} for q in card["questions"]]
        self.assertEqual(strip(chat["card"]), strip(operator["card"]))
        self.assertEqual([q["key"] for q in chat["card"]["questions"]], [q["key"] for q in operator["card"]["questions"]])

    def test_questions_that_appear_once_the_record_is_decided_are_asked_next(self):
        name, found = self.to_card()
        pay = found["card"]["questions"][0]
        self.second_round = True
        found = self.answer_card(name, [{"key": pay["key"], "value": "cash"}])
        self.assertEqual(found["stage"], documents.ASKING)
        self.assertEqual([q["kind"] for q in found["card"]["questions"]], ["account"])
        found = self.answer_card(name, [{"key": found["card"]["questions"][0]["key"], "value": "51-01"}])
        self.assertEqual(found["stage"], documents.REVIEW)

    def test_a_question_whose_turn_never_came_is_not_counted_as_asked(self):
        # 12-22：物料题选了已有的非库存物料，科目题没出过；重判后仍要定科目，下一轮要照问（记成问过票就被留下）
        account = {"key": "acc", "when": {"key": "it", "value": "__expense__"}}
        reached = lambda *rows: not documents._not_reached(account, [{"key": key, "value": value} for key, value in rows])
        self.assertFalse(reached(("it", "P-1")))
        self.assertTrue(reached(("it", "__expense__")))
        self.assertTrue(reached())                      # 物料题没答：照旧（票本来就留下）
        self.assertFalse(documents._not_reached({"key": "x"}, [{"key": "it", "value": "P-1"}]))
        account = {"key": "acc", "when": {"keys": ["it", "it2"], "value": "__expense__"}}   # 整单一题等全部物料题
        self.assertFalse(reached(("it", "__expense__")))
        self.assertFalse(reached(("it", "P-1"), ("it2", "P-2")))
        self.assertTrue(reached(("it", "P-1"), ("it2", "__expense__")))
        source = inspect.getsource(documents.answer)
        self.assertIn("if not _not_reached(q, rows)", source)

    def test_a_source_answer_on_the_card_brings_its_dependent_question_into_the_same_card_without_saving(self):
        # 车 2（12-18）：付款点了还没交，peek 按暂答判出科目题，同一张卡就地补；不记、不存、不推、版本不变，判定整笔回滚
        name, found = self.to_card()
        pay = found["card"]["questions"][0]
        self.second_round = True
        version, recorded = self.docs[name].version, len(self.recorded)
        trail = []
        saved_db = frappe.db
        frappe.db = types.SimpleNamespace(commit=lambda: trail.append("commit"), rollback=lambda: trail.append("rollback"))
        try:
            peeked = run.peek(name, {"answers": [{"key": pay["key"], "value": "cash"}]}, version)
        finally:
            frappe.db = saved_db
        self.assertEqual(sorted(q["kind"] for q in peeked["card"]["questions"]), ["account", "payment"])  # 排在源题后由页面定
        self.assertEqual(trail, ["rollback"])
        self.assertEqual((self.docs[name].version, len(self.recorded)), (version, recorded))
        self.assertTrue(any(a and "I:1" in a for a in self.assumed))
        # 页面看到的版本旧了：不判，叫页面重取
        self.assertEqual(run.peek(name, {"answers": []}, version + 5), {"changed": "version"})

    def test_answering_the_source_and_its_dependent_together_records_once_with_no_second_round(self):
        name, found = self.to_card()
        pay = found["card"]["questions"][0]
        self.second_round = True
        account = next(q for q in run.peek(name, {"answers": [{"key": pay["key"], "value": "cash"}]},
                                           self.docs[name].version)["card"]["questions"] if q["kind"] == "account")
        found = self.answer_card(name, [{"key": pay["key"], "value": "cash"}, {"key": account["key"], "value": "51-01"}])
        self.assertEqual(found["stage"], documents.REVIEW)
        self.assertEqual(len([r for r in self.recorded if r["guided"]]), 1)

    def test_tickets_waiting_for_the_chart_are_not_skipped_they_wait_with_the_reason_and_ask_once_read(self):
        # 12-03 录制：识别完时科目表还没读到，3 张都在等，卡上写成「ข้ามแล้ว 3」、不说原因、不再取；读到后要切走再切回才出题
        name = run.start("S1", "purchase")["run"]
        run.answer(name, {"documents": ["F1"]})
        self.reading = False
        self.waiting = {"I:1": "Reading the chart of accounts", "I:2": "Reading the chart of accounts"}
        found = run.view(self.docs[name])
        self.assertEqual(found["stage"], documents.REVIEW)
        review = found["review"]
        self.assertEqual((review["rows"], review["held"], review["held_reasons"], review["ready"]), ([], [], [], False))
        self.assertEqual(review["waiting"], [{"reason": "waiting_for_computer", "text": "Reading the chart of accounts",
                                              "docs": ["I:1", "I:2"], "wait": True}])
        self.assertTrue(review["wait"])          # 页面过一会儿再取
        self.waiting = {}                       # 电脑读到了科目表：再取就重判，该问的出题
        found = run.view(self.docs[name])
        self.assertEqual(found["stage"], documents.ASKING)
        self.assertEqual([q["kind"] for q in found["card"]["questions"]], ["payment"])

    def test_only_waits_that_heal_by_themselves_spin_the_others_only_say_why(self):
        # 12-03 B 下半截：电脑没开、要更新 CC 桌面版这类不会自己好的只列原因、不转圈不重取；在读的照旧转圈
        name, _found = self.to_card()
        self.waiting = {"I:1": ("Computer offline", "offline"), "I:2": ("Reading the chart of accounts", "reading")}
        review = run.view(self.docs[name])["review"]
        by_text = {group["text"]: group for group in review["waiting"]}
        self.assertEqual((by_text["Computer offline"]["wait"], by_text["Computer offline"]["state"]), (False, "offline"))
        self.assertEqual((by_text["Reading the chart of accounts"]["wait"], by_text["Reading the chart of accounts"]["state"]),
                         (True, "reading"))
        self.assertTrue(review["wait"])
        self.waiting = {"I:1": ("Computer offline", "offline"), "I:2": ("CC Desktop needs an update", "update_needed")}
        review = run.view(self.docs[name])["review"]
        self.assertNotIn("wait", review)          # 没有会自己好的：页面不再取
        self.assertEqual(sorted(group["text"] for group in review["waiting"]), ["CC Desktop needs an update", "Computer offline"])

    def test_a_reason_code_from_the_product_is_never_shown_as_is(self):
        # ERP 的等待 / 写不了原因是码（express.no_writer、no_account_set）：卡上用共用原因表那句，表里没有退回这一组的那句，不露码
        name, _found = self.to_card()
        self.waiting = {"I:1": "express.no_writer", "I:2": "Reading the chart of accounts"}
        review = run.view(self.docs[name])["review"]
        texts = [group["text"] for group in review["waiting"]]
        self.assertNotIn("express.no_writer", texts)
        self.assertIn("Reading the chart of accounts", texts)
        self.assertEqual(sorted(d for group in review["waiting"] for d in group["docs"]), ["I:1", "I:2"])
        self.assertEqual(documents._fact_text("no_account_set"), documents.reason_text("no_account_set"))
        self.assertEqual(documents._fact_text("请更新 CC 桌面版"), "请更新 CC 桌面版")
        # 带细节的码（`doc_sanity` 的 currency_not_thb:usd）按冒号前的码找那句
        with mock.patch.object(documents, "reason_text", side_effect=lambda code: "THB only" if code == "currency_not_thb" else ""):
            self.assertEqual(documents._fact_text("currency_not_thb:usd"), "THB only")

    def test_every_reason_the_review_card_can_show_has_words(self):
        # 12-03：选的账套被判「其他公司的账套」时卡上只写「无法写入」不说清；复核卡与结果行会出的原因码都要在共用原因表里有人话
        rows = (ROOT / "apps/pearnly_core/pearnly_core/i18n/messages.tsv").read_text(encoding="utf-8").splitlines()
        keys = {row.split("\t")[-1] for row in rows if "\t" in row}
        for code in ("not_this_company_book", "not_this_conversation_book", "already_queued", "already_written",
                     "unknown_document", "not_writable", "waiting_for_computer", "held", "last_write_result_unknown",
                     "no_account_set"):
            self.assertIn("guide.reason." + code, keys, code)

    def test_one_ticket_waiting_does_not_hold_back_the_others_and_is_not_written(self):
        name, found = self.to_card()
        self.waiting = {"I:2": "Reading the chart of accounts"}
        found = self.answer_card(name, [{"key": found["card"]["questions"][0]["key"], "value": "credit"}])
        self.assertEqual(found["stage"], documents.REVIEW)
        self.assertEqual([row["doc_id"] for row in found["review"]["rows"]], ["I:1"])
        self.assertEqual((found["review"]["held"], found["review"]["held_reasons"]), ([], []))
        self.assertEqual([g["docs"] for g in found["review"]["waiting"]], [["I:2"]])
        found = run.confirm(name, found["version"], found["review"]["seen"])
        self.assertEqual(PLANS[-1][2], ["I:1"])
        rows = {row["doc_id"]: row for row in found["result"]["rows"]}
        self.assertEqual((rows["I:2"]["status"], rows["I:2"]["reason"]), ("held", "waiting_for_computer"))

    def test_held_tickets_say_why_by_reason(self):
        name, found = self.to_card()
        self.items["I:2"] = [dict(ACCOUNT, subject="purchase|ink")]
        found = run.view(self.docs[name])
        keys = {q["kind"]: q["key"] for q in found["card"]["questions"]}
        found = self.answer_card(name, [{"key": keys["payment"], "value": "cash"}])
        self.assertEqual(found["review"]["held_reasons"], [{"reason": "held", "text": "", "docs": ["I:2"]}])
        self.assertNotIn("wait", found["review"])

    def test_a_question_left_unanswered_holds_those_tickets_and_is_not_asked_again(self):
        name, found = self.to_card()
        self.items["I:2"] = [dict(ACCOUNT, subject="purchase|ink")]
        found = run.view(self.docs[name])
        keys = {q["kind"]: q["key"] for q in found["card"]["questions"]}
        found = self.answer_card(name, [{"key": keys["payment"], "value": "cash"}])  # 没点 I:2 的科目
        self.assertEqual(found["stage"], documents.REVIEW)
        self.assertEqual([row["doc_id"] for row in found["review"]["rows"]], ["I:1"])
        self.assertEqual(found["review"]["held"], ["I:2"])
        found = run.confirm(name, found["version"], found["review"]["seen"])
        rows = {row["doc_id"]: row for row in found["result"]["rows"]}
        self.assertEqual((rows["I:1"]["status"], rows["I:2"]["status"]), ("queued", "held"))  # 留下的那张结果行可见
        self.assertEqual(self.confirmed[0][0], ["I:1"])
        # 写账状态只向产品要交出去的那几张；留下的另要一次，只取票号（D-24）
        self.assertEqual(self.asked_results, [["I:1"], ["I:2"]])
        self.assertEqual(rows["I:2"]["reason"], "held")

    def test_tickets_held_for_an_unanswered_question_can_be_asked_again_from_the_review(self):
        # 12-03 窗口 5：多页题卡没加载完就提交，票被留下、复核卡只剩「待选择」没有再答的入口；点那组重新出题，只动这几张
        name, found = self.to_card()
        self.items["I:2"] = [dict(ACCOUNT, subject="purchase|ink")]
        found = run.view(self.docs[name])
        keys = {q["kind"]: q["key"] for q in found["card"]["questions"]}
        found = self.answer_card(name, [{"key": keys["payment"], "value": "cash"}])
        self.assertEqual([g["reason"] for g in found["review"]["held_reasons"]], ["held"])
        found = run.reopen(name, run.HELD_KEY, found["version"])
        self.assertEqual(found["stage"], documents.ASKING)
        [question] = found["card"]["questions"]
        self.assertEqual((question["kind"], question["docs"]), ("account", ["I:2"]))
        found = self.answer_card(name, [{"key": question["key"], "value": "51-01"}])
        self.assertEqual(found["stage"], documents.REVIEW)
        self.assertNotIn("I:2", found["review"]["held"])   # 重问答了的那张不再留下（替身的记答案对已记住的项也算没答，只看这张）

    def test_asking_again_is_refused_when_nothing_waits_for_a_choice(self):
        name, found = self.to_review()
        self.assertEqual(found["review"]["held"], [])
        self.assertEqual(run.reopen(name, run.HELD_KEY, found["version"])["outcome"], run.REFUSED)

    def test_a_ticket_judged_a_debit_note_is_on_the_review_card_and_goes_on_once_its_type_is_changed(self):
        """用户 12-22「误判成借项单，都能改」：判成借项的那张照样列在复核卡上、这一张不写，不算跳过；人改了类型就从头判它，
        该问的题照出，前面答题时因为写不了留下的不算数。"""
        self.not_writable, self.retype = {"I:2": "Debit notes need a person"}, {"I:2"}
        plain = ATTRS["app.review"]

        def review(ctx, doc_ids):
            rows = plain(ctx, doc_ids)["rows"]
            return {"rows": [{**row, "blocking": ["doc_type"], "doc_type": {"value": "debit_note"}} if row["doc_id"] in self.not_writable
                             else row for row in rows]}

        ATTRS["app.review"] = review
        self.addCleanup(ATTRS.__setitem__, "app.review", plain)
        name, found = self.to_review()
        self.assertEqual([row["doc_id"] for row in found["review"]["rows"]], ["I:1", "I:2"])
        self.assertEqual((found["review"]["held"], found["review"]["ready"]), ([], True))
        self.assertEqual(found["review"]["rows"][1]["doc_type"]["reason"], "Debit notes need a person")   # 为什么不写，说在那一格下面
        self.assertIn("I:2", documents.state(self.docs[name])["held"])

        def edit(ctx, doc_id, field, value):
            self.not_writable = {}
            return {"doc_id": doc_id}

        before = ATTRS["app.edit"]
        ATTRS["app.edit"] = edit
        self.addCleanup(ATTRS.__setitem__, "app.edit", before)
        found = run.edit(name, "I:2", "doc_type", "tax_invoice", found["version"])
        self.assertEqual(documents.state(self.docs[name])["held"], [])
        self.assertEqual([row["doc_id"] for row in found["review"]["rows"]], ["I:1", "I:2"])   # 题都答过了：两张都能写

    def test_a_ticket_that_only_lacks_something_is_filled_in_on_the_card_and_goes_on(self):
        """A10（12-28）：缺供应商的票原来只剩一行「缺少供应商」、没处补。应有：照样列在复核卡上、缺的那格标着、这一张不写；补齐之前留在复核，
        补齐了从头判它、该问的题照出、能写。写不了又补不了的（没有账套）照旧只列原因。"""
        self.doc_ids = ["I:1", "I:2", "I:3"]
        self.items["I:3"], self.directions["I:3"], self.faces["I:3"], self.row_version["I:3"] = [dict(PAY)], "purchase", {"total": "1.00"}, 1
        self.not_writable = {"I:2": "low_confidence:supplier_missing,invoice_no_missing", "I:3": "no_account_set"}
        self.lacks = {"I:2": ["party_name", "doc_no"]}
        name, found = self.to_review()
        rows = {row["doc_id"]: row for row in found["review"]["rows"]}
        self.assertEqual({doc_id: row["blocking"] for doc_id, row in rows.items()}, {"I:1": [], "I:2": ["party_name", "doc_no"]})
        self.assertEqual((found["review"]["held"], found["review"]["ready"]), (["I:3"], True))
        plain = ATTRS["app.edit"]

        def edit(ctx, doc_id, field, value):
            self.lacks[doc_id].remove(field)
            if not self.lacks[doc_id]:
                self.lacks.pop(doc_id), self.not_writable.pop(doc_id)
            return plain(ctx, doc_id, field, value)

        ATTRS["app.edit"] = edit
        self.addCleanup(ATTRS.__setitem__, "app.edit", plain)
        found = run.edit(name, "I:2", "party_name", "ABC", found["version"])
        self.assertEqual(found["stage"], documents.REVIEW)
        self.assertEqual({row["doc_id"]: row["blocking"] for row in found["review"]["rows"]}["I:2"], ["doc_no"])
        found = run.edit(name, "I:2", "doc_no", "IV-2", found["version"])
        if found["stage"] == documents.ASKING:   # 从头判它：没答过的题照出
            found = self.answer_card(name, [{"key": q["key"], "value": "credit"} for q in found["card"]["questions"]])
        self.assertEqual({row["doc_id"]: row["blocking"] for row in found["review"]["rows"]}, {"I:1": [], "I:2": []})
        run.confirm(name, found["version"], found["review"]["seen"])
        self.assertEqual([docs for docs, _consent in self.confirmed], [["I:1", "I:2"]])

    def test_a_ticket_still_lacking_something_is_not_written_and_says_what(self):
        self.not_writable, self.lacks = {"I:2": "low_confidence:supplier_missing"}, {"I:2": ["party_name"]}
        name, found = self.to_review()
        run.confirm(name, found["version"], found["review"]["seen"])
        self.assertEqual([docs for docs, _consent in self.confirmed], [["I:1"]])
        [left] = json.loads(self.docs[name]["result"])["held"]
        self.assertEqual((left["doc_id"], left["reason"], bool(left.get("reason_text"))), ("I:2", documents.BLOCKING, True))

    def test_a_corrected_ticket_gets_its_question_even_when_another_ticket_left_the_same_one_unanswered(self):
        """两张票是同一题（同一归类键），另一张没答、跳过了：改了类型的这张照样出题，不掉进「待选择」。"""
        self.not_writable, self.retype = {"I:2": "Debit notes need a person"}, {"I:2"}
        name, _found = self.to_card()
        found = self.answer_card(name, [])
        self.assertEqual(([row["doc_id"] for row in found["review"]["rows"]], found["review"]["held"]), (["I:2"], ["I:1"]))

        def edit(ctx, doc_id, field, value):
            self.not_writable = {}
            return {"doc_id": doc_id}

        before = ATTRS["app.edit"]
        ATTRS["app.edit"] = edit
        self.addCleanup(ATTRS.__setitem__, "app.edit", before)
        found = run.edit(name, "I:2", "doc_type", "tax_invoice", found["version"])
        self.assertEqual(found["stage"], documents.ASKING)
        self.assertTrue(any("I:2" in q["docs"] for q in found["card"]["questions"]))

    def test_a_corrected_ticket_of_the_other_business_is_asked_about_even_when_another_one_was_answered(self):
        """采购引导里两张销售票，一张误判成借项：那题只问了另一张、答不写入；改了类型后这张也要问，不能不问就能写。"""
        self.directions = {"I:1": "sales", "I:2": "sales"}
        self.items = {"I:1": [], "I:2": []}
        self.not_writable, self.retype = {"I:2": "Debit notes need a person"}, {"I:2"}
        name, found = self.to_card()
        [question] = found["card"]["questions"]
        self.assertEqual((question["kind"], question["docs"]), ("direction", ["I:1"]))
        found = self.answer_card(name, [{"key": question["key"], "value": documents.SKIP}])
        self.assertEqual(found["stage"], documents.REVIEW)

        def edit(ctx, doc_id, field, value):
            self.not_writable = {}
            return {"doc_id": doc_id}

        before = ATTRS["app.edit"]
        ATTRS["app.edit"] = edit
        self.addCleanup(ATTRS.__setitem__, "app.edit", before)
        found = run.edit(name, "I:2", "doc_type", "tax_invoice", found["version"])
        self.assertEqual(found["stage"], documents.ASKING)
        [question] = found["card"]["questions"]
        self.assertIn("I:2", question["docs"])

    def test_a_debit_note_nobody_corrected_is_left_with_its_own_reason_when_the_rest_is_written(self):
        self.not_writable, self.retype = {"I:2": "Debit notes need a person"}, {"I:2"}
        plain = ATTRS["app.review"]
        ATTRS["app.review"] = lambda ctx, doc_ids: {"rows": [{**row, "blocking": ["doc_type"] if row["doc_id"] == "I:2" else []}
                                                             for row in plain(ctx, doc_ids)["rows"]]}
        self.addCleanup(ATTRS.__setitem__, "app.review", plain)
        name, found = self.to_review()
        run.confirm(name, found["version"], found["review"]["seen"])
        self.assertEqual([docs for docs, _consent in self.confirmed], [["I:1"]])
        stored = json.loads(self.docs[name]["result"])
        self.assertEqual([(item["doc_id"], item["reason"], item.get("reason_text")) for item in stored["held"]],
                         [("I:2", documents.BLOCKING, "Debit notes need a person")])

    def test_review_edits_go_to_the_product_and_computed_cells_do_not_change(self):
        name, found = self.to_review()
        found = run.edit(name, "I:1", "doc_no", "IV-9", found["version"])
        self.assertEqual(self.edits, [("I:1", "doc_no", "IV-9")])
        self.assertEqual(found["review"]["rows"][0]["face"]["doc_no"], "IV-9")
        before = found["version"]
        found = run.edit(name, "I:1", "total", "999", before)
        self.assertEqual((found["outcome"], found["refused"]["total"]["code"]), (run.REFUSED, "computed"))
        self.assertEqual(set(found["refused"]["total"]), {"code", "text"})   # 同表单与作答的拒收形状 {格: {code, text}}（约定 11-19）
        self.assertEqual(run.edit(name, "I:9", "doc_no", "x", found["version"])["outcome"], run.REFUSED)  # 不在复核里的票
        self.assertEqual(run.edit(name, "I:1", "doc_no", "x", before - 1)["outcome"], run.CHANGED)

    def test_the_review_says_how_each_document_will_be_written(self):
        """12-24：按写账件给的那几行挂在票面下，品名对得上的行才带；没有写账件的不带。代录只说说得准的。"""
        self.effects = {"I:1": {"direction": "purchase", "payment": "credit", "party": {"code": "S1"}, "account": {"code": "5301"},
                                "lines": [{"name": "nothing like it", "item": {"code": "P1"}}]}}
        _name, found = self.to_review()
        first, second = found["review"]["rows"]
        self.assertEqual([row["key"] for row in first["effect"]["head"]], ["payment", "party", "account"])
        self.assertNotIn("lines", first["effect"])
        self.assertNotIn("effect", second)
        rows = documents._written_as([{"doc_id": "I:1", "direction": "purchase"}], {"effects": self.effects}, operating=True)
        self.assertEqual([row["key"] for row in rows[0]["effect"]["head"]], ["payment", "party"])

    def test_confirm_in_direct_write_goes_through_the_write_plan_then_the_products_confirm_once(self):
        name, found = self.to_review()
        found = run.confirm(name, found["version"], found["review"]["seen"])
        consent = f"guide:{name}:{found['version'] - 2}"
        self.assertEqual(PLANS, [("S1", "CO1", ["I:1", "I:2"], consent)])
        self.assertEqual(self.confirmed, [(["I:1", "I:2"], consent)])
        self.assertEqual(HANDED, [])
        self.assertEqual((found["status"], [row["status"] for row in found["result"]["rows"]]), ("done", ["queued", "queued"]))
        self.assertTrue(found["result"]["wait"])
        again = run.confirm(name, int(consent.rsplit(":", 1)[1]))
        self.assertEqual((again["outcome"], len(self.confirmed)), ("", 1))  # 同一确定再来一次不办第二次

    def test_a_ticket_that_stops_for_a_choice_while_written_brings_the_same_card_back_to_ask_it(self):
        # 车 2（12-18）：直写确定后 I:2 写入时停在要人选（Cowork 推送回 needs_choice / ERP 后台准备停下）：同一张卡转回出题只问 I:2，
        # 答完再确定只写 I:2；I:1 的结果照旧列在同一张结果卡上；再停一次不来回转
        name, found = self.to_review()
        stopped = {"I:2"}
        self.result = lambda ctx, doc_ids: {"rows": [{"doc_id": d, "status": "held" if d in stopped else "entered",
                                                     **({"choose": True} if d in stopped else {})} for d in doc_ids],
                                            "wait": False}
        ATTRS["app.result"] = lambda ctx, doc_ids: self.result(ctx, doc_ids)
        found = run.confirm(name, found["version"], found["review"]["seen"])
        self.assertTrue(found["result"]["reask"])
        self.items["I:2"].append(dict(ACCOUNT))     # 判定此刻判得出停下的那一题（同推送那一刻的判据）
        found = run.reask(name, found["version"])
        self.assertEqual(found["status"], run.ASKING)
        self.assertEqual(found["stage"], documents.ASKING)
        self.assertEqual({d for q in found["card"]["questions"] for d in q["docs"]}, {"I:2"})
        account = next(q for q in found["card"]["questions"] if q["kind"] == "account")
        found = self.answer_card(name, [{"key": account["key"], "value": "51-01"}])
        found = run.confirm(name, found["version"], found["review"]["seen"])
        self.assertEqual(self.confirmed[-1][0], ["I:2"])
        self.assertEqual([row["doc_id"] for row in found["result"]["rows"]], ["I:1", "I:2"])
        found = run.reask(name, found["version"])
        self.assertEqual(found["outcome"], run.REFUSED)   # 没有新题：不拿同一题来回转
        # 又缺一样没问过的（先缺导入菜单、读到单位表后又缺单位，12-24 D-70）：再转回，只问新的那题
        self.items["I:2"].append({**ACCOUNT, "subject": "purchase|mug", "label": "Mug"})
        sessions, card_for = [], documents.card_for
        with mock.patch.object(documents, "card_for", lambda *a, **k: sessions.append((frappe.local.pearnly_assistant or {}).get("session_id")) or card_for(*a, **k)):
            found = run.reask(name, found["version"])
        self.assertEqual(set(sessions), {"S1"})   # 都在这次引导的对话里判，网页口径判不出只有对话里才问的题
        self.assertEqual((found["status"], found["stage"]), (run.ASKING, documents.ASKING))
        self.assertEqual([q["title_params"]["label"] for q in found["card"]["questions"]], ["Mug"])

    def test_confirm_in_an_operator_task_hands_the_same_tickets_to_the_computer(self):
        self.now["mode"] = "operator"
        name, found = self.to_review()
        run.confirm(name, found["version"], found["review"]["seen"])
        self.assertEqual(HANDED, [("CO1", "TK1", ["I:1", "I:2"])])
        self.assertEqual(self.confirmed, [])  # 代录不调直写的确定

    def test_the_operator_result_says_what_the_task_row_says(self):
        """D-35（12-23 真机）：上面写待处理 / 结果不明，下面的结果卡写「单据在代录中 · 已跳过」。代录的单有结论就照任务的单据行说；
        产品已说写进账本的不改；没有结论的照产品说；直写不看任务。"""
        owned = {"doc_id": "I:1", "status": "held", "reason_text": "With the computer", "wait": False}
        stored = {"status": "started", "docs": ["I:1", "I:2"], "write": ["I:1", "I:2"], "held": []}
        done = {"doc_id": "I:2", "status": "entered", "docnum": "RR9"}
        self.addCleanup(SEEN.clear)
        doc = Doc(session_id="S1")
        for mode, seen, want in (
                ("operator", {"status": "failed", "reason_text": "No item"}, {"doc_id": "I:1", "status": "failed", "reason_text": "No item"}),
                ("operator", {"status": "unconfirmed", "reason_text": "Check first"}, {"doc_id": "I:1", "status": "unconfirmed", "reason_text": "Check first"}),
                ("operator", {"status": "entered", "docnum": "RR1"}, {"doc_id": "I:1", "status": "entered", "docnum": "RR1"}),
                ("operator", None, owned), ("operator again", {"status": "failed", "reason_text": "old"}, {"doc_id": "I:1", "status": "queued"}), ("direct", {"status": "failed", "reason_text": "No item"}, owned)):
            with self.subTest(mode=mode, seen=seen):
                SEEN.clear()
                SEEN.update({"I:2": {"status": "failed", "reason_text": "late"}, **({"I:1": seen} if seen else {})})
                now = want if mode == "operator again" else owned  # 单据页又交回去了：任务的行还是上一次的，照产品说的
                with mock.patch.object(documents, "_call", lambda path, ctx, ids: {"rows": [dict(now), dict(done)], "wait": False}):  # noqa: B023
                    found = documents.result.__wrapped__(PURCHASE, doc, {}, {**stored, "mode": mode.split()[0]})
                self.assertEqual(found["rows"], [want, done])

    def test_a_ticket_changed_elsewhere_after_review_is_not_written(self):
        name, found = self.to_review()
        self.row_version["I:2"] += 1  # 网页 / LINE 编辑页改过
        found = run.confirm(name, found["version"], found["review"]["seen"])
        self.assertEqual(found["outcome"], run.CHANGED)
        self.assertEqual((PLANS, self.confirmed), ([], []))
        self.assertIn(found["status"], run.OPEN)
        found = run.confirm(name, found["version"], found["review"]["seen"])
        self.assertEqual(len(self.confirmed), 1)

    def test_sales_tickets_in_a_purchase_guide_ask_whether_to_write_them(self):
        self.directions["I:2"] = "sales"
        name, found = self.to_card()
        keys = {q["kind"]: q for q in found["card"]["questions"]}
        self.assertEqual((keys["direction"]["docs"], keys["direction"]["tier"]), (["I:2"], "whether"))
        found = self.answer_card(name, [{"key": keys["payment"]["key"], "value": "cash"},
                                        {"key": keys["direction"]["key"], "value": documents.SKIP}])
        self.assertEqual(found["review"]["held"], ["I:2"])
        self.assertNotIn("direction", [q["kind"] for q in run.view(self.docs[name]).get("card", {}).get("questions", [])])

    def test_answers_not_on_the_card_are_not_recorded_and_the_page_gets_the_card_as_it_is(self):
        # 12-14：答案对不上此刻的卡 = 卡变了（不是人答错），回 changed + 此刻的卡（原来回拒收、卡原样，页面不显示）
        name, before = self.to_card()
        found = self.answer_card(name, [{"key": "payment|nope", "value": "cash"}])
        self.assertEqual((found["outcome"], found["version"]), (run.CHANGED, before["version"] + 1))
        self.assertEqual(self.recorded, [])

    def test_answers_still_on_the_card_are_kept_when_another_one_was_settled_meanwhile(self):
        # 12-20 真机（Cowork 代录 DP-6912-2001）：卡上答了两题，提交时其中一题已被别的来源定掉（键不在此刻的卡上）：原来整卡不收、
        # 页面换新卡后已答的也清空。对得上的照记、新卡上不再问；对不上的那一条不记（不拿别的值当人答的）
        self.items["I:1"] = [dict(PAY), dict(ACCOUNT)]
        name, before = self.to_card()
        keys = {q["kind"]: q["key"] for q in before["card"]["questions"]}
        self.items["I:1"] = [dict(PAY), {**ACCOUNT, "subject": "purchase|elsewhere", "value": "52-01", "source": c.EXPRESS_HISTORY}]
        found = self.answer_card(name, [{"key": keys["payment"], "value": "credit"}, {"key": keys["account"], "value": "51-01"}])
        self.assertEqual((found["outcome"], found["version"]), (run.CHANGED, before["version"] + 1))
        self.assertEqual([[a["key"] for a in row["answers"]] for row in self.recorded], [[keys["payment"]]])
        self.assertNotIn("payment", [q["kind"] for q in (found.get("card") or {}).get("questions") or ()])

    def test_an_answer_whose_option_is_gone_is_asked_again_and_the_others_are_kept(self):
        # 选项在出题后变了（值不在此刻的选项里）：那一题不当问过、不因它留下单，新卡上照此刻的选项再问；同卡别的答案照记
        self.items["I:1"] = [dict(PAY), dict(ACCOUNT)]
        name, before = self.to_card()
        keys = {q["kind"]: q["key"] for q in before["card"]["questions"]}
        self.items["I:1"] = [dict(PAY), {**ACCOUNT, "options": [{"code": "52-01"}, {"code": "53-01"}]}]
        found = self.answer_card(name, [{"key": keys["payment"], "value": "credit"}, {"key": keys["account"], "value": "51-01"}])
        self.assertEqual(found["outcome"], run.CHANGED)
        self.assertEqual([[a["key"] for a in row["answers"]] for row in self.recorded], [[keys["payment"]]])
        now = run.view(self.docs[name])
        self.assertEqual([q["kind"] for q in now["card"]["questions"]], ["account"])
        self.assertNotIn("I:1", documents.state(self.docs[name])["held"])
        found = self.answer_card(name, [{"key": keys["account"], "value": "53-01"}])
        self.assertEqual(self.recorded[-1]["answers"], [{"key": keys["account"], "value": "53-01"}])


class Proposals(unittest.TestCase):
    """照预选写的项（写入计划卡确认前逐项列出，12-04 ②）：只列预选（已定、未定、「做不做」类不列），带预选值的说法与依据；
    大列表题的推荐用 ``value_label``；不在这几张单里的不列。"""

    def test_only_proposed_values_of_the_written_documents_are_listed_with_their_reason(self):
        pay = {"kind": "payment", "subject": "purchase|0105", "label": "ISUZU", "value": "cash", "source": c.RULE,
               "options": [{"code": "cash", "name": "Cash", "note": "By rule"}, {"code": "credit", "name": "Credit"}]}
        account = {"kind": "account", "subject": "purchase|0105", "label": "ISUZU", "value": "5370-01", "source": c.SUGGESTED,
                   "value_label": "ค่าน้ำมัน", "search": "accounts"}
        decided = {"kind": "vat", "subject": "purchase|0105", "label": "ISUZU", "value": "claim", "source": c.REMEMBERED,
                   "options": [{"code": "claim"}, {"code": "expense"}]}
        open_item = {"kind": "party", "subject": "purchase|0999|00000|x", "label": "X", "value": "", "source": "",
                     "options": [{"code": "S1"}, {"code": "S2"}]}
        card = c.merge([{"doc_id": "I:1", "state": c.CHECK, "items": [pay, account, decided], "direction": "purchase"},
                        {"doc_id": "I:2", "state": c.CHECK, "items": [open_item], "direction": "purchase"}])
        found = documents.proposals(card, ["I:1"])
        self.assertEqual([(row["value"], row["label"], row["why"]) for row in found],
                         [("5370-01", "ค่าน้ำมัน", ""), ("cash", "Cash", "By rule")])
        self.assertTrue(all(row["title"] for row in found))  # 没有译文时题目用题上的名字
        self.assertEqual(documents.proposals(card, ["I:2"]), [])

    def test_the_card_carries_the_reason_of_each_proposed_value_for_the_pending_card(self):
        # 网页待处理照共用契约「预选没答照写」：卡上每个预选项带依据 ``why``（选项 note；没有译文的词条不出），已定、未定不带
        pay = {"kind": "payment", "subject": "purchase|0105", "label": "ISUZU", "value": "cash", "source": c.RULE,
               "options": [{"code": "cash", "note": "By rule"}, {"code": "credit"}]}
        other = {"kind": "vat", "subject": "purchase|0105", "label": "ISUZU", "value": "claim", "source": c.RULE,
                 "options": [{"code": "claim"}, {"code": "expense"}]}
        card = c.merge([{"doc_id": "I:1", "state": c.CHECK, "items": [pay, other], "direction": "purchase"}])
        precheck_api._with_reasons(card)
        found = {item["kind"]: item.get("why") for item in c.items_of(card)}
        self.assertEqual(found, {"payment": "By rule", "vat": None})


class Entries(unittest.TestCase):
    """选项带 entry（A3：单位题「填换算」、成本题「填单位成本」）：答案「码:数」，数要合 entry 的下限。"""

    CARD = {"questions": [{"key": "unit|1", "options": [{"code": "same"},
                                                       {"code": "factor", "entry": {"input": "number", "min_exclusive": "0"}}]}]}

    def test_a_number_after_an_entry_option_is_taken_and_a_bad_one_is_refused(self):
        self.assertEqual(documents.check_answers(self.CARD, [{"key": "unit|1", "value": "factor:6"}]),
                         [{"key": "unit|1", "value": "factor:6"}])
        self.assertEqual(documents.check_answers(self.CARD, [{"key": "unit|1", "value": "same"}])[0]["value"], "same")
        # 数的口径同共用记答（contracts.entry_answer）：交出去的是规整后的「码:数」
        self.assertEqual(documents.check_answers(self.CARD, [{"key": "unit|1", "value": "factor:1,200"}])[0]["value"], "factor:1200")
        for bad in ("factor:0", "factor:x", "same:3", "factor", "factor:nan"):
            self.assertRaises(documents.AnswerError, documents.check_answers, self.CARD, [{"key": "unit|1", "value": bad}])


    def test_free_question_takes_the_typed_value(self):
        card = {"questions": [{"key": "cost|1", "free": True, "options": [{"code": "none"},
                                                                         {"code": "given", "entry": {"input": "number", "min_exclusive": "0"}}]}]}
        self.assertEqual(documents.check_answers(card, [{"key": "cost|1", "value": "120"}])[0]["value"], "120")
        self.assertRaises(documents.AnswerError, documents.check_answers, self.CARD, [{"key": "unit|1", "value": "120"}])


class NewItemTick(unittest.TestCase):
    """12-17：存货题答「新建」时卡上紧跟的「允许负库存」勾选（Y / N）随这一题交过核对；别的题、别的值不带。"""

    CARD = {"questions": [{"key": "item|1", "kind": "item", "options": [{"code": "__new__"}, {"code": "ICE01"}]},
                          {"key": "pay|1", "kind": "payment", "options": [{"code": "cash"}]}]}

    def test_the_tick_rides_only_on_a_new_item(self):
        self.assertEqual(documents.check_answers(self.CARD, [{"key": "item|1", "value": "__new__", "negallow": "Y"}]),
                         [{"key": "item|1", "value": "__new__", "negallow": "Y"}])
        for given in ({"key": "item|1", "value": "ICE01", "negallow": "Y"}, {"key": "pay|1", "value": "cash", "negallow": "Y"},
                      {"key": "item|1", "value": "__new__", "negallow": "maybe"}):
            self.assertNotIn("negallow", documents.check_answers(self.CARD, [given])[0])


class HandOver(Base):
    """公开入口：别的引导（待处理改票面、收银日汇总建好的票）/ 代录开始前把已有单据交进来，从判定或复核接着走。"""

    def test_handed_documents_go_straight_to_the_card_without_files_or_the_business_question(self):
        self.directions["I:2"] = "sales"
        found = run.start("S1", "purchase", doc_ids=["I:1", "I:2", "I:1"])
        self.assertEqual(found["stage"], documents.ASKING)
        self.assertEqual([q["kind"] for q in found["card"]["questions"]], ["payment"])  # 不是按菜单交的票：不问业务对不上
        self.assertEqual(COMMITTED, [])

    def test_handed_documents_at_review_skip_the_card_and_hold_what_is_undecided(self):
        self.items["I:2"] = [dict(PAY, subject="erp-intake-pay:purchase|0999", source=c.REMEMBERED)]  # 另一个对方、记住过
        found = run.start("S1", "purchase", doc_ids=["I:1", "I:2"], at="review")
        self.assertEqual(found["stage"], documents.REVIEW)
        self.assertEqual(([row["doc_id"] for row in found["review"]["rows"]], found["review"]["held"]), (["I:2"], ["I:1"]))
        # 从复核接着走的卡点「待选择」也真的出题（不去掉 at 就永远算复核：状态成了出题、卡上却没题）
        found = run.reopen(found["run"], run.HELD_KEY, found["version"])
        self.assertEqual(found["stage"], documents.ASKING)
        self.assertEqual([q["docs"] for q in found["card"]["questions"]], [["I:1"]])

    def test_a_guide_only_for_handed_documents_runs_from_the_card_to_the_result(self):
        """12-22：待处理里停下的收银日汇总、出入库、盘点——没有交文件与改票面，只能带单据开，其余走同一套。"""
        posted = {**{key: value for key, value in PURCHASE.items() if key not in ("intake", "uploads", "edit", "reject", "restore")},
                  "id": "posted", "modes": ["chat"], "steps": [], "handed": True}
        ATTRS["app.GUIDES"] = [PURCHASE, posted]
        self.assertRaises(ValueError, run.start, "S1", "posted")
        self.assertRaises(ValueError, run.start, "S1", "posted", doc_ids=["I:1"], at="fill")
        found = run.start("S1", "posted", doc_ids=["I:1"])
        name = found["run"]
        self.assertEqual((found["business"], found["stage"]), ("posted", documents.ASKING))
        self.assertEqual(run.answer(name, {"documents": ["F1"]}, found["version"])["refused"]["documents"]["code"], "not offered")
        found = self.answer_card(name, [{"key": found["card"]["questions"][0]["key"], "value": "cash"}])
        self.assertEqual(found["stage"], documents.REVIEW)
        done = run.confirm(name, found["version"], seen=found["review"]["seen"])
        self.assertNotIn(done.get("outcome"), ("refused", "changed"))
        self.assertEqual(self.confirmed[-1][0], ["I:1"])
        self.now["mode"] = "operator"
        self.assertRaises(ValueError, run.start, "S1", "posted", doc_ids=["I:1"])

    def test_bad_hand_overs_are_refused_before_anything_is_replaced(self):
        first = run.start("S1", "purchase")["run"]
        self.assertRaises(ValueError, run.start, "S1", "purchase", doc_ids=[])
        self.assertRaises(ValueError, run.start, "S1", "purchase", doc_ids=["I:1"], at="files")
        self.assertRaises(PermissionError, run.start, "S1", "purchase", doc_ids=["I:1", "I:9"])  # 不是本人能写的
        self.assertEqual(self.docs[first].status, "asking")  # 核不过不作废开着的那次


class LedgerEntry(Base):
    """12-05 testerp（ERP 网页 CC 直写收单卡「已识别 1 张 · 未选账套 1 · 写入灰」、点哪都没反应）两个缺口：
    ① 这家这个月一本可选的账套都没有（共用层 ``none``）：卡上报「没有账套」并给连接入口（``act: connect``），不再只有灰按钮；
    ② 有可选、问过没答 / 没存上：账套题一直挂着；复核里「未选账套」的单进「待选择」组，点了重新出账套题，选一次记住后接着写。"""

    def setUp(self):
        super().setUp()
        self.saved_ledger = (LEDGER["view"], sys.modules["pearnly_core.assistant.ledger"].choose)
        self.chosen = []

        def choose(session, ledger_id, by="page"):
            self.chosen.append(ledger_id)
            self.now["ledger"] = ledger_id   # 对话此刻就是这一本
            LEDGER["view"] = {**LEDGER["view"], "current": ledger_id, "status": "set"}
            LEDGER["view"].pop("placed", None)   # 会话上记成人选的
            self.not_writable = {}   # 定了账套，判定不再报「未选账套」
            return {"status": "set", "ledger": ledger_id}

        sys.modules["pearnly_core.assistant.ledger"].choose = choose

    def tearDown(self):
        LEDGER["view"], sys.modules["pearnly_core.assistant.ledger"].choose = self.saved_ledger
        super().tearDown()

    def test_no_account_set_says_so_with_a_connect_entry_instead_of_a_grey_button(self):
        LEDGER["view"] = {"current": "", "options": [], "status": "none"}
        self.not_writable = {"I:1": "no_account_set", "I:2": "no_account_set"}
        name, found = self.to_card()
        self.assertEqual(found["stage"], documents.REVIEW)   # 没得选：不出账套题
        self.assertEqual(found["review"]["rows"], [])
        self.assertFalse(found["review"]["ready"])
        [group] = found["review"]["held_reasons"]
        self.assertEqual((group["reason"], group["docs"], group["act"]), ("not_writable", ["I:1", "I:2"], documents.CONNECT))
        self.assertEqual(self.chosen, [])

    def test_the_asking_card_carries_the_connect_entry_under_its_facts(self):
        LEDGER["view"] = {"current": "", "options": [], "status": "none"}
        self.not_writable = {"I:2": "no_account_set"}
        name, found = self.to_card()
        self.assertEqual(found["stage"], documents.ASKING)
        self.assertEqual(found["card"]["act"], documents.CONNECT)
        self.assertEqual(len(found["card"]["facts"]["not_writable"]), 1)
        # 连接入口由出卡那一处（card_for）定，打字开的卡（guide_tool）同一份：按原因一组，带张数
        self.assertEqual([(g["docs"], g["act"]) for g in found["card"]["act_reasons"]], [(["I:2"], documents.CONNECT)])
        _found, typed = documents.card_for("C1", ["I:1", "I:2"], "S1", "purchase")
        self.assertEqual((typed["act"], typed["act_reasons"][0]["docs"]), (documents.CONNECT, ["I:2"]))
        self.assertEqual(documents.act_of("express.account_set_missing"), documents.CONNECT)
        self.assertEqual(documents.act_of("ledger_needed"), "")

    def test_the_page_hands_existing_documents_as_a_json_list(self):
        # 对话末尾「需要处理」框里停在未选账套的单交进单据引导（`api.guide_start` 的 doc_ids）：没给照旧开空的；形状不对拒
        self.assertIsNone(documents.handed_ids(None))
        self.assertIsNone(documents.handed_ids(""))
        self.assertEqual(documents.handed_ids('["P:PI-1", " P:PI-2 "]'), ["P:PI-1", "P:PI-2"])
        for bad in ("[]", "{}", "nope", '[1]', '[""]', '"P:PI-1"'):
            with self.assertRaises(Exception):
                documents.handed_ids(bad)

    def test_an_account_set_asked_and_not_answered_is_asked_again_until_chosen(self):
        LEDGER["view"] = {"current": "", "options": [{"id": "B1", "label": "T.8"}, {"id": "B2", "label": "T.9"}],
                          "status": "needed"}
        self.not_writable = {"I:1": "ledger_needed", "I:2": "ledger_needed"}
        self.items = {"I:1": [dict(PAY)], "I:2": [dict(PAY)]}
        name, found = self.to_card()
        book = found["card"]["questions"][0]
        self.assertTrue(book["key"].startswith(documents.LEDGER_PREFIX))
        self.assertNotIn("not_writable", found["card"].get("facts") or {})   # 同一件事卡上只说一次：就是这道题
        # 只答了别的、没选账套：卡仍停在出题、账套题还在（原来问过就不再出，复核只剩「未选账套」、没有入口）
        found = self.answer_card(name, [])
        self.assertEqual(found["stage"], documents.ASKING)
        self.assertEqual(found["card"]["questions"][0]["key"], book["key"])
        found = self.answer_card(name, [{"key": book["key"], "value": "B2"}])
        self.assertEqual(self.chosen, ["B2"])
        # 账套定了：判定接着出这几张自己的题（付款），答了进复核、可写
        self.assertEqual(found["stage"], documents.ASKING)
        self.assertNotIn(book["key"], [q["key"] for q in found["card"]["questions"]])
        pay = found["card"]["questions"][0]
        found = self.answer_card(name, [{"key": pay["key"], "value": "cash"}])
        self.assertEqual(found["stage"], documents.REVIEW)
        self.assertEqual([row["doc_id"] for row in found["review"]["rows"]], ["I:1", "I:2"])

    def test_an_account_set_nobody_chose_is_asked_for_the_tickets_it_does_not_fit_and_only_once(self):
        """D-315：账套是系统自动摆上的（``placed``），其中一张的日期该用的不是它：出账套题，只说这一张、不预选；人选了（哪怕就是摆着的那本）
        不再问，几张都能写。人选过的、或几张都合适的不出这一题。"""
        options = [{"id": "B1", "label": "LGA", "covers": True}, {"id": "B2", "label": "LGB"}]
        LEDGER["view"] = {"current": "B1", "options": options, "status": "set", "placed": True}
        self.assertIsNone(documents.ledger_question("S1", ["I:1", "I:2"]))
        self.assertIsNotNone(documents.ledger_question("S1", ["I:1", "I:2"], ["I:1"]))
        refs = {f"I:{n}": f"IV-{n}" for n in range(1, 7)}
        for unsure, detail in ((["I:1"], "IV-1"), (["I:1", "I:2", "I:3", "I:4", "I:5"], "IV-1 · IV-2 · IV-3 · +2"), (list(refs), None)):
            self.assertEqual(documents.ledger_question("S1", list(refs), unsure, refs).get("detail"), detail)   # 全都要问的不用逐张写
        LEDGER["view"] = {"current": "B1", "options": options, "status": "set"}
        self.assertIsNone(documents.ledger_question("S1", ["I:1", "I:2"], ["I:1"]))
        LEDGER["view"] = {"current": "B1", "options": options, "status": "set", "placed": True}
        self.not_writable = {"I:1": "ledger_needed"}
        self.items = {"I:1": [dict(PAY)], "I:2": [dict(PAY)]}
        name, found = self.to_card()
        book = found["card"]["questions"][0]
        self.assertEqual((book["key"], book["docs"], book["preselected"]), (documents.LEDGER_PREFIX + "S1", ["I:1"], ""))
        pay = found["card"]["questions"][1]
        found = self.answer_card(name, [{"key": book["key"], "value": "B1"}, {"key": pay["key"], "value": "cash"}])
        self.assertEqual(self.chosen, ["B1"])
        self.assertEqual(found["stage"], documents.REVIEW)
        self.assertEqual([row["doc_id"] for row in found["review"]["rows"]], ["I:1", "I:2"])

    def test_choosing_another_book_on_the_card_keeps_the_card_going(self):
        """01-02 真写第二轮：系统摆着 B1，卡上改选 B2 提交，卡片当场失效。答的就是对话此刻这一本的接着走；对话被别处换成另一本的照旧失效。"""
        for now, alive in (("B2", True), ("B3", False)):
            with self.subTest(now=now):
                LEDGER["view"] = {"current": "B1", "options": [{"id": b, "label": b} for b in ("B1", "B2", "B3")], "status": "set", "placed": True}
                self.now["ledger"] = "B1"
                self.not_writable = {"I:1": "ledger_needed", "I:2": "ledger_needed"}
                self.items = {"I:1": [dict(PAY)], "I:2": [dict(PAY)]}
                choose = sys.modules["pearnly_core.assistant.ledger"].choose

                def chosen(session, ledger_id, by="page"):
                    found = choose(session, ledger_id, by)
                    self.now["ledger"] = now
                    return found

                with mock.patch.object(sys.modules["pearnly_core.assistant.ledger"], "choose", chosen):
                    name, found = self.to_card()
                    self.answer_card(name, [{"key": found["card"]["questions"][0]["key"], "value": "B2"}])
                self.assertEqual(run._stale(run._guide(self.docs[name]), self.docs[name], self.now), "" if alive else "ledger")
                if alive:
                    self.assertEqual(run.view(self.docs[name])["stage"], documents.ASKING)   # 接着问付款，按新选的那本

    def test_the_run_follows_the_chosen_book_in_the_same_commit(self):
        """选账套的那次提交放开了行锁：后面判定出错、或同一张卡又交一次时，引导记的已经是新选的那本，不当成别处换了账套而失效。"""
        trail = []
        run_row = types.SimpleNamespace(db_set=lambda field, value, update_modified=True: trail.append((field, value, update_modified)))
        card = {"questions": [{"key": documents.LEDGER_PREFIX + "S1"}]}
        rows = [{"key": documents.LEDGER_PREFIX + "S1", "value": "B2"}]
        broken = mock.patch.object(precheck_api, "record", mock.Mock(side_effect=RuntimeError("judging failed")))
        with broken, mock.patch.object(frappe.db, "commit", lambda: trail.append("commit")), self.assertRaises(RuntimeError):
            documents.record(card, "CO1", ["D1"], rows, doc=run_row)
        self.assertEqual(trail, [("ledger", "B2", False), "commit"])

    def test_a_review_holding_tickets_for_the_account_set_can_ask_it_again(self):
        LEDGER["view"] = {"current": "", "options": [{"id": "B1", "label": "T.8"}], "status": "needed"}
        self.not_writable = {"I:1": "ledger_needed"}
        self.items["I:2"] = [dict(PAY, source=c.REMEMBERED)]
        found = run.start("S1", "purchase", doc_ids=["I:1", "I:2"], at="review")
        self.assertEqual(found["stage"], documents.REVIEW)
        # 「未选账套」的那张进「待选择」组（可点），不进写不了的组
        self.assertEqual([(g["reason"], g["docs"]) for g in found["review"]["held_reasons"]], [("held", ["I:1"])])
        found = run.reopen(found["run"], run.HELD_KEY, found["version"])
        self.assertEqual(found["stage"], documents.ASKING)
        self.assertTrue(found["card"]["questions"][0]["key"].startswith(documents.LEDGER_PREFIX))
        found = self.answer_card(found["run"], [{"key": found["card"]["questions"][0]["key"], "value": "B1"}])
        self.assertEqual(self.chosen, ["B1"])   # 选一次记进会话（`ledger.choose`），之后不再出账套题
        questions = (found.get("card") or {}).get("questions") or []
        self.assertFalse([q for q in questions if q["key"].startswith(documents.LEDGER_PREFIX)])
        self.assertNotIn("not_writable", [g["reason"] for g in (found.get("review") or {}).get("held_reasons") or ()])


class Fill(Base):
    """先填票面（``at=fill``，单据卡的手工新建、修改；P3）：交进来的单先在复核卡上就地填（不判定、不写），确定后不写、转成从判定
    接着走（判定卡 → 复核 → 写入）；写不进账本的格还空着不放过去。"""

    def test_fill_first_then_the_card_then_review_and_write(self):
        def judged(company, doc_ids, hint="", assume=None):
            JUDGED.append(list(doc_ids))
            return self.card(company, doc_ids, hint)
        JUDGED = []
        precheck_api.card = judged
        found = run.start("S1", "purchase", doc_ids=["I:1"], at="fill")
        self.assertEqual((found["stage"], found["review"]["fill"], JUDGED), (documents.REVIEW, True, []))   # 空白票不判、不核
        self.assertEqual([row["doc_id"] for row in found["review"]["rows"]], ["I:1"])
        name = found["run"]
        found = run.edit(name, "I:1", "lines.add", "", found["version"])
        self.assertEqual(self.edits, [("I:1", "lines.add", "")])
        found = run.confirm(name, found["version"], found["review"]["seen"])
        self.assertEqual((found["outcome"], found["status"], found["stage"]), ("", "asking", documents.ASKING))
        self.assertEqual((PLANS, self.confirmed), ([], []))                 # 填票面那一下确定不写
        self.assertEqual([q["kind"] for q in found["card"]["questions"]], ["payment"])
        found = self.answer_card(name, [{"key": found["card"]["questions"][0]["key"], "value": "cash"}])
        self.assertEqual((found["stage"], found["review"].get("fill")), (documents.REVIEW, None))
        found = run.confirm(name, found["version"], found["review"]["seen"])
        self.assertEqual((found["status"], [ids for ids, _consent in self.confirmed]), ("done", [["I:1"]]))

    def test_a_ticket_with_a_cell_that_cannot_go_into_the_ledger_stays_on_fill(self):
        ATTRS["app.review"] = lambda ctx, doc_ids: {"rows": [{"doc_id": d, "version": 1, "face": {"doc_no": ""}, "marks": ["number"],
                                                              "cells": {"doc_no": "number"}, "blocking": ["doc_no"]} for d in doc_ids]}
        found = run.start("S1", "purchase", doc_ids=["I:1"], at="fill")
        self.assertFalse(found["review"]["ready"])
        found = run.confirm(found["run"], found["version"], found["review"]["seen"])
        self.assertEqual((found["outcome"], found["stage"]), (run.REFUSED, documents.REVIEW))
        self.assertTrue(found["review"]["fill"])


    def test_cancel_stop_and_reopen_while_filling_write_nothing_and_keep_the_fill(self):
        """先填票面时：取消 = 这次结束、什么都不写；对话停止之后的确定不办、仍在填票面；documents 源没有「回到某一步」
        （复核就地改），重开 = 同一张单再开一次（旧的那次作废、新的从填票面开始）。"""
        found = run.start("S1", "purchase", doc_ids=["I:1"], at="fill")
        name = found["run"]
        _plan._to_utc = getattr(_plan, "_to_utc", lambda moment: moment)       # 替身：时钟本来就是同一时区
        self.now["stopped_at"] = self.tick()                                 # 对话里按了停止（晚于这次最后一次改动）
        found = run.confirm(name, found["version"], found["review"]["seen"])
        self.assertEqual((found["outcome"], found["stage"], found["review"]["fill"]), (run.STOPPED, documents.REVIEW, True))
        self.now["stopped_at"] = None
        found = run.reopen(name, "documents", found["version"])
        self.assertEqual((found["outcome"], found["review"]["fill"]), (run.REFUSED, True))
        again = run.start("S1", "purchase", doc_ids=["I:1"], at="fill")      # 重开：旧的作废，新的照样先填票面
        self.assertEqual((self.docs[name].status, again["review"]["fill"]), ("cancelled", True))
        found = run.cancel(again["run"])
        self.assertEqual(found["status"], "cancelled")
        self.assertEqual((PLANS, self.confirmed, self.recorded), ([], [], []))  # 都没写、没记答

    def test_adding_or_removing_a_line_in_review_goes_back_to_filling_first(self):
        """复核卡上加行 / 删行：新行填到一半会判出新题，这次转成先填票面，填完「确定」再出判定卡；改一格照旧留在复核。"""
        name, found = self.to_review()
        found = run.edit(name, "I:1", "doc_no", "IV-9", found["version"])
        self.assertEqual((found["stage"], found["review"].get("fill")), (documents.REVIEW, None))
        found = run.edit(name, "I:1", "lines.add", "", found["version"])
        self.assertEqual((found["stage"], found["review"].get("fill")), (documents.REVIEW, True))
        found = run.confirm(name, found["version"], found["review"]["seen"])
        self.assertEqual((found["outcome"], PLANS, self.confirmed), ("", [], []))
        found = run.confirm(name, found["version"], found["review"]["seen"])   # 没有新题：回到复核，这一下才写
        self.assertEqual(len(self.confirmed), 1)

    def test_the_other_hand_over_steps_do_not_change(self):
        """``at=asking`` 照旧先判定出题卡，``at=review`` 照旧不出题、没定的留下；都不带 fill。"""
        asking = run.start("S1", "purchase", doc_ids=["I:1"])
        self.assertEqual((asking["stage"], "review" in asking), (documents.ASKING, False))
        review = run.start("S1", "purchase", doc_ids=["I:1", "I:2"], at="review")
        self.assertEqual((review["stage"], review["review"].get("fill"), review["review"]["held"]), (documents.REVIEW, None, ["I:1", "I:2"]))


class OperatorStart(Base):
    """A4：代录开始前那张卡并进引导（`express_operator.guide_start`）：这个月的完整待录清单开一次引导；写过的问再录不录、结果不明的
    问入没入账、没单时问月份；三张卡的题在同一张卡上；确定后带「再录一次」交 `hand_in`。"""

    def setUp(self):
        super().setUp()
        self.now["mode"] = "operator"
        self.pre = {"I:1": {"state": "ready"}, "I:2": {"state": "written", "docnum": "RR0007", "ref": "IV2"}}
        self.months, self.moved, self.resolved, self.sources = [], [], [], ["I:1", "I:2"]
        self.extra = {}  # 资料行的其余字段（别月票带 other_month）
        tasks = _module("pearnly_core.express_operator.tasks", RESULT_UNKNOWN="push.result_unknown",
                        read=lambda name: {"company": "CO1", "period": self.now["period"], "status": "preparing", "session_id": "S1"})
        tasks.waiting_documents = lambda: []
        self.noted = {}  # 记到代录任务上的「已入账」答案
        tasks.choose_entered = lambda name, chosen: self.noted.setdefault(name, {}).update(chosen)
        self.tickets = {}  # {单: 键}：键相同是同一张票
        products = _module("pearnly_core.express_operator.products",
                           names_tickets=lambda: bool(self.tickets),
                           tickets=lambda company, ids: {d: {"key": self.tickets[d], "ref": "IV-" + self.tickets[d]} for d in ids if d in self.tickets},
                           written=lambda company, ids: [{"doc_id": d, **self.pre[d]} for d in ids if self.pre.get(d, {}).get("state") == "written"],
                           sources=lambda company, period, offset, limit: {
                               "documents": [{"doc_id": d, "kind": "purchase", **self.extra.get(d, {})} for d in self.sources]
                               if offset == 0 else [],
                               "next_offset": None},
                           precheck=lambda company, ids: {"documents": [{"doc_id": d, **self.pre.get(d, {"state": "ready"})} for d in ids]},
                           elsewhere=lambda company, period: list(self.months),
                           computer_words=lambda company, user: "", unavailable=lambda company, user: UNAVAILABLE.get(company, ""),
                           resolve=lambda company, doc_id, entered: self.resolved.append((doc_id, entered)) or {"ok": True})
        api = sys.modules["pearnly_core.express_operator.api"]
        api.SOURCES_MAX, api.BATCH_MAX = 1000, 200
        api._own = lambda task: set()
        api.precheck = lambda company, ids, task="": {"targets": [{"account_set_title": "T.8", "count": len(ids)}]}
        sys.modules["pearnly_core.express_operator"].tasks = tasks
        sys.modules["pearnly_core.express_operator"].products = products
        sys.modules["pearnly_core.express_operator"].api = api
        sessions = sys.modules["pearnly_core.assistant.sessions"]
        sessions.SESSION = "Pearnly Assistant Session"

        def move(session, project, period="", scope=""):
            self.moved.append(period)
            self.now["period"] = period
            return {"period": period}

        sessions.move = move
        frappe.db.get_value = lambda doctype, filters, fields=None, as_dict=False: {"project": "CO1", "project_scope": ""}
        from pearnly_core.express_operator import guide_start
        self.guide_start = guide_start

    def test_a_month_of_as_many_documents_as_the_list_allows_fits_on_the_one_start_card(self):
        # 12-23 实验栈：合卡那一道只容 500 张，501–1000 张的月份开始卡一直转圈
        self.assertEqual((c.MAX_DOCUMENTS, documents.OPERATOR_DOCS_MAX), (1000, 1000))
        merged = c.merge([{"doc_id": f"I:{n}", "items": []} for n in range(documents.OPERATOR_DOCS_MAX)])
        self.assertEqual(len(merged["ready"]), documents.OPERATOR_DOCS_MAX)
        self.assertGreaterEqual(c.MAX_ANSWERS, documents.OPERATOR_DOCS_MAX)

    def test_the_head_follows_what_this_person_may_enter_when_there_is_nothing_yet(self):
        # 12-22：采购、销售各看各的权限；还没有单时原来一律按采购开，只勾了销售的人整张开始卡会打不开
        from unittest import mock

        from pearnly_core.assistant.guide import registry
        for offered, rows, business in ((["purchase", "sales"], [], "purchase"), (["sales"], [], "sales"), (["purchase"], [], "purchase"),
                                        (["purchase", "sales"], [{"kind": "sales"}], "sales"),
                                        (["purchase", "sales"], [{"kind": "sales"}, {"kind": "purchase"}], "purchase")):
            with mock.patch.object(registry, "offered", lambda offered=offered: {"operator": offered}):
                self.assertEqual(self.guide_start._business(rows), business, (offered, rows))

    def test_one_card_asks_again_or_skip_for_a_written_ticket_before_the_write_questions(self):
        found = self.guide_start.start("TK1")
        kinds = [q["kind"] for q in found["card"]["questions"]]
        self.assertEqual(kinds, ["operator_again", "payment"])  # 代录自己的题在前，写账判定的题在后，同一张卡
        again = found["card"]["questions"][0]
        self.assertEqual((again["docs"], again["tier"], again["preselected"]), (["I:2"], "whether", ""))
        self.assertEqual(found["operator"]["targets"][0]["account_set_title"], "T.8")
        pay = found["card"]["questions"][1]
        found = self.answer_card(found["run"], [{"key": again["key"], "value": "again"},
                                                {"key": pay["key"], "value": "credit"}])
        self.assertEqual(found["stage"], documents.REVIEW)
        found = run.confirm(found["run"], found["version"], found["review"]["seen"])
        self.assertEqual(HANDED, [("CO1", "TK1", ["I:1", "I:2"])])
        self.assertEqual(self.confirmed, [])

    def other_month_card(self, value):
        """P4 11-24：本人放进这次代录、票面不是任务月份的（资料行带 other_month）先问一题「票面 X 月 · 本对话 Y 月」，不预选；
        本次不录的不交，照录的照交（答过不再问）。原来 ERP 不问就交、Cowork 交不进（整批「请求无效」）。"""
        self.pre = {}
        self.extra = {"I:2": {"other_month": "2026-10", "ref": "IV2"}}
        found = self.guide_start.start("TK1")
        other, *rest = found["card"]["questions"]
        self.assertEqual((other["kind"], other["docs"], other["preselected"], [o["code"] for o in other["options"]]),
                         ("operator_other", ["I:2"], "", ["follow", "skip"]))
        self.assertEqual(other["title_params"], {"label": "IV2", "month": "2026-10", "period": self.now["period"]})
        # 翻译过（替身没有译文时标题落回单号、选项落回码；真站点是「票面 X · 本对话 Y」与两项选项字）
        self.assertEqual((other["title"], [o["label"] for o in other["options"]]), ("IV2", ["follow", "skip"]))
        found = self.answer_card(found["run"], [{"key": other["key"], "value": value},
                                                *({"key": q["key"], "value": "cash"} for q in rest)])
        self.assertEqual(found["stage"], documents.REVIEW)  # 答过的不再问
        run.confirm(found["run"], found["version"], found["review"]["seen"])
        return HANDED[-1][2]

    def test_a_ticket_of_another_month_left_out_this_time_is_not_handed_in(self):
        self.assertEqual(self.other_month_card("skip"), ["I:1"])

    def test_a_ticket_of_another_month_entered_by_its_date_is_handed_in(self):
        self.assertEqual(self.other_month_card("follow"), ["I:1", "I:2"])

    def test_a_ticket_of_another_month_put_in_from_the_menu_of_an_operator_conversation_is_asked_too(self):
        """代录对话里按菜单交的票（不是开始卡那种运行）同样先问；直写对话不问。"""
        self.pre = {}
        self.extra = {"I:1": {"other_month": "2026-10", "ref": "IV1"}}
        sessions = sys.modules["pearnly_core.assistant.sessions"]
        owned = sessions.owned
        self.addCleanup(setattr, sessions, "owned", owned)
        sessions.owned = lambda session_id: {"session_id": session_id, "operator_task": "TK1"}
        found = run.start("S1", "purchase", doc_ids=["I:1"])
        self.assertEqual([q["kind"] for q in found["card"]["questions"]][:1], ["operator_other"])
        sessions.owned = lambda session_id: {"session_id": session_id, "operator_task": ""}
        found = run.start("S1", "purchase", doc_ids=["I:1"])
        self.assertNotIn("operator_other", [q["kind"] for q in found["card"]["questions"]])

    def put_in(self, *doc_ids):
        """在代录对话里交的票（不是开始前那张卡）。"""
        sessions = sys.modules["pearnly_core.assistant.sessions"]
        self.addCleanup(setattr, sessions, "owned", sessions.owned)
        sessions.owned = lambda session_id: {"session_id": session_id, "operator_task": "TK1"}
        return run.start("S1", "purchase", doc_ids=list(doc_ids))

    def test_a_ticket_already_entered_put_in_the_conversation_is_asked_like_on_the_start_card(self):
        # D-24，用户 12-23「也问一句，两个入口保持一致」：同一道题、同两个选项、不预选、每张一题；没重复的票照常走
        self.pre["I:2"]["ref"] = "IV2"
        listed = next(q for q in self.guide_start.start("TK1")["card"]["questions"] if q["kind"] == "operator_again")
        found = self.put_in("I:1", "I:2")
        asked = next(q for q in found["card"]["questions"] if q["kind"] == "operator_again")
        self.assertEqual(asked, listed)
        self.assertEqual((asked["docs"], asked["preselected"], asked["title_params"]["label"], asked["detail"]), (["I:2"], "", "IV2", "RR0007"))
        self.assertEqual([o["code"] for o in asked["options"]], ["skip", "again"])

    def test_fetching_the_card_does_not_run_the_whole_precheck_again(self):
        """12-23 量过：200 张时整套预检让取一次卡从 1.2 秒变 3–5 秒。对话里交票只问「是不是已写进账本」。"""
        products = sys.modules["pearnly_core.express_operator"].products
        products.precheck = lambda company, ids: self.fail("whole precheck on every card")
        found = self.put_in("I:1", "I:2")
        self.assertEqual([q["docs"] for q in found["card"]["questions"] if q["kind"] == "operator_again"], [["I:2"]])

    def answer_again(self, value):
        words = {"guide.reason.already_entered": "已入账", "guide.reason.held": "待选择"}
        saved = frappe._
        frappe._ = lambda text: words.get(text, saved(text))
        self.addCleanup(setattr, frappe, "_", saved)
        handed = []
        api = sys.modules["pearnly_core.express_operator.api"]
        self.addCleanup(setattr, api, "hand_in", api.hand_in)
        api.hand_in = lambda company, task, doc_ids, again=None, book=None, since=None: handed.append((list(doc_ids), list(again or ()))) or {"results": [
            {"doc_id": d, "status": "queued"} for d in doc_ids]}
        found = self.put_in("I:1", "I:2")
        rows = [{"key": q["key"], "value": value} if q["kind"] == "operator_again" else {"key": q["key"], "value": "cash"}
                for q in found["card"]["questions"] if value or q["kind"] != "operator_again"]
        found = self.answer_card(found["run"], rows)
        self.assertEqual(found["stage"], documents.REVIEW)
        done = run.confirm(found["run"], found["version"], found["review"]["seen"])
        return found["review"], done, handed

    def test_enter_again_writes_it_with_the_others(self):
        review, _done, handed = self.answer_again("again")
        self.assertEqual((review["held"], handed), ([], [(["I:1", "I:2"], ["I:2"])]))

    def test_skip_or_no_answer_leaves_only_that_ticket_out_and_says_which(self):
        for value in ("skip", ""):
            with self.subTest(value=value):
                review, done, handed = self.answer_again(value)
                self.assertEqual([(g["reason"], g["text"], g["docs"]) for g in review["held_reasons"]],
                                 [("held", "IV2 · 待选择 · RR0007", ["I:2"])])
                self.assertEqual(handed, [(["I:1"], [])])
                row = next(row for row in done["result"]["rows"] if row["doc_id"] == "I:2")
                self.assertEqual((row["status"], row["reason_text"], row["docnum"]), ("held", "已入账", "RR0007"))
                self.setUp()

    def test_a_ticket_left_out_can_be_asked_again_from_the_review(self):
        found = self.put_in("I:1", "I:2")
        found = self.answer_card(found["run"], [{"key": q["key"], "value": "skip" if q["kind"] == "operator_again" else "cash"}
                                                for q in found["card"]["questions"]])
        found = run.reopen(found["run"], run.HELD_KEY, found["version"])
        self.assertEqual([q["kind"] for q in found["card"]["questions"]], ["operator_again"])

    def several(self, count=3):
        """已写进账本的 ``count`` 张（I:2 起）加一张没写过的 I:1；回全部单号。"""
        for index in range(2, count + 2):
            doc_id = f"I:{index}"
            self.pre[doc_id] = {"state": "written", "docnum": f"RR000{index}", "ref": f"IV{index}"}
            self.items[doc_id], self.directions[doc_id] = [dict(PAY)], "purchase"
            self.faces[doc_id], self.row_version[doc_id] = {"doc_no": f"IV{index}", "total": "107.00"}, 1
        self.sources = ["I:1", *(f"I:{index}" for index in range(2, count + 2))]
        return list(self.sources)

    def again_of(self, found):
        return [q for q in found["card"]["questions"] if q["kind"].startswith("operator_again")]

    def answer_several(self, found, whole, each=None):
        """总题答 ``whole``，每张那题照 ``each``（{单: 值}）；别的题照现金。"""
        rows = []
        for q in found["card"]["questions"]:
            value = whole if q["kind"] == "operator_again_all" else (each or {}).get(q["docs"][0], "") if q["kind"] == "operator_again" else "cash"
            rows += [{"key": q["key"], "value": value}] if value else []
        return self.answer_card(found["run"], rows)

    def test_several_tickets_already_entered_are_asked_once_for_all_or_one_by_one_in_both_entrances(self):
        # 用户 12-23「合并和逐张做成可选」：两张起前面加总题；逐张那几题等总题答「逐张选择」才出
        docs = self.several(3)
        listed, asked = self.again_of(self.guide_start.start("TK1")), self.again_of(self.put_in(*docs))
        self.assertEqual(listed, asked)
        whole, *each = asked
        self.assertEqual((whole["kind"], whole["docs"], whole["preselected"], [o["code"] for o in whole["options"]]),
                         ("operator_again_all", ["I:2", "I:3", "I:4"], "", ["skip", "again", "each"]))
        self.assertEqual(whole["title_params"]["label"], "IV2 · RR0002、IV3 · RR0003、IV4 · RR0004")
        self.assertEqual([(q["docs"], q["when"], q["detail"]) for q in each],
                         [([f"I:{n}"], {"key": whole["key"], "value": "each"}, f"RR000{n}") for n in (2, 3, 4)])

    def test_two_of_the_same_ticket_or_one_still_queued_are_asked_in_both_entrances(self):
        # D-209：一起交的几张里有两张相同、或另一张还在排队，原来都不问，直接写出第二张；标题照实，不说「已入账」
        docs = self.several(2)
        self.pre["I:2"], self.pre["I:3"] = {"state": "ready"}, {"state": "written", "docnum": "", "ref": "IV3", "reason": "already_queued"}
        self.tickets = {"I:1": "A", "I:2": "A", "I:3": "B"}
        asked = self.again_of(self.put_in(*docs))
        self.assertEqual(self.again_of(self.guide_start.start("TK1")), asked)
        self.assertEqual([(q["docs"], q["title_key"]) for q in asked],
                         [(["I:2", "I:3"], "guide.q.operator_twin"), (["I:2"], "guide.q.operator_twin"), (["I:3"], "guide.q.operator_twin")])
        found = self.answer_several(self.put_in(*docs), "each", {"I:2": "again", "I:3": "skip"})
        self.assertEqual(found["review"]["held"], ["I:3"])
        run.confirm(found["run"], found["version"], found["review"]["seen"])
        self.assertEqual(HANDED[-1][2], ["I:1", "I:2"])

    def test_one_ticket_already_entered_has_no_question_for_all(self):
        asked = self.again_of(self.put_in(*self.several(1)))
        self.assertEqual([(q["kind"], "when" in q) for q in asked], [("operator_again", False)])

    def test_more_than_five_say_how_many_are_not_listed_and_each_still_has_its_own_question(self):
        whole, *each = self.again_of(self.put_in(*self.several(7)))
        self.assertTrue(whole["title_params"]["label"].endswith("IV6 · RR0006、guide.more_documents"))
        self.assertEqual((whole["count"], len(each)), (7, 7))

    def test_all_left_out_or_all_entered_again_is_one_answer(self):
        docs = self.several(3)
        for value, held, again in (("skip", docs[1:], []), ("again", [], docs[1:])):
            with self.subTest(value=value):
                found = self.answer_several(self.put_in(*docs), value)
                self.assertEqual((found["stage"], found["review"]["held"]), (documents.REVIEW, held))  # 每张那题不再追问
                run.confirm(found["run"], found["version"], found["review"]["seen"])
                self.assertEqual(HANDED[-1][2], [doc for doc in docs if doc not in held])
                self.assertEqual(documents.state(self.docs[found["run"]]).get("again") or [], again)

    def test_answers_on_the_guide_card_are_kept_on_the_task_so_the_start_card_does_not_ask_again(self):
        docs = self.several(3)
        self.answer_several(self.put_in(*docs), "each", {"I:2": "again", "I:3": "skip"})
        self.assertEqual(self.noted, {"TK1": {"I:2": "again", "I:3": "skip"}})  # 没答的 I:4 不记，开始前卡照问

    def test_one_by_one_takes_each_answer_and_leaves_the_unanswered_out(self):
        docs = self.several(3)
        found = self.answer_several(self.put_in(*docs), "each", {"I:2": "again", "I:3": "skip"})
        self.assertEqual((found["stage"], found["review"]["held"]), (documents.REVIEW, ["I:3", "I:4"]))
        self.assertEqual([g["text"] for g in found["review"]["held_reasons"]][0].split(" · ")[0], "IV3")

    def test_an_answer_for_all_is_not_overridden_by_single_answers_sent_with_it(self):
        docs = self.several(2)
        found = self.answer_several(self.put_in(*docs), "skip", {"I:2": "again"})
        self.assertEqual(found["review"]["held"], ["I:2", "I:3"])

    def test_a_ticket_entered_while_the_card_is_open_is_not_covered_by_the_earlier_answer(self):
        docs = self.several(3)
        self.pre["I:4"] = {"state": "ready"}
        found = self.put_in(*docs)
        before = self.again_of(found)[0]
        self.pre["I:4"] = {"state": "written", "docnum": "RR0004", "ref": "IV4"}  # 别处刚写进账本
        found = self.answer_card(found["run"], [{"key": before["key"], "value": "again"}])
        self.assertEqual(found["stage"], documents.ASKING)
        self.assertEqual(self.again_of(found)[0]["docs"], ["I:2", "I:3", "I:4"])
        self.assertFalse(documents.state(self.docs[found["run"]]).get("again"))

    def test_several_left_out_are_asked_again_the_same_way_from_the_review(self):
        docs = self.several(2)
        found = self.answer_several(self.put_in(*docs), "skip")
        found = run.reopen(found["run"], run.HELD_KEY, found["version"])
        self.assertEqual([q["kind"] for q in found["card"]["questions"]], ["operator_again_all", "operator_again", "operator_again"])
        found = self.answer_several(found, "again")
        self.assertEqual((found["stage"], found["review"]["held"]), (documents.REVIEW, []))

    def test_a_ticket_with_broken_data_does_not_close_the_card_for_the_others(self):
        products = sys.modules["pearnly_core.express_operator"].products
        check = products.written
        self.addCleanup(setattr, products, "written", check)

        def written(company, ids):
            if "I:1" in ids:
                raise ArithmeticError("abc")
            return check(company, ids)

        products.written = written
        with mock.patch.object(frappe, "log_error", lambda **kw: None, create=True), \
                mock.patch.object(frappe, "get_traceback", lambda *a, **k: "tb", create=True), \
                mock.patch.object(frappe, "clear_messages", lambda: None, create=True):
            found = self.put_in("I:1", "I:2")
        self.assertEqual([q["docs"] for q in found["card"]["questions"] if q["kind"] == "operator_again"], [["I:2"]])

    def test_a_direct_conversation_does_not_ask(self):
        sessions = sys.modules["pearnly_core.assistant.sessions"]
        self.put_in("I:1")
        sessions.owned = lambda session_id: {"session_id": session_id, "operator_task": ""}
        found = run.start("S1", "purchase", doc_ids=["I:1", "I:2"])
        self.assertNotIn("operator_again", [q["kind"] for q in found["card"]["questions"]])

    def test_a_written_ticket_left_as_skip_is_not_handed_in(self):
        found = self.guide_start.start("TK1")
        again, pay = found["card"]["questions"]
        found = self.answer_card(found["run"], [{"key": again["key"], "value": "skip"}, {"key": pay["key"], "value": "cash"}])
        self.assertEqual(found["review"]["held"], ["I:2"])
        run.confirm(found["run"], found["version"], found["review"]["seen"])
        self.assertEqual(HANDED[-1][2], ["I:1"])

    def test_a_result_unknown_ticket_is_resolved_on_the_card(self):
        self.pre["I:2"] = {"state": "blocked", "reason": "push.result_unknown", "ref": "IV2"}
        found = self.guide_start.start("TK1")
        unknown = found["card"]["questions"][0]
        self.assertEqual(unknown["kind"], "operator_resolve")
        self.answer_card(found["run"], [{"key": unknown["key"], "value": "entered"}])
        self.assertEqual(self.resolved, [("I:2", True)])

    def test_a_direct_card_asks_the_same_question_and_holds_or_writes_by_the_answer(self):
        """用户 12-24：结果不明、原来那台电脑核不了的，直写引导卡与代录开始前那张卡同一道题；能核的（产品不给这个原因）不问。"""
        self.now["mode"] = "chat"
        saved = precheck_api.card
        self.addCleanup(setattr, precheck_api, "card", saved)
        state = {"I:2": "push.result_unknown", "I:1": "cc_desktop.result_unknown"}

        def card(company, ids, *args, **kwargs):
            found = saved(company, ids, *args, **kwargs)
            return {**found, "unknown": [{"doc_id": d, "reason": state[d], "ref": "IV-" + d[-1]} for d in ids if d in state],
                    "ready": [d for d in found.get("ready") or () if d not in state]}

        precheck_api.card = card
        for value in ("not_entered", "entered"):
            with self.subTest(value=value):
                self.resolved.clear()
                state["I:2"] = "push.result_unknown"
                found = run.start("S1", "purchase", doc_ids=["I:1", "I:2"])
                asked = [q for q in found["card"]["questions"] if q["kind"] == "operator_resolve"]
                self.assertEqual([(q["docs"], q["title_params"]["label"]) for q in asked], [(["I:2"], "IV-2")])
                self.answer_card(found["run"], [{"key": asked[0]["key"], "value": value}])
                self.assertEqual(self.resolved, [("I:2", value == "entered")])

    def test_an_empty_month_asks_for_another_month_and_reopens_the_card_there(self):
        self.sources, self.months = [], [{"month": "2026-08", "count": 25}, {"month": "2026-07", "count": 3}]
        found = self.guide_start.start("TK1")
        [month] = found["card"]["questions"]
        self.assertEqual([o["code"] for o in month["options"]], ["2026-08", "2026-07", "stay"])
        self.assertEqual(month["options"][0]["name"], "2026-08 · 25")
        self.sources = ["I:1"]
        found = self.answer_card(found["run"], [{"key": month["key"], "value": "2026-08"}])
        self.assertEqual(self.moved, ["2026-08"])
        self.assertEqual((found["period"], found["stage"]), ("2026-08", documents.ASKING))  # 按新月份重开的那次
        self.assertEqual(self.docs["RUN1"].status, run.EXPIRED)

    def traced(self):
        # 写与只读判定之间的提交（11-25 实验栈复现：Cowork 判定开头 `require_clean`，答「已入账」/ 改月份重开卡都被 PendingWrites 拒）
        trail, saved = [], frappe.db
        frappe.db = types.SimpleNamespace(commit=lambda: trail.append("commit"), rollback=lambda: trail.append("rollback"),
                                          get_value=saved.get_value)
        self.addCleanup(setattr, frappe, "db", saved)
        products = sys.modules["pearnly_core.express_operator"].products
        check = products.precheck
        products.precheck = lambda company, ids: trail.append("judge") or check(company, ids)
        self.addCleanup(setattr, products, "precheck", check)
        return trail

    def test_a_resolved_ticket_is_committed_before_the_card_is_judged_again(self):
        self.pre["I:2"] = {"state": "blocked", "reason": "push.result_unknown", "ref": "IV2"}
        found = self.guide_start.start("TK1")
        unknown = found["card"]["questions"][0]
        trail = self.traced()
        products = sys.modules["pearnly_core.express_operator"].products
        self.addCleanup(setattr, products, "resolve", products.resolve)
        products.resolve = lambda company, doc_id, entered: trail.append("resolve")
        record = documents.record
        documents.record = lambda *args, **kwargs: trail.append("record") or record(*args, **kwargs)
        self.addCleanup(setattr, documents, "record", record)
        self.answer_card(found["run"], [{"key": unknown["key"], "value": "entered"}])
        self.assertIn("record", trail, trail)
        self.assertIn("commit", trail[trail.index("resolve"):trail.index("record")], trail)

    def test_a_new_month_is_committed_before_the_card_reopens_and_judges(self):
        self.sources, self.months = [], [{"month": "2026-08", "count": 25}]
        found = self.guide_start.start("TK1")
        [month] = found["card"]["questions"]
        self.sources = ["I:1"]
        trail = self.traced()
        sessions = sys.modules["pearnly_core.assistant.sessions"]
        move = sessions.move
        sessions.move = lambda *args, **kwargs: trail.append("move") or move(*args, **kwargs)
        self.addCleanup(setattr, sessions, "move", move)
        end = run._end
        run._end = lambda *args, **kwargs: trail.append("end") or end(*args, **kwargs)
        self.addCleanup(setattr, run, "_end", end)
        self.answer_card(found["run"], [{"key": month["key"], "value": "2026-08"}])
        self.assertIn("judge", trail, trail)
        first_judge = trail.index("judge")
        self.assertIn("commit", trail[trail.index("move"):trail.index("end")], trail)
        self.assertIn("commit", trail[trail.index("end"):first_judge], trail)


class LedgerAnswerKept(unittest.TestCase):
    """11-19 回滚审计 P1：卡上选的本对话账套（``ledger.choose``）当场提交，再交产品记其余答案。产品判卡片「只是看」要回滚，
    没提交的账套会被冲掉：卡记下了这题不再问，单据却一直「账套未定」。"""

    def test_the_chosen_book_is_committed_before_the_product_records(self):
        trail = []
        ledger = sys.modules["pearnly_core.assistant.ledger"]
        saved = (ledger.choose, frappe.db, precheck_api.record)
        ledger.choose = lambda session, ledger_id, by="page": trail.append("choose") or {"status": "set"}
        frappe.db = types.SimpleNamespace(commit=lambda: trail.append("commit"), rollback=lambda: trail.append("rollback"))
        precheck_api.record = lambda company, doc_ids, rows, guided=False, assume=None: trail.append("record") or {"writable": list(doc_ids)}
        try:
            card = {"questions": [{"key": documents.LEDGER_PREFIX + "S1"}]}
            out = documents.record(card, "CO1", ["D1"], [{"key": documents.LEDGER_PREFIX + "S1", "value": "B2"}])
        finally:
            ledger.choose, frappe.db, precheck_api.record = saved
        self.assertEqual(out["writable"], ["D1"])
        self.assertEqual(trail, ["choose", "commit", "record"])


class ResultReasons(unittest.TestCase):
    """11-24（P3）：结果行缺文字的原因码按共用原因表补上（写入计划跳过的 not_found / account_period_mismatch 等原来没有字，卡上只有
    「已跳过」）；整次没办成的原因也带上。表里没有的码不造字。"""

    def test_rows_and_the_whole_run_get_the_reason_from_the_shared_table(self):
        words = {"guide.reason.not_found": "未找到", "guide.reason.account_period_mismatch": "期间不符"}
        saved = frappe._
        frappe._ = lambda text: words.get(text, text)
        try:
            stored = {"status": "failed", "reason": "not_found", "docs": ["D1", "D2", "D3"], "write": [],
                      "held": [{"doc_id": "D1", "reason": "account_period_mismatch"}, {"doc_id": "D2", "reason": "odd_code"},
                               {"doc_id": "D3", "reason": "not_found"}]}
            out = documents.result.__wrapped__({}, None, {}, stored)
        finally:
            frappe._ = saved
        self.assertEqual([(row["doc_id"], row.get("reason_text")) for row in out["rows"]],
                         [("D1", "期间不符"), ("D2", None), ("D3", "未找到")])
        self.assertEqual(out["reason_text"], "未找到")


class AnswerOnACardThatChanged(Base):
    """12-14 erpcowork（运行 8s34aovd9b）：题卡是每次现算的，出题到作答之间判定变了时，作答原来回 200 + 拒收（整卡键 answers）、
    版本不变、什么都不存，页面题卡也不显示拒收——卡原样、按钮点了不动、不说原因。三条分支都改为「卡变了」：版本 +1、不记答案，
    回此刻的卡，页面按新版本换卡接着走。"""

    def ask(self):
        name, found = self.to_card()
        return name, found, found["card"]["questions"][0]["key"]

    def test_the_run_is_no_longer_asking_when_the_answer_arrives(self):
        name, before, key = self.ask()
        for doc_id in self.doc_ids:   # 别处已定（例如记住了）：此刻全部已定，不再出题
            self.items[doc_id] = [{**i, "value": "cash", "source": c.REMEMBERED} for i in self.items[doc_id]]
        found = run.answer(name, {"answers": [{"key": key, "value": "credit"}]}, before["version"])
        self.assertEqual((found["outcome"], found["version"], found["stage"]), (run.CHANGED, before["version"] + 1, documents.REVIEW))
        self.assertEqual(self.recorded, [])

    def test_the_answer_is_not_on_the_card_as_it_is_now(self):
        name, before, key = self.ask()
        for doc_id in self.doc_ids:   # 题键变了（判定换了对象）
            self.items[doc_id] = [{**i, "subject": "someone else"} for i in self.items[doc_id]]
        found = run.answer(name, {"answers": [{"key": key, "value": "credit"}]}, before["version"])
        self.assertEqual((found["outcome"], found["version"]), (run.CHANGED, before["version"] + 1))
        self.assertNotIn("refused", found)
        self.assertNotEqual(found["card"]["questions"][0]["key"], key)   # 回的是此刻的卡
        self.assertEqual(self.recorded, [])

    def test_the_product_refuses_the_answer_against_the_card_as_it_is_now(self):
        name, before, key = self.ask()
        precheck_api.record = lambda company, doc_ids, answers, resume=False, guided=False, assume=None: {
            "errors": [{"key": key, "code": c.ERR_UNKNOWN_KEY}]}
        found = run.answer(name, {"answers": [{"key": key, "value": "credit"}]}, before["version"])
        self.assertEqual((found["outcome"], found["version"]), (run.CHANGED, before["version"] + 1))
        self.assertEqual(documents.state(self.docs[name])["asked"], [])   # 没记下这一轮

    def test_a_malformed_request_is_still_refused_without_moving_the_version(self):
        name, before, _key = self.ask()
        found = run.answer(name, {"answers": "not a list"}, before["version"])
        self.assertEqual((found["outcome"], found["version"]), (run.REFUSED, before["version"]))

    def test_an_answer_on_the_card_as_it_is_still_goes_through(self):
        name, before, key = self.ask()
        found = run.answer(name, {"answers": [{"key": key, "value": "credit"}]}, before["version"])
        self.assertEqual((found.get("outcome", ""), found["version"]), ("", before["version"] + 1))
        self.assertEqual(len(self.recorded), 1)


class AnswerThatLeavesATicketUnwritable(Base):
    """D-111（12-25 真机）：一张卡上两张没读到供应商的采购票，各问一道记录自己的题（仓库）。按暂答判，答了的那张就判成写不了
    （缺供应商）、它的题从卡上撤掉：点了甲的题消失、只剩乙，点了乙甲又回来；交上去这条答案「对不上此刻的卡」，一条不记，永远交不了。
    应有：答过的题留在卡上、照记；每道题只问一次；都答完交得上，写不了的那几张在复核卡上按原因留下。"""

    def setUp(self):
        super().setUp()
        self.items = {d: [{"kind": "payment", "subject": f"erp-intake-pay:purchase|{d}", "label": f"IV{d[-1]}",
                           "options": [{"code": "cash"}, {"code": "credit"}]}] for d in self.doc_ids}
        self.no_party = set(self.doc_ids)   # 这几张定了记录自己的题以后，判出缺供应商写不了

    def card(self, company, doc_ids, hint="", assume=None):
        # 定了哪一类就判得出缺供应商（默认记录自己的题 = 付款；``falls_on = "account"``：要到依赖题科目定了才判得出）
        kind = getattr(self, "falls_on", "")
        settled = {d for d in doc_ids if any(not kind or r["kind"] == kind for r in (assume or {}).get(d) or ())
                   or any(i.get("source") == c.REMEMBERED and (not kind or i["kind"] == kind) for i in self.items[d])}
        self.not_writable = {d: "partial_fields" for d in settled if d in self.no_party}
        return super().card(company, doc_ids, hint, assume)

    def keys(self, card):
        return sorted(q["key"] for q in card["questions"])

    def test_the_answered_question_stays_on_the_card_and_both_answers_go_through_together(self):
        name, found = self.to_card()
        first, second = sorted(found["card"]["questions"], key=lambda q: q["key"])
        both = self.keys(found["card"])
        # 点了甲：甲那道题还在（不跳），乙照旧在
        peeked = run.peek(name, {"answers": [{"key": first["key"], "value": "cash"}]}, self.docs[name].version)
        self.assertEqual(self.keys(peeked["card"]), both)
        answers = [{"key": first["key"], "value": "cash"}, {"key": second["key"], "value": "credit"}]
        self.assertEqual(self.keys(run.peek(name, {"answers": answers}, self.docs[name].version)["card"]), both)
        # 两道都答了交上去：一次记下两条，进复核，两张按写不了的原因留下，不再出题
        done = self.answer_card(name, answers)
        self.assertNotIn("outcome", done)
        self.assertEqual(done["stage"], documents.REVIEW)
        self.assertEqual([sorted(a["key"] for a in r["answers"]) for r in self.recorded if r["guided"]], [both])
        self.assertEqual(sorted(done["review"]["held"]), sorted(self.doc_ids))
        self.assertEqual([(g["reason"], sorted(g["docs"])) for g in done["review"]["held_reasons"]],
                         [("not_writable", sorted(self.doc_ids))])

    def test_answering_one_of_them_records_it_instead_of_bringing_the_card_back(self):
        # 只答甲就交（共用口径：卡上出过、这次没点的题不再追问）：甲照记、按写不了的原因留下；乙按没答留下，不当成「卡变了」整卡重来
        name, found = self.to_card()
        first, second = sorted(found["card"]["questions"], key=lambda q: q["key"])
        done = self.answer_card(name, [{"key": first["key"], "value": "cash"}])
        self.assertNotIn("outcome", done)
        self.assertEqual(done["stage"], documents.REVIEW)
        self.assertEqual([[a["key"] for a in r["answers"]] for r in self.recorded if r["guided"]], [[first["key"]]])
        self.assertEqual([(g["reason"], g["docs"]) for g in done["review"]["held_reasons"]],
                         [("not_writable", first["docs"]), ("held", second["docs"])])

    def test_a_ticket_that_stays_writable_under_its_answer_still_gets_its_dependent_question_on_the_same_card(self):
        # 只有甲缺供应商：乙按暂答照旧判出依赖题（科目）、同卡补出；甲那道题照旧留着
        self.no_party, self.second_round = {"I:1"}, True
        name, found = self.to_card()
        first, second = sorted(found["card"]["questions"], key=lambda q: q["key"])
        peeked = run.peek(name, {"answers": [{"key": first["key"], "value": "cash"}, {"key": second["key"], "value": "cash"}]},
                          self.docs[name].version)
        self.assertEqual(sorted(q["kind"] for q in peeked["card"]["questions"]), ["account", "payment", "payment"])


    def test_a_dependent_answer_that_makes_the_ticket_unwritable_keeps_the_dependent_question_on_the_card(self):
        # 审查（12-25）：源题答了照旧可写、冒出依赖题（科目），依赖题答了才判成写不了：依赖题也留在卡上、交得上
        self.second_round, self.falls_on, self.no_party, self.doc_ids = True, "account", {"I:1"}, ["I:1"]
        name, found = self.to_card()
        pay = found["card"]["questions"][0]
        version = self.docs[name].version
        account = next(q for q in run.peek(name, {"answers": [{"key": pay["key"], "value": "cash"}]}, version)["card"]["questions"]
                       if q["kind"] == "account")
        answers = [{"key": pay["key"], "value": "cash"}, {"key": account["key"], "value": "51-01"}]
        self.assertEqual(sorted(q["key"] for q in run.peek(name, {"answers": answers}, version)["card"]["questions"]),
                         sorted([pay["key"], account["key"]]))
        done = self.answer_card(name, answers)
        self.assertNotIn("outcome", done)
        self.assertEqual(done["stage"], documents.REVIEW)
        self.assertEqual([sorted(a["key"] for a in r["answers"]) for r in self.recorded if r["guided"]],
                         [sorted([pay["key"], account["key"]])])


class ResultSaysWhyAtConfirm(unittest.TestCase):
    """12-14 线上实测 A / B：确定时产品说了这一张为什么没交（提交被拒「单位未定义」、开录前留下），结果卡事后按记录现状重推，
    提交回滚后推不出、或推成别的（「未选付款方式」、只写「已跳过」）。结果卡以确定那一刻的原因为准；交出去的照产品现状。"""

    def run_result(self, stored, rows):
        words = {"guide.reason.held": "待选择", "guide.reason.payment_undecided": ""}
        saved = frappe._
        frappe._ = lambda text: words.get(text, text)
        try:
            with mock.patch.object(documents, "_call", return_value={"rows": rows}):
                return documents.result.__wrapped__({"result": "x"}, None, {}, stored)
        finally:
            frappe._ = saved

    def test_direct_write_uses_the_reason_given_at_confirm(self):
        stored = {"status": "started", "docs": ["I:1", "I:2", "I:3"], "write": ["I:1", "I:2", "I:3"], "held": [],
                  "confirmed": {"docs": [{"doc_id": "I:1", "status": "failed", "reason_text": "单位「รีม」未定义"},
                                         {"doc_id": "I:2", "status": "queued", "document": "PO-2"},
                                         {"doc_id": "I:3", "status": "held", "reason": "payment_undecided",
                                          "reason_text": "未选付款方式"}]}}
        rows = [{"doc_id": "I:1", "status": "held"},   # 提交回滚：产品此刻推不出原因
                {"doc_id": "I:2", "status": "failed", "reason_text": "账本拒收"},
                {"doc_id": "I:3", "status": "held", "reason_text": "未选付款方式"}]
        out = self.run_result(stored, rows)
        self.assertEqual([(row["doc_id"], row["status"], row.get("reason_text")) for row in out["rows"]],
                         [("I:1", "failed", "单位「รีม」未定义"), ("I:2", "failed", "账本拒收"), ("I:3", "held", "未选付款方式")])

    def test_proxy_entry_uses_the_reason_of_a_ticket_not_handed_in(self):
        stored = {"status": "started", "docs": ["I:1", "I:2"], "write": ["I:1", "I:2"], "held": [],
                  "handed": {"results": [{"doc_id": "I:1", "status": "failed", "reason": "Unit is not defined"},
                                         {"doc_id": "I:2", "status": "failed", "reason": "odd_code"}]}}
        rows = [{"doc_id": "I:1", "status": "held"}, {"doc_id": "I:2", "status": "held"}]
        out = self.run_result(stored, rows)
        # 原因码表里没有的不把码上卡（同 ResultReasons）
        self.assertEqual([(row["status"], row.get("reason_text")) for row in out["rows"]],
                         [("failed", "Unit is not defined"), ("held", None)])

    def test_the_products_current_reason_wins_over_the_one_at_confirm(self):
        # 代录开录前没交成，之后在任务里答完重交、提交后停在别的原因上：以产品现状为准，不改成「未完成」
        stored = {"status": "started", "docs": ["I:1"], "write": ["I:1"], "held": [],
                  "handed": {"results": [{"doc_id": "I:1", "status": "failed", "reason": "Payment not chosen yet"}]}}
        out = self.run_result(stored, [{"doc_id": "I:1", "status": "held", "reason_text": "写入前要选"}])
        self.assertEqual([(row["status"], row["reason_text"]) for row in out["rows"]], [("held", "写入前要选")])

    def test_a_ticket_left_on_the_review_keeps_its_review_reason_on_the_result(self):
        # 12-14 拼车补验 P3：复核卡上写不了的那张（「已入账」）确定后一律记成「待选择」，结果卡写「待选择 · 已跳过」
        found = {c.NOT_WRITABLE: [{"doc_id": "I:2", "reason": "already_written", "reason_text": "已入账"}]}
        now = {"stage": documents.REVIEW, "doc_ids": ["I:1", "I:2", "I:3"], "review_docs": ["I:1"], "held": ["I:2", "I:3"],
               "found": found, "fill": False}
        words = {"guide.reason.held": "待选择", "guide.reason.not_writable": "无法写入"}
        saved = frappe._
        frappe._ = lambda text: words.get(text, text)
        try:
            with mock.patch.object(documents, "stage", return_value=now), \
                    mock.patch.object(documents, "_call", return_value={"rows": [{"doc_id": "I:1"}]}), \
                    mock.patch.object(documents, "_judge", return_value=({}, {})), \
                    mock.patch.object(_plan, "from_page", create=True, return_value={"status": "failed", "reason": "x"}):
                stored = documents.confirm.__wrapped__({"review": "r"}, None, {"session": "S1", "company": "CO1"}, "c")
        finally:
            frappe._ = saved
        self.assertEqual(stored["held"], [{"doc_id": "I:2", "reason": "not_writable", "reason_text": "已入账"},
                                          {"doc_id": "I:3", "reason": "held", "reason_text": "待选择"}])
        out = self.run_result({**stored, "status": "started"}, [])
        self.assertEqual([(row["doc_id"], row["status"], row.get("reason_text")) for row in out["rows"]],
                         [("I:2", "held", "已入账"), ("I:3", "held", "待选择")])

    def test_proxy_entry_says_why_a_ticket_was_skipped_when_handed_in(self):
        # 12-14 拼车补验 P4：同一张票已写进账本，代录交单跳过（handed.skipped already_entered），结果卡只写「已跳过」
        stored = {"status": "started", "docs": ["I:1", "I:2"], "write": ["I:1", "I:2"], "held": [],
                  "handed": {"results": [{"doc_id": "I:1", "status": "queued"}],
                             "skipped": [{"doc_id": "I:2", "reason": "already_entered"}]}}
        saved = frappe._
        frappe._ = lambda text: {"guide.reason.already_entered": "已入账"}.get(text, text)
        try:
            with mock.patch.object(documents, "_call", return_value={"rows": [{"doc_id": "I:1", "status": "queued"},
                                                                              {"doc_id": "I:2", "status": "held"}]}):
                out = documents.result.__wrapped__({"result": "x"}, None, {}, stored)
        finally:
            frappe._ = saved
        self.assertEqual([(row["status"], row.get("reason_text")) for row in out["rows"]], [("queued", None), ("held", "已入账")])

    def test_documents_the_background_has_not_handed_in_yet_show_as_queued_and_the_card_keeps_reading(self):
        """代录一次交几百张：后几批由后台接着交，还没轮到的产品那边没有这一件、会说「没推过」。结果卡写排队、页面接着刷新；轮到以后照现状。"""
        ids = [f"I:{n}" for n in range(300)]
        stored = {"status": "started", "mode": "operator", "docs": ids, "write": ids, "held": [],
                  "handed": {"batch": "TK1", "results": [{"doc_id": d, "status": "sent" if n < 200 else "handing_in"} for n, d in enumerate(ids)]}}
        rows = [{"doc_id": "I:0", "status": "entered", "docnum": "RR1"},
                *({"doc_id": d, "status": "queued" if n < 200 else "held"} for n, d in enumerate(ids) if n)]
        asked, left = [], set(ids[220:])                 # 已又交了 20 张
        handing = types.SimpleNamespace(handing=lambda task, late: asked.append((task, len(late))) or left & set(late))
        with mock.patch.object(sys.modules["pearnly_core.express_operator"], "tasks", handing, create=True), \
                mock.patch.dict(sys.modules, {"pearnly_core.express_operator.tasks": handing}), \
                mock.patch.object(documents, "_call", lambda path, ctx, wanted: {"rows": [dict(row) for row in rows], "wait": False}):
            found = documents.result.__wrapped__(PURCHASE, Doc(session_id="S1"), {}, stored)
            by = {row["doc_id"]: row["status"] for row in found["rows"]}
            self.assertEqual((asked, len(by), by["I:0"]), ([("TK1", 100)], 300, "entered"))
            self.assertEqual({by[d] for d in left}, {"queued"})
            self.assertEqual({by[d] for d in ids[200:220]}, {"held"})
            self.assertTrue(found["wait"])
            left.clear()                                 # 都轮到了：照产品说的，不再为它们刷新
            found = documents.result.__wrapped__(PURCHASE, Doc(session_id="S1"), {}, stored)
            self.assertEqual(({row["status"] for row in found["rows"][200:]}, found["wait"]), ({"held"}, False))

    def test_a_skipped_ticket_says_which_document_it_is_and_its_number_in_the_ledger(self):
        # D-24：同一张票再交，结果行只写「单据 · 已入账 · 已跳过」，看不出是哪张
        def product(hook, ctx, doc_ids):
            return {"rows": [{"doc_id": doc_id, "status": "held", "doc_no": f"IV-{doc_id[-1]}"} for doc_id in doc_ids]}
        stored = {"status": "started", "docs": ["I:1", "I:2", "I:3"], "write": ["I:1"],
                  "held": [{"doc_id": "I:2", "reason": "already_entered", "docnum": "RR0000684"}, {"doc_id": "I:3", "reason": "held"}],
                  "handed": {"results": [], "skipped": [{"doc_id": "I:1", "reason": "already_entered", "docnum": "RR0000685"}]}}
        with mock.patch.object(documents, "_call", side_effect=product):
            out = documents.result.__wrapped__({"result": "x"}, None, {}, stored)
        self.assertEqual([(row["doc_no"], row.get("docnum"), row["status"]) for row in out["rows"]],
                         [("IV-1", "RR0000685", "held"), ("IV-2", "RR0000684", "held"), ("IV-3", None, "held")])

    def test_a_product_sentence_on_an_unwritable_fact_is_what_the_card_says(self):
        # 12-14 拼车补验 P2：缺单号（low_confidence:invoice_no_missing）共用表里没有，复核卡只剩「无法写入」；产品给的那句照用
        saved = frappe._
        frappe._ = lambda text: {"guide.reason.not_writable": "无法写入"}.get(text, text)
        try:
            groups = documents._held_reasons({c.NOT_WRITABLE: [
                {"doc_id": "I:1", "reason": "low_confidence:invoice_no_missing", "reason_text": "部分字段无法确认"},
                {"doc_id": "I:2", "reason": "low_confidence:invoice_no_missing"}]}, ["I:1", "I:2"])
            lines = documents._fact_lines({c.NOT_WRITABLE: [{"doc_id": "I:1", "reason": "x_y", "reason_text": "部分字段无法确认"}]})
        finally:
            frappe._ = saved
        self.assertEqual([(group["text"], group["docs"]) for group in groups], [("部分字段无法确认", ["I:1"]), ("无法写入", ["I:2"])])
        self.assertEqual(lines, {c.NOT_WRITABLE: ["I:1 · 部分字段无法确认"]})
        self.assertEqual(c._fact({"reason": "x_y", "reason_text": "部分字段无法确认"}, "I:1")["reason_text"], "部分字段无法确认")

    def test_a_single_word_reason_is_kept_and_a_code_is_not_shown(self):
        self.assertEqual(documents._said("invalid"), "invalid")
        self.assertEqual(documents._said("partial_saved"), "")


class FactLines(unittest.TestCase):
    """12-04 拼车 O2：问账套那张卡上同时有一张「没有账套」写不了的单——服务端把判定的事实对象 {doc_id, reason, ref, party} 原样放进
    card.facts，页面把对象当文字渲染、整页崩（React #31）。约定（`lib/guide-run.ts`）是「带原因的那句、已翻译」：拼成「单号 · 原因」。"""

    def test_facts_go_to_the_page_as_one_translated_line_each(self):
        words = {"guide.reason.account_set_missing": "没有账套", "guide.reason.waiting_for_computer": "等电脑"}
        saved = frappe._
        frappe._ = lambda text: words.get(text, text)
        try:
            lines = documents._fact_lines({
                "not_writable": [{"doc_id": "P:PUR-1", "reason": "express.account_set_missing", "ref": "HP001", "party": "ABC"},
                                 {"doc_id": "P:PUR-2", "reason": "ตัวอย่าง已翻好的一句", "ref": "", "party": ""},
                                 {"doc_id": "P:PUR-1", "reason": "express.account_set_missing", "ref": "HP001", "party": "ABC"}],
                "waiting": [{"doc_id": "S:SD-1", "reason": "", "ref": "IV9"}], "unknown": [], "odd": ["已经是文字"]})
        finally:
            frappe._ = saved
        self.assertEqual(lines, {"not_writable": ["HP001 · 没有账套", "P:PUR-2 · ตัวอย่าง已翻好的一句"],
                                 "waiting": ["IV9 · 等电脑"], "odd": ["已经是文字"]})
        self.assertTrue(all(isinstance(line, str) for group in lines.values() for line in group))

    def test_the_asking_card_and_the_review_hand_lines_not_objects(self):
        import inspect

        source = inspect.getsource(documents.view)
        self.assertIn('out["card"]["facts"] = _fact_lines(now["card"]["facts"])', source)
        self.assertIn("return _fact_lines(", inspect.getsource(documents._facts))


class Declaration(unittest.TestCase):
    def test_a_documents_guide_names_all_six_product_functions_or_none(self):
        self.assertEqual(declaration.problems(PURCHASE), [])
        partial = {**PURCHASE}
        partial.pop("edit")
        self.assertTrue(any("names all of" in text for text in declaration.problems(partial)))
        menu_only = {key: value for key, value in PURCHASE.items() if key not in declaration.DOCUMENT_HOOKS}
        self.assertEqual(declaration.problems(menu_only), [])
        self.assertTrue(any("for documents guides" in text for text in declaration.problems(
            {**menu_only, "source": "chat", "steps": [], "intake": "app.intake"})))
        self.assertTrue(any("has no edit" in text for text in declaration.problems(
            {**menu_only, "source": "chat", "steps": [], "edit": "app.edit"})))
        self.assertIn("app.intake", declaration.paths(PURCHASE))

    def test_a_menu_only_documents_guide_cannot_start_on_the_page(self):
        base = Base("run")
        base.setUp()
        try:
            ATTRS["app.GUIDES"] = [{key: value for key, value in PURCHASE.items() if key not in declaration.DOCUMENT_HOOKS}]
            self.assertRaises(ValueError, run.start, "S1", "purchase")
        finally:
            base.tearDown()


class SameConversation(Base):
    """守门（11-23 Cowork 直写销售：卡上判「可写」不出付款 / 收入科目题，确定后在对话里推送却「要人选」被跳过）：documents 源出题、
    开始前核单、记答案、复核、确定时的判定与写入，全在这次引导的那段对话里做（`assistant.guided.within`），同一口径；页面接口
    不是工具调用，不靠调用方带对话。出了这几步不留对话（不串到别的请求）。"""

    def setUp(self):
        super().setUp()
        self.seen = []

        def spy(label, fn):
            def wrapped(*args, **kwargs):
                self.seen.append((label, (frappe.local.pearnly_assistant or {}).get("session_id")))
                return fn(*args, **kwargs)
            return wrapped

        precheck_api.card = spy("card", precheck_api.card)
        precheck_api.record = spy("record", precheck_api.record)
        precheck_api.search = spy("search", lambda company, doc_id, kind, txt, start, page_length: {"options": [], "more": False})
        _plan._judge = spy("judge", _plan._judge)
        _plan.from_page = spy("plan", _plan.from_page)
        ATTRS["app.confirm"] = spy("confirm", ATTRS["app.confirm"])
        ATTRS["app.review"] = spy("review", ATTRS["app.review"])

    def test_every_judgement_of_a_page_driven_run_happens_in_the_run_conversation(self):
        name = run.start("S1", "purchase", doc_ids=["I:1", "I:2"])["run"]   # 开始前核单
        found = run.view(self.docs[name])                                    # 出题（页面看卡）
        pay = found["card"]["questions"][0]
        run.search(name, pay["key"]) if pay.get("search") else None
        found = self.answer_card(name, [{"key": pay["key"], "value": "credit"}])  # 记答案、复核
        run.confirm(name, found["version"], found["review"]["seen"])         # 确定：判定、计划、产品写入
        labels = {label for label, _session in self.seen}
        self.assertTrue({"card", "record", "judge", "review", "plan", "confirm"} <= labels, labels)
        self.assertEqual({session for _label, session in self.seen}, {"S1"}, self.seen)
        self.assertIsNone(frappe.local.pearnly_assistant)  # 出来还原，不串到别的请求

    def test_judging_writable_on_the_card_and_writing_after_confirm_use_the_same_reading(self):
        # 判定的口径只看是否在对话里（`guided.active`）：卡上那次与确定后写入那次必须一样，判「可写」的写的时候不会再缺选择
        self.items["I:1"] = [dict(PAY, source=c.REMEMBERED)]   # 判定此刻可写（付款记住过）
        name = run.start("S1", "purchase", doc_ids=["I:1"], at="review")["run"]
        found = run.view(self.docs[name])
        run.confirm(name, found["version"], found["review"]["seen"])
        judged = [session for label, session in self.seen if label == "card"]
        written = [session for label, session in self.seen if label in ("plan", "confirm")]
        self.assertTrue(judged and written)
        self.assertEqual(set(judged), set(written))
        self.assertEqual(set(judged), {"S1"})


class ManyDocuments(Base):
    """12-22 限制整改 H1 / H2：一张卡办 200 张、其余接着开下一张卡；一次交多少份都交识别，识别队列满了排着等。"""

    def many(self, count, sales=()):
        self.doc_ids = [f"I:{n:03d}" for n in range(count)]
        self.items = {doc_id: [dict(PAY, source=c.REMEMBERED)] for doc_id in self.doc_ids}   # 都定了：直接到复核
        self.directions = {doc_id: "sales" if doc_id in sales else "purchase" for doc_id in self.doc_ids}
        self.faces = {doc_id: {"doc_no": doc_id, "total": "107.00"} for doc_id in self.doc_ids}
        self.row_version = {doc_id: 1 for doc_id in self.doc_ids}

    def confirm_open(self):
        name = next(d.name for d in self.docs.values() if d.status in run.OPEN)
        found = run.view(self.docs[name])
        run.confirm(name, found["version"], found["review"]["seen"])
        return name, found

    def test_250_documents_are_written_on_two_cards(self):
        self.many(250)
        _name, found = self.to_card()
        self.assertEqual((found["stage"], len(found["review"]["rows"]), found["later"]["count"]), ("review", 200, 50))
        first, _found = self.confirm_open()
        second, found = self.confirm_open()   # 第一张办完自动接着开：页面关了也在
        self.assertNotEqual(first, second)
        self.assertEqual(len(found["review"]["rows"]), 50)
        self.assertNotIn("later", found)
        self.assertEqual([len(docs) for docs, _consent in self.confirmed], [200, 50])
        self.assertEqual([d for docs, _consent in self.confirmed for d in docs], self.doc_ids)   # 一张不少、不重
        self.assertEqual([d for d in self.docs.values() if d.status in run.OPEN], [])
        self.assertEqual(len(COMMITTED), 1)   # 第二张卡不重新交识别

    def test_exactly_200_documents_open_one_card(self):
        self.many(200)
        _name, found = self.to_card()
        self.assertNotIn("later", found)
        self.confirm_open()
        self.assertEqual(len(self.docs), 1)

    def test_rejecting_the_first_card_goes_on_with_the_rest_and_never_brings_the_rejected_back(self):
        self.many(250)
        name, _found = self.to_card()
        ATTRS["app.reject"] = lambda ctx, ids: {"doc_ids": ids}
        ATTRS["app.restore"] = lambda ctx, ids: {"doc_ids": ids}
        with mock.patch.dict(PURCHASE, {"reject": "app.reject", "restore": "app.restore"}):
            run.cancel(name, reject=True)
        self.assertEqual(len(documents.rejected(self.docs[name])), 200)
        _second, found = self.confirm_open()
        self.assertEqual([row["doc_id"] for row in found["review"]["rows"]], self.doc_ids[200:])

    def test_the_rest_is_opened_once_even_when_the_first_card_comes_back(self):
        self.many(250)
        name, _found = self.to_card()
        self.confirm_open()
        run._open_next(self.docs[name])   # 写入后又回到出题、再办完
        self.assertEqual(len(self.docs), 2)

    def test_one_missing_document_does_not_keep_the_rest_from_opening(self):
        self.many(250)
        self.to_card()
        del self.items["I:220"]   # 期间删了
        self.confirm_open()
        _name, found = self.confirm_open()
        self.assertEqual(len(found["review"]["rows"]), 49)

    def test_mixed_directions_are_split_first_and_cut_into_cards_after(self):
        sales = [f"I:{n:03d}" for n in range(230, 250)]   # 第一张卡放不下的那一段里
        self.many(250, sales)
        ATTRS["app.GUIDES"] = [PURCHASE, {**PURCHASE, "id": "sales", "order": 21}]
        name = run.start("S1", "purchase", guessed=True)["run"]
        run.answer(name, {"documents": ["F1"]})
        self.reading = False
        run.reroute(name)
        self.assertEqual(run.view(self.docs[name])["later"]["count"], 50)
        cards = []
        while any(d.status in run.OPEN for d in self.docs.values()):
            opened, found = self.confirm_open()
            cards.append((self.docs[opened].business, len(found["review"]["rows"])))
        self.assertEqual(cards, [("purchase", 200), ("purchase", 30), ("sales", 20)])

    def test_handed_documents_past_200_are_taken_and_a_foreign_one_is_still_refused(self):
        self.many(250)
        run.start("S1", "purchase", doc_ids=list(self.doc_ids))
        with self.assertRaises(PermissionError):
            run.start("S1", "purchase", doc_ids=[*self.doc_ids, "I:other"])

    # ── 交文件 ──
    def feed(self):
        from pearnly_core.assistant.guide import feeding
        from pearnly_core.execution import language

        lock = types.SimpleNamespace(acquire=lambda blocking=True: True, release=lambda: None)
        with mock.patch.object(frappe, "set_user", lambda user: None, create=True), \
                mock.patch.object(frappe, "cache", types.SimpleNamespace(lock=lambda *a, **k: lock), create=True), \
                mock.patch.object(frappe.local, "site", "s", create=True), \
                mock.patch.object(frappe.db, "exists", lambda doctype, name: name in self.docs, create=True), \
                mock.patch.object(frappe, "get_doc", lambda doctype, name: self.docs[name], create=True), \
                mock.patch.object(language, "settle", lambda lang: None):
            feeding.feed(next(iter(self.docs)), "u@example.com")

    def test_sixty_files_wait_for_the_queue_and_all_get_read(self):
        taken = []

        def intake(ctx, files):
            ROOM["left"] -= len(files)
            taken.extend(files)
            return {"batches": [f"B-{f}" for f in files]}

        ATTRS["app.intake"] = intake
        files = [f"F{n}" for n in range(60)]
        name = run.start("S1", "purchase")["run"]
        found = run.answer(name, {"documents": files})
        self.assertEqual((len(taken), len(QUEUED)), (20, 1))   # 当场交 20 份，其余后台
        self.assertEqual((found["stage"], len(found["uploads"]["files"]), found["uploads"]["wait"]), ("reading", 60, True))
        self.feed()
        self.assertEqual((len(taken), ROOM["left"]), (50, 0))   # 名额满了：排着，不算失败
        self.reading = False
        found = run.view(self.docs[name])
        self.assertEqual((found["stage"], sum(f["state"] == "queued" for f in found["uploads"]["files"])), ("reading", 10))
        ROOM["left"] = 50
        self.feed()
        self.assertEqual(taken, files)   # 一份不少、每份只交一次
        self.assertEqual(run.view(self.docs[name])["stage"], "asking")
        self.assertEqual([f for part in STARTED for f in part], files)

    def test_a_queue_that_fills_up_halfway_keeps_the_files_waiting(self):
        from pearnly_core.execution.errors import QueueFull

        def full(ctx, files):
            raise QueueFull("full")

        ATTRS["app.intake"] = full
        name = run.start("S1", "purchase")["run"]
        found = run.answer(name, {"documents": ["F1", "F2"]})
        self.assertNotIn("refused", found)
        self.assertEqual([f["state"] for f in found["uploads"]["files"]], ["queued", "queued"])

    def test_a_site_without_a_capacity_store_says_the_files_were_not_taken(self):
        ROOM["limited"] = False   # 名额库没配：没有名额会腾出来，不一直排着
        self.addCleanup(ROOM.pop, "limited")
        ATTRS["app.intake"] = lambda ctx, files: {"batches": [], "refused": {item: "queue_busy" for item in files}}
        name = run.start("S1", "purchase")["run"]
        found = run.answer(name, {"documents": ["F1", "F2"]})
        self.assertNotIn("uploads", found)   # 一份都没收下：照原来整次没收下说原因，不进「识别中」
        self.assertEqual({item["code"] for item in found["refused"].values()}, {"not accepted"})
        self.assertEqual(QUEUED, [])
        self.assertEqual(STARTED, [])   # 没收下的不再交一次

    def in_an_operator_task(self):
        sessions, uploads = sys.modules["pearnly_core.assistant.sessions"], types.ModuleType("pearnly_core.express_operator.uploads")
        for what in ("refuse", "forget"):
            setattr(uploads, what, lambda task, files, what=what: UPLOADS.append((what, task, list(files))))
        UPLOADS.clear()
        for patcher in (mock.patch.object(sessions, "owned", lambda session_id: {"session_id": session_id, "operator_task": "TK1"}),
                        mock.patch.object(sys.modules["pearnly_core.express_operator"], "uploads", uploads, create=True),
                        mock.patch.dict(sys.modules, {"pearnly_core.express_operator.uploads": uploads})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_file_the_card_calls_failed_is_not_handed_in_again_behind_it(self):
        def intake(ctx, files):
            if files == ["F25"]:
                raise RuntimeError("storage was away for a moment")
            return {"batches": [f"B-{f}" for f in files]}

        self.in_an_operator_task()
        ATTRS["app.intake"] = intake
        name = run.start("S1", "purchase")["run"]
        run.answer(name, {"documents": [f"F{n}" for n in range(30)]})
        self.feed()
        self.assertNotIn("F25", [f for part in STARTED for f in part])   # 再交一次就会识别、扣费，卡上却说没成
        self.assertEqual(UPLOADS, [("refuse", "TK1", ["F25"])])

    def test_a_file_that_hit_a_database_conflict_is_handed_in_again_not_called_failed(self):
        from pearnly_core.transaction import conflicts

        tries = []

        def intake(ctx, files):
            tries.extend(files)
            if files == ["F25"] and tries.count("F25") == 1:
                raise RuntimeError("deadlock")
            return {"batches": [f"B-{f}" for f in files]}

        ATTRS["app.intake"] = intake
        name = run.start("S1", "purchase")["run"]
        run.answer(name, {"documents": [f"F{n}" for n in range(30)]})
        with mock.patch.object(conflicts, "is_conflict", lambda error: "deadlock" in str(error)):
            self.feed()
        st = documents.state(self.docs[name])
        self.assertEqual((st["todo"], tries[-1]), (["F25"], "F29"))   # 排到最后，别的先交；这一轮不接着撞
        self.feed()                                                    # 下一分钟
        st = documents.state(self.docs[name])
        self.assertEqual((st["todo"], st.get("refused") or {}, tries[-1]), ([], {}, "F25"))

    def test_a_card_whose_files_still_wait_for_recognition_does_not_go_stale(self):
        name = run.start("S1", "purchase")["run"]
        documents._save_state(self.docs[name], {**documents.state(self.docs[name]), "todo": ["F1"]})
        with mock.patch.object(run, "_idle", lambda doc: True):
            self.assertEqual(run._stale(PURCHASE, self.docs[name], self.now), "")
            documents._save_state(self.docs[name], {**documents.state(self.docs[name]), "todo": []})
            self.assertEqual(run._stale(PURCHASE, self.docs[name], self.now), "idle")

    def test_the_next_card_asks_about_the_other_direction_too(self):
        self.many(250, sales=("I:010", "I:240"))
        name, found = self.to_card()
        asks = lambda found: [q for q in (found.get("card") or {}).get("questions") or () if q["key"].startswith(documents.MISMATCH_PREFIX)]
        self.assertEqual(len(asks(found)), 1)
        self.answer_card(name, [{"key": asks(found)[0]["key"], "value": documents.SKIP}])
        self.confirm_open()
        second = next(d for d in self.docs.values() if d.status in run.OPEN)
        self.assertEqual([q["docs"] for q in asks(run.view(second))], [["I:240"]])

    def test_files_not_handed_in_leave_the_task_when_the_card_is_refused(self):
        self.in_an_operator_task()
        ATTRS["app.intake"] = lambda ctx, files: {"batches": list(files)}
        name = run.start("S1", "purchase")["run"]
        run.answer(name, {"documents": [f"F{n}" for n in range(30)]})
        QUEUED.clear()
        run.cancel(name, reject=True)
        self.assertEqual(len(QUEUED), 1)   # 拒绝时排一趟去收
        self.feed()
        self.assertEqual(UPLOADS, [("forget", "TK1", [f"F{n}" for n in range(20, 30)])])
        self.assertEqual(documents.state(self.docs[name])["todo"], [])   # 之后撤回拒绝，也不会悄悄又交去识别

    def test_a_card_that_asks_again_stays_when_a_later_card_opens(self):
        self.many(450)
        first, _found = self.to_card()
        self.confirm_open()
        second = next(d.name for d in self.docs.values() if d.status in run.OPEN)
        self.docs[first].status = run.ASKING   # 第一张里几张写入后停在要人选，转回出题（`run.reask`）
        found = run.view(self.docs[second])
        run.confirm(second, found["version"], found["review"]["seen"])
        self.assertEqual(self.docs[first].status, run.ASKING)
        self.assertEqual(len([d for d in self.docs.values() if d.status in run.OPEN]), 2)   # 第三张也开了
        run.start("S1", "purchase")            # 人自己另开一项业务：照旧都换掉
        self.assertEqual(self.docs[first].status, run.CANCELLED)

    def test_nothing_more_is_handed_in_once_the_card_is_refused(self):
        taken = []
        ATTRS["app.intake"] = lambda ctx, files: taken.extend(files) or {"batches": list(files)}
        name = run.start("S1", "purchase")["run"]
        run.answer(name, {"documents": [f"F{n}" for n in range(30)]})
        run.cancel(name, reject=True)
        self.feed()
        self.assertEqual(len(taken), 20)

    def test_a_file_that_cannot_be_read_later_is_listed_and_the_others_go_on(self):
        def intake(ctx, files):
            if files == ["F25"]:
                raise RuntimeError("broken")
            return {"batches": [f"B-{f}" for f in files]}

        ATTRS["app.intake"] = intake
        name = run.start("S1", "purchase")["run"]
        run.answer(name, {"documents": [f"F{n}" for n in range(30)]})
        self.feed()
        self.reading = False
        failed = [f for f in run.view(self.docs[name])["uploads"]["files"] if f["state"] == "failed"]
        self.assertEqual([f["batch"] for f in failed], ["F25"])


class Reject(Base):
    """引导卡点「拒绝」（12-03 主会话）：卡上此刻的票交产品标「已拒绝」，结束的卡上可撤回；业务胶囊上取消选择不算拒绝。"""

    def setUp(self):
        super().setUp()
        self.rejected_calls, self.restored_calls = [], []
        ATTRS["app.GUIDES"] = [{**PURCHASE, "reject": "app.reject", "restore": "app.restore"}]
        ATTRS["app.reject"] = lambda ctx, ids: self.rejected_calls.append(list(ids)) or {"doc_ids": [d for d in ids if d != "I:9"]}
        ATTRS["app.restore"] = lambda ctx, ids: self.restored_calls.append(list(ids)) or {"doc_ids": list(ids)}

    def test_rejecting_the_card_marks_its_tickets_and_they_can_be_restored(self):
        name, found = self.to_review()
        found = run.cancel(name, reject=True)
        self.assertEqual((found["status"], self.rejected_calls), ("cancelled", [["I:1", "I:2"]]))
        self.assertEqual(found["rejected"], ["I:1", "I:2"])
        found = run.restore(name, found["version"])
        self.assertEqual(self.restored_calls, [["I:1", "I:2"]])
        self.assertNotIn("rejected", found)
        # 撤回后卡重新打开、回到复核（两张都能写），状态存在运行记录上，再取一次照旧（刷新保持）
        self.assertEqual((found["status"], found["stage"]), ("asking", documents.REVIEW))
        self.assertEqual(run.view(self.docs[name])["stage"], documents.REVIEW)
        self.assertEqual(run.restore(name, found["version"])["outcome"], run.REFUSED)   # 撤回过了，没有可撤回的

    def test_restoring_while_another_card_is_open_keeps_this_one_ended(self):
        name, _found = self.to_review()
        found = run.cancel(name, reject=True)
        other = run.start("S1", "purchase")["run"]
        found = run.restore(name, found["version"])
        self.assertEqual((found["status"], self.restored_calls), ("cancelled", [["I:1", "I:2"]]))
        self.assertEqual(self.docs[other].status, "asking")

    def test_a_stale_restore_is_not_applied(self):
        name, _found = self.to_review()
        found = run.cancel(name, reject=True)
        self.assertEqual(run.restore(name, found["version"] - 1)["outcome"], run.CHANGED)
        self.assertEqual(self.restored_calls, [])

    def test_a_failing_product_mark_still_ends_the_card(self):
        def broken(ctx, ids):
            raise LookupError("gone")
        ATTRS["app.reject"] = broken
        name, _found = self.to_review()
        found = run.cancel(name, reject=True)
        self.assertEqual(found["status"], "cancelled")
        self.assertNotIn("rejected", found)
        self.assertIn("Guide reject not marked", LOGGED)

    def test_clearing_the_business_is_not_a_rejection(self):
        name, _found = self.to_review()
        found = run.cancel(name)
        self.assertEqual((found["status"], self.rejected_calls), ("cancelled", []))
        self.assertNotIn("rejected", found)

    def test_a_card_still_waiting_for_files_rejects_nothing(self):
        name = run.start("S1", "purchase")["run"]
        found = run.cancel(name, reject=True)
        self.assertEqual((found["status"], self.rejected_calls), ("cancelled", []))

    def test_a_product_without_the_hooks_only_ends_the_card(self):
        ATTRS["app.GUIDES"] = [PURCHASE]
        name, _found = self.to_review()
        found = run.cancel(name, reject=True)
        self.assertEqual((found["status"], self.rejected_calls), ("cancelled", []))
        self.assertEqual(run.restore(name, found["version"])["outcome"], run.REFUSED)

    def test_the_hooks_come_as_a_pair_on_a_documents_guide(self):
        self.assertEqual(declaration.problems({**PURCHASE, "reject": "app.reject", "restore": "app.restore"}), [])
        self.assertTrue(any("named together" in text for text in declaration.problems({**PURCHASE, "reject": "app.reject"})))


class WriteGuardReasons(unittest.TestCase):
    """12-05 真机：ERP 判定以 date_future（票日晚于今天）挡下，卡上只显示通用「无法写入」、点开没原因。写账防呆码（共用
    `doc_sanity` 的四个，加 MR.ERP 的两个）在引导卡（``guide.reason.<码>``）、Cowork 单据 / LINE / 待处理（``intake.error.<码>``）、
    ERP 待处理 / LINE / 单据（`pending.known_label`：``express.fail.<码>`` 或 ``mrerp.error.<码>``）都要有一句原因。"""

    GUARDS = ("currency_not_thb", "credit_note", "debit_note", "date_implausible", "date_future")
    MRERP = ("mrerp_currency_not_thb", "mrerp_credit_note", "mrerp_debit_note")

    def keys(self, app):
        root = pathlib.Path(__file__).resolve().parents[1]
        rows = (root / f"apps/{app}/{app}/i18n/messages.tsv").read_text(encoding="utf-8").splitlines()
        return {row.split("\t")[4] for row in rows if len(row.split("\t")) >= 5}

    def test_the_guard_set_is_the_one_doc_sanity_returns(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        sanity = (root / "apps/pearnly_core/pearnly_core/express_rules/push/doc_sanity.py").read_text(encoding="utf-8")
        for code in self.GUARDS:
            self.assertIn(code, sanity)

    def test_every_guard_has_a_sentence_on_every_entry(self):
        core, cowork, erp = self.keys("pearnly_core"), self.keys("pearnly_cowork"), self.keys("pearnly_erp_portal")
        self.assertEqual({c for c in self.GUARDS + self.MRERP if f"guide.reason.{c}" not in core}, set())
        self.assertEqual({c for c in self.GUARDS + self.MRERP if f"intake.error.{c}" not in cowork}, set())
        self.assertEqual({c for c in self.GUARDS + self.MRERP
                          if f"express.fail.{c}" not in erp and f"mrerp.error.{c}" not in erp}, set())


class DecidedNames(unittest.TestCase):
    """12-18 真机：Cowork 代录开始卡「已定 3 项」里付款方式露出原值 credit（题目上是翻好的名字）。「已定」的值名称与题目选项同一份翻法。"""

    def test_a_decided_fixed_value_gets_the_same_name_as_the_question_option(self):
        words = {"guide.option.payment.credit": "赊账", "guide.option.service_vat.accrual": "权责发生制"}
        saved = documents._
        documents._ = lambda text: words.get(text, text)
        try:
            built = documents._translate({"questions": [], "decided": [
                {"key": "k1", "kind": "payment", "value": "credit", "value_label": "", "source_key": "",
                 "options": [{"code": "cash", "label_key": "guide.option.payment.cash"},
                             {"code": "credit", "label_key": "guide.option.payment.credit"}]},
                {"key": "k2", "kind": "service_vat", "value": "accrual", "value_label": "", "source_key": ""},
                {"key": "k3", "kind": "party", "value": "S1", "value_label": "S1 · Shop", "source_key": ""},
                {"key": "k4", "kind": "account", "value": "5300", "value_label": "", "source_key": ""}]})
        finally:
            documents._ = saved
        names = {item["key"]: item.get("value_label") for item in built["decided"]}
        self.assertEqual(names, {"k1": "赊账", "k2": "权责发生制", "k3": "S1 · Shop", "k4": ""})
        self.assertEqual([o["label"] for o in built["decided"][0]["options"]], ["cash", "赊账"])  # 没有译文的照码



class PartyLabels(unittest.TestCase):
    """对方档选项上的字只写人认得的编号（D-110，12-25；前端 `guide-card.optionText` 同一条，`tests/test_cc_guide_card.py`）。"""

    def test_cowork_express_codes_stay_and_erp_record_numbers_and_markers_never_show(self):
        label = documents._option_label
        # Cowork：code 就是 Express 客户编码，照旧「编码 · 名称 · 分店」
        self.assertEqual(label("party", {"code": "ท001", "name": "บริษัท ก", "branch": "00001"}), "ท001 · บริษัท ก · 00001")
        self.assertEqual(label("party", {"code": "ท001", "name": "บริษัท ก", "branch": "00000"}), "ท001 · บริษัท ก")
        self.assertEqual(label("party", {"code": "เงินสด", "name": "เงินสด"}), "เงินสด")
        # ERP：code 是自己的记录号，写 ref（Express 编码）；没接 Express 的只写名称；散客标记码不写
        self.assertEqual(label("party", {"code": "CUS-230895", "ref": "ท001", "name": "บริษัท ก"}), "ท001 · บริษัท ก")
        self.assertEqual(label("party", {"code": "CUS-230896", "ref": "", "name": "บริษัท ข"}), "บริษัท ข")
        self.assertEqual(label("party", {"code": "@any", "ref": "", "name": "散客"}), "散客")
        self.assertEqual(label("party", {"code": "@any", "name": "散客"}), "散客")
        self.assertEqual(label("item", {"code": "PRD-00001", "name": "Mug"}), "Mug")   # 别的类本来就只写名称


if __name__ == "__main__":
    unittest.main()
