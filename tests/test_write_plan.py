"""CC 写账由用户一句话下令开始（用户 11-10；主会话 11-10 批复，A 线 11-11）：写入计划 `pearnly_core.assistant.write_plan`。

三道保险都在服务端：复述之后用户确实又说了一句才开始（用户消息序号）；只写看过之后没再改的票（写账判定摘要）；停过就不开始、
直写已开始的计划停之后不再推。代录按服务端完整待录清单定这次写哪几张（51 张不漏），开始时整份交给任务；直写只推已开始计划里的单。
写账前置判定的契约用真函数（纯函数），产品、对话、代录接口用替身。
"""
import importlib.util
import json
import sys
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "apps/pearnly_core/pearnly_core"
T0 = datetime(2026, 11, 11, 10, 0, 0)


class _Throw(Exception):
    pass


class _Db:
    def __init__(self):
        self.rows = {}
        self.sessions = {}

    def get_value(self, doctype, filters, fields=None, as_dict=False):
        if doctype == "Pearnly Assistant Session":
            row = self.sessions.get((filters or {}).get("session_id"))
            if row and row["user"] == filters.get("user"):
                return types.SimpleNamespace(**row) if as_dict else row
            return None
        raise AssertionError(doctype)

    def commit(self):
        self.committed = {name: dict(row) for name, row in self.rows.items()}

    def exists(self, doctype, name):
        return name in self.rows

    def set_value(self, doctype, name, field, value, update_modified=True):
        self.rows[name][field] = value
        self.rows[name]["modified"] = FAKE.now()

    def delete(self, doctype, filters):
        for name in [n for n, row in self.rows.items() if row["session_id"] == filters["session_id"]]:
            del self.rows[name]


class _Doc(types.SimpleNamespace):
    def insert(self, ignore_permissions=False):
        FAKE.count += 1
        self.name = f"WP{FAKE.count}"
        self.creation = self.modified = FAKE.now()
        FAKE.db.rows[self.name] = dict(vars(self))
        return self

    def db_set(self, values, update_modified=True):
        values = dict(values, modified=FAKE.now())
        vars(self).update(values)
        FAKE.db.rows[self.name].update(values)


class _Fake:
    def __init__(self):
        self.db = _Db()
        self.count = 0
        self.clock = T0
        self.published = []

    def now(self):
        self.clock += timedelta(seconds=1)
        return self.clock


FAKE = _Fake()


