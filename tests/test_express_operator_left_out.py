"""代录开始前「这次不录」（12-03 拼车 O2）：用户在代录对话里说跳过的单（任务的 ``left_out``）不进写入计划、也不交单，跳过原因
``left_out``；票本身不动，下次的任务照常列出。``api.waiting`` 是写入计划（`assistant.write_plan.make`）与交单（`api.start`）共用的
那份清单，ERP、Cowork 同一份（产品只给 ``sources`` / ``precheck``）。不连库。"""
import contextlib
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class _Throw(Exception):
    pass


class LeftOutWaitingTests(unittest.TestCase):
    def setUp(self):
        self.tasks_rows = {"t1": {"name": "t1", "owner": "a@example.com", "left_out": json.dumps(["I:LI-2"])},
                           "t2": {"name": "t2", "owner": "b@example.com", "left_out": json.dumps(["I:LI-1"])}}
        frappe = types.ModuleType("frappe")
        frappe.session = types.SimpleNamespace(user="a@example.com")
        frappe._ = lambda text: text
        frappe._dict = dict
        frappe.whitelist = lambda *a, **k: (lambda fn: fn)

        def throw(message, exc=None):
            raise _Throw(message)

        def get_value(doctype, filters, field):
            row = self.tasks_rows.get(filters["name"])
            return row.get(field) if row and row["owner"] == filters["owner"] else None

        frappe.throw = throw
        frappe.parse_json = lambda text: json.loads(text) if isinstance(text, str) else text
        frappe.db = types.SimpleNamespace(get_value=get_value, commit=lambda: None)
        sources = [{"doc_id": "I:LI-1", "group": "purchase"}, {"doc_id": "I:LI-2", "group": "purchase", "ref": "W9LO-02", "party": "ACME", "date": "2026-10-03", "total": 214},
                   {"doc_id": "P:PI-9", "group": "skip"}]
        products = types.SimpleNamespace(
            sources=lambda company, period, offset, limit: {"documents": [dict(r) for r in sources], "next_offset": None},
            precheck=lambda company, ids, **kw: {"documents": [{"doc_id": i, "state": "ready"} for i in ids]})
        tasks = types.SimpleNamespace(DOCTYPE="Pearnly Express Operator Task", RESULT_UNKNOWN="push.result_unknown", HAND_MAX=200,
                                      first_batch=lambda ids, again=(): (list(ids), []),
                                      _user=lambda: frappe.session.user,
                                      left_out=lambda doc: [str(i) for i in json.loads(doc.get("left_out") or "[]")],
                                      entered_choices=lambda name: {}, stopped_since=lambda doc, passed: False, _ledger_id=lambda name: "")
        listed = types.SimpleNamespace(remember=lambda task, company, rows: {}, gone=lambda *a, **k: [],
                                       ENTERED="already_entered", LEFT="no_longer_waiting")
        package = types.ModuleType("pearnly_core.express_operator")
        package.listed, package.products, package.tasks = listed, products, tasks
        # 一张坏单只坏它自己（真实现，只依赖 frappe）
        sys.modules["frappe"] = frappe
        spec_isolate = importlib.util.spec_from_file_location(
            "lo_isolate", ROOT / "apps/pearnly_core/pearnly_core/express_operator/isolate.py")
        package.isolate = importlib.util.module_from_spec(spec_isolate)
        spec_isolate.loader.exec_module(package.isolate)
        package.book_change = types.SimpleNamespace()
        package.in_turn = types.SimpleNamespace()  # 只被引入，待录清单这几条不交单
        package.same_ticket = types.SimpleNamespace(settled=lambda documents: set(), partners=lambda *a: [], mates=lambda *a: {}, repeats=lambda *a, **k: {}, marked=lambda documents, found: documents)
        spec_limits = importlib.util.spec_from_file_location(
            "lo_limits", ROOT / "apps/pearnly_core/pearnly_core/express_operator/limits.py")
        package.limits = importlib.util.module_from_spec(spec_limits)
        spec_limits.loader.exec_module(package.limits)
        package.shapes = types.SimpleNamespace(GROUPS=("purchase", "sales", "skip"))
        package.uploads = types.SimpleNamespace()
        originals = types.ModuleType("pearnly_core.originals")
        originals.local_file, originals.upload_limits = types.SimpleNamespace(), types.SimpleNamespace()
        rules = types.ModuleType("pearnly_core.originals.rules")
        rules.UPLOAD_MAX_BYTES = 1
        errors = types.ModuleType("pearnly_core.execution.errors")
        errors.Deferred = type("Deferred", (Exception,), {})
        core = types.ModuleType("pearnly_core")
        core.__path__ = []
        assistant = types.ModuleType("pearnly_core.assistant")
        assistant.ledger = types.SimpleNamespace(held=lambda task, book: contextlib.nullcontext())
        spec_time = importlib.util.spec_from_file_location("lo_site_time", ROOT / "apps/pearnly_core/pearnly_core/site_time/__init__.py")
        core.site_time = importlib.util.module_from_spec(spec_time)
        spec_time.loader.exec_module(core.site_time)
        stubs = {"frappe": frappe, "pearnly_core": core,
                 "pearnly_core.express_operator": package, "pearnly_core.assistant": assistant, "pearnly_core.originals": originals,
                 "pearnly_core.originals.rules": rules, "pearnly_core.execution": types.ModuleType("pearnly_core.execution"),
                 "pearnly_core.execution.errors": errors}
        self.saved = {key: sys.modules.get(key) for key in stubs}
        sys.modules.update(stubs)
        spec = importlib.util.spec_from_file_location("lo_api", ROOT / "apps/pearnly_core/pearnly_core/express_operator/api.py")
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value

    def test_documents_left_out_of_the_task_are_skipped_with_their_own_reason(self):
        doc_ids, _groups, skipped = self.api.waiting("CO-1", "2026-10", [], task="t1")
        self.assertEqual(doc_ids, ["I:LI-1"])
        # 带单号、对方、日期、金额（同待录清单），写入计划复述时说得出是哪张（12-04 真机：只有 doc_id，CC 说不出单号）
        self.assertIn({"doc_id": "I:LI-2", "reason": self.api.LEFT_OUT, "ref": "W9LO-02", "party": "ACME",
                       "date": "2026-10-03", "total": 214}, skipped)
        self.assertIn({"doc_id": "P:PI-9", "reason": "moved_to_not_entered"}, skipped)

    def test_details_carry_number_party_date_and_amount_of_every_document(self):
        # 写入计划给所有跳过的单补全用的同一份（不管跳过原因，12-04 真机第 5 任）
        details = {}
        self.api.waiting("CO-1", "2026-10", [], task="t1", details=details)
        self.assertEqual(details["I:LI-2"], {"ref": "W9LO-02", "party": "ACME", "date": "2026-10-03", "total": 214})
        self.assertEqual(set(details), {"I:LI-1", "I:LI-2", "P:PI-9"})

    def test_handing_in_a_document_outside_a_started_task_does_not_precheck_the_whole_waiting_list(self):
        # 12-04 真机（op_mr51nmtuln）：任务录 A 时说「B 也录」，交单时为认 B 还在不在待录去预检了整份清单，清单里另一张读坏的
        # 销售单（数量 abc）抛错，B「工具执行失败」——只认资料行，不预检；B 作为新行交进同一任务，分组照资料行
        frappe = sys.modules["frappe"]
        frappe.PermissionError = PermissionError
        self.api.products.enabled = lambda: True
        self.api.products.allowed = lambda user, company: True

        def precheck(company, ids):
            raise ValueError("a broken document in the waiting list")

        self.api.products.precheck = precheck
        locked = types.SimpleNamespace(name="t1", company="CO-1", status="queued", get=lambda key, default=None: [])
        frappe.get_doc = lambda *a, **k: locked
        tasks = self.api.tasks
        tasks._own_name = lambda name, for_update=False: name
        tasks.view = lambda doc: {"period": "2026-10"}
        tasks.expired = lambda doc: False
        handed = {}

        def rehand(doc, doc_ids, answers=None, again=(), fresh=(), groups=None, book=None, passed=None):
            handed.update(doc_ids=list(doc_ids), fresh=list(fresh), groups=dict(groups or {}))
            return [{"doc_id": d, "status": "queued"} for d in fresh], []

        tasks.rehand = rehand
        out = self.api.start("CO-1", ["I:LI-2", "I:LI-404"], task="t1")
        self.assertEqual(handed["fresh"], ["I:LI-2"])          # 还在待录的交进任务；不在清单里的不交
        self.assertEqual(handed["groups"], {"I:LI-2": "purchase"})
        self.assertEqual(out["results"], [{"doc_id": "I:LI-2", "status": "queued"}])

    def test_a_waiting_document_with_broken_data_is_skipped_alone_with_read_failed(self):
        # 12-04 真机：待录里一张数量是 abc 的旧坏单让整批预检抛错——逐张重读，坏的那张跳过（read_failed）、带单号四项，别的照列
        import decimal
        frappe = sys.modules["frappe"]
        frappe.log_error = lambda **kw: None
        frappe.get_traceback = lambda *a, **k: "tb"
        frappe.clear_messages = lambda: None

        def precheck(company, ids):
            for doc_id in ids:
                if doc_id == "I:LI-1":
                    decimal.Decimal("abc")
            return {"documents": [{"doc_id": i, "state": "ready"} for i in ids]}

        self.api.products.precheck = precheck
        doc_ids, _groups, skipped = self.api.waiting("CO-1", "2026-10", [])
        self.assertEqual(doc_ids, ["I:LI-2"])
        self.assertIn({"doc_id": "I:LI-1", "reason": "read_failed"}, skipped)

    def test_what_the_operator_cannot_enter_is_skipped_with_its_reason_and_the_rest_are_written(self):
        """12-22 代录对照直写 G-07 / G-13：按台号码、收银日汇总不悄悄消失、也不录成别的单：这次不写，带原因列进跳过。"""
        for code in self.api.limits.CODES:
            self.api.products.precheck = lambda company, ids, code=code: {"documents": [
                {"doc_id": i, "state": "blocked", "reason": code} if i == "I:LI-1" else {"doc_id": i, "state": "ready"} for i in ids]}
            doc_ids, _groups, skipped = self.api.waiting("CO-1", "2026-10", ["I:LI-1"])  # 说了「再录一次」也一样
            self.assertEqual(doc_ids, ["I:LI-2"])
            self.assertEqual([item["reason"] for item in skipped if item["doc_id"] == "I:LI-1"], [code])
        words = (ROOT / "apps/pearnly_core/pearnly_core/i18n/messages.tsv").read_text(encoding="utf-8")
        page = (ROOT / "frontend/assistant/src/i18n.ts").read_text(encoding="utf-8")
        for code in self.api.limits.CODES:
            for prefix in ("guide.reason.", "operator.report.reason."):
                self.assertIn(f"\t{prefix}{code}\n", words)
            self.assertEqual(page.count(f"      {code}: "), 4, code)  # 四语

    def test_only_this_task_counts_and_without_a_task_nothing_is_left_out(self):
        self.assertEqual(self.api.waiting("CO-1", "2026-10", [])[0], ["I:LI-1", "I:LI-2"])            # 没有任务（直写）不读
        self.assertEqual(self.api.waiting("CO-1", "2026-10", [], task="t2")[0], ["I:LI-1", "I:LI-2"])  # 别人的任务不算
        self.assertEqual(self.api.waiting("CO-1", "2026-10", [], task="t9")[0], ["I:LI-1", "I:LI-2"])  # 没有这个任务

    def test_the_reason_has_a_stop_exit_and_words(self):
        stop_exits = (ROOT / "apps/pearnly_core/pearnly_core/assistant/stop_exits.py").read_text(encoding="utf-8")
        self.assertIn(f'"{self.api.LEFT_OUT}": ask(', stop_exits)
        words = (ROOT / "apps/pearnly_core/pearnly_core/i18n/messages.tsv").read_text(encoding="utf-8")
        self.assertIn(f"\tguide.reason.{self.api.LEFT_OUT}\n", words)
        plan = (ROOT / "apps/pearnly_core/pearnly_core/assistant/write_plan.py").read_text(encoding="utf-8")
        self.assertIn(f'SKIP_LEFT_OUT = "{self.api.LEFT_OUT}"', plan)  # 写入计划登记的跳过原因与这里同一个码


if __name__ == "__main__":
    unittest.main()