def _frappe():
    frappe = types.ModuleType("frappe")
    frappe._ = lambda text: text
    frappe.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
    frappe.PermissionError = type("PermissionError", (Exception,), {})

    def throw(message, exc=None):
        raise (exc or _Throw)(message)

    frappe.throw = throw
    frappe.session = types.SimpleNamespace(user="u@example.com")
    frappe.local = types.SimpleNamespace(pearnly_assistant={"session_id": "sesn_1"})
    frappe.db = FAKE.db

    def get_doc(value, name=None):
        if isinstance(value, dict):
            return _Doc(**value)
        return _Doc(**FAKE.db.rows[name])

    def get_all(doctype, filters=None, fields=None, pluck=None, order_by=None, limit_page_length=None):
        rows = [row for row in FAKE.db.rows.values() if all(row.get(k) == v for k, v in (filters or {}).items()
                                                            if not isinstance(v, list))]
        rows = sorted(rows, key=lambda row: row.get("started_at") or row["modified"], reverse="desc" in (order_by or ""))
        if pluck:
            return [row[pluck] for row in rows]
        return [types.SimpleNamespace(**row) for row in rows]

    frappe.get_doc, frappe.get_all = get_doc, get_all
    frappe.publish_realtime = lambda event, payload, user=None, after_commit=False: FAKE.published.append(payload["event"])
    frappe.log_error = lambda title=None: None
    frappe.utils = types.SimpleNamespace(get_datetime=lambda value: value, now_datetime=FAKE.now,
                                         get_system_timezone=lambda: "UTC")
    frappe.model = types.SimpleNamespace(document=types.SimpleNamespace(Document=object))
    return frappe


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class WritePlanTests(unittest.TestCase):
    def setUp(self):
        global FAKE
        FAKE = _Fake()
        self.turn, self.stopped, self.handed = [0], [None], []
        self.docs = {f"D{n:03d}": {"state": "check", "items": []} for n in range(1, 61)}
        sessions = types.ModuleType("pearnly_core.assistant.sessions")
        sessions.user_turn = lambda sid: self.turn[0]
        sessions.last_stop = lambda sid: self.stopped[0]
        products = types.ModuleType("pearnly_core.write_precheck.products")
        products.allowed = lambda user, company: company == "CO-1"
        products.check = lambda company, ids: {"company_title": "Acme", "documents": [
            {"doc_id": doc_id, "target": {"connection": "EXP1", "account_set": "K1", "account_set_title": "Acme 2026"},
             **self.docs[doc_id]} for doc_id in ids if doc_id in self.docs]}
        operator_api = types.ModuleType("pearnly_core.express_operator.api")
        # 完整待录清单（不看页面加载了几页）：D007 移到不入账，D010 已写进 Express；D061 起不在这家这个月
        self.waited = []
        # 待录清单那一处给每张单的单号、对方、日期、金额（`details`，写入计划按它给所有跳过的单补全）
        self.described = {}
        operator_api.waiting = lambda company, period, again, task="", details=None, among=None: self.waited.append(task) or (
            details.update(self.described) if details is not None else None) or (
            [d for d in self.docs if d not in ("D007", "D010") or d in again], {},
            [{"doc_id": "D007", "reason": "moved_to_not_entered"}]
            + ([] if "D010" in again else [{"doc_id": "D010", "reason": "already_entered"}]))
        self.handed_answers, self.hand_in_result = [], {}
        def hand_in(company, task, ids, again=(), answers=None, book=None, since=None):
            self.handed_book = book
            # 产品交单途中会回滚当前事务：交单前计划的「已开始」必须已经提交（11-11 真模型场景）
            self.committed_at_hand_in = [row["status"] for row in getattr(FAKE.db, "committed", {}).values()]
            self.handed.append((company, task, list(ids), list(again)))
            self.handed_answers.append(answers)
            return {"batch": task, **self.hand_in_result}

        operator_api.hand_in = hand_in
        self.chosen_again = []  # 开始前卡上答了「再写一次」的（`api.again_of`）
        operator_api.again_of = lambda task: list(self.chosen_again)
        operator_api.NOTHING_HANDED_IN = "nothing_handed_in"  # 同 `express_operator.api`
        tasks = types.ModuleType("pearnly_core.express_operator.tasks")
        self.task_documents = []  # 任务开始后这个任务里已有的单（`tasks.read` 的 documents）
        tasks.read = lambda name: {"company": "CO-1", "period": "2026-10", "documents": [{"doc_id": d} for d in self.task_documents]}
        # 本对话放进来的票识别出的单（`uploads.read`，任务还没交过时写入计划默认只写它们，12-14 J）
        self.uploaded = []
        uploads = types.ModuleType("pearnly_core.express_operator.uploads")
        self.reading = False  # 本对话放了票、还一张没识别出
        uploads.read = lambda name: {"uploads": [{"documents": [{"doc_id": d} for d in self.uploaded]}]
                                     if self.uploaded or self.reading else []}
        assistant = types.ModuleType("pearnly_core.assistant")
        assistant.sessions = sessions
        # 本对话账套（`assistant.ledger`）：``self.book`` 是此刻的（None = 产品没有）
        self.book = None
        assistant.ledger = types.SimpleNamespace(of_session=lambda session_id=None: self.book and {
            "status": "set" if self.book[0] else "needed", "id": self.book[0], "label": self.book[1], "options": []},
            same=lambda project, left, right: left == right or {left, right} <= self.same_book)
        self.same_book = set()  # 同一本的新旧两种编号（账套身份跨电脑：旧「连接|键」读时映射）
        assistant.contracts = types.SimpleNamespace(REALTIME_EVENT="pearnly_assistant")
        # 这个月以外还等着录的单按月计数（产品 `elsewhere`，A 线 11-15）：``self.elsewhere`` 是此刻的
        self.elsewhere, self.elsewhere_calls = [], []
        operator_products = types.ModuleType("pearnly_core.express_operator.products")
        self.computer = ""  # 本人此刻没有能写的电脑时产品给的那句（默认能写）
        operator_products.computer_words = lambda company, user: self.computer
        operator_products.elsewhere = lambda company, period: self.elsewhere_calls.append((company, period)) or self.elsewhere
        express_operator = types.ModuleType("pearnly_core.express_operator")
        express_operator.api, express_operator.tasks, express_operator.uploads = operator_api, tasks, uploads
        # 一张坏单只坏它自己（`express_operator.isolate`，真实现，只依赖 frappe）
        isolate = types.ModuleType("pearnly_core.express_operator.isolate")
        isolate.__dict__.update({"__file__": str(CORE / "express_operator/isolate.py")})
        express_operator.isolate = isolate
        express_operator.products = operator_products
        write_precheck = types.ModuleType("pearnly_core.write_precheck")
        write_precheck.products = products
        # 共用原因表（`assistant.guide.reasons`）：按码出本轮语言的一句，测试里用可辨认的假句子
        guide = types.ModuleType("pearnly_core.assistant.guide")
        guide.reasons = types.SimpleNamespace(text=lambda code: {"left_out": "SKIP-TEXT"}.get(code, ""))

        def proposals(card, docs):
            # 照预选写的项（真实现 `guide.documents.proposals` 另在 test_cc_guide_documents 核翻法），这里只认卡上预选、单在照写里的
            items = sys.modules["pearnly_core.write_precheck"].contracts.items_of(card)
            return [{"key": item["key"], "title": item.get("label") or "", "value": item["value"],
                     "label": item.get("value_label") or item["value"], "why": "WHY-" + item["source"]}
                    for item in items if item["state"] == "proposed" and set(item["docs"]) & set(docs)]

        guide.documents = types.SimpleNamespace(proposals=proposals)
        # 打几个词怎么算（`desk.text_search`，真实现，纯规则）
        desk = types.ModuleType("pearnly_core.desk")
        spec = importlib.util.spec_from_file_location("pearnly_core.desk.text_search", CORE / "desk/text_search.py")
        desk.text_search = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(desk.text_search)
        modules = {"frappe": _frappe(), "pearnly_core.desk": desk, "pearnly_core": types.ModuleType("pearnly_core"), "pearnly_core.assistant": assistant,
                   "pearnly_core.assistant.sessions": sessions, "pearnly_core.assistant.contracts": assistant.contracts,
                   "pearnly_core.write_precheck": write_precheck, "pearnly_core.write_precheck.products": products,
                   "pearnly_core.express_operator": express_operator, "pearnly_core.express_operator.api": operator_api,
                   "pearnly_core.express_operator.tasks": tasks, "pearnly_core.express_operator.uploads": uploads,
                   "pearnly_core.express_operator.products": operator_products,
                   "pearnly_core.express_operator.isolate": isolate,
                   "pearnly_core.assistant.guide": guide, "pearnly_core.assistant.guide.reasons": guide.reasons,
                   "pearnly_core.assistant.guide.documents": guide.documents}
        patcher = mock.patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        exec(compile((CORE / "express_operator/isolate.py").read_text(encoding="utf-8"), str(CORE / "express_operator/isolate.py"),
                     "exec"), isolate.__dict__)
        # 预选卡契约用共用的编码换回原样（纯契约，真实现）
        for name in ("pearnly_core.express_rules", "pearnly_core.express_rules.contracts"):
            patcher_pkg = mock.patch.dict(sys.modules, {name: types.ModuleType(name)})
            patcher_pkg.start()
            self.addCleanup(patcher_pkg.stop)
        sys.modules["pearnly_core.express_rules.contracts"].codes = _load(
            "pearnly_core.express_rules.contracts.codes", CORE / "express_rules/contracts/codes.py")
        tax_documents = types.ModuleType("pearnly_core.tax_documents")  # 共用记答按票面金额那套读数（纯函数，只依赖标准库）
        patcher_tax = mock.patch.dict(sys.modules, {"pearnly_core.tax_documents": tax_documents})
        patcher_tax.start()
        self.addCleanup(patcher_tax.stop)
        tax_documents.amounts = _load("pearnly_core.tax_documents.amounts", CORE / "tax_documents/amounts.py")
        write_precheck.contracts = _load("pearnly_core.write_precheck.contracts", CORE / "write_precheck/contracts.py")
        self.plan_module = _load("pearnly_core.assistant.write_plan", CORE / "assistant/write_plan.py")
        self.conversation(operator_task="OPT-1")

    def conversation(self, operator_task="", project="CO-1"):
        FAKE.db.sessions["sesn_1"] = {"name": "S1", "session_id": "sesn_1", "user": "u@example.com",
                                      "operator_task": operator_task, "project": project, "period": "2026-10"}

    def plan(self, **tool_input):
        return json.loads(self.plan_module.tool_plan(tool_input))

    def start(self, plan):
        return json.loads(self.plan_module.tool_start({"plan": plan}))

    def test_an_operator_plan_can_be_limited_to_the_documents_the_user_agreed_to_enter_now(self):
        # 12-03 拼车：任务开始后用户说「那张也录」、CC 问过、用户同意现在录：计划只列那几张，清单外的、跳过的照旧不写
        out = self.plan(documents=["D003", "D007", "D999"])
        self.assertEqual((out["status"], out["documents"]), ("ready", ["D003"]))
        # D007 照原因（移到不入账）；其余还在待录的照「本次不录」列进跳过，不悄悄消失（主会话 12-04 定）
        reasons = {item["doc_id"]: item["reason"] for item in out["skipped"]}
        self.assertEqual((reasons["D007"], reasons["D010"]), ("moved_to_not_entered", "already_entered"))
        # 共 59 张跳过（60 张去掉要写的 D003）；回给页面的清单最多列 SKIPPED_SHOWN 张，张数报实数
        self.assertEqual(out["skipped_count"], 59)
        self.assertEqual(len(out["skipped"]), self.plan_module.SKIPPED_SHOWN)
        self.assertTrue(all(reason == "left_out" for doc_id, reason in reasons.items() if doc_id not in ("D007", "D010")))

    def test_after_the_start_documents_already_in_the_task_are_not_listed_as_left_out(self):
        # 审查：任务在录 D002–D005 时用户说「那张也录」（documents=[D001]）：在录的不显示成「本次不录」，别的待录照列
        self.docs = {f"D{n:03d}": {"state": "check", "items": []} for n in range(1, 9)}
        self.task_documents = ["D002", "D003", "D004", "D005"]
        out = self.plan(documents=["D001"])
        left = {item["doc_id"] for item in out["skipped"] if item["reason"] == "left_out"}
        self.assertEqual(left, {"D006", "D008"})  # D007 替身里本来就移到不入账

    def test_a_plan_for_some_documents_lists_every_other_waiting_one_as_left_out(self):
        # 12-04 真机第 5 任：「只录 W5NEW，其余这次不录」CC 没调「本次不录」、直接带 documents 建计划，卡上只出「已跳过 1」、嘴上说 11 张
        # 不录：给了 documents 时，清单外还在待录的都列成跳过（本次不录，同用户自己说不录），张数 = 其余张数，四项带全
        self.docs = {f"D{n:03d}": {"state": "check", "items": []} for n in range(1, 13)}
        self.described = {f"D{n:03d}": {"ref": f"R-{n}", "party": "ACME", "date": "2026-12-04", "total": n} for n in range(1, 13)}
        out = self.plan(documents=["D001"])
        self.assertEqual((out["status"], out["documents"]), ("ready", ["D001"]))
        # 其余 11 张都在跳过里：本来就跳过的照各自原因（替身里 D007 移到不入账、D010 已入账），别的是本次不录
        self.assertEqual(out["skipped_count"], 11)
        self.assertEqual({item["doc_id"] for item in out["skipped"]}, {f"D{n:03d}" for n in range(2, 13)})
        self.assertEqual(len([item for item in out["skipped"] if item["reason"] == "left_out"]), 9)
        self.assertTrue(all(item.get("ref") and item.get("date") and "total" in item for item in out["skipped"]))

    def test_documents_left_out_this_time_stay_listed_when_the_plan_is_limited(self):
        # 12-04 真机：开始前说 11 张这次不录，建计划时模型带了 documents，复述成「没有跳过的单据」：说过不录的照列、带原因
        operator_api = sys.modules["pearnly_core.express_operator.api"]
        operator_api.waiting = lambda company, period, again, task="", details=None, among=None: (
            ["D001", "D003"], {}, [{"doc_id": "D002", "reason": "left_out"}, {"doc_id": "D007", "reason": "moved_to_not_entered"}])
        out = self.plan(documents=["D001"])
        self.assertEqual((out["status"], out["documents"]), ("ready", ["D001"]))
        # 说过不录的 D002 照列；D003 不在 documents 里也列成本次不录，本来就跳过的 D007 照原因（不悄悄消失）
        self.assertEqual(sorted((item["doc_id"], item["reason"]) for item in out["skipped"]),
                         [("D002", "left_out"), ("D003", "left_out"), ("D007", "moved_to_not_entered")])
        # 计划卡逐张列：每张带本轮语言的原因句（共用原因表），不靠模型复述
        self.assertEqual(out["skipped"][0]["reason_text"], "SKIP-TEXT")

    def test_continuing_a_handed_task_plans_only_its_own_documents_and_reports_the_others(self):
        # 12-14 J（testerp 代录销售 OS1）：任务里一张卡在「选择单据菜单」，对话说「继续写入」，计划带上这家上午挂着的 6 张、只说
        # 「共 7 张」：没点名时只写这个任务已交的单；整月别的待录单不写、不列成跳过，只报张数与前几张（四项带全）
        self.described = {f"D{n:03d}": {"ref": f"R-{n}", "party": "ACME", "date": "2026-12-14", "total": n} for n in range(1, 61)}
        self.task_documents = ["D002"]
        out = self.plan()
        self.assertEqual((out["status"], out["documents"], out["count"]), ("ready", ["D002"], 1))
        self.assertEqual(out["writing"], [{"doc_id": "D002", "ref": "R-2", "party": "ACME", "date": "2026-12-14", "total": 2}])
        self.assertEqual(out["skipped"], [])  # D007 / D010 不是这次的单，不列
        self.assertEqual(out["other_waiting_count"], 57)
        self.assertEqual(len(out["other_waiting"]), self.plan_module.SKIPPED_SHOWN)
        self.assertTrue(all(item.get("ref") and item.get("party") for item in out["other_waiting"]))
        self.assertIn(self.plan_module.OTHER_WAITING_NOTE, out["note"])
        self.assertIn("Never add them on your own", out["note"])
        # 用户点了确认：只交这一张
        self.turn[0] += 1
        self.assertEqual(self.start(out["plan"])["documents"], ["D002"])
        self.assertEqual(self.handed[-1][2], ["D002"])

    def test_before_the_start_a_plan_takes_only_the_documents_sent_in_this_conversation(self):
        # 准备中的代录、对话里放了两张票：写入计划只写这两张（同 express_operator_status 的 sent_here），整月旧挂单只报
        self.uploaded = ["D005", "D006"]
        out = self.plan()
        self.assertEqual(out["documents"], ["D005", "D006"])
        self.assertEqual(out["other_waiting_count"], 56)

    def test_files_still_being_read_do_not_fall_back_to_the_whole_month(self):
        # 审查 12-14：票还在识别时说「录吧」，本对话的单一张都还没有：不退回整月待录清单，照实说还在识别
        self.reading = True
        out = self.plan()
        self.assertEqual((out["status"], out["count"], out["skipped"]), ("nothing_to_write", 0, []))
        self.assertEqual(out["note"], self.plan_module.UPLOADS_READING_NOTE)
        self.assertEqual(self.elsewhere_calls, [])

    def test_a_named_document_outside_the_task_is_planned_when_the_user_asks(self):
        # 用户点名要录整月里的另一张（other_waiting 里的）：带 documents 重建，照点名写（原口径）
        self.task_documents = ["D002"]
        out = self.plan(documents=["D003"])
        self.assertEqual(out["documents"], ["D003"])
        self.assertNotIn("other_waiting_count", out)

    def test_nothing_writable_in_the_task_reports_the_others_and_does_not_offer_other_months(self):
        # 任务的单已写进 Express（D010）：这次没有可写的；整月别的待录单照报，不去问换月份（本月还有单）
        self.task_documents = ["D010"]
        self.elsewhere = [{"period": "2026-09", "count": 3}]
        out = self.plan()
        self.assertEqual(out["status"], "nothing_to_write")
        self.assertEqual([item["reason"] for item in out["skipped"]], ["already_entered"])
        self.assertEqual(out["other_waiting_count"], 58)
        self.assertNotIn("other_months", out)
        self.assertIn(self.plan_module.OTHER_WAITING_NOTE, out["note"])

    def test_every_planned_document_is_listed_not_only_counted(self):
        # 12-14 J：回复只说「共 7 张」：计划结果逐张给单号 / 对方 / 金额（writing），说明要求逐张复述
        self.described = {"D001": {"ref": "IV-1", "party": "ACME", "total": 10}}
        out = self.plan()
        self.assertEqual(out["writing"][0], {"doc_id": "D001", "ref": "IV-1", "party": "ACME", "total": 10})
        self.assertEqual(len(out["writing"]), self.plan_module.SKIPPED_SHOWN)
        self.assertIn("list every document in writing one per line", out["note"])
        self.assertIn("never only the count", out["note"])
        self.assertNotIn("other_waiting_count", out)  # 代录页开的整月任务、对话里没放票：照整月（11-11 原口径）

    def test_an_operator_plan_takes_the_whole_waiting_list_not_only_a_loaded_page(self):
        # 第 4 项同一个口子：代录的单由服务端按完整待录清单定，51 张起也在；跳过的列原因
        out = self.plan()
        self.assertEqual(out["status"], "ready")  # 与 B 线「录吧」的约定：有要写的回 ready
        self.assertEqual(out["count"], 58)
        self.assertIn("D051", out["documents"])
        self.assertEqual({item["doc_id"]: item["reason"] for item in out["skipped"]},
                         {"D007": "moved_to_not_entered", "D010": "already_entered"})
        self.assertEqual(out["account_sets"], [{"account_set": "K1", "account_set_title": "Acme 2026", "count": 58}])
        self.assertIn("say back to the user in one sentence", out["note"])
        # 跳过的逐张点名（单号 + 原因），不只报张数（12-04 真机：一句话复述把 11 张压成「其余 11 张已跳过」）
        self.assertIn("list every one of them", out["note"])
        self.assertIn("never only count them", out["note"])
        self.assertEqual(FAKE.published[-1]["status"], "awaiting")  # 页面据此出「录吧」
        self.assertTrue(self.waited[-1])  # 按这次代录任务取：列出过、之后被直写的单照「已入账」跳过（主会话 11-24）

    def test_the_plan_names_come_from_the_server_and_carry_no_note_text(self):
        """11-15 线上：CC 复述计划时账套那行夹了英文「(This conversation's account set)」——给模型的说明句被照抄。计划结果里给人看的
        名字只有服务端的公司名 / 账套名，说明句另放在 note；note 要求按 company_title / account_set_title 原样说、不加任何东西。"""
        out = self.plan()
        shown = [out["company_title"], *[item.get("account_set_title", "") for item in out["account_sets"]]]
        notes = [(CORE / "assistant/ledger.py").read_text(encoding="utf-8"), self.plan_module.PLAN_NOTE]  # 给模型的说明句
        for name in shown:
            self.assertNotIn("account set is", name)
            self.assertNotIn("conversation", name.lower())
            for note in notes:
                self.assertNotIn(name.strip() or "x" * 40, note)  # 名字不是说明句的一段
        self.assertIn("exactly as company_title and account_set_title give them", out["note"])
        self.assertIn("no explanation in brackets", out["note"])

    def test_writing_starts_only_after_the_user_answered_the_plan(self):
        out = self.plan()
        refused = self.start(out["plan"])  # CC 复述后没等用户回话就开始
        self.assertEqual(refused["status"], "not_confirmed")
        self.assertEqual(self.handed, [])
        self.turn[0] += 1  # 用户回了一句「录吧」
        started = self.start(out["plan"])
        self.assertEqual(started["status"], "started")
        self.assertEqual(self.handed, [("CO-1", "OPT-1", out["documents"], [])])
        self.assertEqual(self.committed_at_hand_in, ["started"])  # 先提交「已开始」再交单
        self.assertEqual(self.start(out["plan"])["status"], "not_awaiting")  # 同一份计划只开始一次
        self.assertEqual(started["note"], self.plan_module.OPERATOR_START_NOTE)

    def test_the_proposals_said_back_in_the_plan_are_handed_in_as_the_user_agreed(self):
        """11-30 云端真机（DG-TEST-2106-01）：收单记录的行物料「新建并入库」、付款「现金」只是预选，计划照共用契约判可写、复述给
        用户，用户点「写入」后产品开录判「未定」整张不交——同一个「预选算不算定」两边口径相反。用户同意了复述的计划，这几项就当
        人定的交下去（同 LINE 一键照预选确认）；只用这一次（不按对方记住），整家公司一个口径的入账方式照旧记住。"""
        line = {"kind": "item", "subject": "erp-intake:LI-1:0", "label": "ACER 52X", "value": "@new", "value_label": "New",
                "source": "rule", "search": "own_products", "direction": "purchase"}
        pay = {"kind": "payment", "subject": "erp-intake-pay:purchase|0105", "label": "Digital", "value": "cash",
               "source": "rule", "options": [{"code": "cash", "name": "Cash"}, {"code": "credit", "name": "Unpaid"}],
               "direction": "purchase"}
        posting = {"kind": "goods_posting", "subject": "goods_posting", "label": "Goods", "value": "stock", "source": "rule",
                   "options": [{"code": "stock", "name": "Stock"}, {"code": "expense", "name": "Expense"}]}
        decided = {"kind": "payment", "subject": "erp-intake-pay:purchase|0999", "label": "Other", "value": "cash",
                   "source": "remembered", "options": [{"code": "cash", "name": "Cash"}]}
        self.docs = {"I:LI-1": {"state": "check", "items": [line, pay, posting]},
                     "I:LI-2": {"state": "check", "items": [decided]}}
        out = self.plan()
        self.assertEqual(sorted(out["documents"]), ["I:LI-1", "I:LI-2"])  # 预选照共用契约判可写，进计划复述
        # 确认前计划卡逐项列出照预选写的项：值与依据（12-04 ②）；已定的不列
        self.assertEqual([(row["value"], row["label"], row["why"]) for row in out["proposed"]],
                         [("@new", "New", "WHY-rule"), ("stock", "stock", "WHY-rule"), ("cash", "cash", "WHY-rule")])
        self.turn[0] += 1
        self.assertEqual(self.start(out["plan"])["status"], "started")
        answers = self.handed_answers[-1]
        self.assertEqual(sorted(answers), ["I:LI-1"])  # 只交有预选的那张；已定的不用答
        given = {row["kind"]: row for row in answers["I:LI-1"]}
        self.assertEqual({kind: row["value"] for kind, row in given.items()},
                         {"item": "@new", "payment": "cash", "goods_posting": "stock"})
        self.assertEqual(given["item"]["subject"], "erp-intake:LI-1:0")  # 产品按归类键写回记录的那一行
        self.assertFalse(given["item"]["remember"])
        self.assertFalse(given["payment"]["remember"])  # 预选只用这一次：不按对方记住
        self.assertTrue(given["goods_posting"]["remember"])  # 同 `record` 补记的整家公司口径

    def test_the_kept_proposals_are_the_same_as_the_answer_tool_keeps(self):
        # 计划交预选时按公司记住的那几类，与 `write_precheck.api.record` 补记的同一份（两处各写一份，这里核一致）
        import ast
        tree = ast.parse((CORE / "write_precheck/api.py").read_text(encoding="utf-8"))
        kept = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                    and getattr(node.targets[0], "id", "") == "KEPT_PROPOSALS")
        self.assertEqual(tuple(kept), tuple(self.plan_module.KEPT_PROPOSALS))

    def test_a_plan_whose_documents_were_all_left_out_says_why_not_invalid_request(self):
        # 11-30 云端真机：交过一次的任务再写，原来一律「请求无效」；现在逐张给原因，说明不让 CC 再建同一份计划
        self.hand_in_result = {"results": [], "status": "nothing_handed_in",
                               "skipped": [{"doc_id": "D001", "reason": "already_queued"}]}
        out = self.plan()
        self.turn[0] += 1
        started = self.start(out["plan"])
        self.assertEqual(started["handed"]["status"], "nothing_handed_in")
        self.assertEqual(started["note"], self.plan_module.OPERATOR_NOTHING_HANDED_NOTE)
        self.hand_in_result = {"results": [{"doc_id": "D002", "status": "queued"}],
                               "skipped": [{"doc_id": "D001", "reason": "already_queued"}]}
        out = self.plan()
        self.turn[0] += 1
        started = self.start(out["plan"])
        self.assertIn(self.plan_module.OPERATOR_SKIPPED_NOTE, started["note"])

    def test_an_operator_start_with_no_computer_of_the_user_does_not_say_handed_to_a_computer(self):
        # 11-16 H 组（测试机1 H5）：交单了，任务主人却没有能写的电脑，CC 照「已交给电脑」说。改成照产品那句（单据页同一句）说清
        self.computer = "CC Desktop not connected"
        out = self.plan()
        self.turn[0] += 1
        started = self.start(out["plan"])
        self.assertEqual(started["status"], "started")
        self.assertEqual(started["no_computer"], "CC Desktop not connected")
        self.assertIn("CC Desktop not connected", started["note"])
        self.assertNotEqual(started["note"], self.plan_module.OPERATOR_START_NOTE)

    def test_a_document_changed_after_the_plan_is_left_out(self):
        out = self.plan()
        self.docs["D003"] = {"state": "check", "items": [{"kind": "account", "subject": "x", "value": "5101", "label": "",
                                                          "source": "remembered"}]}  # 计划后改了科目
        self.turn[0] += 1
        started = self.start(out["plan"])
        self.assertEqual(started["changed"], ["D003"])
        self.assertNotIn("D003", self.handed[0][2])
        self.assertEqual(len(self.handed[0][2]), 57)

    def test_a_stop_after_the_plan_keeps_it_from_starting(self):
        out = self.plan()
        self.turn[0] += 1
        self.stopped[0] = FAKE.now()
        self.assertEqual(self.start(out["plan"])["status"], "stopped")
        self.assertEqual(self.handed, [])

    def test_nothing_writable_says_why_and_offers_no_start(self):
        self.docs = {"D001": {"state": "not_writable", "reason": "period_locked"}}
        out = self.plan()
        self.assertEqual((out["status"], out["count"]), ("nothing_to_write", 0))
        self.assertIn({"doc_id": "D001", "reason": "period_locked"}, out["skipped"])
        self.assertEqual((out["plan"], FAKE.db.rows), ("", {}))  # 不存计划：页面不出「录吧」
        self.assertEqual(FAKE.published, [])

    def test_a_document_the_plan_itself_skips_carries_its_number_and_party(self):
        # 12-04 真机：未选账套（ledger_needed）那张在计划卡上只显示「单据」——计划自己判定跳过的单按产品判定补单号与对方
        self.docs = {"D001": {"state": "not_writable", "reason": "ledger_needed", "ref": "W5NEW-1204-01", "party": "ACME"}}
        out = self.plan()
        self.assertEqual(out["status"], "nothing_to_write")
        row = next(item for item in out["skipped"] if item["doc_id"] == "D001")
        self.assertEqual((row["reason"], row["ref"], row["party"]), ("ledger_needed", "W5NEW-1204-01", "ACME"))

    def test_every_skipped_document_carries_number_party_date_and_amount_whatever_the_reason(self):
        # 12-04 真机第 5 任：本次不录的带全了，未选账套（计划自己判定跳过）那张只有 doc_id——不管跳过原因，都从待录清单那一处补全四项
        self.docs = {"D001": {"state": "not_writable", "reason": "ledger_needed", "ref": "PRE-1", "party": "PRE-PARTY"},
                     "D002": {"state": "check", "items": []}}
        self.described = {"D001": {"ref": "W5NEW-1204-01", "party": "ACME", "date": "2026-12-04", "total": 214},
                          "D007": {"ref": "R-7", "party": "P-7", "date": "2026-12-01", "total": 100}}
        out = self.plan()
        rows = {item["doc_id"]: item for item in out["skipped"]}
        for doc_id, reason in (("D001", "ledger_needed"), ("D007", "moved_to_not_entered")):
            self.assertEqual(rows[doc_id]["reason"], reason)
            self.assertEqual({key: rows[doc_id][key] for key in ("ref", "party", "date", "total")}, self.described[doc_id])

    def test_a_document_with_broken_data_is_skipped_alone_and_the_plan_writes_the_rest(self):
        # 12-04 真机：一张数量是 abc 的旧坏单让判定抛错、整份计划建不出来——逐张重判，坏的那张跳过（read_failed），别的照写
        import decimal
        self.docs = {"D001": {"state": "check", "items": []}, "D002": {"state": "check", "items": []}}
        products = sys.modules["pearnly_core.write_precheck.products"]
        check = products.check

        def broken(company, ids, *rest):
            if "D002" in ids:
                decimal.Decimal("abc")
            return check(company, ids, *rest)

        products.check = broken
        self.addCleanup(setattr, products, "check", check)
        frappe = sys.modules["frappe"]
        logged = []
        for name, value in (("log_error", lambda **kw: logged.append(kw.get("title"))), ("get_traceback", lambda *a, **k: "tb"),
                            ("clear_messages", lambda: None)):
            patcher = mock.patch.object(frappe, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        out = self.plan()
        self.assertEqual((out["status"], out["documents"]), ("ready", ["D001"]))
        self.assertIn("read_failed", {item["reason"] for item in out["skipped"] if item["doc_id"] == "D002"})
        self.assertEqual(len(logged), 1)  # 坏的那张记一条错误日志

    def test_an_empty_operator_month_says_how_many_other_months_have(self):
        """11-13 测试机1：6 月的单放在 10 月的代录对话里，计划只回「0 张」不说原因。这个月没有可录的、别的月份有：带上服务端数的
        各月张数，叫 CC 说清再用提问卡问要不要改月份（A 线 11-15）。"""
        self.docs = {}
        self.elsewhere = [{"month": "2026-06", "count": 1}, {"month": "2026-05", "count": 3}]
        out = self.plan()
        self.assertEqual((out["status"], out["count"], out["plan"]), ("nothing_to_write", 0, ""))
        self.assertEqual((out["period"], out["other_months"]), ("2026-10", self.elsewhere))
        self.assertEqual(self.elsewhere_calls, [("CO-1", "2026-10")])
        self.assertIn("pearnly_operator_month", out["note"])
        self.assertIn("ask_user", out["note"])
        # 别的月份也没有：照旧只说原因
        self.elsewhere = []
        out = self.plan()
        self.assertNotIn("other_months", out)
        self.assertEqual(out["note"], self.plan_module.NOTHING_NOTE)
        # 有可录的：不查别的月份
        self.docs, self.elsewhere_calls = {"D001": {"state": "check", "items": []}}, []
        self.assertEqual(self.plan()["status"], "ready")
        self.assertEqual(self.elsewhere_calls, [])

    def test_an_empty_direct_plan_never_counts_other_months(self):
        self.conversation(operator_task="")
        self.docs = {"D001": {"state": "not_writable", "reason": "period_locked"}}
        self.elsewhere = [{"month": "2026-06", "count": 1}]
        out = self.plan(documents=["D001"])
        self.assertNotIn("other_months", out)
        self.assertEqual(self.elsewhere_calls, [])

    def test_again_lets_an_entered_document_in_only_when_the_user_said_so(self):
        out = self.plan(again=["D010"])
        self.assertIn("D010", out["documents"])
        self.turn[0] += 1
        self.start(out["plan"])
        self.assertEqual(self.handed[0][3], ["D010"])

    def test_enter_again_chosen_on_the_start_card_needs_no_word_in_the_conversation(self):
        self.chosen_again = ["D010"]
        out = self.plan()
        self.assertIn("D010", out["documents"])
        self.turn[0] += 1
        self.start(out["plan"])
        self.assertEqual(self.handed[0][3], ["D010"])

    def test_a_new_plan_replaces_the_one_not_started(self):
        first = self.plan()
        second = self.plan()
        self.assertEqual(FAKE.db.rows[first["plan"]]["status"], "replaced")
        self.turn[0] += 1
        self.assertEqual(self.start(first["plan"])["status"], "not_awaiting")
        self.assertEqual(self.start(second["plan"])["status"], "started")

    def test_direct_push_only_pushes_documents_of_a_started_plan_until_a_stop(self):
        self.conversation(operator_task="")
        allowed, refused = self.plan_module.permit(["D001"])
        self.assertEqual((allowed, refused), ([], {"D001": "not_started"}))  # 没有计划：不推
        out = self.plan(documents=["D001", "D002"])
        self.assertEqual(self.plan_module.permit(["D001"])[1], {"D001": "not_started"})  # 还没开始：不推
        self.turn[0] += 1
        self.assertEqual(self.start(out["plan"])["status"], "started")
        self.assertEqual(self.handed, [])  # 直写由 CC 接着用推送工具推
        self.assertEqual(self.plan_module.permit(["D001", "D009"]), (["D001"], {"D009": "not_in_plan"}))
        self.stopped[0] = FAKE.now()
        self.assertEqual(self.plan_module.permit(["D002"]), ([], {"D002": "stopped"}))
        # 不在 CC 对话里执行（网页待处理、定时任务）不经计划
        sys.modules["frappe"].local.pearnly_assistant = None
        self.assertEqual(self.plan_module.permit(["D005"]), (["D005"], {}))

    def test_a_direct_conversation_without_a_company_is_refused(self):
        self.conversation(operator_task="", project="")
        out = self.plan(documents=["D001"])
        self.assertEqual(out["status"], "no_company")
        self.assertIn("pearnly_file_conversation", out["note"])
        self.assertEqual(FAKE.db.rows, {})

    def test_the_plan_belongs_to_its_conversation(self):
        out = self.plan()
        FAKE.db.rows[out["plan"]]["session_id"] = "sesn_other"
        self.turn[0] += 1
        with self.assertRaises(_Throw):
            self.start(out["plan"])

    def test_both_tools_are_declared_for_both_modes_and_direct_push_asks_the_plan(self):
        source = (CORE / "assistant/tools.py").read_text(encoding="utf-8")
        for name, handler in (("pearnly_write_plan", "write_plan.tool_plan"), ("pearnly_write_start", "write_plan.tool_start")):
            block = source[source.index(f'{{"name": "{name}"'):]
            block = block[:block.index('"handler"') + 80]
            self.assertIn(handler, block)
            self.assertNotIn('"modes"', block)
        for path in ("apps/pearnly_cowork/pearnly_cowork/assistant/tools.py",
                     "apps/pearnly_erp_portal/pearnly_erp_portal/express/cc_tools.py"):
            text = (ROOT / path).read_text(encoding="utf-8")
            push = text[text.index("def push_documents(tool_input)"):]
            push = push[:push.index("\ndef ")]
            self.assertIn("direct_push.permitted(names)", push)

    def test_a_plan_lists_each_retargeted_document_with_its_old_and_new_account_set(self):
        # A 线 11-12（主会话三条）：产品按「目标 = 本对话账套」判，原来指着同公司另一本的逐张带 {from, to}；别家公司的进 skipped
        # （原因同写入闸），不改投；建计划不写票（判定只看，票上的目标由产品在真推送那一刻才改）
        self.conversation()
        moved = {"from": {"connection": "EXP1", "account_set": "K9", "label": "T.9"},
                 "to": {"connection": "EXP1", "account_set": "K8", "label": "T.8"}}
        self.docs["D001"] = {"state": "check", "items": [], "retargeted": moved}
        self.docs["D003"] = {"state": "not_writable", "reason": "not_this_company_book", "items": []}
        out = self.plan(documents=["D001", "D002", "D003"])
        self.assertEqual(out["documents"], ["D001", "D002"])
        self.assertEqual(out["retargeted"], [{"document": "D001", **moved}])
        self.assertIn("list them separately", out["note"])
        self.assertEqual(out["skipped"], [{"doc_id": "D003", "reason": "not_this_company_book"}])
        # 没有改投的计划不带这一项、说明照旧
        out = self.plan(documents=["D002"])
        self.assertNotIn("retargeted", out)
        self.assertNotIn("list them separately", out["note"])

    # B5（A 线 11-12）：计划记下建计划时的本对话账套；开始 / 放行时它变了（右栏改了、CC 用 pearnly_conversation_ledger 换了）
    # 就不写，回 ledger_changed，叫模型按新账套重新建计划并复述（复述的是 T.8，不能写进 T.9）
    def test_an_operator_plan_is_not_started_after_the_account_set_changed(self):
        self.book = ("EXP1|t8", "T.8")
        out = self.plan()
        self.assertEqual(FAKE.db.rows[out["plan"]]["ledger"], "EXP1|t8")
        self.book = ("EXP1|t9", "T.9")
        self.turn[0] += 1
        refused = self.start(out["plan"])
        self.assertEqual(refused["status"], "ledger_changed")
        self.assertIn("Make a new plan", refused["note"])
        self.assertIn("T.9", refused["note"])
        self.assertEqual(self.handed, [])
        self.assertEqual(FAKE.db.rows[out["plan"]]["status"], "replaced")  # 页面的「录吧」随之消失

    def test_a_started_direct_plan_stops_pushing_after_the_account_set_changed(self):
        self.conversation(operator_task="")
        self.book = ("EXP1|t8", "T.8")
        out = self.plan(documents=["D001", "D002"])
        self.turn[0] += 1
        self.assertEqual(self.start(out["plan"])["status"], "started")
        self.assertEqual(self.plan_module.permit(["D001"]), (["D001"], {}))
        self.book = ("", "")  # 改成了未定
        self.assertEqual(self.plan_module.permit(["D001", "D002"]), ([], {"D001": "ledger_changed", "D002": "ledger_changed"}))
        self.assertIn("ledger_changed", self.plan_module.PERMIT_NOTES)

    def test_a_plan_with_the_old_id_of_the_same_book_still_pushes(self):
        # 账套身份跨电脑（A 线 11-12）：计划记的是旧编号「连接|键」，此刻读出的是同一本的新编号 → 不判 ledger_changed
        self.conversation(operator_task="")
        self.book = ("EXP1|t8", "T.8")
        out = self.plan(documents=["D001"])
        self.turn[0] += 1
        self.assertEqual(self.start(out["plan"])["status"], "started")
        self.book = ("f0d9eb730fc68b32b827ebf17cd4422e3e4fc13b", "T.8")
        self.same_book = {"EXP1|t8", "f0d9eb730fc68b32b827ebf17cd4422e3e4fc13b"}
        self.assertEqual(self.plan_module.permit(["D001"]), (["D001"], {}))
        self.same_book = set()  # 不是同一本：照旧判变了
        self.assertEqual(self.plan_module.permit(["D001"]), ([], {"D001": "ledger_changed"}))

    def test_a_product_without_a_conversation_account_set_is_not_affected(self):
        out = self.plan()
        self.assertEqual(FAKE.db.rows[out["plan"]]["ledger"], "")
        self.turn[0] += 1
        self.assertEqual(self.start(out["plan"])["status"], "started")


if __name__ == "__main__":
    unittest.main()
