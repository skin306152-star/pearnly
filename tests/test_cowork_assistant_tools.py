"""Cowork 智能体工具（ADR-019）的离线检查：声明完整、步骤名有译文、推送请求号确定、筛选口径、逐张提交。

不连库：Frappe 与 Cowork 各域服务用最小替身，只看工具层自己的逻辑。
"""
from pathlib import Path
import importlib.util
import json
import pathlib
import sys
import types
import unittest
from moved_modules import moved  # noqa: E402  （ADR-025 搬进共用层的模块）
import uuid
from datetime import date, datetime, timezone
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
COWORK = ROOT / "apps/pearnly_cowork/pearnly_cowork"
CORE = ROOT / "apps/pearnly_core/pearnly_core"


_CORE_DIR = Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core"
# 搬进共用层的纯函数包（ADR-025）：替身包带真的目录，子模块照样按文件导入或由测试换成替身
_CORE_PACKAGES = ("express_rules", "express_rules.contracts", "express_rules.push", "express_rules.targets",
                  "cc_desktop", "cc_desktop.wire")


def _core_stub():
    """共用层的替身包：仍能导入真的纯函数子包（ADR-025：Express 写账规则在 ``pearnly_core.express_rules``）。"""
    module = types.ModuleType("pearnly_core")
    module.__path__ = [str(_CORE_DIR)]
    _core_packages()
    return module


def _core_packages():
    for name in _CORE_PACKAGES:
        full = "pearnly_core." + name
        if full not in sys.modules:
            package = types.ModuleType(full)
            package.__path__ = [str(_CORE_DIR.joinpath(*name.split(".")))]
            sys.modules[full] = package


class _Frappe(types.ModuleType):
    class ValidationError(Exception):
        pass

    class PermissionError(Exception):
        pass

    class DoesNotExistError(Exception):
        pass

    class AuthenticationError(Exception):
        pass

    class QueryDeadlockError(Exception):
        pass

    def __init__(self):
        super().__init__("frappe")
        self.calls, self.commits, self.rollbacks = [], 0, 0
        self.rows, self.grouped = [], []
        self.session = types.SimpleNamespace(user="a@example.com")
        self.local = types.SimpleNamespace(lang="en", site="s1", pearnly_assistant=None, message_log=[])
        self.db = types.SimpleNamespace(commit=self._commit, rollback=self._rollback,
                                        get_value=lambda *a, **k: ("express", 3))

    def _commit(self):
        self.commits += 1

    def _rollback(self):
        self.rollbacks += 1

    def get_list(self, doctype, **kwargs):
        """按 limit_start / limit_page_length 从 `rows` 切（每次给新副本：工具会改行）；数总数的查询回 total。
        按一列分组计数的（各账套几张）另记在 `grouped`，`calls` 仍只是列表与总数：分组只认等值筛选，同列表不看别的条件。"""
        if kwargs.get("group_by"):
            self.grouped.append(kwargs)
            field, counts = kwargs["group_by"], {}
            equal = {key: value for key, value in (kwargs.get("filters") or {}).items() if isinstance(value, str)}
            for row in self.rows:
                if all(row.get(key) == value for key, value in equal.items()):
                    counts[row.get(field)] = counts.get(row.get(field), 0) + 1
            return [{field: value, "count": count} for value, count in counts.items()]
        self.calls.append(kwargs)
        if kwargs.get("fields") and isinstance(kwargs["fields"][0], dict):
            return [{"total": len(self.rows)}]
        start, size = kwargs.get("limit_start") or 0, kwargs.get("limit_page_length")
        return [dict(row) for row in self.rows[start:start + size if size else None]]

    def clear_messages(self):
        pass

    # CC 改单据的来源记录（`assistant.document_checks`，Frappe 原生 Comment）：插入的记在 `comments`，按单据读回
    comments = []

    def get_doc(self, values):
        comments = self.comments
        return types.SimpleNamespace(insert=lambda ignore_permissions=False: comments.append(dict(values)))

    def get_all(self, doctype, filters=None, fields=None, order_by=None, limit_page_length=None):
        if doctype != "Comment":
            return []
        rows = [row for row in self.comments if all(row.get(key) == value for key, value in (filters or {}).items())]
        return [types.SimpleNamespace(owner="a@example.com", creation=f"2026-11-03 10:00:{index:02d}",
                                      content=row["content"]) for index, row in enumerate(rows)][::-1]

    def throw(self, message, exc=None):
        raise (exc or self.ValidationError)(message)

    @staticmethod
    def _(text, lang=None):
        return text


def _stub_person_names():
    """共用显示名（`pearnly_core.account.names`）换成原样回账号的替身：这里不测人名，测的是取名之外的行为。"""
    names = types.ModuleType("pearnly_core.account.names")
    names.display_name = lambda user: str(user or "")
    names.display_names = lambda users: {str(user): str(user) for user in users or () if user}
    sys.modules["pearnly_core.account.names"] = names
    if "pearnly_core.account" in sys.modules:
        sys.modules["pearnly_core.account"].names = names


def _install():
    frappe = _Frappe()
    sys.modules["frappe"] = frappe
    _stub_person_names()
    names = ["pearnly_cowork", "pearnly_cowork.access", "pearnly_cowork.assistant", "pearnly_cowork.connections",
             "pearnly_cowork.folder_intake",
             "pearnly_cowork.history", "pearnly_cowork.push", "pearnly_cowork.push.application"]
    for name in names:
        sys.modules[name] = types.ModuleType(name)
    leaf = {
        "pearnly_cowork.access.scope": dict(require_read=lambda: None, require=lambda feature: None, own_filters=lambda *a: {}),
        # 「本公司」（`access.own_company`，12-14）：这里的用例没有公司主档，按工作空间税号兜底（同改前口径）
        "pearnly_cowork.access.own_company": dict(
            tax=lambda workspace, **k: (sys.modules["frappe"].db.get_value("Cowork Workspace", workspace, "tax_id") or "")
            if workspace else ""),
        "pearnly_cowork.connections.api": dict(request_refresh=lambda *a: {},
                                                ensure_account_masters=lambda *a: {"state": "ready"}),
        "pearnly_cowork.connections.service": dict(
            records=lambda *a: [], targets=lambda name: {},
            main_of=lambda rows, adapter: next((r for r in rows or () if r.get("adapter") == adapter and r.get("main")),
                                               None)),
        "pearnly_cowork.folder_intake.destinations": dict(online=lambda *a: True, pin=lambda connection, key, chosen="": chosen, intake_state=lambda *a: "ready",
                                                          READY="ready", UNREACHABLE="unreachable", MISSING="missing",
                                                          of=lambda adapter: None),
        "pearnly_cowork.folder_intake.readers": dict(resolve=lambda value, root=None: ("", value),
                                                     state=lambda device, connection: {}),
        "pearnly_cowork.folder_intake.rules": dict(listing=lambda: {}, run_now=lambda n: {}, runs=lambda n: {},
                                                   waiting=lambda *a: None, account_label=lambda c, k: k,
                                                   master_names=lambda c, k: {},
                                                   continues_from=lambda reader, root, folder, current=None: None),
        "pearnly_cowork.history.push_state": dict(record_failure=lambda *a: None),
        "pearnly_cowork.history.storage": dict(read=lambda name: None, declare_direction=lambda names, direction: []),
        "pearnly_cowork.push.application.service": dict(last_withdrawn=lambda name: ""),  # 没有被人撤回的（D-177）
        "pearnly_cowork.push.application.api": dict(),
        # 结果不明的票原来那台电脑能不能核（另有 test_cowork_push_recheck）：默认不是这种
        "pearnly_cowork.push.recheck": dict(again=lambda name: "", outlet=lambda record: "", of_document=lambda name: "ask"),
        # 推送原因按用户语言给模型（真的 reason_text 要查翻译表，这里标出「翻过了」）
        "pearnly_cowork.push.export_facts": dict(reason_text=lambda reason: "said:" + reason),
        # 推送记录此刻是不是在等 Express 关闭（只读查询，另有 test_cowork_express_wait）：默认没有在等的
        "pearnly_cowork.push.express_wait": dict(many=lambda names, moment=None: {}, CODE="ACCOUNT_BUSY_LOCKED",
                                                 account=lambda connection, account_key, moment=None: False),
    }
    for name, attrs in leaf.items():
        module = types.ModuleType(name)
        module.__dict__.update(attrs)
        sys.modules[name] = module
        parent, _, child = name.rpartition(".")
        setattr(sys.modules[parent], child, module)
    # 定时任务的纯规则（默认值各类、哪类适用）用真的：工具的说明与校验要与它一致
    spec = importlib.util.spec_from_file_location("pearnly_cowork.folder_intake.contracts",
                                                  COWORK / "folder_intake/contracts.py")
    contracts = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(contracts)
    sys.modules[spec.name] = sys.modules["pearnly_cowork.folder_intake"].contracts = contracts
    # 报税的纯规则（所得类型码）也用真的：工具的枚举取自它；共用票种规则一并按文件载入，不把整个共用层放上路径。
    # 认 50 ทวิ 的口径规则（`contracts.document_policy`）也用真的：识别结果说「预扣税凭证」与报税草稿同一条规则
    for name in ("pearnly_core", "pearnly_core.tax_documents", "pearnly_cowork.tax", "pearnly_cowork.contracts"):
        sys.modules[name] = _core_stub() if name == "pearnly_core" else types.ModuleType(name)
    for name, path in (("pearnly_core.tax_documents.codes", CORE / "tax_documents/codes.py"),
                       ("pearnly_core.tax_documents.amounts", CORE / "tax_documents/amounts.py"),
                       ("pearnly_core.tax_documents.ledger_guard", CORE / "tax_documents/ledger_guard.py"),
                       ("pearnly_core.tax_documents.rules", CORE / "tax_documents/rules.py"),
                       ("pearnly_core.tax_documents.payment_terms", CORE / "tax_documents/payment_terms.py"),
                       ("pearnly_core.tax_documents.printed_parties", CORE / "tax_documents/printed_parties.py"),
                       ("pearnly_cowork.contracts.document_policy", COWORK / "contracts/document_policy.py"),
                       ("pearnly_cowork.access.search_rules", COWORK / "access/search_rules.py"),
                       ("pearnly_cowork.tax.periods", COWORK / "tax/periods.py"),
                       ("pearnly_cowork.tax.thai_words", COWORK / "tax/thai_words.py"),
                       ("pearnly_cowork.tax.wht", COWORK / "tax/wht.py")):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        parent, _, child = name.rpartition(".")
        setattr(sys.modules[parent], child, module)
    # 撞上写者锁时整笔重来的共用处（`push.application.conflicts` 经 `transaction.conflicts`）用真的：次数、退避与用尽时的原因都按它
    sys.modules["pearnly_core.transaction"] = types.ModuleType("pearnly_core.transaction")
    spec = importlib.util.spec_from_file_location("pearnly_core.transaction.conflicts", Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/transaction/conflicts.py")
    shared = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = sys.modules["pearnly_core.transaction"].conflicts = shared
    spec.loader.exec_module(shared)
    spec = importlib.util.spec_from_file_location("pearnly_core.transaction.snapshot", Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/transaction/snapshot.py")
    sys.modules[spec.name] = sys.modules["pearnly_core.transaction"].snapshot = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sys.modules[spec.name])
    spec = importlib.util.spec_from_file_location("pearnly_cowork.push.application.conflicts",
                                                  COWORK / "push/application/conflicts.py")
    conflicts = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = sys.modules["pearnly_cowork.push.application"].conflicts = conflicts
    spec.loader.exec_module(conflicts)
    # MR.ERP 推之前要选的（菜单、默认值）按方向挑的纯规则也用真的：工具与网页推送前那一步同一份判据
    sys.modules["pearnly_core.mrerp"] = types.ModuleType("pearnly_core.mrerp")
    for name, path in (("pearnly_core.mrerp.menus", CORE / "mrerp/menus.py"),
                       ("pearnly_core.mrerp.masters", CORE / "mrerp/masters.py"),
                       ("pearnly_core.mrerp.needs", CORE / "mrerp/needs.py")):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        parent, _, child = name.rpartition(".")
        setattr(sys.modules[parent], child, module)
    # 单据自检与改动记录（`assistant.document_checks`）用真的
    spec = importlib.util.spec_from_file_location("pearnly_cowork.assistant.document_checks",
                                                  COWORK / "assistant/document_checks.py")
    checks = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = sys.modules["pearnly_cowork.assistant"].document_checks = checks
    spec.loader.exec_module(checks)
    # 只写本对话公司的账套（`assistant.write_scope`）另有专门的测试（test_cc_write_scope）：这里放行一切，测的是别的行为
    scope_stub = types.ModuleType("pearnly_cowork.assistant.write_scope")
    scope_stub.check = lambda connection, account_set_key, company=None, day="", task="", whole_company=False: None
    scope_stub.keep = lambda options, connection_of=None, company=None, task="": list(options or ())
    # 本对话账套（A 线 11-12）同样另有专门的测试：这里一律当作没有（照旧取票上 / 模型给的）
    scope_stub.aim = lambda *a, **k: None
    scope_stub.pinned = lambda company=None, task="": None
    scope_stub.allowed = lambda company=None: None  # 按名字给的对象（单据、回读、草稿）同样不限，另有专门的测试
    scope_stub.key_of = lambda value: str(value or "").casefold()
    scope_stub.NO_COMPANY = "no_company"
    # 没归公司的对话（主会话 11-16）：默认当用户有多家公司（先问是哪家）；真实现另有 test_cc_write_scope
    scope_stub.only_company = lambda: ""
    scope_stub.company_needed = lambda **fields: {"status": "needs_company", "reason": "no_company", **fields,
                                                  "companies": [], "note": "Ask the user with ask_user which company"}
    sys.modules[scope_stub.__name__] = sys.modules["pearnly_cowork.assistant"].write_scope = scope_stub
    spec = importlib.util.spec_from_file_location("cowork_assistant_tools", COWORK / "assistant/tools.py")
    tools = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tools)
    return frappe, tools


frappe, tools = _install()


class DeclarationTests(unittest.TestCase):
    def test_every_tool_is_complete_and_translated(self):
        names = [t["name"] for t in tools.TOOLS]
        self.assertEqual(len(names), len(set(names)))
        terms = {line.split("\t", 1)[0] for line in (COWORK / "i18n/messages.tsv").read_text(encoding="utf-8").splitlines()}
        for tool in tools.TOOLS:
            self.assertTrue(tool["name"].startswith("cowork_"), tool["name"])
            self.assertTrue(tool["description"] and tool["input_schema"]["type"] == "object")
            module, _, attr = tool["handler"].rpartition(".")
            self.assertEqual(module, "pearnly_cowork.assistant.tools")
            self.assertTrue(callable(getattr(tools, attr)), attr)
            self.assertIn(tool["label"], terms, tool["name"])
            # 等「允许」时卡片上的问句也要有译文（`ask`，以及随参数变的 `ask_when`）
            for ask in [tool.get("ask")] + list((tool.get("ask_when") or {}).values()):
                if ask:
                    self.assertIn(ask, terms, tool["name"])
            for key in tool.get("ask_when") or {}:
                self.assertIn(key, tool["input_schema"]["properties"], tool["name"])
        hooks = (COWORK / "hooks.py").read_text(encoding="utf-8")
        self.assertRegex(hooks, r'pearnly_assistant_tools = \["pearnly_cowork\.assistant\.tools\.TOOLS"[,\]]')

    def test_every_tool_says_what_it_is_doing_while_it_runs(self):
        # 工作状态行（教程第 8 条）：执行中显示这一步的进行时（「正在识别单据」），本 App 自己声明、译文在本 App 术语表
        spec = importlib.util.spec_from_file_location("cowork_step_names", COWORK / "assistant/step_names.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        terms = {}
        for line in (COWORK / "i18n/messages.tsv").read_text(encoding="utf-8").splitlines()[1:]:
            cells = line.split("\t")
            if cells and cells[0]:
                terms[cells[0]] = cells[1:4]
        for tool in tools.TOOLS:
            running = module.STEP_NAMES.get(tool["name"])
            self.assertTrue(running, f"{tool['name']} needs a running step name")
            self.assertNotEqual(running, tool["label"], tool["name"])
            self.assertIn(running, terms, tool["name"])
            self.assertTrue(all(terms[running][:3]), f"{running} needs zh / th / ja")
        hooks = (COWORK / "hooks.py").read_text(encoding="utf-8")
        self.assertIn('pearnly_assistant_step_names = ["pearnly_cowork.assistant.step_names.STEP_NAMES"', hooks)

    def test_the_four_capabilities_are_covered(self):
        names = {t["name"] for t in tools.TOOLS}
        for name in ("cowork_companion_status", "cowork_push_documents", "cowork_folder_tasks", "cowork_push_results"):
            self.assertIn(name, names)

    def test_tools_only_use_public_services(self):
        source = (COWORK / "assistant/tools.py").read_text(encoding="utf-8")
        for forbidden in ("frappe.db.sql", "frappe.db.set_value", ".insert(", ".save(", "ignore_permissions"):
            self.assertNotIn(forbidden, source)


class BehaviourTests(unittest.TestCase):
    def setUp(self):
        frappe.calls.clear()

    def test_push_request_key_is_stable_per_version_and_changes_after_a_failure(self):
        first = tools._key("H-1", 3, "")
        self.assertEqual(first, tools._key("H-1", 3, ""))
        self.assertNotEqual(first, tools._key("H-1", 4, ""))
        self.assertNotEqual(first, tools._key("H-1", 3, "choice_needed:branch"))
        self.assertTrue(first.startswith("assistant:"))

    def test_document_filters(self):
        tools.list_documents({"push_state": "not_pushed", "uploaded_from": "2026-10-10", "limit": 500})
        call = frappe.calls[-1]
        self.assertEqual(call["filters"]["last_push_status"], ["is", "not set"])
        self.assertEqual(call["filters"]["creation"], [">=", "2026-10-10"])
        self.assertEqual(call["limit_page_length"], tools.LIST_MAX)
        tools.list_documents({"push_state": "failed"})
        self.assertEqual(frappe.calls[-1]["or_filters"],
                         [["last_push_status", "=", "manual"], ["last_push_reason", "is", "set"]])

    def test_documents_can_be_found_by_tax_id_or_party(self):
        tools.list_documents({"search": "0107-5650-00620"})
        call = frappe.calls[-1]
        self.assertIn(["seller_tax", "like", "%0107565000620%"], call["or_filters"])
        self.assertIn(["seller_name", "like", "%0107-5650-00620%"], call["or_filters"])
        self.assertIn(["filename", "like", "%0107-5650-00620%"], call["or_filters"])  # 预填只有文件名的单（复审第 3 轮）
        self.assertIn("seller_tax", call["fields"])
        # 记录号也认；% _ 按字面；先按先后找，一条都没有才放宽成不论先后（12-22）
        before = len(frappe.calls)
        tools.list_documents({"search": "scan_01 50%"})
        made = frappe.calls[before:]
        self.assertIn(["name", "like", "%scan\\_01%50\\%%"], made[0]["or_filters"])
        if len(made) > 1 and made[-1]["or_filters"] is None:
            self.assertIn(["name", "like", "%50\\%%"], made[-1]["filters"][-1])
        tools.list_documents({"search": "Advice", "push_state": "failed"})
        self.assertEqual(frappe.calls[-1]["limit_page_length"], tools.LIST_SCAN_PAGE)  # 失败条件改在取回后筛

    def test_companion_status_leaves_account_set_lists_to_intake_options(self):
        tools.connections.records = lambda *a: [{"name": "C1", "label": "Office", "adapter": "express", "enabled": True}]
        tools.connections.targets = lambda name: {"account_sets": [{"source_id": "x", "label": "Acme"}], "status": "fresh"}
        data = json.loads(tools.companion_status({}))["connections"][0]
        self.assertEqual(data["account_sets_status"], "fresh")
        self.assertNotIn("account_sets", data)
        self.assertIn("cc_desktop_online", data)  # 模型读到的键也不带旧称

    def test_the_model_is_told_cc_desktop_names_once(self):
        # 2026-10-13：模型从没被告知 Windows 端叫什么，又读到 companion，就转述成「小助手 / ผู้ช่วย / コンパニオン」。
        # 第 7 批 B8（10-18 lab）：只写在 cowork_companion_status 的说明里时，中文的排队回复照抄了「CC Desktop」；
        # 改为放进每轮都带的 GUIDANCE，只说一次。
        for name in ("CC Desktop", "CC 桌面版", "CC เดสก์ท็อป", "CC デスクトップ"):
            self.assertIn(name, tools.CC_DESKTOP)
        self.assertEqual(tools.GUIDANCE.count(tools.CC_DESKTOP), 1)
        self.assertEqual(sum(tools.CC_DESKTOP in t["description"] for t in tools.TOOLS), 0)
        run = json.loads(tools.run_folder_task({"task": "R1"}))
        self.assertTrue(run["note"].startswith("CC Desktop "))

    def test_already_pushed_documents_are_not_pushed_again_and_each_is_settled(self):
        docs = {"A": types.SimpleNamespace(last_push_status="success"),
                "B": types.SimpleNamespace(last_push_status="", push_connection="")}
        tools.storage.read = lambda name: docs[name]
        result = json.loads(tools.push_documents({"documents": ["A", "B"]}))["results"]
        self.assertEqual(result[0], {"document": "A", "status": "already_success"})
        self.assertEqual(result[1]["status"], "failed")
        self.assertEqual(result[1]["reason"], "no_push_target")


class PushTargetTests(unittest.TestCase):
    """仅识别的单据也能推：这次说的连接与账套优先，没说就用识别时选的。"""

    def test_the_named_account_set_is_used_for_a_recognize_only_document(self):
        seen = []
        doc = types.SimpleNamespace(last_push_status="", push_connection="", push_account_set="", posting_kind="",
                                    record_version=2, last_push_record="", last_push_reason="")
        tools.storage.read = lambda name: doc
        tools.application.choices_view = lambda name, target, account_set, kind: seen.append((target, account_set, kind)) or {"needed": []}
        tools.application.submit = lambda *a, **k: {"status": "failed", "reason": "stop here"}
        tools._push_one("H1", "EXP1", "c:\\70exp\\t9", "stock")
        self.assertEqual(seen[-1], ("EXP1", "c:\\70exp\\t9", "stock"))
        doc.push_connection, doc.push_account_set = "EXP1", "c:\\70exp\\t8"
        tools._push_one("H1")
        self.assertEqual(seen[-1][:2], ("EXP1", "c:\\70exp\\t8"))
        tools._push_one("H1", "EXP2")  # 换了连接就不沿用原连接的账套
        self.assertEqual(seen[-1][:2], ("EXP2", None))


class PushWhileChartIsReadTests(unittest.TestCase):
    """推送时这份账套的科目表还没读到：不记成「要人选」（没得选），说电脑正在读；要升级 / 读不到的照实记在票上。"""

    def setUp(self):
        self.failures = []
        self.doc = types.SimpleNamespace(last_push_status="", push_connection="EXP1", push_account_set="K",
                                         posting_kind="service", record_version=1, last_push_record="",
                                         last_push_reason="")
        tools.storage.read = lambda name: self.doc
        tools.push_state.record_failure = lambda *a, **k: self.failures.append((*a, k))
        tools.application.submit = lambda *a, **k: self.fail("must not prepare while the chart is missing")

    def _push(self, state):
        tools.application.choices_view = lambda *a: {"needed": [{"kind": "account", "subject": "S"}], "options": {},
                                                     "wait": {"state": state, "message": "msg:" + state}}
        return tools._push_one("H1")

    def test_reading_waits_without_recording_a_choice(self):
        out = self._push("reading")
        self.assertEqual((out["status"], out["reason"]), ("waiting_for_cc", "reading"))
        self.assertEqual(self.failures, [])
        description = next(t for t in tools.TOOLS if t["name"] == "cowork_push_documents")["description"]
        self.assertIn("waiting_for_cc", description)

    def test_update_needed_is_recorded_on_the_document(self):
        out = self._push("update_needed")
        self.assertEqual(out["status"], "failed")
        # 停下时把这次要推往的连接与账套一并抄到票上（验收 F17：先识别后推的票原本没有去向，待处理页没法当场选）
        self.assertEqual(self.failures, [("H1", "msg:update_needed", {"connection": "EXP1", "account_set": "K"})])
        # 电脑离线不会自己好：同样记成原因进待处理（12-03 B 下半截，与 LINE 保存、复核卡同一口径）
        offline = self._push("offline")
        self.assertEqual((offline["status"], offline["reason"]), ("failed", "offline"))
        self.assertIn(("H1", "msg:offline", {"connection": "EXP1", "account_set": "K"}), self.failures)


class RecognizeAttachmentTests(unittest.TestCase):
    """对话里的附件交给录入工作台识别：同一附件同一请求号（不重复扣费）、只识别时不带推送目标、余额不足照实回。"""

    def setUp(self):
        self.created, self.submitted = [], []
        errors = types.ModuleType("pearnly_core.execution.errors")

        class Deferred(Exception):
            def __init__(self, reason):
                super().__init__(reason)
                self.reason = reason

        errors.Deferred, errors.QueueFull = Deferred, type("QueueFull", (Exception,), {})
        self.Deferred = Deferred
        chat = types.ModuleType("pearnly_core.assistant.files")
        chat.attachment = self._attachment
        chat.attachments = lambda: [{"file_id": "file_abc", "filename": "receipt.jpg"}]
        chat.origin = lambda file_id: {"file_page": "tool", "file_folder": "folder"}.get(file_id, "user")
        chat.resolve = lambda ref: {"receipt.jpg": "file_abc", "/mnt/session/uploads/file_abc/receipt.jpg": "file_abc"}.get(
            ref, ref)
        self.taken = {}  # 代录会话里放进输入框时已交给任务识别的：{文件编号: 识别任务号}
        chat.taken = lambda file_id: self.taken.get(file_id, "")
        self.refused = ""  # 代录会话里这家公司的账本代录承接不了时的那句原因
        chat.operator_refused = lambda: self.refused
        originals = types.ModuleType("pearnly_cowork.files.service")
        originals.create = lambda workspace, name, content, key: self.created.append((name, content, key)) or {"name": "CWS-1"}
        ocr = types.ModuleType("pearnly_cowork.ocr.execution.service")
        ocr.submit = self._submit
        ocr.detail = lambda batch: {"state": "saved", "page_count": 1, "billing_state": "pending", "requires_review": 0,
                                    "history_records": ["H1"]}
        ocr.certificates = lambda batch: {"pages": 0, "kept": 0}
        history = types.ModuleType("pearnly_core.express_rules.contracts.history")
        history.primary_page_fields = lambda pages: pages[0]["fields"]
        for name, module in {"pearnly_core.execution.errors": errors, "pearnly_core.assistant.files": chat,
                             "pearnly_cowork.files.service": originals, "pearnly_cowork.ocr.execution.service": ocr,
                             "pearnly_core.express_rules.contracts.history": history}.items():
            sys.modules[name] = module
        for parent in ("pearnly_core", "pearnly_core.execution", "pearnly_core.assistant", "pearnly_cowork.files",
                       "pearnly_cowork.ocr", "pearnly_cowork.ocr.execution", "pearnly_cowork.contracts"):
            sys.modules.setdefault(parent, _core_stub() if parent == "pearnly_core" else types.ModuleType(parent))
        sys.modules["pearnly_cowork.files"].service = originals
        sys.modules["pearnly_cowork.ocr.execution"].service = ocr
        sys.modules["pearnly_cowork.contracts"].history = history
        sys.modules["pearnly_core.assistant"].files = chat
        sys.modules["pearnly_core.execution"].errors = errors
        tools.scope.default_workspace = lambda: "WS"
        search = types.ModuleType("pearnly_cowork.connections.account_search")
        search.usable = lambda adapter, rows: rows
        sys.modules["pearnly_cowork.connections.account_search"] = search
        tools.connections.targets = lambda name: {"account_sets": [{"source_id": "K"}]}
        tools.storage.read = lambda name: name
        tools.storage.project = lambda doc: {"name": doc, "invoice_no": "R308", "seller_name": "CP ALL", "total_amount": 90,
                                             "staged": 1, "pages": [{"fields": {"seller_tax": "0107542000011", "vat": 5.89,
                                                                                 "items": [{"description": "Americano"}]}}]}

    def _attachment(self, file_id):
        if file_id == "file_gone":
            raise frappe.ValidationError("This attachment is not in this conversation.")
        return ("note.txt" if file_id == "file_txt" else "receipt.jpg"), b"img-" + file_id.encode()

    def _submit(self, source, key, **choices):
        self.submitted.append((source, key, choices))
        return {"name": "B1"}

    def test_recognize_only_uses_one_fixed_key_and_returns_the_recognized_values(self):
        out = json.loads(tools.recognize_attachments({"files": ["file_abc"], "direction": "purchase"}))["results"][0]
        self.assertEqual(self.created, [("receipt.jpg", b"img-file_abc", "assistant:file_abc")])
        source, key, choices = self.submitted[0]
        self.assertEqual((source, key), ("CWS-1", "assistant:file_abc"))
        self.assertEqual(choices["direction"], "purchase")
        self.assertIsNone(choices["connection"])
        self.assertNotIn("payment", choices)  # 空的付款方式会被识别服务拒绝：没选就不带
        doc = out["documents"][0]
        self.assertEqual((out["state"], doc["invoice_no"], doc["seller_tax"], doc["vat"]), ("saved", "R308", "0107542000011", 5.89))
        self.assertEqual(doc["items"], [{"description": "Americano"}])
        self.assertNotIn("items_total", doc)
        # 限制整改 M7：明细只列前几行时说一共几行
        self.assertEqual(tools._items_total({"items": [{}] * 31}), {"items_total": 31})
        self.assertFalse(out["needs_review"])
        self.assertNotIn("billing", out)  # 刚存完那一刻的「待扣」会被模型说成扣了两次
        self.assertNotIn("currency", doc)  # 空项不给
        self.assertEqual(doc["push_target"], "not chosen yet")  # 仅识别不说成「不推送」
        self.assertNotIn("intake_target", doc)

    def test_an_operator_upload_already_recognizing_is_taken_back_not_recognized_again(self):
        # 11-07 本机实验栈真引擎：代录会话放进输入框就交了任务识别，CC 再调本工具按自己的请求号又交一次——同一份收两次费、
        # 资料里 11 张列成 22 行、CC 等的是排在后面的自己那份（答「还在排队」，卡片已 7/12）
        self.taken = {"file_abc": "B-UPLOAD"}
        sys.modules["pearnly_cowork.ocr.execution.service"].detail = lambda batch: {
            "state": "saved", "page_count": 12, "requires_review": 0, "history_records": ["H1"]}
        out = json.loads(tools.recognize_attachments({"files": ["receipt.jpg"]}))["results"][0]
        self.assertEqual((self.created, self.submitted), ([], []))
        self.assertEqual((out["file"], out["batch"], out["state"]), ("receipt.jpg", "B-UPLOAD", "saved"))

    def test_an_operator_conversation_on_a_ledger_no_computer_can_enter_recognizes_nothing(self):
        # 12-22：上传那一步拒收后 taken 回空，本工具原来当作没交过、按自己的请求号另交，照常扣费
        self.refused = "MR.ERP 账套暂不支持代录"
        out = json.loads(tools.recognize_attachments({"files": ["receipt.jpg"]}))["results"][0]
        self.assertEqual((self.created, self.submitted), ([], []))
        self.assertEqual((out["status"], out["reason"]), ("not_started", "MR.ERP 账套暂不支持代录"))

    def test_an_operator_upload_that_failed_is_recognized_again_by_the_tool(self):
        self.taken = {"file_abc": "B-UPLOAD"}
        states = {"B-UPLOAD": "failed", "B1": "saved"}
        sys.modules["pearnly_cowork.ocr.execution.service"].detail = lambda batch: {
            "state": states[batch], "page_count": 1, "requires_review": 0, "history_records": ["H1"]}
        out = json.loads(tools.recognize_attachments({"files": ["file_abc"]}))["results"][0]
        self.assertEqual([key for _source, key, _choices in self.submitted], ["assistant:file_abc"])
        self.assertEqual(out["batch"], "B1")

    def test_the_key_follows_the_file_whatever_the_model_calls_it(self):
        # 接续新上下文后模型按文件名称呼旧附件：请求号仍按本对话里的文件编号，不重复识别，也不与别的对话里的同名文件撞
        for ref in ("file_abc", "receipt.jpg", "/mnt/session/uploads/file_abc/receipt.jpg"):
            out = json.loads(tools.recognize_attachments({"files": [ref]}))["results"][0]
            self.assertEqual(out["file"], ref)
        self.assertEqual({key for _name, _content, key in self.created}, {"assistant:file_abc"})
        self.assertEqual({key for _source, key, _choices in self.submitted}, {"assistant:file_abc"})

    def test_wrong_ids_and_unsupported_files_are_explained_not_attempted(self):
        missing = json.loads(tools.recognize_attachments({"files": ["file_gone"]}))["results"][0]
        self.assertEqual(missing["status"], "not_found")
        self.assertEqual(missing["attachments_in_this_chat"], [{"file_id": "file_abc", "filename": "receipt.jpg"}])
        text = json.loads(tools.recognize_attachments({"files": ["file_txt"]}))["results"][0]
        self.assertEqual(text["status"], "unsupported_type")
        self.assertEqual(self.created, [])

    def test_files_made_by_tools_are_not_recognized_but_files_from_a_folder_are(self):
        # L3：工具产出也留在对话里能再当输入；原件页图、回读的账不是票据，送识别还要扣费（2026-10 CC 闭环，评审三-12）
        made = json.loads(tools.recognize_attachments({"files": ["file_page"]}))["results"][0]
        self.assertEqual(made["status"], "not_started")
        self.assertTrue(made["reason"].startswith("made_by_tool"))
        self.assertEqual(self.created, [])
        fetched = json.loads(tools.recognize_attachments({"files": ["file_folder"]}))["results"][0]
        self.assertEqual(fetched["batch"], "B1")
        self.assertEqual(self.created, [("receipt.jpg", b"img-file_folder", "assistant:file_folder")])

    def test_a_push_target_is_only_sent_with_its_connection(self):
        tools.recognize_attachments({"files": ["file_a"], "target": "express", "connection": "C1", "account_set_key": "K"})
        tools.recognize_attachments({"files": ["file_b"], "target": "express"})
        self.assertEqual((self.submitted[0][2]["connection"], self.submitted[0][2]["account_set_key"]), ("C1", "K"))
        self.assertIsNone(self.submitted[1][2]["connection"])

    def test_an_account_set_no_longer_in_the_list_is_not_written_into_documents(self):
        out = json.loads(tools.recognize_attachments({"files": ["file_a"], "target": "express", "connection": "C1",
                                                      "account_set_key": "c:\\70exp\\gone"}))["results"][0]
        self.assertEqual(out["status"], "not_started")
        self.assertIn("account_set_unavailable", out["reason"])
        self.assertEqual(self.created, [])

    def test_a_failed_recognition_is_tried_again_with_a_new_key_and_finished_ones_are_kept(self):
        # 2026-10-13 测试机：上一次谷歌报错 / 回放库里没有，再调永远拿回那份失败的
        states = {"assistant:file_f": "failed", "assistant:file_f:2": "uncertain"}

        def submit(source, key, **choices):
            self.submitted.append((source, key, choices))
            return {"name": "B-" + key, "state": states.get(key, "queued")}

        sys.modules["pearnly_cowork.ocr.execution.service"].submit = submit
        out = json.loads(tools.recognize_attachments({"files": ["file_f"]}))["results"][0]
        self.assertEqual([key for _source, key, _choices in self.submitted],
                         ["assistant:file_f", "assistant:file_f:2", "assistant:file_f:3"])
        self.assertEqual([item[2] for item in self.created],
                         ["assistant:file_f", "assistant:file_f:2", "assistant:file_f:3"])
        self.assertEqual((out["batch"], out["attempt"]), ("B-assistant:file_f:3", 3))
        # 已出结果（含「不是发票」）、还在跑、被取消的：照旧拿回原来那份，不重识别、不重扣
        for state in ("saved", "not_invoice", "running", "queued", "deferred", "cancelled"):
            self.submitted.clear()
            states["assistant:file_k"] = state
            out = json.loads(tools.recognize_attachments({"files": ["file_k"]}))["results"][0]
            self.assertEqual([key for _source, key, _choices in self.submitted], ["assistant:file_k"], state)
            self.assertNotIn("attempt", out)
        # 一直失败：最多识别 RECOGNIZE_ATTEMPTS 次，最后那份失败的照实回
        self.submitted.clear()
        sys.modules["pearnly_cowork.ocr.execution.service"].submit = lambda source, key, **choices: (
            self.submitted.append(key) or {"name": "B-" + key, "state": "failed"})
        sys.modules["pearnly_cowork.ocr.execution.service"].detail = lambda batch: {
            "state": "failed", "page_count": 1, "last_code": "ocr.replay_missing"}
        out = json.loads(tools.recognize_attachments({"files": ["file_x"]}))["results"][0]
        self.assertEqual(len(self.submitted), tools.RECOGNIZE_ATTEMPTS)
        self.assertEqual((out["state"], out["reason"], out["attempt"]), ("failed", "ocr.replay_missing", 5))
        description = {tool["name"]: tool for tool in tools.TOOLS}["cowork_recognize_attachments"]["description"]
        self.assertIn("only when its last recognition failed", description)

    def test_a_withholding_certificate_is_named_not_just_not_an_invoice(self):
        # 2026-10-13 测试机：两张 50 ทวิ（选了不录入）只回了「不是发票」，CC 说不清是什么
        ocr = sys.modules["pearnly_cowork.ocr.execution.service"]
        ocr.detail = lambda batch: {"state": "not_invoice", "page_count": 1}
        ocr.certificates = lambda batch: {"pages": 1, "kept": 1}
        out = json.loads(tools.recognition_results({"batches": ["B1"]}))["results"][0]
        self.assertEqual((out["state"], out["document_kind"], out["kept_for_wht_draft"]),
                         ("not_invoice", "withholding_certificate", 1))
        # 别的非发票（空白页、信函）照旧只说不是发票
        ocr.certificates = lambda batch: {"pages": 0, "kept": 0}
        out = json.loads(tools.recognition_results({"batches": ["B1"]}))["results"][0]
        self.assertEqual(out, {"batch": "B1", "state": "not_invoice", "pages": 1})
        # 选了录入（或还没选）：凭证成了记录，documents 里说是预扣税凭证；读数没有标记、只有凭证样子的同样认
        ocr.detail = lambda batch: {"state": "saved", "page_count": 1, "requires_review": 0, "history_records": ["H1"]}
        shapes = ({"document_type": "other", "document_flag": "withholding_certificate", "seller_tax": "0105599210021"},
                  {"document_type": "other", "is_not_invoice": True, "seller_tax": "0105599210021",
                   "buyer_tax": "1990100000029", "wht_amount": "180.00"})
        for fields in shapes:
            tools.storage.project = lambda doc, fields=fields: {"name": doc, "pages": [{"fields": fields}]}
            doc, = json.loads(tools.recognition_results({"batches": ["B1"]}))["results"][0]["documents"]
            self.assertEqual(doc["document_kind"], "withholding_certificate")
        # 和票扫在一起、选了不录入的凭证：documents 只有那张票，另说存了几张给预扣税草稿
        ocr.certificates = lambda batch: {"pages": 1, "kept": 1}
        tools.storage.project = lambda doc: {"name": doc, "pages": [{"fields": {"document_type": "tax_invoice",
                                                                                  "wht_amount": "1250.00"}}]}
        out = json.loads(tools.recognition_results({"batches": ["B1"]}))["results"][0]
        self.assertNotIn("document_kind", out["documents"][0])
        self.assertNotIn("document_kind", out)
        self.assertEqual(out["kept_for_wht_draft"], 1)
        description = {tool["name"]: tool for tool in tools.TOOLS}["cowork_recognize_attachments"]["description"]
        self.assertIn("document_kind withholding_certificate", description)

    def test_not_enough_balance_is_reported_and_nothing_waits(self):
        def refuse(source, key, **choices):
            raise self.Deferred("insufficient_balance")

        sys.modules["pearnly_cowork.ocr.execution.service"].submit = refuse
        out = json.loads(tools.recognize_attachments({"files": ["file_c"]}))["results"][0]
        self.assertEqual(out, {"file": "file_c", "status": "not_started", "reason": "insufficient_balance"})



class RecognitionWaitTests(unittest.TestCase):
    """识别完了 CC 不主动继续（用户 2026-11-06）：还没识别完的这次调用挂起（共用层 ``assistant.waits``），识别有结论时按原工具
    同一取数交回；进度是各份真实已读页数；识别结束的提醒按识别任务号找到等它的调用。"""

    _attachment = RecognizeAttachmentTests._attachment
    _submit = RecognizeAttachmentTests._submit

    def setUp(self):
        RecognizeAttachmentTests.setUp(self)
        # 本对话挂的公司（识别批次记公司，12-14）读会话表：这里的桩库不带会话行，按没挂公司
        patcher = mock.patch.object(tools, "_filed_company", return_value="")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _states(self, **by_batch):
        """各份识别此刻的样子：{批次: (状态, 已读页, 共几页, 开始读了没有)}。"""
        def detail(batch):
            state, done, pages, reading, *checking = by_batch[batch]
            return {"state": state, "page_count": pages, "pages_done": done, "reading": reading,
                    **({"checked": checking[0], "to_check": checking[1]} if checking else {}),
                    "requires_review": 0, "history_records": ["H1"] if state == "saved" else []}
        sys.modules["pearnly_cowork.ocr.execution.service"].detail = detail

    def _store(self):
        store = types.ModuleType("pearnly_cowork.ocr.execution.store")
        store.wait_key = lambda name: f"ocr:cowork.invoice:{name}"
        sys.modules["pearnly_cowork.ocr.execution.store"] = store
        sys.modules["pearnly_cowork.ocr.execution"].store = store

    def test_a_long_recognition_parks_the_call_instead_of_answering_still_running(self):
        self._store()
        self._states(B1=("recognizing", 0, 12, True))
        with mock.patch.object(frappe, "local", types.SimpleNamespace(lang="en", site="s1", message_log=[],
                                                                       pearnly_assistant={"session_id": "conv"})):
            out = json.loads(tools.recognize_attachments({"files": ["file_abc"]}))["results"][0]
            wait = frappe.local.pearnly_assistant.get("wait")
        self.assertEqual(out["batch"], "B1")
        self.assertEqual(wait, {"keys": ["ocr:cowork.invoice:B1"], "check": tools.RECOGNITION_WAIT})
        self.assertEqual(tools.RECOGNITION_WAIT, "pearnly_cowork.assistant.tools.recognition_wait")
        # 识别完了的不挂
        self._states(B1=("saved", 1, 1, False))
        with mock.patch.object(frappe, "local", types.SimpleNamespace(lang="en", site="s1", message_log=[],
                                                                       pearnly_assistant={"session_id": "conv"})):
            tools.recognize_attachments({"files": ["file_abc"]})
            self.assertIsNone(frappe.local.pearnly_assistant.get("wait"))

    def test_waiting_in_place_reports_the_pages_read_so_far_each_time_they_change(self):
        # 11-10 线上压测 S1（直写 7 份 102 页）/ S5a（代录 25 页）：推送线程先当场等 90 秒才挂起，这段状态行只有「识别中」。
        # 当场等的每一轮按挂起后核对同一个算法（识别完的按整份、还在读的按已读页）算一次，有变化就报给这次调用。
        self._store()
        timeline = [dict(B1=("queued", 0, 12, False), B2=("queued", 0, 3, False)),
                    dict(B1=("recognizing", 4, 12, True), B2=("queued", 0, 3, False)),
                    dict(B1=("recognizing", 4, 12, True), B2=("queued", 0, 3, False)),
                    dict(B1=("recognizing", 9, 12, True), B2=("saved", 3, 3, False)),
                    dict(B1=("saved", 12, 12, False), B2=("saved", 3, 3, False))]
        clock, reports = [0.0], []
        self._states(**timeline[0])
        batches = iter(["B1", "B2"])

        def sleep(seconds):
            clock[0] += seconds
            self._states(**timeline[min(int(clock[0] // 3), len(timeline) - 1)])

        with mock.patch.object(frappe, "local", types.SimpleNamespace(lang="en", site="s1", message_log=[],
                                                                       pearnly_assistant={"session_id": "conv",
                                                                                          "may_wait": True})), \
                mock.patch.object(tools.time, "sleep", sleep), mock.patch.object(tools.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(tools, "_submit", lambda *a, **k: ({"name": next(batches), "state": "queued"}, None)), \
                mock.patch.object(tools.waits, "report", reports.append, create=True):
            out = json.loads(tools.recognize_attachments({"files": ["file_abc", "file_two"]}))["results"]
            self.assertIsNone(frappe.local.pearnly_assistant.get("wait"))  # 当场等到了，不挂
        self.assertEqual([item["state"] for item in out], ["saved", "saved"])
        self.assertEqual(reports, [{"done": 0, "total": 15, "label": "queued"},
                                   {"done": 4, "total": 15, "label": "reading_pages"},
                                   {"done": 12, "total": 15, "label": "reading_pages"}])
        # 与挂起后的核对同一个数
        interim = json.dumps({"results": [{"file": "file_abc", "batch": "B1"}, {"file": "file_two", "batch": "B2"}]})
        self._states(**timeline[3])
        self.assertEqual(tools.recognition_wait({}, interim, None)["progress"], reports[-1])

    def test_an_operator_upload_still_reading_is_the_one_waited_for(self):
        # 代录会话放进输入框时已交识别、还在读：工具不另交，挂着等的就是那一份（结束提醒按它的识别号找回来），进度与上传卡片同一份数
        self._store()
        self.taken = {"file_abc": "B-UP"}
        self._states(**{"B-UP": ("recognizing", 7, 12, True)})
        with mock.patch.object(frappe, "local", types.SimpleNamespace(lang="en", site="s1", message_log=[],
                                                                       pearnly_assistant={"session_id": "conv"})):
            interim = tools.recognize_attachments({"files": ["file_abc"]})
            wait = frappe.local.pearnly_assistant.get("wait")
        self.assertEqual((self.created, self.submitted), ([], []))
        self.assertEqual(wait, {"keys": ["ocr:cowork.invoice:B-UP"], "check": tools.RECOGNITION_WAIT})
        self.assertEqual(tools.recognition_wait({}, interim, None)["progress"], {"done": 7, "total": 12, "label": "reading_pages"})
        # 各页都读完、在逐页重读（12-20 长文件）：报重读到第几页
        self._states(**{"B-UP": ("recognizing", 12, 12, True, 2, 5)})
        self.assertEqual(tools.recognition_wait({}, interim, None)["progress"], {"done": 2, "total": 5, "label": "checking_pages"})
        # 余额不足停下的：当场交回并带原因，不一直续等
        service = sys.modules["pearnly_cowork.ocr.execution.service"]
        service.detail = lambda batch: {"state": "deferred", "last_code": "insufficient_balance", "page_count": 12, "pages_done": 0}
        found = tools.recognition_wait({}, interim, None)
        self.assertTrue(found["done"])
        self.assertEqual(json.loads(found["text"])["results"][0]["reason"], "insufficient_balance")
        self.assertNotIn("note", json.loads(found["text"]))
        service.detail = lambda batch: {"state": "deferred", "last_code": "remote_dispatched", "page_count": 12, "pages_done": 3}
        self.assertFalse(tools.recognition_wait({}, interim, None)["done"])

    def test_the_check_reports_real_pages_and_hands_back_the_same_result_when_done(self):
        interim = json.dumps({"results": [{"file": "file_abc", "batch": "B1"}, {"file": "file_two", "batch": "B2"}]})
        self._states(B1=("recognizing", 0, 12, True), B2=("queued", 0, 3, False))
        found = tools.recognition_wait({}, interim, None)
        self.assertEqual(found, {"done": False, "progress": {"done": 0, "total": 15, "label": "reading_pages"}})
        self._states(B1=("recognizing", 7, 12, True), B2=("saved", 3, 3, False))
        self.assertEqual(tools.recognition_wait({}, interim, None)["progress"], {"done": 10, "total": 15,
                                                                                "label": "reading_pages"})
        self._states(B1=("queued", 0, 12, False), B2=("queued", 0, 3, False))
        self.assertEqual(tools.recognition_wait({}, interim, None)["progress"]["label"], "queued")
        self._states(B1=("saved", 12, 12, False), B2=("failed", 0, 3, False))
        found = tools.recognition_wait({}, interim, None)
        out = json.loads(found["text"])
        self.assertTrue(found["done"])
        self.assertEqual([item["state"] for item in out["results"]], ["saved", "failed"])
        self.assertEqual(out["results"][0]["documents"][0]["invoice_no"], "R308")
        self.assertNotIn("note", out)

    def test_handing_back_early_says_it_is_still_running(self):
        interim = json.dumps({"results": [{"file": "file_abc", "batch": "B1"}]})
        self._states(B1=("recognizing", 0, 12, True))
        for final in (tools.waits.DEADLINE, tools.waits.USER_MESSAGE):
            found = tools.recognition_wait({}, interim, final)
            out = json.loads(found["text"])
            self.assertTrue(found["done"])
            self.assertEqual(out["results"][0]["state"], "recognizing")
            self.assertEqual(out["note"], tools.STILL_RUNNING[final])
            self.assertIn("cowork_recognition_results", out["note"])

    def test_claude_recognition_reports_pages_and_pushes_them_to_waiting_chats(self):
        """生产走的 Claude 识别原来完全不报页（代录卡片一直「0 / 12 页」）：两条 Claude 路线都带上每段读完的回报，写进与谷歌路线
        同一个按页缓存；读到新页、开始读时推给 CC 对话里挂着等这份的调用。"""
        root = Path(__file__).resolve().parents[1] / "apps/pearnly_cowork/pearnly_cowork/ocr/execution"
        workflow = (root / "workflow.py").read_text(encoding="utf-8")
        claude_part = workflow.split("if claude_ocr.uses_claude():", 1)[1].split("return _freeze_result", 1)[0]
        self.assertIn("store.pages_reached(doc.name, done + 1, checking=checking)", claude_part)
        self.assertEqual(claude_part.count("on_pages=on_pages"), 2)
        store = (root / "store.py").read_text(encoding="utf-8")
        for function in ("def pages_reached(", "def reading_started("):
            self.assertIn("_touch_waits(name)", store.split(function, 1)[1].split("\ndef ", 1)[0], function)
        self.assertIn('return f"ocr:cowork.invoice:{name}"', store)

    def test_the_finish_notice_finds_the_waiters_by_batch(self):
        self._store()
        seen = []
        with mock.patch.object(tools.waits, "finished", seen.append), \
                mock.patch.object(frappe.db, "get_value", lambda doctype, name, field: "B7", create=True):
            for status, code in (("succeeded", ""), ("failed", "x"), ("uncertain", ""), ("cancelled", ""),
                                 ("deferred", "insufficient_balance"), ("deferred", "remote_dispatched"),
                                 ("running", ""), ("queued", "")):
                tools.recognition_finished("W1", "cowork.invoice", status, code)
        self.assertEqual(seen, ["ocr:cowork.invoice:B7"] * 5)
        hooks = (globals()["_COWORK_DIR"] / "hooks.py").read_text(encoding="utf-8") if "_COWORK_DIR" in globals() else \
            Path(__file__).resolve().parents[1].joinpath("apps/pearnly_cowork/pearnly_cowork/hooks.py").read_text("utf-8")
        handlers = hooks.split("pearnly_ocr_finished_handlers", 1)[1].split("\n# ", 1)[0]
        self.assertIn("pearnly_cowork.assistant.tools.recognition_finished", handlers)


class PosImportToolTests(unittest.TestCase):
    """L9：对话里的 POS 导出按天建票（不识别、不扣费）；认列问一次（附件或文件夹任务里停着的那份），旧版 .xls 说清楚。"""

    def setUp(self):
        self.created, self.calls = [], []
        chat = types.ModuleType("pearnly_core.assistant.files")
        chat.resolve = lambda ref: {"sales-oct.xlsx": "file_pos"}.get(ref, ref)
        chat.attachment = lambda ref: {"file_pos": ("sales-oct.xlsx", b"x"), "file_xls": ("sales.xls", b"x"),
                                       "file_jpg": ("bill.jpg", b"x")}[chat.resolve(ref)]
        chat.attachments = lambda: []
        originals = types.ModuleType("pearnly_cowork.files.service")
        originals.create = lambda workspace, name, content, key: self.created.append((workspace, name, key)) or {
            "name": "CWS-" + key[-8:]}
        tables = types.ModuleType("pearnly_cowork.pos_import.tables")
        tables.kind_of = lambda name: {"xlsx": "workbook", "csv": "delimited", "xls": "legacy"}.get(
            name.rsplit(".", 1)[-1], "")
        service = types.ModuleType("pearnly_cowork.pos_import.service")
        service.preview = lambda source, **kw: self.calls.append(("preview", source, kw)) or dict(self.preview)
        service.admit = lambda source, key, **kw: self.calls.append(("admit", source, key, kw)) or dict(self.admitted)
        package = types.ModuleType("pearnly_cowork.pos_import")
        package.service, package.tables = service, tables
        for name, module in {"pearnly_core.assistant.files": chat, "pearnly_cowork.files.service": originals,
                             "pearnly_cowork.pos_import": package, "pearnly_cowork.pos_import.service": service,
                             "pearnly_cowork.pos_import.tables": tables}.items():
            sys.modules[name] = module
        for parent in ("pearnly_core", "pearnly_core.assistant", "pearnly_cowork.files"):
            sys.modules.setdefault(parent, _core_stub() if parent == "pearnly_core" else types.ModuleType(parent))
        sys.modules["pearnly_core.assistant"].files = chat
        sys.modules["pearnly_cowork.files"].service = originals
        search = types.ModuleType("pearnly_cowork.connections.account_search")
        search.usable = lambda adapter, rows: rows
        sys.modules["pearnly_cowork.connections.account_search"] = search
        tools.connections.targets = lambda name: {"account_sets": [{"source_id": "K"}]}
        tools.scope.default_workspace = lambda: "WS"
        self.preview = {"status": "ready", "days": []}
        self.admitted = {"status": "ok", "histories": ["H1", "H2"], "days": [{"document": "H1", "date": "2026-10-13"}]}

    def _import(self, **extra):
        return json.loads(tools.pos_import({"files": ["file_pos"], "connection": "C1", "account_set_key": "K", **extra}))

    def test_one_fixed_key_per_attachment_and_no_recognition(self):
        out = self._import(posting_kind="stock")["results"][0]
        self.assertEqual(self.created, [("WS", "sales-oct.xlsx", "assistant:pos:file_pos")])
        _kind, source, key, kw = self.calls[0]
        self.assertEqual((source, key), ("CWS-file_pos", "assistant:pos:file_pos"))
        self.assertEqual((kw["connection"], kw["account_set_key"], kw["posting_kind"], kw["workspace"]),
                         ("C1", "K", "stock", "WS"))
        self.assertEqual((out["status"], out["histories"]), ("ok", ["H1", "H2"]))

    def test_a_file_named_by_its_filename_keeps_the_same_key(self):
        out = json.loads(tools.pos_import({"files": ["sales-oct.xlsx"], "connection": "C1", "account_set_key": "K"}))
        self.assertEqual(out["results"][0]["file"], "sales-oct.xlsx")
        self.assertEqual(self.created, [("WS", "sales-oct.xlsx", "assistant:pos:file_pos")])
        self.assertEqual(self.calls[0][2], "assistant:pos:file_pos")
        self.assertNotIn("key", out["results"][0])

    def test_layout_questions_come_back_and_answers_are_remembered_before_entering(self):
        self.admitted = {"status": "layout_needed", "headers": ["Date"], "questions": [{"kind": "date_order"}]}
        out = self._import()["results"][0]
        self.assertEqual((out["status"], out["questions"]), ("layout_needed", [{"kind": "date_order"}]))
        self.calls.clear()
        self.admitted = {"status": "ok", "histories": ["H1"], "days": []}
        self._import(answers={"date_order": "dmy", "junk": 1})
        self.assertEqual([call[0] for call in self.calls], ["preview", "admit"])
        self.assertEqual(self.calls[0][2]["answers"], {"date_order": "dmy"})

    def test_old_excel_and_other_files_are_explained_without_a_source(self):
        out = json.loads(tools.pos_import({"files": ["file_xls", "file_jpg"], "connection": "C1",
                                           "account_set_key": "K"}))["results"]
        self.assertEqual([item["code"] for item in out], ["pos.xls_not_supported", "pos.type_unsupported"])
        self.assertEqual((self.created, self.calls), ([], []))

    def test_an_account_set_no_longer_in_the_list_is_refused(self):
        out = json.loads(tools.pos_import({"files": ["file_pos"], "connection": "C1", "account_set_key": "gone"}))
        self.assertIn("account_set_unavailable", out["results"][0]["reason"])
        self.assertEqual(self.created, [])

    def test_the_account_set_entered_into_is_named_by_its_company(self):
        tools.connections.targets = lambda name: {"account_sets": [{"source_id": "K", "label": "T.9 Shop Co., Ltd."}],
                                                  "groups": [{"label": "70EXP", "items": [
                                                      {"value": "K", "label": "T.9 Shop Co., Ltd.", "description": ""}]}]}
        out = self._import()
        self.assertEqual(list(out)[:2], ["account_label", "account_set_key"])
        self.assertEqual(out["account_label"], "70EXP · T.9 Shop Co., Ltd.")
        attached = json.loads(tools.pos_layout({"file": "file_pos", "connection": "C1", "account_set_key": "K"}))
        self.assertEqual(attached["account_label"], "70EXP · T.9 Shop Co., Ltd.")

    def test_a_held_folder_file_is_answered_with_its_tasks_target_and_resumed(self):
        held = {"file": "F1", "filename": "pos.csv", "source_file": "CWS-9", "task": "R1", "title": "Shop sales",
                "workspace": "WS", "client": None, "connection": "C2", "account_set_key": "K2", "posting_kind": None}
        resumed = []
        with mock.patch.object(tools.rules, "pos_file", lambda name: held, create=True), \
                mock.patch.object(tools.rules, "resume_pos", lambda name: resumed.append(name) or True, create=True):
            out = json.loads(tools.pos_layout({"folder_file": "F1", "answers": {"amount_basis": "inclusive"}}))
        self.assertEqual((out["status"], out["resumed"], resumed), ("ready", True, ["F1"]))
        _kind, source, kw = self.calls[0]
        self.assertEqual((source, kw["connection"], kw["account_set_key"], kw["answers"]),
                         ("CWS-9", "C2", "K2", {"amount_basis": "inclusive"}))
        self.preview = {"status": "layout_needed", "questions": [{"kind": "column", "field": "amount"}]}
        resumed.clear()
        with mock.patch.object(tools.rules, "pos_file", lambda name: held, create=True), \
                mock.patch.object(tools.rules, "resume_pos", lambda name: resumed.append(name) or True, create=True):
            out = json.loads(tools.pos_layout({"folder_file": "F1"}))
        self.assertEqual((out["status"], out["resumed"], resumed), ("layout_needed", False, []))


class EditDocumentTests(unittest.TestCase):
    """复核修改：只改主页、日期写原文、金额按十进制校验、税号校验、带版本号保存，冲突与错误照实回。"""

    def setUp(self):
        self.saved = []
        history = types.ModuleType("pearnly_core.express_rules.contracts.history")
        history.primary_page = lambda pages: next(p for p in pages if not p.get("is_copy"))
        sys.modules["pearnly_core.express_rules.contracts.history"] = history
        sys.modules.setdefault("pearnly_cowork.contracts", types.ModuleType("pearnly_cowork.contracts")).history = history
        amounts = types.ModuleType("pearnly_core.tax_documents.amounts")
        amounts.valid_tax_id = lambda raw: raw == "0107542000011"
        sys.modules["pearnly_core.tax_documents.amounts"] = amounts
        for parent in ("pearnly_core", "pearnly_core.tax_documents"):
            sys.modules.setdefault(parent, _core_stub() if parent == "pearnly_core" else types.ModuleType(parent))
        sys.modules["pearnly_core.tax_documents"].amounts = amounts
        self.doc = {"name": "H1", "record_version": 4, "pages": [
            {"is_copy": True, "fields": {"total_amount": 1}},
            {"fields": {"seller_name": "CP ALL", "total_amount": 90, "date": "2026-09-29", "items": [{"name": "A"}]}}]}
        tools.storage.read = lambda name: name
        tools.storage.project = lambda doc: self.doc
        tools.storage.update_pages = self._update

    def _update(self, name, pages, version):
        self.saved.append((name, pages, version))
        return {**self.doc, "pages": pages, "record_version": 5}

    def test_only_the_primary_page_changes_and_the_version_is_passed(self):
        out = json.loads(tools.edit_document({"document": "H1", "version": 4, "basis": "the user read it off page 2", "changes": {
            "total_amount": "1,070.00", "date": "29/09/69", "seller_tax": "0107-5420-00011"}}))
        name, pages, version = self.saved[0]
        self.assertEqual((name, version), ("H1", "4"))
        self.assertEqual(pages[0], {"is_copy": True, "fields": {"total_amount": 1}})
        fields = pages[1]["fields"]
        self.assertEqual((fields["total_amount"], fields["date_raw"], fields["seller_tax"]), ("1070.00", "29/09/69", "0107542000011"))
        self.assertEqual(fields["items"], [{"name": "A"}])
        self.assertEqual((out["status"], out["version"]), ("saved", 5))

    def test_the_type_told_is_the_one_judged_and_picking_another_is_kept_as_the_persons(self):
        """12-22：判成借项的，CC 也说借项通知单；用户说是税务发票 → 记成人定的，改动记录写得出从哪改到哪。"""
        self.doc["pages"][1]["fields"].update(document_type="tax_invoice", doc_kind="debit_note")
        self.assertEqual(json.loads(tools.document_detail({"document": "H1"}))["document_type"], "debit_note")
        noted = []
        with mock.patch.object(tools.document_checks, "record", lambda name, before, after, keys, **kw: noted.append(
                (before["document_type"], after["document_type"]))):
            out = json.loads(tools.edit_document({"document": "H1", "version": 4, "basis": "the user said so",
                                                  "changes": {"document_type": "tax_invoice"}}))
        self.assertEqual((out["status"], out["document_type"]), ("saved", "tax_invoice"))
        self.assertEqual(self.saved[0][1][1]["fields"]["document_type_manual"], "tax_invoice")
        self.assertEqual(noted, [("debit_note", "tax_invoice")])

    def test_editing_items_keeps_each_lines_posting_kind(self):
        """11-06（按行选物料 C8）：复核页逐行选的服务 / 存货，CC 改明细时没给就沿用同名那一行的；给了照给的；乱填不保存。"""
        self.doc["pages"][1]["fields"]["items"] = [{"name": "Freight", "subtotal": "40", "posting_kind": "service"},
                                                   {"name": "Ice", "subtotal": "60", "posting_kind": "stock"}]
        out = json.loads(tools.edit_document({"document": "H1", "version": 4, "basis": "the user said so", "items": [
            {"name": "Ice", "qty": "2", "subtotal": "60"}, {"name": "Freight", "subtotal": "45"},
            {"name": "Box", "subtotal": "5", "posting_kind": "stock"}]}))
        self.assertEqual(out["status"], "saved")
        items = self.saved[0][1][1]["fields"]["items"]
        self.assertEqual([row.get("posting_kind") for row in items], ["stock", "service", "stock"])
        self.assertEqual([row.get("posting_kind") for row in out["items"]], ["stock", "service", "stock"])
        out = json.loads(tools.edit_document({"document": "H1", "version": 4, "basis": "x",
                                              "items": [{"name": "Ice", "posting_kind": "goods"}]}))
        self.assertEqual(out["status"], "not_saved")
        self.assertEqual(len(self.saved), 1)

    def test_lines_with_the_same_name_keep_their_own_posting_kind(self):
        """12-24 审查：同名两行一行没选、一行选了存货时，改明细不能把存货挪到没选的那行；自己给了类型的行也占掉它原来那一行。"""
        for old, given, kinds in (((None, "stock"), (None, None), [None, "stock"]), (("service", "stock"), ("stock", None), ["stock", "stock"])):
            self.doc["pages"][1]["fields"]["items"] = [{"name": "Ice", "qty": "1", "subtotal": str(at), **({"posting_kind": kind} if kind else {})}
                                                       for at, kind in enumerate(old, 1)]
            json.loads(tools.edit_document({"document": "H1", "version": 4, "basis": "the user said so", "items": [
                {"name": "Ice", "qty": "2", "subtotal": "9", **({"posting_kind": kind} if kind else {})} for kind in given]}))
            self.assertEqual([line.get("posting_kind") for line in self.saved[-1][1][1]["fields"]["items"]], kinds)

    def test_editing_items_keeps_each_lines_printed_unit(self):
        """D-99（12-24）：CC 改明细不丢票面单位（丢了推送就不换算），也不配错：同名同数、只改品名、改数量的沿用；同名几行单位不同又对不上数、
        换成别的物料、新加的行不带；给了 unit 照给的，空串去掉。"""
        ice, tee = {"name": "Ice", "qty": "48.00", "subtotal": "480.00", "unit": "ชิ้น"}, {"name": "Tee", "qty": "2", "subtotal": "240", "unit": "กล่อง"}
        box = {"name": "Ice", "qty": "1", "subtotal": "120", "unit": "กล่อง"}
        row = lambda name, qty, subtotal, **more: {"name": name, "qty": qty, "subtotal": subtotal, **more}
        for old, items, units in (
                ([ice, tee], [row("Tee", 3, 360), row("Ice", 48, 480)], ["กล่อง", "ชิ้น"]),
                ([ice, tee], [row("Ice cube", 48, 480), row("Tee", 2, 240), row("Box", 1, 5)], ["ชิ้น", "กล่อง", None]),
                ([ice, box], [row("Ice", 1, 120)], ["กล่อง"]),
                ([ice, box], [row("Ice", 48, 480), row("Water", 1, 120)], ["ชิ้น", "กล่อง"]),
                ([ice, box], [row("Ice", 7, 70)], [None]),
                ([ice, box], [row("Ice", 50, 500), row("Ice", 2, 240)], ["ชิ้น", "กล่อง"]),
                ([{"name": "Ice", "qty": "48", "amount": "480", "unit": "ชิ้น"}], [row("Ice cube", 48, 480)], ["ชิ้น"]),
                ([ice, tee], [row("Rice", 2, 1000), row("Tee", 2, 240)], [None, "กล่อง"]),
                ([ice, tee], [row("Ice", 4, 480, unit="กล่อง"), row("Tee", 2, 240, unit="")], ["กล่อง", None]),
                ([{**ice, "qty": "?"}], [row("Ice", 48, 480)], ["ชิ้น"])):
            self.doc["pages"][1]["fields"]["items"] = [dict(line) for line in old]
            out = json.loads(tools.edit_document({"document": "H1", "version": 4, "basis": "the user said so", "items": items}))
            self.assertEqual([line.get("unit") for line in self.saved[-1][1][1]["fields"]["items"]], units, items)
            self.assertEqual([line.get("unit") for line in out["items"]], units)

    def test_bad_values_and_unknown_fields_are_refused_before_saving(self):
        for changes in ({"total_amount": "abc"}, {"seller_tax": "123"}, {"direction": "refund"}, {"push_state": "x"}):
            out = json.loads(tools.edit_document({"document": "H1", "version": 4, "changes": changes}))
            self.assertEqual(out["status"], "not_saved", changes)
        self.assertEqual(self.saved, [])
        # 不带版本不保存（否则就跳过了「别人刚改过不覆盖」）
        out = json.loads(tools.edit_document({"document": "H1", "changes": {"notes": "x"}}))
        self.assertEqual(out["status"], "not_saved")
        self.assertEqual(self.saved, [])

    def test_money_and_identity_changes_need_a_basis_that_is_kept_with_the_change(self):
        """2026-11-03「CC 通用疑难处理」：CC 改金额、税号、单号、日期、明细必须说依据，没依据不改；改了留一条记录（谁、何时、
        改前改后、依据），单据详情的 edits 读得到。备注之类不用依据。"""
        frappe.comments.clear()
        for changes, items in (({"total_amount": "1070"}, None), ({"invoice_number": "IV9"}, None), ({}, [{"name": "B"}])):
            out = json.loads(tools.edit_document({"document": "H1", "version": 4, "changes": changes, "items": items}))
            self.assertEqual(out["status"], "not_saved", changes)
            self.assertIn("basis", out["reason"])
        self.assertEqual((self.saved, frappe.comments), ([], []))
        self.assertEqual(json.loads(tools.edit_document({"document": "H1", "version": 4,
                                                         "changes": {"notes": "x"}}))["status"], "saved")
        out = json.loads(tools.edit_document({"document": "H1", "version": 4, "changes": {"total_amount": "41589.83"},
                                              "basis": "38,869.00 + VAT 2,720.83 printed on page 1"}))
        self.assertEqual(out["status"], "saved")
        record = json.loads(frappe.comments[-1]["content"])
        self.assertEqual((frappe.comments[-1]["reference_name"], frappe.comments[-1]["subject"]),
                         ("H1", "pearnly.document_edit"))
        self.assertEqual(record, {"by": "cc", "basis": "38,869.00 + VAT 2,720.83 printed on page 1",
                                  "changes": {"total_amount": [90, "41589.83"]}})
        self.assertEqual(out["edits"][0]["basis"], "38,869.00 + VAT 2,720.83 printed on page 1")

    def test_detail_reports_the_checks_cc_starts_from(self):
        """单据详情的 checks：写账前护栏的原因（与推送同一判据）、识别时的复核原因、推送停下的原因；CC 从这里去看原件找根因。"""
        self.doc = {"name": "H2", "record_version": 1, "last_push_reason": "amounts_not_consistent",
                    "review_reasons": [{"code": "amount_math"}],
                    "pages": [{"fields": {"subtotal": "38869.00", "vat": "2720.83", "invoice_number": "IV7",
                                          "date": "2026-10-01", "document_type": "tax_invoice"}}]}
        out = json.loads(tools.document_detail({"document": "H2"}))
        self.assertEqual(out["checks"], {"recognition": ["amount_math"], "ledger": ["total_missing"],
                                         "push": "amounts_not_consistent"})

    def test_someone_elses_newer_edit_is_reported_not_overwritten(self):
        def stale(name, pages, version):
            raise frappe.ValidationError("The record changed. Reload it before saving.")

        tools.storage.update_pages = stale
        out = json.loads(tools.edit_document({"document": "H1", "version": 3, "changes": {"notes": "x"}}))
        self.assertEqual(out["status"], "not_saved")
        self.assertIn("changed", out["reason"])


class IntakeChoiceTests(unittest.TestCase):
    """录入口径：每种 ERP 一条连接与状态、上次用的账套排第一、上次口径来自上一次识别；科目组与 MR.ERP 设置走连接服务。"""

    def setUp(self):
        search = types.ModuleType("pearnly_cowork.connections.account_search")
        search.usable = lambda adapter, rows: [r for r in rows if r.get("active", True)]
        search.label = lambda adapter, row: row["label"]
        search.labels = lambda adapter, rows: [row["label"] for row in rows]
        search.search = lambda adapter, rows, query: [{"value": r["source_id"], "label": r["label"]}
                                                      for r in rows if query.lower() in r["label"].lower()]
        sys.modules["pearnly_cowork.connections.account_search"] = search
        # 每种 ERP 只认主连接（服务端 `records` 标的 `main`，ADR-021）；列表顺序（按修改时间）不再决定用哪条
        tools.connections.records = lambda *a: [
            {"name": "EXP2", "adapter": "express", "enabled": True, "main": False},
            {"name": "EXP1", "adapter": "express", "enabled": True, "label": "Office", "main": True},
            {"name": "MR1", "adapter": "mrerp", "enabled": False, "main": True}]
        tools.connections.targets = lambda name: {"account_sets": [
            {"source_id": "c:\\70exp\\dat", "label": "Z. blank", "attributes": {"root_label": "70EXP"}},
            {"source_id": "A", "label": "Alpha Co", "attributes": {"root_label": "59EXP"}},
            {"source_id": "C", "label": "Gamma Co", "attributes": {"root_label": "70EXP"}},
            {"source_id": "B", "label": "Beta Co", "attributes": {"root_label": "68EXP"}},
            {"source_id": "X", "label": "Old Co", "active": False}]}
        tools.destinations.online = lambda adapter, name: True
        tools.destinations.intake_state = lambda adapter, name: "ready"
        self.batch_filters = []
        frappe.get_all = lambda doctype, **kw: self.batch_filters.append(kw["filters"]) or [
            {"intake_target": "express", "target_connection": "EXP1", "target_account_set": "b",
             "direction": "purchase", "posting_kind": "stock", "payment": None}]

    def tearDown(self):
        del frappe.get_all

    def test_targets_states_and_the_last_used_account_set_first(self):
        out = json.loads(tools.intake_options({}))
        express, mrerp, none = out["targets"]
        self.assertEqual((express["connection"], express["state"], express["account_sets_total"]), ("EXP1", "ready", 4))
        # 上次用的第一（大小写不同也认），其余新年度在前，Express 自带的空白模板（DAT）最后
        self.assertEqual([a["key"] for a in express["account_sets"]], ["B", "C", "A", "c:\\70exp\\dat"])
        # 上次口径只取本人录进 ERP 的那次（仅识别的不算）
        self.assertEqual(self.batch_filters[0], {"actor": "a@example.com", "intake_target": ["in", ["express", "mrerp"]]})
        self.assertEqual(mrerp["state"], "disabled")
        self.assertEqual(none, {"target": "none", "state": "ready"})
        # 上次用的那份带上清单里的名字、排在键前面（2026-10-13 录屏：只给键，CC 说成文件夹名「demo02」）
        self.assertEqual(out["suggested"], {"target": "express", "connection": "EXP1", "account_label": "Beta Co",
                                            "account_set_key": "b", "direction": "purchase", "posting_kind": "stock"})
        self.assertLess(list(out["suggested"]).index("account_label"), list(out["suggested"]).index("account_set_key"))
        self.assertEqual(list(express["account_sets"][0]), ["label", "key"])
        found = json.loads(tools.intake_options({"search": "alp"}))["targets"][0]["account_sets"]
        self.assertEqual(found, [{"key": "A", "label": "Alpha Co"}])

    def test_a_last_used_account_set_that_is_gone_is_not_suggested(self):
        frappe.get_all = lambda doctype, **kw: [{"intake_target": "express", "target_connection": "EXP1",
                                                 "target_account_set": "c:\\70exp\\gone", "direction": "purchase"}]
        out = json.loads(tools.intake_options({}))
        self.assertIsNone(out["suggested"])
        self.assertEqual(out["last_used_unavailable"]["account_set_key"], "c:\\70exp\\gone")
        self.assertNotIn("account_label", out["last_used_unavailable"])  # 目录里没有了：没有名字可给，只留键
        self.assertNotIn("_keys", out["targets"][0])

    def test_no_computer_that_can_write_is_not_ready_but_an_offline_one_is(self):
        # D4（ADR-021）：能写的电脑关着照样能选（排队、开机后写）；自己的电脑一台能写的都没有才不能选
        tools.destinations.online = lambda adapter, name: False
        self.assertEqual(json.loads(tools.intake_options({}))["targets"][0]["state"], "ready")
        # 10-16 审查（第 53 条）：有电脑却都够不到能写的账套是「没有能写的电脑」，一台都没有才是「CC 桌面版未连接」；
        # 各带一句给模型的说明，不再一律说成离线
        for state, expected in (("unreachable", "no_writer"), ("missing", "cc_desktop_not_connected")):
            tools.destinations.intake_state = lambda adapter, name, state=state: state
            express = json.loads(tools.intake_options({}))["targets"][0]
            self.assertEqual((express["state"], express["note"]), (expected, tools.TARGET_NOTES[expected]))
            self.assertNotIn("account_sets", express)

    def test_stock_group_and_mrerp_choices_go_through_the_connection_services(self):
        calls = []
        tools.connections_api.choose_stock_acc_group = lambda *a: calls.append(("stock",) + a) or {"chosen": a[2]}
        tools.connections_api.choose_mrerp_menu = lambda *a: calls.append(("menu",) + a) or {}
        tools.connections_api.choose_mrerp_default = lambda *a: calls.append(("default",) + a) or {}
        tools.connections_api.mrerp_menu = lambda *a: {"known": True}
        tools.stock_group({"connection": "EXP1", "account_set_key": "B", "acccod": "1140"})
        # 存了 MR.ERP 的选择就推一次这家公司「记住的选择」变了（10-19 lab：公司页到下一条消息才出现）
        companies = types.ModuleType("pearnly_cowork.companies")
        companies.service = types.SimpleNamespace(announce=lambda *a, **k: calls.append(("announce",) + a + (k,)))
        companies.tasks = types.SimpleNamespace(company_of=lambda connection, key: {"company": "CO1", "branch": ""})
        with mock.patch.dict(sys.modules, {"pearnly_cowork.companies": companies,
                                           "pearnly_cowork.companies.service": companies.service,
                                           "pearnly_cowork.companies.tasks": companies.tasks}):
            tools.mrerp_setup({"connection": "MR1", "account_set_key": "1:2", "menus": {"purchase": 7},
                               "defaults": {"department": "D1"}})
            tools.mrerp_setup({"connection": "MR1", "account_set_key": "1:2", "direction": "sales"})  # 只读：不推
        self.assertEqual(calls, [("stock", "EXP1", "B", "1140"), ("menu", "MR1", "1:2", "purchase", "7"),
                                 ("default", "MR1", "1:2", "department", "D1"),
                                 ("announce", "upsert", "CO1", {"part": "choices"})])

    def test_stock_groups_of_an_unread_account_set_are_requested_from_the_computer(self):
        asked = []
        unread = lambda *a: {"account_set_key": a[1], "known": False, "groups": []}
        with mock.patch.object(tools.connections_api, "stock_acc_group", unread, create=True), \
                mock.patch.object(tools.connections_api, "ensure_account_masters",
                                  lambda *a: asked.append(a) or {"state": "reading"}):
            out = json.loads(tools.stock_group({"connection": "EXP1", "account_set_key": "B"}))
            self.assertEqual(asked, [("EXP1", "B")])
            self.assertEqual(out["status"], "reading")
            with mock.patch.object(tools.connections_api, "stock_acc_group",
                                   lambda *a: {"account_set_key": a[1], "known": True, "groups": []}):
                out = json.loads(tools.stock_group({"connection": "EXP1", "account_set_key": "B"}))
        self.assertEqual((len(asked), "status" in out), (1, False))


class PushFollowUpTests(unittest.TestCase):
    """推送前取要选的项（推送那一步的 `_choices_view`）、结果不明的确认：都走复核页同一套服务。要人选的项改由共用卡片
    （``pearnly_precheck`` + ``ask_user``）问，见 test_cowork_write_precheck。"""

    def setUp(self):
        self.calls = []
        doc = types.SimpleNamespace(push_connection="EXP1", push_account_set="K", posting_kind="stock",
                                    last_push_record="PR1")
        tools.storage.read = lambda name: doc
        self.doc = doc
        tools.application.choices_view = lambda *a: {"needed": [{"kind": "item", "subject": "Coffee"}],
                                                     "options": {"products": [{"code": f"P{i}", "name": f"Item {i}"}
                                                                              for i in range(100)]},
                                                     "account_set": "K"}
        tools.application_api.save_choices = lambda *a: self.calls.append(("save",) + a) or {"saved": 1}
        tools.application_api.resolve_unknown = lambda *a: self.calls.append(("resolve",) + a) or {"status": "success"}

    def test_an_unread_account_set_is_read_by_the_companion_then_tried_again(self):
        attempts, calls = [], []

        def view(*a, **k):
            attempts.append(a)
            if len(attempts) == 1:
                raise frappe.ValidationError("catalog_refresh_invalid")
            return {"needed": [], "options": {}, "account_set": "K"}

        tools.application.choices_view = view
        tools.connections_api.request_refresh = lambda *a: calls.append(("request",) + a) or {"request_id": "R1", "status": "requested"}
        tools.connections_api.refresh_status = lambda *a: calls.append(("status",) + a) or {"status": "succeeded"}
        saved_sleep, tools.time.sleep = tools.time.sleep, lambda s: None
        try:
            out = tools._choices_view("H1", "EXP1", "K", None)
        finally:
            tools.time.sleep = saved_sleep
        self.assertEqual(len(attempts), 2)
        self.assertEqual((calls[0][0], calls[0][1], calls[0][3]), ("request", "EXP1", "K"))
        self.assertEqual(out["needed"], [])

    def test_an_account_set_the_computer_cannot_read_is_explained(self):
        def stale(*a, **k):
            raise frappe.ValidationError("catalog_refresh_invalid")

        tools.application.choices_view = stale
        tools.connections_api.request_refresh = lambda *a: {"request_id": "R1", "status": "requested"}
        tools.connections_api.refresh_status = lambda *a: {"status": "failed", "error_code": "account_set_missing"}
        saved_sleep, tools.time.sleep = tools.time.sleep, lambda s: None
        try:
            with self.assertRaises(frappe.ValidationError) as caught:
                tools._choices_view("H1", "EXP1", "K", None)
        finally:
            tools.time.sleep = saved_sleep
        # 走词条（与网页「要选的项」同一句），记成原因后按看的人的语言显示；读的代码不进界面（11-09 中文界面显示英文原因）
        self.assertEqual(str(caught.exception), "cowork.masters.failed")

    def test_unknown_result_is_confirmed_only_with_a_push_to_confirm(self):
        tools.resolve_push_result({"document": "H1", "entered": True, "docnum": "RR001"})
        self.assertEqual(self.calls[-1], ("resolve", "PR1", 1, "RR001"))
        self.doc.last_push_record = ""
        out = json.loads(tools.resolve_push_result({"document": "H1", "entered": False}))
        self.assertEqual(out["status"], "not_saved")


class DeleteAndExportTests(unittest.TestCase):
    """删除走列表同一个删除服务（已推送的由它跳过）；导出的工作簿放进对话、回位置给智能体。"""

    def setUp(self):
        self.calls = []
        removal = types.ModuleType("pearnly_cowork.history.removal")
        removal.delete = lambda records: self.calls.append(("delete", json.loads(records))) or {"deleted": 1, "skipped": 1}
        sys.modules["pearnly_cowork.history.removal"] = removal
        sys.modules["pearnly_cowork.history"].removal = removal
        roundtrip = types.ModuleType("pearnly_cowork.roundtrip.service")
        roundtrip.export = lambda names: self.calls.append(("export", json.loads(names))) or b"PK-xlsx"
        export = types.ModuleType("pearnly_cowork.roundtrip.export")
        export.ExportError = type("ExportError", (Exception,), {"code": "x"})
        sys.modules.setdefault("pearnly_cowork.roundtrip", types.ModuleType("pearnly_cowork.roundtrip"))
        sys.modules["pearnly_cowork.roundtrip.service"], sys.modules["pearnly_cowork.roundtrip.export"] = roundtrip, export
        sys.modules["pearnly_cowork.roundtrip"].service, sys.modules["pearnly_cowork.roundtrip"].export = roundtrip, export
        chat = sys.modules.setdefault("pearnly_core.assistant.files", types.ModuleType("pearnly_core.assistant.files"))
        chat.add_to_conversation = lambda name, content, mime: self.calls.append(("attach", name, content)) or \
            "/mnt/session/uploads/file_x/" + name
        sys.modules.setdefault("pearnly_core", _core_stub())
        sys.modules.setdefault("pearnly_core.assistant", types.ModuleType("pearnly_core.assistant")).files = chat

    def test_delete_passes_the_list_and_reports_skipped(self):
        out = json.loads(tools.delete_documents({"documents": ["H1", "H2"]}))
        self.assertEqual(self.calls, [("delete", ["H1", "H2"])])
        self.assertEqual(out, {"deleted": 1, "skipped": 1})

    def test_what_is_over_the_limit_is_reported_not_dropped(self):
        # 限制整改（12-22）：超出一次上限的几张原来悄悄切掉，照推送工具同一写法逐张回
        out = json.loads(tools.delete_documents({"documents": [f"H{n}" for n in range(tools.DELETE_MAX + 2)]}))
        self.assertEqual(len(self.calls[0][1]), tools.DELETE_MAX)
        self.assertEqual([(row["document"], row["status"], row["reason"]) for row in out["results"]],
                         [("H500", "not_deleted", "too_many"), ("H501", "not_deleted", "too_many")])

    def test_export_adds_the_workbook_to_the_conversation(self):
        import datetime

        site_now = datetime.datetime(2026, 10, 11, 2, 2, 8)  # 站点时区（曼谷）的时间，不是容器的 UTC
        with mock.patch.object(tools.frappe, "utils", types.SimpleNamespace(now_datetime=lambda: site_now), create=True):
            out = json.loads(tools.export_review_workbook({"documents": ["H1", "H1", "H2"]}))
        self.assertEqual(self.calls[1][1], "cowork-review-20261011-020208.xlsx")
        self.assertEqual(self.calls[0], ("export", ["H1", "H2"]))
        self.assertEqual(self.calls[1][2], b"PK-xlsx")
        self.assertRegex(self.calls[1][1], r"^cowork-review-\d{8}-\d{6}\.xlsx$")  # 每次导出新名字，对话里出新卡片
        self.assertTrue(out["files_added_to_chat"])


class FolderTaskTests(unittest.TestCase):
    """定时任务：选项（文件夹只列电脑开放的、可搜、截断）、保存 / 启停 / 删除都走任务服务，服务拒绝时照实回。"""

    def setUp(self):
        self.calls = []
        tools.rules.options = lambda connection, key: {
            "readers": [{"connection": "EXP1", "label": "DESKTOP-1", "fresh": True,
                         "roots": [{"id": "r1", "label": "C:\\Bills", "folders": [f"2026-{i:02d}" for i in range(1, 80)]}]}],
            "accounts": None, "departments": None, "stock_group": None}
        tools.rules.save = lambda values, cc_session=None: self.calls.append(("save", values)) or {
            "name": "R1", "title": values["title"], "enabled": 1, "defaults": {}, "remind": 0}
        tools.rules.set_enabled = lambda name, enabled=None, remind=None, cc_session=None: self.calls.append(
            ("enabled", name, enabled)) or {"name": name, "enabled": enabled}
        tools.rules.delete = lambda names: self.calls.append(("delete", json.loads(names))) or {"deleted": 1}

    def test_accounts_still_being_read_are_reported_as_reading(self):
        tools.rules.options = lambda connection, key: {"readers": [], "accounts": None, "departments": None,
                                                       "stock_group": None, "masters": {"state": "reading"}}
        out = json.loads(tools.folder_task_options({"connection": "EXP1", "account_set_key": "Y1"}))
        self.assertEqual(out["accounts_status"], "reading")
        self.assertNotIn("accounts", out)
        tools.rules.options = lambda connection, key: {"readers": [], "accounts": [{"code": "5300", "name": "R"}],
                                                       "departments": None, "stock_group": None,
                                                       "masters": {"state": "ready"}}
        out = json.loads(tools.folder_task_options({"connection": "EXP1", "account_set_key": "Y1"}))
        self.assertNotIn("accounts_status", out)
        self.assertEqual(out["accounts"]["total"], 1)

    def test_options_list_the_open_folders_trimmed_and_searchable(self):
        out = json.loads(tools.folder_task_options({"connection": "EXP1"}))
        root = out["computers"][0]["roots"][0]
        self.assertEqual((out["computers"][0]["computer"], root["root_id"], root["folders_total"], len(root["folders"])),
                         ("DESKTOP-1", "r1", 79, tools.FOLDERS_SHOWN))
        found = json.loads(tools.folder_task_options({"connection": "EXP1", "search": "2026-07"}))
        self.assertEqual(found["computers"][0]["roots"][0]["folders"], ["2026-07"])

    def test_each_computer_of_the_pool_is_offered_by_its_reader_id(self):
        """多台电脑（ADR-021 第 4 批）：同一个池里两台电脑各是一项，读者是不透明的「电脑|连接」，存任务、列文件、取文件原样
        传回；旧任务服务（只有连接）照旧给连接。"""
        tools.rules.options = lambda connection, key: {"readers": [
            {"connection": "EXP1", "reader": "PC1|EXP1", "label": "ACC-01", "fresh": True, "roots": []},
            {"connection": "EXP1", "reader": "PC2|EXP1", "label": "ACC-02", "fresh": False, "roots": []},
            {"connection": "MR1", "label": "Old", "fresh": False, "roots": []}]}
        out = json.loads(tools.folder_task_options({"connection": "EXP1"}))
        self.assertEqual([(row["reader"], row["computer"], row["online"]) for row in out["computers"]],
                         [("PC1|EXP1", "ACC-01", True), ("PC2|EXP1", "ACC-02", False), ("MR1", "Old", False)])

    def test_options_give_the_reported_file_counts(self):
        """小助手报了各文件夹现有几份就带上（CC 建任务前能说出来）：数过的（有 counts 键，哪怕是空的）没文件的文件夹给 0；
        没报过的（没有 counts 键）不给，不拿 0 冒充（interfaces-2）。"""
        tools.rules.options = lambda connection, key: {"readers": [{"connection": "EXP1", "label": "PC", "fresh": True, "roots": [
            {"id": "r1", "label": "C:\\Bills", "folders": ["Ice", "Mint"], "counts": {"": 9, "Ice": 7}, "partial": True},
            {"id": "r2", "label": "D:\\Scan", "folders": ["A"]},
            {"id": "r3", "label": "E:\\Empty", "folders": ["2026-11"], "counts": {}}]}]}
        roots = json.loads(tools.folder_task_options({"connection": "EXP1"}))["computers"][0]["roots"]
        self.assertEqual((roots[0]["files"], roots[0]["files_partial"]), ({"": 9, "Ice": 7, "Mint": 0}, True))
        self.assertNotIn("files", roots[1])
        self.assertEqual(roots[2]["files"], {"": 0, "2026-11": 0})
        self.assertNotIn("files_partial", roots[2])
        found = json.loads(tools.folder_task_options({"connection": "EXP1", "search": "mint"}))["computers"][0]["roots"]
        self.assertEqual(found[0]["files"], {"": 9, "Mint": 0})  # 只给列出来的文件夹（与根目录）
        description = next(t for t in tools.TOOLS if t["name"] == "cowork_folder_task_options")["description"]
        self.assertIn("without files means that computer has not reported counts", description)

    def test_the_enable_card_asks_what_actually_changes(self):
        # 2026-10-13：只改提醒时刻，卡片却问「要启用或停用这个定时任务吗？」——带了 enabled 才问启停，否则问「要更改吗」
        tool = next(t for t in tools.TOOLS if t["name"] == "cowork_set_folder_task_enabled")
        self.assertEqual(tool["ask"], "Change this scheduled task?")
        self.assertEqual(tool["ask_when"], {"enabled": "Turn this scheduled task on or off?"})

    def test_the_enable_step_label_does_not_say_on_or_off(self):
        # 2026-10-13 测试机：只改提醒，对话里的步骤却写「启用或停用了文件夹任务」——步骤名用中性的「更新了定时任务」
        tool = next(t for t in tools.TOOLS if t["name"] == "cowork_set_folder_task_enabled")
        self.assertEqual(tool["label"], "Updated a scheduled task")
        root = pathlib.Path(__file__).resolve().parents[1] / "apps/pearnly_cowork/pearnly_cowork"
        rows = [line.split("\t") for line in (root / "i18n/messages.tsv").read_text(encoding="utf-8").splitlines()]
        row, = [row for row in rows if row[0] == "Updated a scheduled task"]
        self.assertEqual(row[1:4], ["更新了定时任务", "อัปเดตงานตามกำหนดเวลาแล้ว", "定期タスクを更新しました"])
        for lang, text in (("zh", "更新了定时任务"), ("th", "อัปเดตงานตามกำหนดเวลาแล้ว"), ("ja", "定期タスクを更新しました")):
            pack = (root / f"translations/{lang}.csv").read_text(encoding="utf-8").splitlines()
            self.assertIn(f"Updated a scheduled task,{text}", pack)
            self.assertFalse([line for line in pack if line.startswith("Turned a folder task on or off,")])

    def test_scheduled_task_steps_and_cards_say_scheduled_task_like_the_page(self):
        # 2026-10-13：页面、授权卡片说定时任务，对话里的步骤名还写「文件夹任务」——四种语言都统一成页面的叫法
        root = pathlib.Path(__file__).resolve().parents[1] / "apps/pearnly_cowork/pearnly_cowork"
        rows = {line.split("\t")[0]: line.split("\t")[1:4]
                for line in (root / "i18n/messages.tsv").read_text(encoding="utf-8").splitlines()}
        self.assertEqual(rows["Scheduled tasks"], ["定时任务", "งานตามกำหนดเวลา", "定期タスク"])  # 页面标题
        shown = [text for t in tools.TOOLS if "folder_task" in t["name"]
                 for text in [t["label"], t.get("ask"), *(t.get("ask_when") or {}).values()] if text]
        # 9 个：含一次启停 / 改提醒几个任务的批量工具（2026-10-15，第 5 条）
        self.assertEqual(len([t for t in tools.TOOLS if "folder_task" in t["name"]]), 9)
        for text in shown:
            self.assertIn("scheduled task", text)
            zh, th, ja = rows[text]
            self.assertIn("定时任务", zh, text)
            self.assertIn("งานตามกำหนดเวลา", th, text)
            self.assertIn("定期タスク", ja, text)
        old = ("folder task", "文件夹任务", "งานโฟลเดอร์", "フォルダータスク")
        for lang in ("en", "zh", "th", "ja"):  # 生成器不删旧行：改名后的旧原文不能留在翻译包里
            pack = (root / f"translations/{lang}.csv").read_text(encoding="utf-8")
            self.assertFalse([line for line in pack.splitlines() if any(word in line for word in old)], lang)

    def test_folder_task_tools_change_only_what_the_user_asked(self):
        # 2026-10-13：用户只让改提醒时刻，CC 却顺手把运行时间也改了
        described = {t["name"]: t["description"] for t in tools.TOOLS}
        for name in ("cowork_save_folder_task", "cowork_save_folder_tasks"):
            self.assertIn("change only the fields the user asked to change; any other value you pass must be the "
                          "task's current one", described[name].lower())
        self.assertIn("give only what the user asked to change", described["cowork_set_folder_task_enabled"])

    def test_save_enable_delete_go_through_the_task_service(self):
        values = {"title": "Ice", "connection": "EXP1", "direction": "purchase", "posting_kind": "stock",
                  "root_id": "r1", "folder": "2026-10", "run_day": 0, "run_time": "22:00", "ignored": 1}
        out = json.loads(tools.save_folder_task(values))
        self.assertEqual(out, {"status": "saved", "task": "R1", "title": "Ice", "enabled": 1, "defaults": {}, "remind": 0})
        self.assertNotIn("ignored", self.calls[0][1])
        tools.set_folder_task_enabled({"task": "R1", "enabled": False})
        tools.delete_folder_tasks({"tasks": ["R1"]})
        self.assertEqual(self.calls[1:], [("enabled", "R1", 0), ("delete", ["R1"])])

    def test_refusals_from_the_service_come_back_as_not_saved(self):
        def overlap(values, cc_session=None):
            raise frappe.ValidationError("The folder overlaps task Ice")

        tools.rules.save = overlap
        out = json.loads(tools.save_folder_task({"title": "B", "connection": "EXP1"}))
        self.assertEqual(out["status"], "not_saved")
        self.assertIn("overlaps", out["reason"])


class ReconTests(unittest.TestCase):
    """对账：两口文件取自对话附件交给对账任务、结果只给要点与没对上的行、导出放进对话；kind 只认三种。"""

    def setUp(self):
        self.calls = []
        mods = {}
        for name in ("pearnly_cowork.recon_center", "pearnly_cowork.reconciliation", "pearnly_core",
                     "pearnly_core.assistant"):
            mods[name] = sys.modules.setdefault(name, _core_stub() if name == "pearnly_core" else types.ModuleType(name))
        jobs = types.ModuleType("pearnly_cowork.recon_center.jobs")
        jobs.start = lambda kind, title, sides, options: self.calls.append(("start", kind, sides)) or {"job": "J1"}
        jobs.status = lambda job: {"state": "done", "stage": "done", "task": "T1",
                                   "files": [{"pages": 3, "done": 3}]}
        api = types.ModuleType("pearnly_cowork.recon_center.api")
        rows = ([{"match_status": "matched", "record_id": "r", "match_layer": 1, "stmt_deposit": 10, "gl_debit": 10}] * 247
                # L6：两笔刷卡毛额 − 总账实际手续费 = 银行到账（同一组）
                + [{"match_status": "matched", "match_layer": 6, "group_no": 7, "stmt_deposit": "14782.29"},
                   {"match_status": "matched", "match_layer": 6, "group_no": 7, "gl_debit": "15093.58"},
                   {"match_status": "matched", "match_layer": 6, "group_no": 7, "gl_credit": "311.29"}]
                + [{"match_status": "stmt_deposit_only", "amount": 5}])
        api.detail = lambda kind, task, start, limit: {"rows": rows[start:start + limit], "total": len(rows),
                                                       "summary": {"matched_count": 250}}
        sheets = types.ModuleType("pearnly_cowork.recon_center.sheets")
        sheets.load = lambda kind, task, lang: {"task": {"name": task, "title": "BBL Feb", "status": "completed",
                                                         "questions": [{"rule": "card_fee"}]}, "sheets": ["big"]}
        labels = types.ModuleType("pearnly_cowork.reconciliation.export.labels")
        labels.layer_label = lambda layer, lang: {1: "L1-วันที่ตรงกัน", 6: "L6-card net (ledger)"}.get(layer, "")
        export = types.ModuleType("pearnly_cowork.reconciliation.export")
        export.labels = labels
        sys.modules["pearnly_cowork.reconciliation.export"] = export
        sys.modules["pearnly_cowork.reconciliation.export.labels"] = labels
        mods["pearnly_cowork.reconciliation"].export = export
        bank = types.ModuleType("pearnly_cowork.reconciliation.bank_recon_service")
        bank.export = lambda task, lang: ("BBL Feb.xlsx", b"PK")
        chat = sys.modules.get("pearnly_core.assistant.files") or types.ModuleType("pearnly_core.assistant.files")
        chat.attachment = lambda file_id: (file_id + ".pdf", b"pdf")
        chat.attachments = lambda: []
        chat.add_to_conversation = lambda name, content, mime: self.calls.append(("attach", name)) or "/mnt/x/" + name
        for name, module in {"pearnly_cowork.recon_center.jobs": jobs, "pearnly_cowork.recon_center.api": api,
                             "pearnly_cowork.recon_center.sheets": sheets,
                             "pearnly_cowork.reconciliation.bank_recon_service": bank,
                             "pearnly_cowork.reconciliation.income_recon_service": types.ModuleType("income"),
                             "pearnly_cowork.reconciliation.vat_check_service": types.ModuleType("vat"),
                             "pearnly_core.assistant.files": chat}.items():
            sys.modules[name] = module
            parent, _, child = name.rpartition(".")
            setattr(sys.modules[parent], child, module)
        toolrun = types.ModuleType("pearnly_core.assistant.toolrun")
        toolrun.fresh = lambda: self.calls.append(("fresh",))
        sys.modules["pearnly_core.assistant.toolrun"] = toolrun
        sys.modules["pearnly_core.assistant"].toolrun = toolrun
        self.store = {}
        store = self.store

        class Cache:
            def set(self, key, value, nx=False, ex=None):
                if nx and key in store:
                    return False
                store[key] = value.encode() if isinstance(value, str) else value
                return True

            def get(self, key):
                return store.get(key)

            def delete(self, key):
                store.pop(key, None)

        frappe.cache = Cache()
        frappe.local = types.SimpleNamespace(lang="th", site="s1", pearnly_assistant={"session_id": "sesn_1"})
        sleeper = mock.patch.object(tools.time, "sleep", lambda _s: None)
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def test_the_same_files_twice_start_one_reconciliation(self):
        """模型一次发了两个同样的开始调用（2026-10-10 测试）：第二个接着等第一套，不再开第二套对账。"""
        first = json.loads(tools.recon_start({"kind": "bank", "left_files": ["s"], "right_files": ["gl"]}))
        second = json.loads(tools.recon_start({"kind": "bank", "left_files": ["s"], "right_files": ["gl"]}))
        self.assertEqual(len([c for c in self.calls if c[0] == "start"]), 1)
        self.assertEqual((first["job"], second["job"]), ("J1", "J1"))

    def test_status_reads_afresh_until_the_reconciliation_finishes(self):
        """推送线程里读过一次的状态会停在进程缓存里：每次查都要先清掉，读到后台刚写的「完成」（2026-10-10 测试一直读到排队中）。"""
        states = iter(["queued", "running", "done"])
        sys.modules["pearnly_cowork.recon_center.jobs"].status = lambda job: {"state": next(states), "task": "T1"}
        out = json.loads(tools.recon_status({"job": "J1"}))
        self.assertEqual((out["state"], out["task"]), ("done", "T1"))
        self.assertEqual(len([c for c in self.calls if c[0] == "fresh"]), 3)

    def test_start_hands_both_sides_from_the_chat_and_reports_the_finished_task(self):
        out = json.loads(tools.recon_start({"kind": "bank", "left_files": ["file_s1", "file_s2"], "right_files": ["file_gl"]}))
        kind, sides = self.calls[0][1], self.calls[0][2]
        self.assertEqual((kind, [n for n, _c in sides["left"]], [n for n, _c in sides["right"]]),
                         ("bank", ["file_s1.pdf", "file_s2.pdf"], ["file_gl.pdf"]))
        self.assertEqual((out["state"], out["task"], out["pages"]), ("done", "T1", 3))

    def test_result_gives_the_gist_and_only_unmatched_rows(self):
        out = json.loads(tools.recon_result({"kind": "bank", "task": "T1"}))
        # 翻完全部明细（不只第一页 200 行），汇总用对账自己存的数
        self.assertEqual((out["title"], out["unmatched_total"], out["rows_total"]), ("BBL Feb", 1, 251))
        self.assertEqual(out["summary"], {"matched_count": 250})
        self.assertEqual(out["unmatched"], [{"match_status": "stmt_deposit_only", "amount": 5}])
        self.assertNotIn("sheets", out)
        self.assertEqual(out["questions"], [{"rule": "card_fee"}])

    def test_bank_result_sums_matched_lines_by_how_they_matched(self):
        """两边合计的差额要能从配上的组里讲清楚（2026-10-11 TTB：总账贷方多出的是 L6 组里总账记的刷卡手续费）。"""
        out = json.loads(tools.recon_result({"kind": "bank", "task": "T1"}))
        self.assertEqual(out["matched_by_kind"], [
            {"kind": "L1-วันที่ตรงกัน", "groups": 0, "lines": 247, "bank_deposits": "2470.00", "gl_debits": "2470.00"},
            {"kind": "L6-card net (ledger)", "groups": 1, "lines": 3, "bank_deposits": "14782.29",
             "gl_debits": "15093.58", "gl_credits": "311.29"}])

    def test_bank_result_names_the_bank_printed_on_the_statement_or_none(self):
        """银行名只给账单上印着的；读不出就不给，不给内部银行码（2026-10-20 录制：虚构的 ธนาคารสาธิต 被说成 กสิกรไทย）。"""
        api = sys.modules["pearnly_cowork.recon_center.api"]
        for bank in ("ธนาคารสาธิต", ""):
            with self.subTest(bank=bank):
                api.detail = lambda kind, task, start, limit, bank=bank: {
                    "rows": [], "total": 0, "summary": {"matched_count": 0}, "bank": bank}
                out = json.loads(tools.recon_result({"kind": "bank", "task": "T1"}))
                if bank:
                    self.assertEqual(out["bank"], bank)
                else:
                    self.assertNotIn("bank", out)
                self.assertNotIn("generic", json.dumps(out).lower())
        spec = next(tool for tool in tools.TOOLS if tool["name"] == "cowork_recon_result")
        self.assertIn("do not name a bank", spec["description"])

    def test_list_reads_the_tasks_the_page_lists(self):
        """列表接口回 {"tasks", "total"}（2026-10-10 测试：读错字段，三种对账都列成空的）。"""
        sys.modules["pearnly_cowork.recon_center.api"].tasks = lambda kind, start, limit: {
            "tasks": [{"name": "CVC-1", "title": "SINCERE 7"}], "total": 1}
        out = json.loads(tools.recon_list({"kind": "vat"}))
        self.assertEqual((out["total"], out["tasks"]), (1, [{"name": "CVC-1", "title": "SINCERE 7"}]))

    def test_vat_result_lists_the_lines_with_problems(self):
        """销项核查也给有问题的行（2026-10-10 测试：只有状态，智能体只好导出再读）。"""
        vat = types.ModuleType("pearnly_cowork.reconciliation.vat_check_service")
        vat.task = lambda task: types.SimpleNamespace(name=task)
        vat.stored_inputs = lambda doc: {}
        vat.compute = lambda inputs, lang: (b"", {"n_total": 3, "n_ok": 1, "rows": [
            {"status_key": "st_ok", "invoice_no": "A"},
            {"status_key": "st_no_inv", "status": "Report only", "invoice_no": "B", "dims": {"tax_id": ""}},
            {"status_key": "st_void", "invoice_no": "C"}]})
        sys.modules["pearnly_cowork.reconciliation.vat_check_service"] = vat
        sys.modules["pearnly_cowork.reconciliation"].vat_check_service = vat
        out = json.loads(tools.recon_result({"kind": "vat", "task": "CVC-1"}))
        self.assertEqual((out["rows_total"], out["unmatched_total"]), (3, 1))
        self.assertEqual(out["unmatched"], [{"status": "Report only", "invoice_no": "B"}])

    def test_delete_passes_the_named_tasks_and_a_refusal_is_returned(self):
        api = sys.modules["pearnly_cowork.recon_center.api"]
        api.delete = lambda kind, names: self.calls.append(("delete", kind, json.loads(names))) or {"deleted": 2}
        out = json.loads(tools.recon_delete({"kind": "income", "tasks": ["T1", "T2"]}))
        self.assertEqual((out, self.calls[-1]), ({"deleted": 2}, ("delete", "income", ["T1", "T2"])))

        def refuse(kind, names):
            frappe.throw("recon.running")

        api.delete = refuse
        out = json.loads(tools.recon_delete({"kind": "bank", "tasks": ["T3"]}))
        self.assertEqual(out["status"], "not_deleted")
        self.assertIn("recon.running", out["reason"])
        with self.assertRaises(frappe.ValidationError):
            tools.recon_delete({"kind": "bank", "tasks": []})
        with self.assertRaises(frappe.ValidationError):
            tools.recon_delete({"kind": "payroll", "tasks": ["T1"]})

    def test_export_goes_into_the_conversation_and_kinds_are_checked(self):
        out = json.loads(tools.recon_export({"kind": "bank", "task": "T1"}))
        self.assertEqual(out["file"], "/mnt/x/BBL Feb.xlsx")
        self.assertEqual((out["files_added_to_chat"], out["files_note"]), (True, tools.FILES_ADDED_NOTE))
        with self.assertRaises(frappe.ValidationError):
            tools.recon_list({"kind": "payroll"})


class TaxDraftTests(unittest.TestCase):
    """报税草稿：没有回读就叫 CC 先回读；回给模型的是要点（问题最多 30 条、按严重程度），工作簿放进对话；
    业务拒绝回 not_drafted；所得类型的回答 / 列出 / 删除走同一个工具。工具层只委托 `tax.service`。"""

    VAT = {"status": "drafted", "draft": "CTD-1", "kind": "vat_return", "period": "2026-09",
           "company": {"tax_id": "0105556000009"}, "boxes": {"5": "700.00", "13": ""}, "outcome": "payable",
           "issues_by_code": {"input_no_document": 40, "input_over_six_months": 1},
           "issues": [{"code": "input_no_document", "level": "info", "index": i} for i in range(40)]
           + [{"code": "input_over_six_months", "level": "error", "index": 99, "refnum": "T9",
               "detail": {"invoice_month": "2026-01"}}],
           "unreadable_rows": [], "sales_rows": [{"big": "x"}], "purchase_rows": [], "excluded_rows": []}

    def setUp(self):
        self.calls = []
        tax_service = types.ModuleType("pearnly_cowork.tax.service")
        tax_service.vat_draft = lambda *args: self.calls.append(("vat",) + args) or self.vat_result()
        tax_service.wht_draft = lambda *args: self.calls.append(("wht",) + args) or self.wht_result()
        tax_service.answer = lambda answers, draft: self.calls.append(("answer", answers, draft)) or {
            "status": "saved", "saved": ["payee:1"]}
        tax_service.forget = lambda payee, category: self.calls.append(("forget", payee, category)) or {
            "status": "removed"}
        tax_service.remembered = lambda: [{"scope": "payee:1", "income_type": "rent"}]
        tax_service.delete = lambda drafts: self.calls.append(("delete", drafts)) or {
            "status": "deleted", "deleted": drafts, "missing": []}
        tax_service.workbook = lambda summary, lang: (f"PP30-{summary['period']}.xlsx", b"PK")
        chat = types.ModuleType("pearnly_core.assistant.files")
        chat.add_to_conversation = lambda name, content, mime, origin="user": self.calls.append(
            ("attach", name, mime, origin)) or "/mnt/x/" + name
        for name, module in {"pearnly_cowork.tax.service": tax_service, "pearnly_core.assistant.files": chat}.items():
            sys.modules[name] = module
            parent, _, child = name.rpartition(".")
            setattr(sys.modules.setdefault(parent, types.ModuleType(parent)), child, module)
        self.vat_result = lambda: dict(self.VAT)
        self.wht_result = lambda: {
            "status": "drafted", "draft": "CTD-2", "period": "2026-09", "company": {"tax_id": "0105556000009"},
            "forms": {"pnd53": {"payees": 50, "sheets": 9, "base": "1.00", "tax": "0.03",
                                "lines": [{"row": f"H{i}", "payee_tax_id": "0105546015062", "rate": "3", "base": "1.00",
                                           "tax": "0.03", "issues": [{"code": "payment_date_assumed", "level": "info"}],
                                           "refs": [f"H{i}"], "include": True} for i in range(50)]},
                      "pnd3": {"payees": 0, "sheets": 0, "base": "0.00", "tax": "0.00", "lines": []}},
            "questions": [{"payee_tax_id": "0105546015062", "suggested": "service"}], "review": [], "suggestions": [],
            "notes": [], "totals": {"tax": "1.50"}, "issues_by_code": {}, "edits_rejected": []}
        frappe.commits = frappe.rollbacks = 0

    def test_the_three_tools_are_declared_and_delegate(self):
        declared = {tool["name"]: tool for tool in tools.TOOLS}
        for name in ("cowork_vat_draft", "cowork_wht_draft", "cowork_wht_answer"):
            self.assertIn(name, declared)
            self.assertNotIn("approval", declared[name])
        edits = declared["cowork_wht_draft"]["input_schema"]["properties"]["edits"]["items"]["properties"]
        answers = declared["cowork_wht_answer"]["input_schema"]["properties"]["answers"]["items"]["properties"]
        wht_rules = sys.modules["pearnly_cowork.tax.wht"]
        self.assertEqual(edits["income_type"]["enum"], list(wht_rules.INCOME_CODES))
        self.assertEqual(answers["income_type"]["enum"], list(wht_rules.INCOME_CODES))
        self.assertEqual(set(edits) - {"row", "reset"}, set(wht_rules.EDIT_KEYS))
        self.assertIn("cowork_express_readback", declared["cowork_vat_draft"]["description"])
        self.assertIn("never say it was filed", declared["cowork_wht_draft"]["description"])

    def test_box_labels_are_the_forms_own_labels(self):
        """2026-10-13 测试机：CC 把第 9 栏（ภาษีที่ชำระเกินเดือนนี้，多缴）说成了应纳税额。栏名取工作簿用的同一组词条。"""
        rows = {}
        tsv = pathlib.Path(__file__).resolve().parents[1] / "apps/pearnly_cowork/pearnly_cowork/i18n/messages.tsv"
        for line in tsv.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if len(parts) == 5 and parts[4].startswith("cowork.tax.pp30.box."):
                rows[parts[4]] = {"en": parts[0], "th": parts[2]}
        real = tools._
        tools._ = lambda text, lang=None: rows[text][lang] if lang else text
        self.addCleanup(setattr, tools, "_", real)
        boxes = {str(number): "1.00" for number in range(1, 13)} | {str(number): "" for number in range(13, 17)}
        shown = {row["box"]: row for row in tools._vat_boxes(boxes)}
        self.assertEqual(list(shown), [str(number) for number in range(1, 13)])
        self.assertTrue(shown["9"]["th"].startswith("ภาษีที่ชำระเกินเดือนนี้"))
        self.assertTrue(shown["9"]["en"].startswith("Tax overpaid this month"))
        self.assertTrue(shown["8"]["th"].startswith("ภาษีที่ต้องชำระเดือนนี้"))
        self.assertTrue(shown["11"]["en"].startswith("Net tax payable"))

    def test_vat_draft_without_readback_asks_for_one(self):
        self.vat_result = lambda: {"status": "readback_needed", "period": "2026-09", "connection": "C",
                                   "account_set_key": "c:\\70exp\\demo02"}
        with mock.patch.object(tools.connections, "targets", lambda name: {"account_sets": [
                {"source_id": "C:\\70EXP\\demo02", "label": "T.9 Example Co., Ltd."}]}):
            out = json.loads(tools.vat_draft({"connection": "C", "account_set_key": "K", "period": "2026-09"}))
        self.assertEqual(out["status"], "readback_needed")
        self.assertIn("cowork_express_readback", out["note"])
        self.assertEqual(out["account_label"], "T.9 Example Co., Ltd.")  # 叫 CC 先回读哪份账套：按名字说
        self.assertLess(list(out).index("account_label"), list(out).index("account_set_key"))
        self.assertFalse([call for call in self.calls if call[0] == "attach"])

    def test_vat_draft_gives_the_points_and_the_workbook(self):
        real = tools._
        tools._ = lambda text, lang=None: f"{lang}:{text}" if lang else text
        self.addCleanup(setattr, tools, "_", real)
        out = json.loads(tools.vat_draft({"connection": "C", "account_set_key": "K", "period": "2026-09",
                                          "excess_brought_forward": "100", "zero_vat_as": ""}))
        self.assertEqual(self.calls[0], ("vat", "C", "K", "2026-09", {"excess_brought_forward": "100"}))
        # 每栏带表上的栏名（泰文 + 英文）；空着的第 13 栏不给
        self.assertEqual(out["boxes"], [{"box": "5", "th": "th:cowork.tax.pp30.box.5", "en": "en:cowork.tax.pp30.box.5",
                                         "amount": "700.00"}])
        self.assertEqual(out["issues_total"], 41)
        self.assertEqual(len(out["issues"]), tools.TAX_ISSUES_SHOWN)
        self.assertEqual(out["issues"][0]["code"], "input_over_six_months")
        self.assertNotIn("index", out["issues"][0])
        self.assertNotIn("sales_rows", out)
        self.assertEqual(out["file"], "/mnt/x/PP30-2026-09.xlsx")
        self.assertEqual((out["files_added_to_chat"], out["files_note"]), (True, tools.FILES_ADDED_NOTE))
        # 草稿工作簿是工具产出：对账工具能取，识别工具不收（L3）
        self.assertEqual([call[3] for call in self.calls if call[0] == "attach"], ["tool"])
        self.assertEqual(frappe.commits, 1)
        self.calls.clear()
        out = json.loads(tools.vat_draft({"connection": "C", "account_set_key": "K", "period": "2026-09",
                                          "workbook": False}))
        self.assertNotIn("file", out)
        self.assertNotIn("files_added_to_chat", out)  # 这次没放文件就不说
        self.assertFalse([call for call in self.calls if call[0] == "attach"])

    def test_refusals_come_back_as_not_drafted(self):
        def refuse(*args):
            raise frappe.ValidationError("The tax month is not valid.")

        sys.modules["pearnly_cowork.tax.service"].vat_draft = refuse
        out = json.loads(tools.vat_draft({"connection": "C", "account_set_key": "K", "period": "x"}))
        self.assertEqual(out, {"status": "not_drafted", "reason": "The tax month is not valid."})
        self.assertEqual(frappe.rollbacks, 1)

    def test_wht_draft_lists_forms_questions_and_trims_lines(self):
        edits = [{"row": "H1", "include": False}]
        out = json.loads(tools.wht_draft({"company_tax_id": "0105556000009", "period": "2026-09", "edits": edits}))
        self.assertEqual(self.calls[0], ("wht", "0105556000009", "2026-09", edits, "", ""))
        pnd53 = out["forms"]["pnd53"]
        self.assertEqual((pnd53["lines_total"], len(pnd53["lines"])), (50, tools.TAX_LINES_SHOWN))
        self.assertEqual(pnd53["lines"][0], {"row": "H0", "payee_tax_id": "0105546015062", "rate": "3", "base": "1.00",
                                             "tax": "0.03", "issues": ["payment_date_assumed"]})
        self.assertEqual(out["questions"][0]["suggested"], "service")
        self.assertTrue(out["file"].endswith(".xlsx"))
        self.assertEqual((out["files_added_to_chat"], out["files_note"]), (True, tools.FILES_ADDED_NOTE))
        self.assertNotIn("excluded", out)

    def test_wht_draft_says_why_documents_read_were_not_counted(self):
        excluded = [{"ref": f"S{i}", "reason": "sales_document", "date": "2026-09-09"} for i in range(45)]
        excluded.insert(0, {"ref": "R1", "reason": "nothing_withheld", "date": "2026-09-02", "seller_name": "Mali"})
        base = self.wht_result
        self.wht_result = lambda: {**base(), "excluded": excluded}
        out = json.loads(tools.wht_draft({"company_tax_id": "0105556000009", "period": "2026-09"}))
        self.assertEqual((out["excluded_total"], out["excluded_by_reason"]),
                         (46, {"nothing_withheld": 1, "sales_document": 45}))
        self.assertEqual(len(out["excluded"]), tools.TAX_LINES_SHOWN)
        self.assertEqual(out["excluded"][0], excluded[0])
        description = {tool["name"]: tool for tool in tools.TOOLS}["cowork_wht_draft"]["description"]
        self.assertIn("excluded", description)

    def test_answers_list_and_remove(self):
        answers = [{"payee_tax_id": "0105546015062", "income_type": "transport"}]
        out = json.loads(tools.wht_answer({"answers": answers, "draft": "CTD-2"}))
        self.assertEqual((out["status"], self.calls[-1]), ("saved", ("answer", answers, "CTD-2")))
        self.assertIn("cowork_wht_draft", out["note"])
        self.assertEqual(json.loads(tools.wht_answer({"action": "list"})),
                         {"remembered": [{"scope": "payee:1", "income_type": "rent"}]})
        json.loads(tools.wht_answer({"action": "remove", "category": "ค่าเช่า"}))
        self.assertEqual(self.calls[-1], ("forget", "", "ค่าเช่า"))

    def test_rows_that_may_be_the_same_payment_name_each_other(self):
        line = {"row": "C1", "issues": [{"code": "pairing_unclear", "level": "warn", "candidates": ["I1", "I2"]},
                                        {"code": "income_type_missing", "level": "warn"}]}
        self.assertEqual(tools._tax_line(line), {"row": "C1", "issues": ["pairing_unclear", "income_type_missing"],
                                                 "check_with": ["I1", "I2"]})
        description = {tool["name"]: tool for tool in tools.TOOLS}["cowork_wht_draft"]["description"]
        for code in ("pairing_unclear", "buyer_unconfirmed", "check_with", "include true"):
            self.assertIn(code, description)

    def test_drafts_are_deleted_through_the_service(self):
        declared = {tool["name"]: tool for tool in tools.TOOLS}["cowork_tax_draft_delete"]
        self.assertEqual(declared["input_schema"]["required"], ["drafts"])
        out = json.loads(tools.tax_draft_delete({"drafts": ["CTD-1", "CTD-2"]}))
        self.assertEqual((out["deleted"], self.calls[-1]), (["CTD-1", "CTD-2"], ("delete", ["CTD-1", "CTD-2"])))
        self.assertEqual(frappe.commits, 1)

        def refuse(drafts):
            raise frappe.PermissionError("Not Permitted")

        sys.modules["pearnly_cowork.tax.service"].delete = refuse
        self.assertEqual(json.loads(tools.tax_draft_delete({"drafts": ["CTD-1"]})),
                         {"status": "not_deleted", "reason": "Not Permitted"})
        self.assertEqual(frappe.rollbacks, 1)


class StocktakeAndWorkTests(unittest.TestCase):
    """库存盘点、任务看板：调页面同一个接口；结果只给要点，业务拒绝回原因不抛给模型。"""

    def setUp(self):
        self.calls = []
        for name in ("pearnly_cowork.stocktake", "pearnly_cowork.work"):
            sys.modules.setdefault(name, types.ModuleType(name))
        desk = types.ModuleType("pearnly_cowork.stocktake.desk_api")
        desk.api_stock_count_review = lambda count: {
            "task": {"title": "March", "status": "Active", "item_total": 3, "counted_total": 2, "difference_total": 1},
            "items": [{"code": "A", "product_name": "Apple", "book_qty": 5.0, "counted": 1, "counted_qty": 5.0, "difference": 0.0},
                      {"code": "B", "product_name": "Bean", "book_qty": 5.0, "counted": 1, "counted_qty": 3.0, "difference": -2.0},
                      {"code": "C", "product_name": "Corn", "book_qty": 1.0, "counted": 0, "counted_qty": None, "difference": None}]}
        desk.api_stock_count_lookup = lambda count, code: {"not_product_code": "这不是商品条码"} if code.startswith("https://") else {
            "product": {"name": "ITEM-" + code}, "rows": [{"warehouse": "WH1", "location": "A-02"}]}
        desk.api_stock_count_recount = lambda count, product: self.calls.append(("recount", product)) or {"cleared": 1}
        desk.api_stock_count_add_entry = lambda count, qty, **kw: self.calls.append(
            ("add", qty, kw["item"], kw["warehouse"], kw["location"])) or {"entry": "E1"}

        def delete(name):
            if name == "closed":
                frappe.throw("stocktake.closed")
            return {"deleted": 1}

        desk.api_stock_count_delete = delete
        work = types.ModuleType("pearnly_cowork.work.api")
        work.board = lambda board: {"board": {"name": "B1", "title": "Team"},
                                    "lists": [{"name": "L1", "title": "To do"}, {"name": "L2", "title": "Done", "is_done_list": 1}],
                                    "cards": [{"name": "C1", "title": "Pay VAT", "board_list": "L1", "assignees": ["a@example.com"]},
                                              {"name": "C2", "title": "Template", "board_list": "L1", "is_template": 1},
                                              {"name": "C3", "title": "File PND", "board_list": "L2", "completed": 1, "assignees": []}]}
        for name, module in {"pearnly_cowork.stocktake.desk_api": desk, "pearnly_cowork.work.api": work}.items():
            sys.modules[name] = module
            parent, _, child = name.rpartition(".")
            setattr(sys.modules[parent], child, module)
        frappe.session = types.SimpleNamespace(user="a@example.com")

    def test_a_stocktake_from_the_same_file_gets_the_same_key_whatever_it_is_called(self):
        # 盘点单号按对话 + 文件编号固定：接续新上下文后模型按文件名称呼同一份表，也只得到同一张
        made = []
        upload = types.ModuleType("pearnly_cowork.stocktake.upload")
        upload.create = lambda title, key, content: made.append((title, key)) or {"count": "S-" + key[:4]}
        sys.modules["pearnly_cowork.stocktake.upload"] = sys.modules["pearnly_cowork.stocktake"].upload = upload
        chat = types.ModuleType("pearnly_core.assistant.files")
        chat.resolve = lambda ref: {"books.xlsx": "file_bk", "/mnt/session/uploads/file_bk/books.xlsx": "file_bk"}.get(ref, ref)
        chat.attachment = lambda ref: ("books.xlsx", b"x")
        chat.attachments = lambda: []
        frappe.local.pearnly_assistant = {"session_id": "sesn_1"}
        try:
            with mock.patch.dict(sys.modules, {"pearnly_core.assistant.files": chat}), \
                    mock.patch.object(sys.modules["pearnly_core.assistant"], "files", chat, create=True), \
                    mock.patch.object(frappe, "db", types.SimpleNamespace(commit=lambda: None, rollback=lambda: None),
                                      create=True):
                for ref in ("file_bk", "books.xlsx", "/mnt/session/uploads/file_bk/books.xlsx"):
                    tools.stocktake_create({"file": ref})
        finally:
            frappe.local.pearnly_assistant = None
        self.assertEqual(len({key for _title, key in made}), 1)
        self.assertEqual(made[0], ("books", str(uuid.uuid5(uuid.NAMESPACE_URL, "pearnly-assistant:sesn_1:file_bk"))))

    def test_report_lists_only_differences_and_uncounted_items(self):
        out = json.loads(tools.stocktake_report({"count": "S1"}))
        self.assertEqual([r["code"] for r in out["items"]], ["B", "C"])
        self.assertEqual((out["items_total"], out["difference_total"]), (3, 1))
        out = json.loads(tools.stocktake_report({"count": "S1", "all_items": True}))
        self.assertEqual(len(out["items"]), 3)

    def test_recount_clears_then_records_the_new_quantity(self):
        tools.stocktake_count({"count": "S1", "code": "B", "qty": 4, "recount": True})
        self.assertEqual(self.calls, [("recount", "ITEM-B"), ("add", 4, "ITEM-B", "WH1", "A-02")])

    def test_count_uses_the_book_position_unless_told_otherwise(self):
        """仓库必填：没说就用账面位置（2026-10-10 测试 P002 / P004 记不进去）；说了在别处就按说的记。"""
        tools.stocktake_count({"count": "S1", "code": "P002", "qty": 9})
        tools.stocktake_count({"count": "S1", "code": "P004", "qty": 38, "warehouse": "WH2", "location": "C-03"})
        self.assertEqual(self.calls, [("add", 9, "ITEM-P002", "WH1", "A-02"), ("add", 38, "ITEM-P004", "WH2", "C-03")])

    def test_a_web_address_code_is_not_counted(self):
        """扫到 / 说的是认证网址码（11-03，同页面）：回未保存与原因，不记数。"""
        out = json.loads(tools.stocktake_count({"count": "S1", "code": "https://appdb.tisi.go.th/Q/i.php?d=x", "qty": 1}))
        self.assertEqual(out, {"status": "not_saved", "reason": "这不是商品条码"})
        self.assertEqual(self.calls, [])

    def test_delete_reports_each_count_and_refusals_do_not_raise(self):
        out = json.loads(tools.stocktake_delete({"counts": ["S1", "closed"]}))
        self.assertEqual(out["deleted"], ["S1"])
        self.assertIn("closed", out["not_deleted"])

    def test_closing_a_count_goes_through_the_page_call_and_a_refusal_is_returned(self):
        desk = sys.modules["pearnly_cowork.stocktake.desk_api"]
        desk.api_stock_count_close = lambda count: self.calls.append(("close", count)) or {"status": "Closed"}
        commits = frappe.commits
        self.assertEqual(json.loads(tools.stocktake_close({"count": "S1"})), {"status": "Closed"})
        self.assertEqual((self.calls, frappe.commits), ([("close", "S1")], commits + 1))

        def refuse(count):
            frappe.throw("stocktake.closed")

        desk.api_stock_count_close = refuse
        rollbacks = frappe.rollbacks
        out = json.loads(tools.stocktake_close({"count": "S1"}))
        self.assertEqual((out["status"], frappe.rollbacks), ("not_saved", rollbacks + 1))
        self.assertIn("stocktake.closed", out["reason"])

    def test_card_tools_call_the_board_page_with_what_the_model_gave(self):
        """卡片的查、建、改、移动 / 完成、评论、搜索：调看板页面同一个接口；改卡片带查卡片时的 modified（别人刚改过就不覆盖）。"""
        work = sys.modules["pearnly_cowork.work.api"]
        for name in ("card", "create", "update", "move", "toggle_done", "comment", "search"):
            setattr(work, name, lambda *args, _name=name: self.calls.append((_name, *args)) or {"ok": _name})
        tools.work_card({"card": "C1"})
        tools.work_create_card({"title": "Pay SSO", "list": "L1"})
        tools.work_update_card({"card": "C1", "modified": "2026-11-07 10:00:00", "values": {"due_date": "2026-11-15"}})
        tools.work_move_card({"card": "C1", "list": "L2"})
        tools.work_move_card({"card": "C1", "toggle_done": True})
        tools.work_comment({"card": "C1", "content": "done"})
        tools.work_search({"keyword": "VAT"})
        self.assertEqual(self.calls, [
            ("card", "C1"), ("create", "Pay SSO", "L1"),
            ("update", "C1", "2026-11-07 10:00:00", json.dumps({"due_date": "2026-11-15"})),
            ("move", "C1", "L2"), ("toggle_done", "C1"), ("comment", "C1", "done"), ("search", "VAT", None)])

    def test_a_card_changed_by_someone_else_is_not_overwritten(self):
        work = sys.modules["pearnly_cowork.work.api"]

        def stale(card, modified, values):
            frappe.throw("work.card.changed")

        work.update = stale
        out = json.loads(tools.work_update_card({"card": "C1", "modified": "old", "values": {"title": "x"}}))
        self.assertEqual(out["status"], "not_saved")
        self.assertIn("work.card.changed", out["reason"])

    def test_board_hides_templates_and_mine_keeps_my_cards(self):
        out = json.loads(tools.work_board({}))
        self.assertEqual([c["card"] for c in out["cards"]], ["C1", "C3"])
        self.assertEqual(out["cards"][1]["list"], "Done")
        out = json.loads(tools.work_board({"mine": True}))
        self.assertEqual([c["card"] for c in out["cards"]], ["C1"])


class ApprovalPreviewTests(unittest.TestCase):
    """要「允许」的那一步：卡片上先列改什么（2026-10-10 测试：只有卡片，点之前不知道要改什么）。"""

    def test_folder_task_change_lists_only_what_changes(self):
        current = {"name": "R1", "title": "QA 月度进项（T9SINCER）", "connection": "EXP1", "account_label": "70EXP · T.7 SINCER",
                   "direction": "purchase", "run_day": 1, "run_time": "22:00:00", "root_label": "Docs", "folder": "CC-QA-empty"}
        with mock.patch.object(tools.rules, "listing", return_value={"rules": [current]}, create=True), \
                mock.patch.object(tools.rules, "account_label", return_value="70EXP · T.9 SINCER", create=True):
            rows = tools.preview_save_folder_task({"name": "R1", "account_set_key": "c:\\70exp\\t9sincer",
                                                   "run_time": "22:00", "direction": "purchase"})
        self.assertEqual([(r["before"], r["after"]) for r in rows],
                         [("", "QA 月度进项（T9SINCER）"), ("70EXP · T.7 SINCER", "70EXP · T.9 SINCER")])


    def test_changing_a_task_keeps_what_was_not_mentioned(self):
        """改已有任务只说了账套：其余照库里现值（2026-10-10 测试缺入账方式被拒）。"""
        current = {"name": "R1", "title": "QA", "connection": "EXP1", "account_set_key": "k7", "direction": "purchase",
                   "posting_kind": "service", "reader": "EXP1", "root_id": "r", "folder": "f", "run_day": 1,
                   "run_time": "22:00:00", "defaults": {}}
        saved = []
        with mock.patch.object(tools.rules, "listing", return_value={"rules": [current]}, create=True), \
                mock.patch.object(tools.rules, "save", lambda values, cc_session=None: saved.append(values) or {"name": "R1"},
                                  create=True):
            tools.save_folder_task({"name": "R1", "account_set_key": "k9"})
        self.assertEqual(saved[0]["account_set_key"], "k9")
        self.assertEqual((saved[0]["posting_kind"], saved[0]["folder"], saved[0]["run_time"]), ("service", "f", "22:00"))


class ApprovalCardTests(unittest.TestCase):
    """删除、结束、立即运行先出「允许」卡片（用户 11-12）：卡上一条一行，写用户认得的名字（单号 · 对方 · 金额、标题、账套与月份），
    读不到名字的照编号列；立即运行列任务名、账套、方向、文件夹和「会识别扣费并推送」。卡片只读，不调删除 / 运行。
    「没允许不执行、允许只执行预览那份、拒绝不执行」走共用层，见 ``test_cc_approval_cards``。"""

    def _module(self, name, **attrs):
        module = types.ModuleType(name)
        module.__dict__.update(attrs)
        parent, _dot, child = name.rpartition(".")
        package = sys.modules.setdefault(parent, types.ModuleType(parent))
        # 只换这一个模块（不用 patch.dict 整表还原：那会连带清掉测试期间别处按需导入的模块）
        before = sys.modules.get(name)
        sys.modules[name] = module
        self.addCleanup(lambda: sys.modules.__setitem__(name, before) if before else sys.modules.pop(name, None))
        patcher = mock.patch.object(package, child, module, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        return module

    def test_documents_are_listed_by_number_party_and_amount(self):
        ListAndRunsTests.setUp(self)  # 同列表测试的识别页 / 方向替身（不导入真的，免得留给后面的测试）
        rows = [{"name": "H1", "invoice_no": "IV-001", "seller_name": "Thai Steel", "buyer_name": "Us",
                 "total_amount": "1,070.00", "pages": "[]", "workspace": ""},
                {"name": "H2", "invoice_no": "", "filename": "scan.jpg", "seller_name": "Us", "buyer_name": "Siam Paper",
                 "total_amount": "50.00", "pages": json.dumps([{"fields": {"direction": "sales", "invoice_number": "x"}}]),
                 "workspace": ""}]
        asked = []
        with mock.patch.object(frappe, "get_list", lambda doctype, **kw: asked.append(kw) or [dict(r) for r in rows]):
            out = tools.preview_delete_documents({"documents": ["H1", "H2", "H9", "H1"]})
        self.assertEqual(asked[0]["filters"], {"name": ["in", ["H1", "H2", "H9"]]})  # 一次查询，走列表同一道权限
        self.assertEqual([(r["field"], r["after"]) for r in out],
                         [("Delete", "IV-001 · Thai Steel · 1,070.00"), ("Delete", "scan.jpg · Siam Paper · 50.00"),
                          ("Delete", "H9")])

    def test_readback_recon_tax_and_stock_counts_show_their_names(self):
        self._module("pearnly_cowork.readback.service",
                     label=lambda name: {"account_set": "70EXP · T.9 SINCER", "period": "2026-10"})
        self._module("pearnly_cowork.recon_center.api",
                     titles=lambda kind, names: {"CBR-1": "KBank Oct"} if kind == "bank" else {})
        self._module("pearnly_cowork.tax.access", VAT="vat_return", WHT="withholding")
        self._module("pearnly_cowork.tax.service", labels=lambda names: {
            "CTD-1": {"kind": "vat_return", "period": "2026-10", "company": "T9 Sincer", "branch": "00000"},
            "CTD-2": {"kind": "withholding", "period": "2026-09", "company": "T9 Sincer", "branch": ""}})
        self._module("pearnly_cowork.stocktake.upload", summaries=lambda names: {
            "ST-1": {"title": "March", "status": "Active", "total": 10, "counted": 7}})
        after = lambda rows: [r["after"] for r in rows]
        self.assertEqual(after(tools.preview_express_readback_delete({"readback": "r" * 32})),
                         ["70EXP · T.9 SINCER · 2026-10"])
        self.assertEqual(after(tools.preview_recon_delete({"kind": "bank", "tasks": ["CBR-1", "CBR-2"]})),
                         ["KBank Oct", "CBR-2"])
        self.assertEqual(after(tools.preview_tax_draft_delete({"drafts": ["CTD-1", "CTD-2"]})),
                         ["T9 Sincer 00000 · cowork.tax.sheet.pp30 · 2026-10",
                          "T9 Sincer · cowork.tax.form.pnd3 / cowork.tax.form.pnd53 · 2026-09"])
        self.assertEqual(after(tools.preview_tax_draft_delete({"drafts": "CTD-1"})),
                         ["T9 Sincer 00000 · cowork.tax.sheet.pp30 · 2026-10"])  # 模型给一个字符串也照删除口径
        self.assertEqual(after(tools.preview_stocktake_delete({"counts": ["ST-1", "ST-9"]})), ["March", "ST-9"])
        self.assertEqual([(r["field"], r["after"]) for r in tools.preview_stocktake_close({"count": "ST-1"})],
                         [("Stock count", "March"), ("cowork.stock.count.countedRows", "7"),
                          ("cowork.stock.count.rowUncounted", "3")])

    def test_run_now_names_the_task_and_says_it_recognizes_and_charges(self):
        row = {"name": "R1", "title": "Monthly purchases", "account_label": "70EXP · T.9 SINCER", "direction": "purchase",
               "root_label": "Docs", "folder": "Invoices\\2026-10"}
        with mock.patch.object(tools.rules, "listing", return_value={"rules": [row]}, create=True):
            out = tools.preview_run_folder_task({"task": "R1"})
            missing = tools.preview_run_folder_task({"task": "R9"})
        self.assertEqual([(r["field"], r["after"]) for r in out],
                         [("cowork.folder.field.title", "Monthly purchases"),
                          ("intake.target.accountSet", "70EXP · T.9 SINCER"),
                          ("intake.field.direction", "intake.dir.purchase"),
                          ("cowork.folder.field.folder", "Docs\\Invoices\\2026-10"),
                          ("", "cowork.folder.runNow.charge")])
        self.assertEqual([r["after"] for r in missing], ["R9", "cowork.folder.runNow.charge"])

    def test_the_fact_line_names_the_company_and_account_set_never_an_id(self):
        """问句下面那一行事实（`note`）：会动到哪家公司、哪本账套，只写名字；对不上名字的、没有去向的不写，没有就是空串。"""
        rows = [{"push_connection": "EXP1", "push_account_set": "c:\\70exp\\t9"},
                {"push_connection": "EXP1", "push_account_set": "c:\\70exp\\t9"},
                {"push_connection": "", "push_account_set": ""}]
        with mock.patch.object(frappe, "get_list", lambda doctype, **kw: [dict(r) for r in rows]), \
                mock.patch.object(tools, "_account_names", lambda cache, connection: {"c:\\70exp\\t9": "70EXP · T.9 SINCER"}):
            self.assertEqual(tools.note_delete_documents({"documents": ["H1", "H2", "H3"]}), "70EXP · T.9 SINCER")
        self.assertEqual(tools.note_delete_documents({"documents": []}), "")
        self._module("pearnly_cowork.readback.service", label=lambda name: {"account_set": "70EXP · T.9 SINCER", "period": "2026-10"})
        self.assertEqual(tools.note_express_readback_delete({"readback": "r" * 32}), "70EXP · T.9 SINCER")
        self._module("pearnly_cowork.tax.service", labels=lambda names: {
            "CTD-1": {"kind": "vat_return", "period": "2026-10", "company": "T9 Sincer", "branch": ""},
            "CTD-2": {"kind": "withholding", "period": "2026-10", "company": "T9 Sincer", "branch": ""}})
        self.assertEqual(tools.note_tax_draft_delete({"drafts": ["CTD-1", "CTD-2"]}), "T9 Sincer")
        task = {"name": "R1", "title": "Monthly", "company": "COMP-0001", "account_label": "70EXP · T.9 SINCER"}
        with mock.patch.object(tools.rules, "listing", return_value={"rules": [task]}, create=True), \
                mock.patch.object(frappe.db, "get_value", lambda doctype, name, field: "T9 Sincer Co." if name == "COMP-0001" else None):
            fact = tools.note_run_folder_task({"task": "R1"})
            self.assertEqual(fact, "T9 Sincer Co. · 70EXP · T.9 SINCER")
            self.assertNotIn("COMP-0001", fact)  # 公司写名字，不写主档编号
            self.assertEqual(tools.note_run_folder_task({"task": "R9"}), "")
        for name in ("cowork_recon_delete", "cowork_stocktake_close", "cowork_stocktake_delete"):
            self.assertNotIn("note", {t["name"]: t for t in tools.TOOLS}[name], name)  # 不分公司：不给那一行

    def test_cards_are_declared_on_every_delete_finish_and_run_now_tool(self):
        by_name = {tool["name"]: tool for tool in tools.TOOLS}
        for name in ("cowork_delete_documents", "cowork_express_readback_delete", "cowork_recon_delete",
                     "cowork_tax_draft_delete", "cowork_stocktake_close", "cowork_stocktake_delete",
                     "cowork_run_folder_task", "cowork_delete_folder_tasks"):
            tool = by_name[name]
            self.assertIs(tool["approval"], True, name)
            self.assertTrue(callable(getattr(tools, tool["preview"].rpartition(".")[2])), name)
            # 确认由卡片承担：说明里不再叫模型「直接删、不另确认」
            self.assertNotIn("no extra confirmation", tool["description"])
        self.assertIn("recognized (charged) and pushed", by_name["cowork_run_folder_task"]["description"])


class OriginalTests(unittest.TestCase):
    """复核页右侧的原件：页图放进对话（同网页入口判权限、记访问日志）。"""

    def test_original_pages_go_into_the_conversation(self):
        added, logged = [], []
        files_mod = types.ModuleType("pearnly_cowork.files")
        access = types.ModuleType("pearnly_cowork.files.access")
        access.page_indices = lambda value: {1, 2}
        service = types.ModuleType("pearnly_cowork.files.service")
        service.page_source = lambda name, number: ("SRC", number)
        service.preview_link = lambda source, number: None
        service.render_page = lambda source, number: b"\xff\xd8\xff-page%d" % number
        originals = types.ModuleType("pearnly_core.originals.checks")
        originals.preview_type = lambda data: "image/jpeg"
        layer = types.ModuleType("pearnly_core.originals")  # 原件层（ADR-024）的父包
        layer.checks = originals
        chat = sys.modules.get("pearnly_core.assistant.files") or types.ModuleType("pearnly_core.assistant.files")
        chat.add_to_conversation = lambda name, content, mime: added.append((name, mime)) or "/mnt/x/" + name
        access_log = types.ModuleType("frappe.core.doctype.access_log.access_log")
        access_log.make_access_log = lambda **kw: logged.append(kw)
        requests = types.ModuleType("requests")
        requests.RequestException = type("RequestException", (Exception,), {})
        mods = {"requests": requests, "pearnly_cowork.files": files_mod, "pearnly_cowork.files.access": access,
                "pearnly_cowork.files.service": service, "pearnly_cowork.ocr": types.ModuleType("pearnly_cowork.ocr"),
                "pearnly_core.originals": layer, "pearnly_core.originals.checks": originals,
                "pearnly_core.assistant.files": chat,
                "frappe.core": types.ModuleType("frappe.core"), "frappe.core.doctype": types.ModuleType("x"),
                "frappe.core.doctype.access_log": types.ModuleType("y"),
                "frappe.core.doctype.access_log.access_log": access_log}
        doc = types.SimpleNamespace(source_page_indices="[1, 2]", invoice_no="IV69/00095")
        with mock.patch.dict(sys.modules, mods), mock.patch.object(tools.storage, "read", return_value=doc, create=True):
            files_mod.access, files_mod.service = access, service
            mods["pearnly_cowork.ocr"].originals = originals
            out = json.loads(tools.document_original({"document": "H1"}))
        self.assertEqual(added, [("IV69-00095-p1.jpg", "image/jpeg"), ("IV69-00095-p2.jpg", "image/jpeg")])
        self.assertEqual((out["pages_total"], len(logged)), (2, 2))
        self.assertTrue(out["files_added_to_chat"])


# 卡片上的叫法：替身 `_` 原样返回词条键，这里给几条带占位符的，看拼出来的句子
TERMS = {"cowork.folder.pair": "{0}: {1}", "cowork.folder.waiting": "{0} files in the folder now",
         "cowork.folder.day": "Day {0}", "cowork.folder.lastDay": "Last day", "cowork.folder.remind.on": "On",
         "cowork.folder.remind.off": "Off", "cowork.folder.field.remind": "Reminder", "intake.dir.purchase": "Purchase",
         "cowork.folder.default.payment": "Payment", "cowork.folder.default.vat": "VAT",
         "cowork.folder.default.account": "Account", "cowork.folder.default.income": "Income account",
         "cowork.folder.vat.claim": "Claim",
         "cowork.folder.vat.expense": "Expense", "cowork.folder.new": "New scheduled task",
         "cowork.folder.remind.sameDay": "Same day", "cowork.folder.remind.dayBefore": "Day before",
         "cowork.folder.remind.daysBefore": "{0} days before"}
DEFAULT_REMIND = "Day before 08:00 / Day before 14:00"


def _term(text):
    return TERMS.get(text, text)


class FolderTaskBatchTests(unittest.TestCase):
    """一次存几个定时任务（一张允许卡片）：任务列表只读一次、改任务以现值为底、默认值按类合并、提醒只在说了时带、
    来源对话取自当前对话（不从表单取）；全有或全无，不通过的照实回；卡片一个任务一行、最多 20 行。"""

    def setUp(self):
        self.current = {"name": "R1", "title": "Ice purchases", "connection": "EXP1", "adapter": "express",
                        "account_set_key": "c:\\70exp\\t9", "account_label": "70EXP · T.9", "direction": "purchase",
                        "posting_kind": "service", "payment": "", "reader": "EXP1", "root_id": "r1",
                        "root_label": "C:\\Bills", "folder": "Ice\\purchase", "run_day": 0, "run_time": "22:00:00",
                        "defaults": {"payment": "cash", "vat": "claim"}, "remind": 0}
        self.listed, self.calls = 0, []
        self.result = {"saved": [], "failed": []}

        def listing():
            self.listed += 1
            return {"rules": [dict(self.current)]}

        def save_many(items, cc_session=None):
            self.calls.append((items, cc_session))
            return self.result

        for name, value in {"listing": listing, "save_many": save_many,
                            "account_label": lambda connection, key: "70EXP · T.8",
                            "waiting": lambda reader, root, folder, direction=None, connection=None:
                                {"files": 7, "partial": True},
                            "master_names": lambda connection, key: {"accounts": {"5100": "Office supplies"}}}.items():
            patcher = mock.patch.object(tools.rules, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        for target, name, value in ((tools.folder_readers, "state",
                                     lambda device, connection: {"roots": [{"id": "r1", "label": "C:\\Bills"}]}),
                                    (frappe.local, "pearnly_assistant", {"session_id": "sesn_7"}),
                                    (frappe.db, "get_value", lambda *a, **k: "express")):
            patcher = mock.patch.object(target, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.new = {"title": "Ice expenses", "connection": "EXP1", "account_set_key": "c:\\70exp\\t8",
                    "direction": "purchase", "posting_kind": "service", "root_id": "r1", "folder": "Ice/expenses",
                    "run_day": 0, "run_time": "22:00", "defaults": {"payment": "credit", "account": "5100",
                                                                   "item": "__new__"}, "remind": True}

    def test_the_list_is_read_once_and_each_task_is_merged(self):
        self.result = {"saved": [{"name": "R1", "title": "Ice purchases", "enabled": 1, "remind": 1,
                                  "defaults": {"payment": "cash", "account": "5100"}},
                                 {"name": "R2", "title": "Ice sales", "enabled": 1, "remind": 0, "defaults": {}}],
                       "failed": []}
        commits, rollbacks = frappe.commits, frappe.rollbacks
        out = json.loads(tools.save_folder_tasks({"tasks": [
            {"name": "R1", "defaults": {"vat": "", "account": "5100"}, "remind": True, "cc_session": "sesn_other"},
            {"title": "Ice sales", "connection": "EXP1", "direction": "sales", "posting_kind": "service",
             "root_id": "r1", "folder": "Ice\\sales", "run_day": 5, "run_time": "09:30"}]}))
        self.assertEqual(self.listed, 1)
        (items, conversation), = self.calls
        self.assertEqual(conversation, "sesn_7")  # 来源对话取自当前对话，模型给的不算
        changed, created = items
        self.assertEqual((changed["posting_kind"], changed["folder"], changed["run_time"], changed["run_day"]),
                         ("service", "Ice\\purchase", "22:00", 0))
        self.assertEqual(changed["defaults"], {"payment": "cash", "account": "5100"})  # 按类合并，空串清掉 vat
        self.assertEqual(changed["remind"], 1)
        self.assertNotIn("cc_session", changed)
        self.assertNotIn("remind", created)  # 没说提醒就不带，由任务服务保留原值
        self.assertNotIn("defaults", created)
        self.assertEqual(out["status"], "saved")
        self.assertEqual(out["tasks"][0], {"task": "R1", "title": "Ice purchases", "enabled": 1,
                                           "defaults": {"payment": "cash", "account": "5100"}, "remind": 1})
        self.assertEqual((frappe.commits - commits, frappe.rollbacks - rollbacks), (1, 0))

    def test_an_existing_task_keeps_its_reader_id_and_does_not_look_moved(self):
        """多台电脑（ADR-021 第 4 批）：任务列表的 ``reader`` 是成员连接、``reader_id`` 是「电脑|连接」。改任务以现值为底时
        传回读者编号（同一个池里几台电脑时不会认成另一台）；卡片不因写法不同把它当成换了文件夹（不说份数）。"""
        self.current.update(reader="EXP1", reader_device="PC2", reader_id="PC2|EXP1")
        tools.save_folder_tasks({"tasks": [{"name": "R1", "run_time": "23:00"}]})
        (items, _conversation), = self.calls
        self.assertEqual(items[0]["reader"], "PC2|EXP1")
        with mock.patch.object(tools, "_", _term):
            rows = tools.preview_save_folder_tasks({"tasks": [{"name": "R1", "run_time": "23:00"}]})
        self.assertEqual(rows[0]["after"], "23:00")

    def test_a_refused_task_keeps_nothing_and_says_which(self):
        self.result = {"saved": [], "failed": [{"task": 2, "title": "Ice sales", "reason": "overlaps «Ice purchases»"}]}
        commits, rollbacks = frappe.commits, frappe.rollbacks
        out = json.loads(tools.save_folder_tasks({"tasks": [self.new, {"title": "Ice sales"}]}))
        self.assertEqual(out["status"], "not_saved")
        self.assertEqual(out["failed"], self.result["failed"])
        self.assertIn("whole list", out["reason"])
        self.assertEqual((frappe.commits - commits, frappe.rollbacks - rollbacks), (0, 1))

    def test_service_errors_come_back_as_not_saved(self):
        def refuse(items, cc_session=None):
            raise frappe.PermissionError("No access to this connection")

        with mock.patch.object(tools.rules, "save_many", refuse):
            out = json.loads(tools.save_folder_tasks({"tasks": [self.new]}))
        self.assertEqual((out["status"], out["reason"]), ("not_saved", "No access to this connection"))

    def test_too_many_tasks_or_misspelled_default_kinds_are_refused_before_saving(self):
        out = json.loads(tools.save_folder_tasks({"tasks": [dict(self.new) for _i in range(21)]}))
        self.assertEqual(out["status"], "not_saved")
        self.assertIn("20", out["reason"])
        out = json.loads(tools.save_folder_tasks({"tasks": [self.new, {"name": "R1", "defaults": {"acount": "5100"}}]}))
        self.assertEqual(out["status"], "not_saved")
        self.assertEqual((out["failed"][0]["task"], out["failed"][0]["title"]), (2, "R1"))
        self.assertIn("acount", out["failed"][0]["reason"])
        with mock.patch.object(tools.rules, "save", lambda *a, **k: self.fail("must not save"), create=True):
            single = json.loads(tools.save_folder_task({"name": "R1", "defaults": {"acount": "5100"}}))
        self.assertEqual(single["status"], "not_saved")
        self.assertEqual(self.calls, [])
        with self.assertRaises(frappe.ValidationError):
            tools.save_folder_tasks({"tasks": []})

    def test_the_card_has_one_row_per_task(self):
        with mock.patch.object(tools, "_", _term):
            rows = tools.preview_save_folder_tasks({"tasks": [self.new, {"name": "R1", "run_time": "23:00",
                                                                         "defaults": {"vat": "expense"}}]})
        self.assertEqual(self.listed, 1)
        new, changed = rows
        self.assertEqual((new["field"], new["before"]), ("Ice expenses", ""))
        self.assertEqual(new["after"].split(" · "), [
            "70EXP", "T.8", "Purchase", "Service", "C:\\Bills\\Ice\\expenses", "Last day", "22:00", "Payment: Credit",
            "Account: 5100", "Office supplies", "Reminder: Day before 08:00 / Day before 14:00",
            "7+ files in the folder now"])
        # 改已有任务只写变了的；没换文件夹不说份数；不适用的默认值（服务类不用 item）不上卡片
        self.assertEqual(changed, {"field": "Ice purchases", "before": "22:00 · VAT: Claim", "after": "23:00 · VAT: Expense"})
        many = tools.preview_save_folder_tasks({"tasks": [dict(self.new) for _i in range(25)]})
        self.assertEqual(len(many), tools.FOLDER_BATCH_MAX)

    def test_single_card_lists_defaults_month_end_reminder_and_files(self):
        with mock.patch.object(tools, "_", _term):
            rows = tools.preview_save_folder_task(self.new)
            shown = {row["field"]: (row["before"], row["after"]) for row in rows}
            self.assertEqual(shown["cowork.folder.field.day"], ("", "Last day"))
            self.assertEqual(shown["Payment"], ("", "Credit"))
            self.assertEqual(shown["Account"], ("", "5100 · Office supplies"))
            self.assertEqual(shown["Reminder"], ("Off", DEFAULT_REMIND))
            self.assertEqual(rows[-1], {"field": "", "before": "", "after": "7+ files in the folder now"})
            # 小助手没报过份数：不说，不拿 0 冒充；MR.ERP 任务没有默认处理
            with mock.patch.object(tools.rules, "waiting", lambda *a: None), \
                    mock.patch.object(frappe.db, "get_value", lambda *a, **k: "mrerp"):
                rows = tools.preview_save_folder_task(self.new)
            self.assertNotIn("", [row["field"] for row in rows])
            self.assertFalse({"Payment", "Account"} & {row["field"] for row in rows})
            with mock.patch.object(tools.rules, "waiting", lambda *a: {"files": 0, "partial": False}):
                rows = tools.preview_save_folder_task(self.new)
            self.assertEqual(rows[-1]["after"], "0 files in the folder now")

    def test_a_sales_task_sets_its_income_account(self):
        """用户 2026-10-20：销项任务可以设默认收入科目（同一个 ``account``），卡片上叫「收入科目」，存下的照实回。"""
        sales = {**self.new, "title": "Ice sales", "direction": "sales", "folder": "Ice/sales",
                 "defaults": {"account": "4100-01"}}
        with mock.patch.object(tools.rules, "master_names", lambda connection, key: {"accounts": {"4100-01": "Sales"}}), \
                mock.patch.object(tools, "_", _term):
            shown = {row["field"]: row["after"] for row in tools.preview_save_folder_task(sales)}
            batch = tools.preview_save_folder_tasks({"tasks": [sales]})
        self.assertEqual(shown["Income account"], "4100-01 · Sales")
        self.assertNotIn("Account", shown)
        self.assertIn("Income account: 4100-01 · Sales", batch[0]["after"])
        self.assertEqual(tools._kept_defaults(sales, "express"), {"account": "4100-01"})
        self.assertEqual(tools._kept_defaults({**sales, "posting_kind": "stock"}, "express"), {"account": "4100-01"})
        self.assertEqual(tools._kept_defaults(sales, "mrerp"), {})
        # 改已有销项任务只说收入科目：以现值为底合并，交给任务服务的是同一个 account
        self.current.update(direction="sales", defaults={})
        self.result = {"saved": [{"name": "R1", "title": "Ice purchases", "enabled": 1, "remind": 0,
                                  "defaults": {"account": "4100-01"}}], "failed": []}
        out = json.loads(tools.save_folder_tasks({"tasks": [{"name": "R1", "defaults": {"account": "4100-01"}}]}))
        (items, _conversation), = self.calls
        self.assertEqual(items[0]["defaults"], {"account": "4100-01"})
        self.assertEqual(out["tasks"][0]["defaults"], {"account": "4100-01"})
        self.assertNotIn("defaults_not_applicable", out["tasks"][0])

    def test_a_task_that_continues_a_paused_one_says_so_instead_of_the_file_count(self):
        """business-logic-1：新任务的文件夹与停用的任务重叠（任务服务会置成只收此后放进来的），卡片说接续哪个任务，
        不说「现有 N 份，到点一起处理」；单个、批量两种卡片同一句。"""
        asked = []

        def continues_from(reader, root, folder, current=None):
            asked.append((reader, root, folder, current))
            return "Old purchases"

        with mock.patch.object(tools, "_", lambda text: {"cowork.folder.continues": "Continues «{0}»"}.get(text, _term(text))), \
                mock.patch.object(tools.rules, "continues_from", continues_from):
            single = tools.preview_save_folder_task(self.new)
            batch = tools.preview_save_folder_tasks({"tasks": [self.new, {"name": "R1", "folder": "Ice\\old"}]})
        self.assertEqual(single[-1], {"field": "", "before": "", "after": "Continues «Old purchases»"})
        self.assertNotIn("7+ files in the folder now", json.dumps(single))
        self.assertEqual(batch[0]["after"].split(" · ")[-1], "Continues «Old purchases»")
        self.assertEqual(batch[1]["after"].split(" · ")[-1], "Continues «Old purchases»")
        # 改已有任务换文件夹：不拿它自己比
        self.assertEqual(asked, [("EXP1", "r1", "Ice/expenses", None), ("EXP1", "r1", "Ice/expenses", None),
                                 ("EXP1", "r1", "Ice\\old", "R1")])

    def test_single_save_passes_the_conversation_and_reports_defaults_not_kept(self):
        saved = []
        with mock.patch.object(tools.rules, "save", lambda values, cc_session=None: saved.append((values, cc_session))
                               or {"name": "R3", "title": "Ice expenses", "enabled": 1, "remind": 1,
                                   "defaults": {"payment": "credit", "account": "5100"}}, create=True):
            out = json.loads(tools.save_folder_task({**self.new, "cc_session": "sesn_other"}))
            values, conversation = saved[0]
            self.assertEqual((conversation, values["remind"]), ("sesn_7", 1))
            self.assertNotIn("cc_session", values)
            self.assertEqual(out["defaults_not_applicable"], ["item"])
            tools.save_folder_task({key: value for key, value in self.new.items() if key != "remind"})
            self.assertNotIn("remind", saved[1][0])

    def test_reminder_alone_can_be_turned_on(self):
        calls = []
        with mock.patch.object(tools.rules, "set_enabled", lambda name, enabled=None, remind=None, cc_session=None:
                               calls.append((name, enabled, remind, cc_session)) or {"name": name, "enabled": 1,
                                                                                      "remind": remind}, create=True):
            out = json.loads(tools.set_folder_task_enabled({"task": "R1", "remind": True}))
            self.assertEqual(calls, [("R1", None, 1, "sesn_7")])
            self.assertEqual((out["status"], out["remind"]), ("saved", 1))
            refused = json.loads(tools.set_folder_task_enabled({"task": "R1"}))
            self.assertEqual((refused["status"], len(calls)), ("not_saved", 1))
        with mock.patch.object(tools, "_", _term):
            rows = tools.preview_set_folder_task_enabled({"task": "R1", "remind": True})
        self.assertEqual([(r["field"], r["before"], r["after"]) for r in rows],
                         [("cowork.folder.field.title", "", "Ice purchases"), ("Reminder", "Off", DEFAULT_REMIND)])

    def test_chosen_reminder_times_go_to_the_service_and_show_on_the_card(self):
        """2026-10-13：提醒时刻只在说了时带给任务服务；卡片写「当天 / 前 N 天 + 时间」，只给提醒时刻也是打开提醒。"""
        times = [{"days_before": 0, "time": "07:05"}, {"days_before": 3, "time": "16:45"}]
        saved = []
        with mock.patch.object(tools.rules, "save", lambda values, cc_session=None: saved.append(values)
                               or {"name": "R1", "title": "Ice purchases", "enabled": 1, "remind": 1,
                                   "remind_times": times, "defaults": {}}, create=True):
            out = json.loads(tools.save_folder_task({"name": "R1", "remind_times": times}))
        self.assertEqual((saved[0]["remind_times"], "remind" in saved[0]), (times, False))
        self.assertEqual((out["remind"], out["remind_times"]), (1, times))
        with mock.patch.object(tools, "_", _term):
            single = {r["field"]: (r["before"], r["after"]) for r in
                      tools.preview_save_folder_task({"name": "R1", "remind_times": times})}
            self.assertEqual(single["Reminder"], ("Off", "3 days before 16:45 / Same day 07:05"))
            # 提醒开着、只换时刻：现在 → 改后；说了关就写关
            self.current.update(remind=1, remind_times=[{"days_before": 1, "time": "08:00"}])
            batch = tools.preview_save_folder_tasks({"tasks": [
                {"name": "R1", "remind_times": [{"days_before": 1, "time": "08:00"}, {"days_before": 2, "time": "09:00"}]}]})
            self.assertEqual((batch[0]["before"], batch[0]["after"]),
                             ("Reminder: Day before 08:00", "Reminder: 2 days before 09:00 / Day before 08:00"))
            off = {r["field"]: r["after"] for r in tools.preview_save_folder_task({"name": "R1", "remind": False,
                                                                                    "remind_times": times})}
            self.assertEqual(off["Reminder"], "Off")
            # 形状不对：卡片照原样给人看（保存时任务服务会拒）
            odd = {r["field"]: r["after"] for r in tools.preview_save_folder_task(
                {"name": "R1", "remind_times": [{"days_before": 9, "time": "08:00"}]})}
            self.assertIn('"days_before": 9', odd["Reminder"])
            rows = tools.preview_set_folder_task_enabled({"task": "R1", "remind_times": [{"days_before": 0, "time": "06:00"}]})
        self.assertEqual(rows[-1], {"field": "Reminder", "before": "Day before 08:00", "after": "Same day 06:00"})
        calls = []
        with mock.patch.object(tools.rules, "set_enabled", lambda name, enabled=None, remind=None, remind_times=None,
                               cc_session=None: calls.append((name, enabled, remind, remind_times)) or
                               {"name": name, "enabled": 1, "remind": 1, "remind_times": remind_times}, create=True):
            out = json.loads(tools.set_folder_task_enabled({"task": "R1", "remind_times": times}))
        self.assertEqual(calls, [("R1", None, None, times)])
        self.assertEqual((out["status"], out["remind_times"]), ("saved", times))


class FolderTaskSwitchBatchTests(unittest.TestCase):
    """一句话改几个任务的提醒或启停，只弹一张「允许」卡片（用户 2026-10-13 第 5 条：改 3 个任务的提醒点了 3 次）。
    卡片一个任务一行（任务名 + 改什么）；允许后逐个照单个工具同一套规则执行、逐个回结果，一个不通过只退回它自己。"""

    TIMES = [{"days_before": 2, "time": "09:00"}]

    def setUp(self):
        self.tasks = {"R1": {"name": "R1", "title": "Daonuea purchases", "enabled": 1, "remind": 1,
                             "remind_times": [{"days_before": 1, "time": "08:00"}]},
                      "R2": {"name": "R2", "title": "Daonuea expenses", "enabled": 1, "remind": 0},
                      "R3": {"name": "R3", "title": "Daonuea sales", "enabled": 0, "remind": 1, "remind_times": None}}
        self.calls, self.points, self.rolled_back, self.committed = [], [], [], 0
        self.refuse = {}

        def set_enabled(name, enabled=None, remind=None, remind_times=None, cc_session=None):
            self.calls.append((name, enabled, remind, remind_times, cc_session))
            if name in self.refuse:
                raise self.refuse[name]
            row = dict(self.tasks[name])
            if enabled is not None:
                row["enabled"] = enabled
            if remind_times is not None:
                row.update(remind=1 if remind is None else remind, remind_times=remind_times)
            elif remind is not None:
                row["remind"] = remind
            return row

        def commit():
            self.committed += 1

        for target, name, value in (
                (tools.rules, "set_enabled", set_enabled),
                (tools.rules, "listing", lambda: {"rules": [dict(row) for row in self.tasks.values()]}),
                (frappe.local, "pearnly_assistant", {"session_id": "sesn_7"}),
                (frappe.db, "savepoint", self.points.append),
                (frappe.db, "rollback", lambda save_point=None: self.rolled_back.append(save_point)),
                (frappe.db, "commit", commit)):
            patcher = mock.patch.object(target, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _tool(self, name):
        return next(t for t in tools.TOOLS if t["name"] == name)

    def test_one_card_lists_every_task_with_what_changes(self):
        tool = self._tool("cowork_set_folder_tasks_enabled")
        self.assertTrue(tool["approval"])
        self.assertEqual((tool["label"], tool["ask"]), ("Updated scheduled tasks", "Change these scheduled tasks?"))
        items = tool["input_schema"]["properties"]["tasks"]
        self.assertEqual((items["maxItems"], items["items"]["required"]), (tools.FOLDER_BATCH_MAX, ["task"]))
        # 与单个工具同一份参数说明（提醒时刻的规则只写一处）
        single = self._tool("cowork_set_folder_task_enabled")["input_schema"]["properties"]
        self.assertIs(items["items"]["properties"], single)
        self.assertIn("cowork_set_folder_tasks_enabled", self._tool("cowork_set_folder_task_enabled")["description"])
        with mock.patch.object(tools, "_", _term):
            rows = tools.preview_set_folder_tasks_enabled({"tasks": [
                {"task": "R1", "remind_times": self.TIMES}, {"task": "R2", "remind_times": self.TIMES},
                {"task": "R3", "enabled": True}, {"task": "R9", "remind": False}, "not a task"]})
        self.assertEqual(rows, [
            {"field": "Daonuea purchases", "before": "Reminder: Day before 08:00", "after": "Reminder: 2 days before 09:00"},
            {"field": "Daonuea expenses", "before": "Reminder: Off", "after": "Reminder: 2 days before 09:00"},
            {"field": "Daonuea sales", "before": "cowork.folder.off", "after": "cowork.folder.on"},
            # 读不到的任务：照编号列出，「现在」留空
            {"field": "R9", "before": "", "after": "Reminder: Off"}])
        # 单个工具的卡片照旧（同一套改动行）
        with mock.patch.object(tools, "_", _term):
            single_rows = tools.preview_set_folder_task_enabled({"task": "R3", "enabled": True, "remind": False})
        self.assertEqual([(r["field"], r["before"], r["after"]) for r in single_rows],
                         [("cowork.folder.field.title", "", "Daonuea sales"),
                          ("intake.col.status", "cowork.folder.off", "cowork.folder.on"),
                          ("Reminder", DEFAULT_REMIND, "Off")])

    def test_each_task_is_changed_and_reported_once_after_one_allow(self):
        out = json.loads(tools.set_folder_tasks_enabled({"tasks": [
            {"task": "R1", "remind_times": self.TIMES}, {"task": "R2", "remind_times": self.TIMES},
            {"task": "R3", "enabled": True}]}))
        self.assertEqual(self.calls, [("R1", None, None, self.TIMES, "sesn_7"), ("R2", None, None, self.TIMES, "sesn_7"),
                                      ("R3", 1, None, None, "sesn_7")])
        self.assertEqual(out["status"], "saved")
        self.assertEqual(out["tasks"], [
            {"task": "R1", "title": "Daonuea purchases", "status": "saved", "enabled": 1, "remind": 1,
             "remind_times": self.TIMES},
            {"task": "R2", "title": "Daonuea expenses", "status": "saved", "enabled": 1, "remind": 1,
             "remind_times": self.TIMES},
            # 提醒开着但没选过时刻：任务服务回的就是 None，不硬造
            {"task": "R3", "title": "Daonuea sales", "status": "saved", "enabled": 1, "remind": 1}])
        self.assertEqual((self.committed, self.rolled_back), (1, []))
        self.assertEqual(len(self.points), 3)  # 每个任务一个保存点

    def test_a_refused_task_is_listed_and_the_others_still_change(self):
        self.refuse = {"R2": frappe.ValidationError("A same-day reminder must be earlier than the run time."),
                       "R3": frappe.PermissionError("Not permitted")}
        out = json.loads(tools.set_folder_tasks_enabled({"tasks": [
            {"task": "R1", "enabled": False}, {"task": "R2", "remind_times": [{"days_before": 0, "time": "23:00"}]},
            {"task": "R3", "enabled": True}, {"task": "R1", "remind": False}, {"task": "R4"}, {"enabled": True}]}))
        self.assertEqual(out["status"], "partly_saved")
        shown = [(item["task"], item["status"], item.get("reason")) for item in out["tasks"]]
        self.assertEqual(shown, [
            ("R1", "saved", None),
            ("R2", "failed", "A same-day reminder must be earlier than the run time."),
            ("R3", "failed", "Not permitted"),
            ("R1", "failed", "This task is already in the list."),
            ("R4", "failed", "Give enabled, remind or remind_times."),
            ("", "failed", "Each item needs task.")])
        self.assertEqual(out["tasks"][1]["title"], "Daonuea expenses")
        # 不通过的只退回到它自己的保存点；做成的照常提交
        self.assertEqual(self.rolled_back, [self.points[1], self.points[2]])
        self.assertEqual(self.committed, 1)
        self.assertEqual([call[0] for call in self.calls], ["R1", "R2", "R3"])

    def test_nothing_changed_is_an_error_and_nothing_is_committed(self):
        self.refuse = {"R1": frappe.DoesNotExistError("Not found")}
        out = json.loads(tools.set_folder_tasks_enabled({"tasks": [{"task": "R1", "enabled": True}]}))
        self.assertEqual((out["status"], self.committed), ("not_saved", 0))
        too_many = json.loads(tools.set_folder_tasks_enabled({"tasks": [{"task": f"R{i}", "enabled": True}
                                                                        for i in range(tools.FOLDER_BATCH_MAX + 1)]}))
        self.assertEqual(too_many["status"], "not_saved")
        self.assertEqual(len(self.calls), 1)
        with self.assertRaises(frappe.ValidationError):
            tools.set_folder_tasks_enabled({"tasks": []})


class PushConflictRetryTests(unittest.TestCase):
    """10-20 lab：待处理页连着推、CC 桌面版同时领单写账，5 张直接报 1020「Record has changed since last read in table
    'tabCowork Push Writer Lock'」，隔几秒再点都成，其中 1 张再点先报 push.native_target_changed（确认那一步撞上、准备已提交，
    再点换了请求号又准备一份）。准备与确认各自整笔回滚重来（`push.application.conflicts`），用替身账本看提交了什么：
    被回滚的那次不留东西，同一张单只有一条推送记录、只排一次。"""

    LOCK = "(1020, \"Record has changed since last read in table 'tabCowork Push Writer Lock'; try restarting transaction\")"

    def setUp(self):
        self.doc = types.SimpleNamespace(last_push_status="", push_connection="EXP1", push_account_set="K",
                                         posting_kind="service", record_version=1, last_push_record="",
                                         last_push_reason="")
        self.pending, self.records, self.queued = [], {}, []
        self.keys, self.confirms, self.sleeps, self.failed, self.cancelled = [], [], [], [], []
        self.submit_conflicts = self.confirm_conflicts = 0

        def commit():
            for kind, key, value in self.pending:
                if kind == "record":
                    self.records.setdefault(key, value)  # 记录按请求号唯一（`reserve` 的 request_digest）
                elif value not in self.queued:
                    self.queued.append(value)  # 确认按 confirmation_request 回放
            self.pending.clear()

        def submit(history, target, key, *a, **k):
            self.keys.append(key)
            row = {"status": "prepared", "name": "CWP-" + key[:12], "revision": 1}
            self.pending.append(("record", key, row))  # 撞上 1020 之前这笔里已经写了记录
            if self.submit_conflicts:
                self.submit_conflicts -= 1
                raise frappe.QueryDeadlockError(self.LOCK)
            return row

        def confirm(target, result, request_key):
            self.confirms.append((result["name"], result["revision"], request_key))
            self.pending.append(("confirm", request_key, result["name"]))
            if self.confirm_conflicts:
                self.confirm_conflicts -= 1
                raise frappe.QueryDeadlockError("(1213, 'Deadlock found when trying to get lock')")

        def submission_failed(history, reason):
            self.pending.clear()
            self.failed.append((history, reason))
            return {"status": "failed", "reason": reason, "history": history}

        destination = types.SimpleNamespace(confirm=confirm)
        for target, name, value in (
                (tools.storage, "read", lambda name: self.doc),
                (tools.application, "choices_view", lambda *a: {"needed": []}),
                (tools.application, "submit", submit),
                (tools.application, "submission_failed", submission_failed),
                (tools.application, "cancel_prepared", lambda name, revision: self.cancelled.append(name)),
                (tools.destinations, "of", lambda adapter: destination),
                (tools.destinations, "online", lambda adapter, connection: True),
                (tools.conflicts.shared.time, "sleep", self.sleeps.append),
                (tools.conflicts.shared.random, "uniform", lambda low, high: 1.0),
                (frappe.db, "commit", commit),
                (frappe.db, "rollback", lambda save_point=None: self.pending.clear()),
                (frappe.db, "get_value", lambda *a, **k: ("express", 3))):
            patcher = mock.patch.object(target, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_conflicts_in_preparation_and_confirm_are_retried_and_pushed_once(self):
        self.submit_conflicts, self.confirm_conflicts = 2, 1
        out = tools._push_one("H1")
        self.assertEqual(out["status"], "sent")
        self.assertEqual(len(set(self.keys)), 1)  # 重来照同一请求号（票没变）
        self.assertEqual(len(self.keys), 3)
        self.assertEqual(list(self.records), self.keys[:1])  # 被回滚的两次没留下记录
        self.assertEqual(self.queued, ["CWP-" + self.keys[0][:12]])  # 只排一次
        # 确认只重来确认：准备不再做一次，同一份准备、同一个确认请求号
        self.assertEqual(len(set(self.confirms)), 1)
        self.assertEqual(len(self.confirms), 2)
        self.assertEqual(self.sleeps, [0.1, 0.2, 0.1])
        self.assertEqual((self.failed, self.cancelled), ([], []))

    def test_a_push_after_someone_took_it_back_is_a_new_request(self):
        """D-177：电脑写到一半被撤回的，票上清回「没推」，请求号原来又和第一次一样，拿回那条已撤的旧记录，怎么推都停下。撤回以后是新的
        一次；连着推两次仍是同一个号。整笔重来途中才被撤回的照第一眼的算，不当成新的一次（D-172）。"""
        taken = {"now": ""}
        self.enterContext(mock.patch.object(tools.application, "last_withdrawn", lambda name: taken["now"], create=True))
        tools._push_one("H1")
        taken["now"] = "CWP-1"
        tools._push_one("H1")
        tools._push_one("H1")
        self.assertEqual((self.keys[1] == self.keys[2], self.keys[0] == self.keys[1]), (True, False))
        self.doc.last_push_reason = "push.no_writer"          # 撤回前后同一个失败原因：也不回到撤回前那个号
        tools._push_one("H1")
        taken["now"] = ""
        tools._push_one("H1")
        self.assertEqual(len(set(self.keys)), 4)
        self.doc.last_push_reason = ""
        self.keys.clear()
        taken["now"], self.submit_conflicts = "", 1
        sleep = tools.conflicts.shared.time.sleep
        with mock.patch.object(tools.conflicts.shared.time, "sleep", lambda seconds: taken.update(now="CWP-2") or sleep(seconds)):
            tools._push_one("H1")
        self.assertEqual(len(set(self.keys)), 1)

    def test_preparation_still_conflicting_is_a_formal_reason_on_the_document(self):
        self.submit_conflicts = 99
        out = tools._push_one("H1")
        self.assertEqual(out, {"document": "H1", "status": "failed", "reason": "push.native_lock_conflict"})
        self.assertEqual(self.failed, [("H1", "push.native_lock_conflict")])
        self.assertEqual(len(self.keys), tools.conflicts.shared.ATTEMPTS)
        self.assertEqual((self.records, self.queued, self.confirms), ({}, [], []))
        self.assertEqual(self.sleeps, list(tools.conflicts.shared.BACKOFF))
        self.assertNotIn("Record has changed", json.dumps(out))

    def test_confirm_still_conflicting_cancels_its_preparation_like_other_confirm_failures(self):
        self.confirm_conflicts = 99
        out = tools._push_one("H1")
        self.assertEqual((out["status"], out["reason"]), ("failed", "push.native_lock_conflict"))
        self.assertEqual(len(self.keys), 1)  # 准备只做一次
        self.assertEqual(len(self.confirms), tools.conflicts.shared.ATTEMPTS)
        self.assertEqual(self.queued, [])
        self.assertEqual(self.cancelled, ["CWP-" + self.keys[0][:12]])
        self.assertEqual(self.failed, [("H1", "push.native_lock_conflict")])


class PushWaitTests(unittest.TestCase):
    """推送后等写账结论再回（用户 2026-10-13 第 9 条：服务端已写入 HP691013-001，只晚了几秒，CC 却答「已排队」就收尾）。
    按真实先后：发出 → CC 桌面版取走（leased）→ 回报成功 / 失败；最多等 PUSH_WAIT_SECONDS、每 PUSH_WAIT_STEP 秒读一次
    本人这几条推送记录；只在推送线程里等，网页请求与后台队列里只读一次就回。"""

    def setUp(self):
        self.clock, self.sleeps, self.reads, self.rollbacks = [0.0], [], [], [0]
        self.timeline = []  # 每读一次账本取下一份结论；读完了就停在最后一份
        self.online = True
        self.waiting = {}
        self.docs = {name: types.SimpleNamespace(last_push_status="", push_connection="EXP1", push_account_set="K",
                                                 posting_kind="service", record_version=1, last_push_record="",
                                                 last_push_reason="") for name in ("H1", "H2", "H3")}

        def sleep(seconds):
            self.sleeps.append(seconds)
            self.clock[0] += seconds

        def outcomes(records):
            self.reads.append((self.clock[0], sorted(records)))
            step = self.timeline[min(len(self.reads), len(self.timeline)) - 1] if self.timeline else {}
            return {name: dict(step[name]) for name in records if name in step}

        def rollback(save_point=None):
            self.rollbacks[0] += 1

        destination = types.SimpleNamespace(confirm=lambda *a: None)
        for target, name, value in (
                (tools.storage, "read", lambda name: self.docs[name]),
                (tools.application, "choices_view", lambda *a: {"needed": []}),
                (tools.application, "submit",
                 lambda history, *a, **k: {"status": "prepared", "name": "PR-" + history, "revision": 1}),
                (tools.application, "outcomes", outcomes),
                (tools.destinations, "of", lambda adapter: destination),
                (tools.destinations, "online", lambda adapter, connection: self.online),
                (tools.destinations, "waiting", lambda adapter, connection: self.waiting),
                (tools.time, "sleep", sleep), (tools.time, "monotonic", lambda: self.clock[0]),
                (frappe.db, "rollback", rollback),
                (frappe.db, "get_value", lambda *a, **k: ("express", 3)),
                (frappe.local, "pearnly_assistant", {"session_id": "sesn_7", "may_wait": True}),
                # 这里只看推后怎么等结论：用户已同意写入计划（计划的门见 WritePlanGateTests）
                (tools.direct_push, "permitted", lambda names: (list(names), []))):
            patcher = mock.patch.object(target, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _push(self, *names):
        return json.loads(tools.push_documents({"documents": list(names)}))

    def test_more_than_one_push_takes_are_returned_as_not_pushed_not_dropped(self):
        # 12-14：一次给超过 PUSH_MAX 张的，多出来的照实回 not_pushed / too_many（原来在结果里悄悄消失）
        names = [f"X{n}" for n in range(1, 26)]
        with mock.patch.object(tools, "_push_listed", lambda name, *a: {"document": name, "status": "queued"}), \
                mock.patch.object(tools, "_settle", lambda results: None):
            out = self._push(*names)
        by = {item["document"]: item for item in out["results"]}
        self.assertEqual(set(by), set(names))
        self.assertEqual([name for name in names if by[name]["status"] == "not_pushed"], names[tools.PUSH_MAX:])
        self.assertTrue(all(by[name]["reason"] == tools.direct_push.TOO_MANY for name in names[tools.PUSH_MAX:]))

    def test_entered_with_the_express_number_once_cc_desktop_reports(self):
        # 录屏同序：发出时还在排队 → 第 3 秒被 CC 桌面版取走 → 第 6 秒回报成功、带 Express 单号
        self.timeline = [{"PR-H1": {"status": "pending"}}, {"PR-H1": {"status": "leased"}},
                         {"PR-H1": {"status": "leased"}},
                         {"PR-H1": {"status": "success", "docnum": "HP691013-001"}}]
        out = self._push("H1")
        self.assertEqual(out["results"], [{"document": "H1", "status": "entered", "adapter": "express",
                                           "cc_desktop_online": True, "docnum": "HP691013-001"}])
        self.assertNotIn("note", out)
        self.assertEqual(len(self.reads), 4)
        self.assertEqual(self.sleeps, [tools.PUSH_WAIT_STEP] * 3)
        # 每次读之前换一份新快照（结论是别的请求提交的）
        self.assertGreaterEqual(self.rollbacks[0], len(self.reads))

    def test_entered_says_how_it_was_written_so_cc_never_sends_the_user_to_express(self):
        # 验收 F19：用户说「จ่ายเงินสด」、这家记成现购，推进去的是 HP 现购（贷现金），CC 却两次叫用户去 Express 核对
        written = {"payment": "cash", "payment_from": "remembered", "debit_account": "53-05-02-00", "vat": "claimed"}
        self.timeline = [{"PR-H1": {"status": "success", "docnum": "HP690923-001", "written": written}}]
        item, = self._push("H1")["results"]
        self.assertEqual((item["status"], item["docnum"], item["written"]), ("entered", "HP690923-001", written))
        self.assertNotIn("record", item)
        description = next(t for t in tools.TOOLS if t["name"] == "cowork_push_documents")["description"]
        for words in ("payment cash = a cash purchase (HP, paid in cash)", "remembered", "simplified tax invoice = paid",
                      "do not claim it was picked for this one document", "periodic inventory",
                      # 测试窗口第 2 轮：入账一定报 ERP 单号；现 / 赊与科目都说清来源；不叫用户去 Express 核对
                      # 第 5 轮测试 8：单号说成 Express / MR.ERP 的，不说「ERP」；已入账的不指去待处理 / 复核 / Express 改
                      "always give the user its document number (docnum), amounts in baht and times in local time",
                      "Call the program by its name, Express or MR.ERP, never 'the ERP'",
                      "never point the user to the pending page, the review page, Express or MR.ERP to check or change it",
                      "written into Express or MR.ERP; docnum is its document number there",
                      "whether it was entered as cash or credit and which account it went to, each with where that "
                      "came from", "never ask the user to check Express for the number, cash or credit, or the account",
                      "account_from = what decided the account", "express_history", "matched", "never guess a source",
                      "a person picked or changed it after this document came in", "the company page"):
            self.assertIn(words, description)
        for name in ("cowork_push_results", "cowork_document_detail"):
            self.assertIn(tools.WRITTEN_NOTE, next(t for t in tools.TOOLS if t["name"] == name)["description"])

    def test_an_entered_document_pushed_again_still_says_how_it_was_written(self):
        # 复审 L1：已入账的不再推，但回执照样带当时怎么写的；记录名只用来查
        self.docs["H1"].last_push_status = "success"
        self.docs["H1"].last_push_record = "PR-H1"
        written = {"payment": "cash", "payment_from": "remembered", "debit_account": "53-05-02-00"}
        asked = []
        with mock.patch.object(tools.application, "written", create=True,
                               new=lambda records: asked.append(list(records)) or {"PR-H1": written}):
            item, = self._push("H1")["results"]
        self.assertEqual(item, {"document": "H1", "status": "already_success", "written": written})
        self.assertEqual(asked, [["PR-H1"]])
        self.assertEqual((self.reads, self.sleeps), ([], []))

    def test_a_refusal_comes_back_with_its_reason_and_an_unknown_result_is_not_called_failed(self):
        self.timeline = [{"PR-H1": {"status": "pending"}, "PR-H2": {"status": "pending"}},
                         {"PR-H1": {"status": "manual", "reason": "[ACCOUNT_COMPANY_MISMATCH] wrong company"},
                          "PR-H2": {"status": "manual", "reason": "ERP_CONFIRMED_PUSH_RESULT_UNKNOWN",
                                    "result_unknown": True}}]
        results = self._push("H1", "H2")["results"]
        self.assertEqual((results[0]["status"], results[0]["reason"]),
                         ("failed", "said:[ACCOUNT_COMPANY_MISMATCH] wrong company"))  # 按用户语言的一句话
        self.assertEqual((results[1]["status"], results[1]["reason"]),
                         ("unconfirmed", "said:ERP_CONFIRMED_PUSH_RESULT_UNKNOWN"))
        self.assertEqual(len(self.reads), 2)
        description = next(t for t in tools.TOOLS if t["name"] == "cowork_push_documents")["description"]
        for word in ("entered", "docnum", "queued", "unconfirmed", "cowork_resolve_push_result", "cowork_push_results",
                     "do not wait"):
            self.assertIn(word, description)

    def test_a_document_waiting_for_express_to_close_says_so(self):
        # 11-12：有人开着这本账套的 Express，电脑回报「等账套」；到点仍排队的那张另带 waiting（现成那句），原有字段不变
        self.timeline = [{"PR-H1": {"status": "pending"}, "PR-H2": {"status": "pending"}, "PR-H3": {"status": "pending"}},
                         {"PR-H1": {"status": "pending", "reason": "ACCOUNT_BUSY_LOCKED"},
                          "PR-H2": {"status": "pending", "reason": "ACCOUNT_BUSY_LOCKED"},
                          "PR-H3": {"status": "pending", "reason": "ACCOUNT_BUSY_LOCKED"}},
                         # H2 被电脑取走在写了、H3 换了别的原因：都不再说在等 Express
                         {"PR-H1": {"status": "pending", "reason": "ACCOUNT_BUSY_LOCKED"},
                          "PR-H2": {"status": "leased", "reason": "ACCOUNT_BUSY_LOCKED"},
                          "PR-H3": {"status": "pending", "reason": "[EXPRESS_BUSY] locked"}}]
        first, second, third = self._push("H1", "H2", "H3")["results"]
        self.assertEqual((first["status"], first["waiting"], first["last_attempt_failed"]),
                         ("queued", "said:ACCOUNT_BUSY_LOCKED", "said:ACCOUNT_BUSY_LOCKED"))
        self.assertEqual((second["status"], third["status"]), ("queued", "queued"))
        self.assertNotIn("waiting", second)
        self.assertNotIn("waiting", third)
        self.assertEqual(third["last_attempt_failed"], "said:[EXPRESS_BUSY] locked")
        for name in ("cowork_push_documents", "cowork_push_results"):
            self.assertIn(tools.EXPRESS_WAIT_NOTE, next(t for t in tools.TOOLS if t["name"] == name)["description"])

    def test_waiting_is_dropped_once_the_document_is_entered(self):
        self.timeline = [{"PR-H1": {"status": "pending", "reason": "ACCOUNT_BUSY_LOCKED"}},
                         {"PR-H1": {"status": "success", "docnum": "HP691112-001"}}]
        item, = self._push("H1")["results"]
        self.assertEqual((item["status"], item["docnum"]), ("entered", "HP691112-001"))
        self.assertNotIn("waiting", item)
        self.assertNotIn("last_attempt_failed", item)

    def test_no_result_within_the_limit_is_queued_with_a_hint(self):
        # 一直没回报（例如 CC 桌面版在写别的账套）：到点照实说已排队，上次没写成的原因带上，提示之后用 cowork_push_results 查
        self.timeline = [{"PR-H1": {"status": "pending"}},
                         {"PR-H1": {"status": "pending", "reason": "[EXPRESS_BUSY] locked"}}]
        out = self._push("H1")
        item, = out["results"]
        self.assertEqual((item["status"], item["last_attempt_failed"]), ("queued", "said:[EXPRESS_BUSY] locked"))
        self.assertIn("cowork_push_results", out["note"])
        self.assertIn("Do not wait or sleep", out["note"])
        self.assertLessEqual(self.clock[0], tools.PUSH_WAIT_SECONDS)
        self.assertGreaterEqual(self.clock[0], tools.PUSH_WAIT_SECONDS - tools.PUSH_WAIT_STEP)
        self.assertLessEqual(len(self.reads), tools.PUSH_WAIT_SECONDS // tools.PUSH_WAIT_STEP + 2)
        self.assertNotIn("record", item)

    def test_a_push_still_open_at_the_limit_is_remembered_for_a_late_follow_up(self):
        # 11-08 生产第 9 条：到点仍在排队、结果不明的记下（推送记录、单号），回执到了在这段对话里补一句；有结论的不记
        self.timeline = [{"PR-H1": {"status": "pending"}, "PR-H2": {"status": "pending"}, "PR-H3": {"status": "pending"}},
                         {"PR-H1": {"status": "success", "docnum": "RR1"}, "PR-H2": {"status": "pending"},
                          "PR-H3": {"status": "manual", "reason": "UNKNOWN", "result_unknown": True}}]
        remembered = []
        followup = types.ModuleType("pearnly_core.assistant.push_followup")
        followup.remember = lambda product, record, label: remembered.append((product, record, label)) or True
        followup.note_origin = lambda product, record: True  # 发出时记来自哪段对话（1.12.23 ⑨，见 test_assistant.PushFollowUpTests）
        package = sys.modules["pearnly_core.assistant"]
        original = tools.frappe.db.get_value
        number = lambda doctype, name, field=None, *args, **kwargs: f"IV-{name}" if (doctype, field) == (tools.HISTORY, "invoice_no") \
            else original(doctype, name, field, *args, **kwargs)
        with mock.patch.dict(sys.modules, {"pearnly_core.assistant.push_followup": followup}), \
                mock.patch.object(package, "push_followup", followup, create=True), \
                mock.patch.object(tools.frappe.db, "get_value", create=True,
                                  new=number):
            results = self._push("H1", "H2", "H3")["results"]
        self.assertEqual([item["status"] for item in results], ["entered", "queued", "unconfirmed"])
        self.assertEqual(remembered, [("cowork", "PR-H2", "IV-H2"), ("cowork", "PR-H3", "IV-H3")])

    def test_several_documents_share_one_limit_and_only_unsettled_ones_are_read_again(self):
        self.timeline = [{"PR-H1": {"status": "pending"}, "PR-H2": {"status": "pending"}, "PR-H3": {"status": "pending"}},
                         {"PR-H1": {"status": "success", "docnum": "RR691013-001"}, "PR-H2": {"status": "leased"},
                          "PR-H3": {"status": "pending"}}]
        results = self._push("H1", "H2", "H3")["results"]
        self.assertEqual([item["status"] for item in results], ["entered", "queued", "queued"])
        self.assertEqual(self.reads[1][1], ["PR-H1", "PR-H2", "PR-H3"])
        self.assertEqual(self.reads[2][1], ["PR-H2", "PR-H3"])  # 有了结论的不再读
        self.assertLessEqual(self.clock[0], tools.PUSH_WAIT_SECONDS)  # 三张共用一个时限

    def test_outside_the_relay_thread_it_reads_once_and_does_not_wait(self):
        # 页面兜底（网页请求线程）、引擎回调（long 队列）执行时：只读一次，不占共用名额干等
        frappe.local.pearnly_assistant = {"session_id": "sesn_7", "may_wait": False}
        self.timeline = [{"PR-H1": {"status": "pending"}}]
        self.assertEqual(self._push("H1")["results"][0]["status"], "queued")
        self.assertEqual((len(self.reads), self.sleeps), (1, []))
        # 已经有结论的（例如同一请求号重放）照样当场给出
        self.reads.clear()
        self.timeline = [{"PR-H1": {"status": "success", "docnum": "HP691013-001"}}]
        self.assertEqual(self._push("H1")["results"][0]["docnum"], "HP691013-001")

    def test_cc_desktop_offline_is_not_waited_for(self):
        self.online = False
        self.timeline = [{"PR-H1": {"status": "pending"}}]
        item, = self._push("H1")["results"]
        self.assertEqual((item["status"], item["cc_desktop_online"]), ("queued", False))
        self.assertEqual((len(self.reads), self.sleeps), (1, []))

    def test_a_push_waiting_for_my_own_computer_names_it(self):
        # 本人能写的电脑与能替他写的同事电脑都关着：回包带在等的电脑。11-17 定稿起同事的电脑在线就替他写（上面算在线），
        # 不再有 cc_desktop_not_yours，说明里也不再说同事的电脑不替他写
        self.online = False
        self.waiting = {"waiting_on": ["PC-ME"]}
        self.timeline = [{"PR-H1": {"status": "pending"}}]
        out = self._push("H1")
        item, = out["results"]
        self.assertEqual((item["cc_desktop_online"], item["waiting_on"]), (False, ["PC-ME"]))
        self.assertNotIn("cc_desktop_not_yours", item)
        self.assertNotIn("not_yours", tools.PUSH_QUEUED_NOTE)
        self.assertNotIn("will not write it for them", tools.PUSH_QUEUED_NOTE)

    def test_documents_not_sent_are_not_waited_for(self):
        self.docs["H1"].last_push_status = "success"
        self.docs["H2"].push_connection = ""
        out = self._push("H1", "H2")
        self.assertEqual([item["status"] for item in out["results"]], ["already_success", "failed"])
        self.assertEqual((self.reads, self.sleeps), ([], []))
        self.assertNotIn("note", out)


def _pushed_module():
    spec = importlib.util.spec_from_file_location("cowork_express_pushed", COWORK / "push/express/pushed.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# 验收 F19 那张：这家记过现购 → HP，借费用科目、贷（小助手换成账套的现金科目）
CASH_PAYLOAD = {"direction": "purchase", "doctype": "HP", "doctype_src": "remembered", "items_account": "53-05-02-00",
                "doc_lane": "goods", "vat_amount": "70.00", "base_amount": "1000.00", "total_amount": "1070.00",
                "lines": [{"acc": "53-05-02-00", "side": "D", "amount": "1000.00"}], "supplier": {"tax_id": "0105562012340"}}


def _push_service(rows):
    """真的 `push.application.service`（其余各域用替身），SQL 交给 ``rows`` 回答，记下每次查询。"""
    queries = []
    fake = types.ModuleType("frappe")
    fake._ = lambda text, *args, **kwargs: text
    fake.session = types.SimpleNamespace(user="a@example.com")

    def sql(query, values=None, as_dict=False):
        queries.append((" ".join(query.split()), values))
        if len(values) == 1:  # `written`：不按人筛，只要入账成功的
            names, = values
            return [types.SimpleNamespace(**row) for row in rows if row["status"] == "success" and row["name"] in names]
        actor, names = values
        return [types.SimpleNamespace(**row) for row in rows if row["actor"] == actor and row["name"] in names]

    fake.db = types.SimpleNamespace(sql=sql)
    modules = {"frappe": fake, "pearnly_cowork": types.ModuleType("pearnly_cowork")}
    for name in ("access", "connections", "targets", "contracts", "contracts.history", "contracts.push", "history",
                 "push", "push.application", "push.application.provenance", "push.automation", "push.express", "push.express.common",
                 "push.express.prepare", "push.express.preflight", "push.express.history",
                 "push.mrerp", "push.native", "push.receipts", "targets.choice", "targets.contracts",
                 "targets.freeze", "targets.selection", "targets.identity"):
        modules[moved("pearnly_cowork." + name)] = mock.MagicMock()
    pushed = modules["pearnly_cowork.push.express.pushed"] = _pushed_module()  # 纯函数：用真的
    modules["pearnly_cowork.push.express"].pushed = pushed
    with mock.patch.dict(sys.modules, modules):
        spec = importlib.util.spec_from_file_location("push_service_outcomes", COWORK / "push/application/service.py")
        service = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(service)
    return service, queries


class PushOutcomeServiceTests(unittest.TestCase):
    """推送的人看自己这几次推送此刻的结论：只认本人发起的记录，只读一条主键查询，单号只在入账成功时给。"""

    ROWS = [{"name": "PR1", "actor": "a@example.com", "status": "success", "reason": "",
             "external_docnum": "HP691013-001", "result_unknown": 0, "payload_json": json.dumps(CASH_PAYLOAD)},
            {"name": "PR2", "actor": "a@example.com", "status": "manual", "reason": "[X] no",
             "external_docnum": "HP-OLD", "result_unknown": 1, "payload_json": json.dumps(CASH_PAYLOAD)},
            {"name": "PR3", "actor": "b@example.com", "status": "success", "reason": "",
             "external_docnum": "HP691013-002", "result_unknown": 0, "payload_json": json.dumps(CASH_PAYLOAD)},
            {"name": "PR4", "actor": "a@example.com", "status": "leased", "reason": None,
             "external_docnum": None, "result_unknown": 0, "payload_json": "{}"},
            # 赊购、没有可判的信号（账套默认）；MR.ERP 的记录（载荷不是 Express 进 / 销项）；改版前的旧记录（没有 doctype_src）
            {"name": "PR5", "actor": "a@example.com", "status": "success", "reason": "",
             "external_docnum": "RR691013-001", "result_unknown": 0,
             "payload_json": json.dumps({**CASH_PAYLOAD, "doctype": "RR", "doctype_src": "config_default"})},
            {"name": "PR6", "actor": "a@example.com", "status": "success", "reason": "",
             "external_docnum": "PO-1", "result_unknown": 0, "payload_json": json.dumps({"menu": "purchase"})},
            {"name": "PR7", "actor": "a@example.com", "status": "success", "reason": "",
             "external_docnum": "HP690901-001", "result_unknown": 0,
             "payload_json": json.dumps({key: value for key, value in CASH_PAYLOAD.items() if key != "doctype_src"})},
            # MR.ERP（2026-10-19 起）：服务端执行器在回执里记了进了哪类单据、哪个导入菜单；之前的回执没有
            {"name": "PR8", "actor": "a@example.com", "status": "success", "reason": "",
             "external_docnum": "SI690930-001", "result_unknown": 0, "payload_json": json.dumps({"histories": []}),
             "target_json": json.dumps({"adapter": "mrerp", "account_set": "12:3"}),
             "response_json": json.dumps({"ok": True, "mrerp_bill_no": "SI690930-001",
                                          "meta": {"doc_type": "sales_cash", "mrerp_menu": "ใบขายเงินสด"}})},
            {"name": "PR9", "actor": "a@example.com", "status": "success", "reason": "",
             "external_docnum": "690930-002", "result_unknown": 0, "payload_json": json.dumps({"histories": []}),
             "target_json": json.dumps({"adapter": "mrerp"}),
             "response_json": json.dumps({"ok": True, "meta": {"stage": "success"}})}]
    CASH = {"payment": "cash", "payment_from": "remembered", "debit_account": "53-05-02-00", "vat": "claimed"}

    def test_only_my_own_pushes_and_the_number_only_when_entered(self):
        service, queries = _push_service(self.ROWS)
        found = service.outcomes(["PR1", "PR2", "PR3", "PR4", "PR1", ""])
        self.assertEqual(found, {
            "PR1": {"status": "success", "reason": "", "docnum": "HP691013-001", "result_unknown": False,
                    "written": {**self.CASH, "docnum": "HP691013-001"}},
            "PR2": {"status": "manual", "reason": "[X] no", "docnum": "", "result_unknown": True, "written": None},
            "PR4": {"status": "leased", "reason": "", "docnum": "", "result_unknown": False, "written": None}})
        (query, values), = queries
        self.assertIn("WHERE actor=%s AND name IN %s", query)
        self.assertNotIn("FOR UPDATE", query)
        self.assertEqual(values, ("a@example.com", ("PR1", "PR2", "PR3", "PR4")))
        service.scope.require.assert_called_with("intake")

    def test_nothing_asked_reads_nothing_and_the_list_is_capped(self):
        service, queries = _push_service(self.ROWS)
        self.assertEqual(service.outcomes([]), {})
        self.assertEqual(queries, [])
        service.outcomes([f"PR{i}" for i in range(50)])
        self.assertEqual(len(queries[0][1][1]), service.OUTCOMES_MAX)
        self.assertEqual(service.OUTCOMES_MAX, tools.PUSH_MAX)

    def test_credit_default_and_records_that_are_not_express_or_older(self):
        service, _queries = _push_service(self.ROWS)
        found = service.outcomes(["PR5", "PR6", "PR7"])
        self.assertEqual(found["PR5"]["written"], {**self.CASH, "payment": "credit", "payment_from": "default",
                                                   "docnum": "RR691013-001"})
        # MR.ERP：不是 Express 载荷，不猜现赊，只带单号（对话推送这条路的 written 也有单号，复审第 3 轮）
        self.assertEqual(found["PR6"]["written"], {"docnum": "PO-1"})
        # 改版前的记录没有 doctype_src：照实给现 / 赊，不编来源
        self.assertEqual(found["PR7"]["written"], {**{key: value for key, value in self.CASH.items() if key != "payment_from"},
                                                   "docnum": "HP690901-001"})

    def test_an_mrerp_record_says_which_kind_and_menu_it_went_into(self):
        """2026-10-19 CC 兼容 MR.ERP：MR.ERP 的单 CC 也答得出现销还是赊销、进了哪个导入菜单（回执 meta），不编 Express 的
        科目与来源；之前推的回执没记，只给单号。"""
        service, _queries = _push_service(self.ROWS)
        found = service.outcomes(["PR8", "PR9"])
        self.assertEqual(found["PR8"]["written"], {"docnum": "SI690930-001", "entered_as": "sales_cash",
                                                   "payment": "cash", "menu": "ใบขายเงินสด"})
        self.assertEqual(found["PR9"]["written"], {"docnum": "690930-002"})
        self.assertEqual(service.written(["PR8"]), {"PR8": found["PR8"]["written"]})
        self.assertEqual(service.MRERP_PAYMENT, {"sales_cash": "cash", "sales_credit": "credit", "purchase": "credit",
                                                 "purchase_expense": "credit"})
        self.assertIn("entered_as with payment: sales_cash", tools.WRITTEN_NOTE)
        self.assertIn("MR.ERP records give no payment_from, accounts, vat or writer", tools.WRITTEN_NOTE)

    def test_results_list_reads_what_was_written_for_entered_records_only(self):
        # cowork_push_results 那条路：记录名来自已按权限取到的单据，这里不按人筛；没成功的不回。单号一律从推送记录带上
        # （测试窗口第 3 轮：待处理页当场选完重推、定时任务推的票，详情 / 推送结果里没有单号）；MR.ERP 只有单号
        service, queries = _push_service(self.ROWS)
        self.assertEqual(service.written(["PR3", "PR2", "PR6", "PR1", "PR3", None]),
                         {"PR3": {**self.CASH, "docnum": "HP691013-002"}, "PR6": {"docnum": "PO-1"},
                          "PR1": {**self.CASH, "docnum": "HP691013-001"}})
        (query, values), = queries
        self.assertIn("WHERE status='success' AND name IN %s", query)
        self.assertEqual(values, (("PR3", "PR2", "PR6", "PR1"),))
        service.scope.require_read.assert_called_with()
        self.assertEqual(service.written([]), {})
        self.assertEqual(len(queries), 1)

    def test_the_computer_that_wrote_it_is_named(self):
        # 第 6 批：Express 记录记了写入的电脑（`written_by_device`），``written.writer`` 给电脑名（电脑归 companion，经钩子
        # `cowork_device_labels` 一次取齐）；没记电脑的（MR.ERP、部署前的）不加
        rows = [{**row, "written_by_device": "CCD-2" if row["name"] in ("PR1", "PR3") else None} for row in self.ROWS]
        service, _queries = _push_service(rows)
        asked = []
        service.frappe.get_hooks = lambda name: ["companion.devices.labels"] if name == "cowork_device_labels" else []
        service.frappe.get_attr = lambda path: (lambda names: asked.append(list(names)) or {"CCD-2": "ACC-02"})
        found = service.written(["PR1", "PR3", "PR6"])
        self.assertEqual((found["PR1"]["writer"], found["PR3"]["writer"]), ("ACC-02", "ACC-02"))
        self.assertNotIn("writer", found["PR6"])
        self.assertEqual(asked, [["CCD-2"]])
        self.assertEqual(service.outcomes(["PR1"])["PR1"]["written"]["writer"], "ACC-02")


class PrintedNumberTests(unittest.TestCase):
    """2026-10-20 教程录制：简易税票 ABB6909-00007 超出 Express 单号宽度（DOCNUM 12 字节），CC 桌面版改用自编号 HS690912-001，
    CC 只报了新单号。推送结果（written）要带上票面号与原因，说明要 CC 两个号都说。"""

    SALE = {"direction": "sales", "doctype": "HS", "doctype_src": "explicit", "ref_no": "ABB6909-00007",
            "items_account": "41-01-00-00", "base_amount": "379.44", "vat_amount": "26.56", "total_amount": "406.00"}

    def test_a_sale_numbered_by_express_says_its_printed_number(self):
        pushed = _pushed_module()
        self.assertEqual(pushed.numbers(self.SALE, "HS690912-001"),
                         {"printed_number": "ABB6909-00007", "number_reason": "too_long"})
        self.assertEqual(pushed.numbers({**self.SALE, "ref_no": "INV-2569/12-000124-ABCDEFGH-01234"}, "HS0000012"),
                         {"printed_number": "INV-2569/12-000124-ABCDEFGH-01234",
                          "reference_written": "INV256912000124ABCDEFGH01234", "number_reason": "too_long"})
        # 票面号就是单号（平常的销项）、POS 日汇总（本来就自编号）、没有单号：不说
        self.assertEqual(pushed.numbers({**self.SALE, "ref_no": "IV6909-0009"}, "IV6909-0009"), {})
        self.assertEqual(pushed.numbers({**self.SALE, "pos": {"days": 1}}, "HS690912-001"), {})
        self.assertEqual(pushed.numbers(self.SALE, ""), {})
        self.assertEqual(pushed.numbers({"menu": "purchase", "ref_no": "X"}, "PO-1"), {})  # MR.ERP 的载荷

    def test_a_purchase_says_only_a_shortened_reference(self):
        pushed = _pushed_module()
        long_ref = {**CASH_PAYLOAD, "ref_no": "G0012-69-0045871"}
        self.assertEqual(pushed.numbers(long_ref, "HP690901-001"),
                         {"printed_number": "G0012-69-0045871", "reference_written": "G0012690045871",
                          "number_reason": "too_long"})
        # 进项单号本来就由账套自己排：票号放得下就不说
        self.assertEqual(pushed.numbers({**CASH_PAYLOAD, "ref_no": "SND-IV-69090021"}, "RR690901-001"), {})

    def test_entered_results_carry_the_printed_number(self):
        rows = [{"name": "PR1", "actor": "a@example.com", "status": "success", "reason": "",
                 "external_docnum": "HS690912-001", "result_unknown": 0, "payload_json": json.dumps(self.SALE)}]
        service, _queries = _push_service(rows)
        for found in (service.written(["PR1"])["PR1"], service.outcomes(["PR1"])["PR1"]["written"]):
            self.assertEqual((found["docnum"], found["printed_number"], found["number_reason"]),
                             ("HS690912-001", "ABB6909-00007", "too_long"))
        for words in ("written.printed_number", "an Express document number holds at most 12 characters",
                      "tell the user in that reply that the document with the printed number was entered as docnum"):
            self.assertIn(words, tools.WRITTEN_NOTE)


class PlannedTests(unittest.TestCase):
    """推前会怎么写（`pushed.planned`）：与入账后的 written 同一个函数；现 / 赊按记住的选择、票面指向另一个值时另给
    document_payment（2026-10-20 教程录制：NL-0907-2569-04 推前说赊购，写进去是记住的现购 HP690907-001）。"""

    def test_a_remembered_payment_against_the_document_is_said_before_the_push(self):
        pushed = _pushed_module()
        planned = pushed.planned(CASH_PAYLOAD, {"payment": "remembered"}, None, (False, "doc_type"))
        self.assertEqual(planned["payment"], "cash")
        self.assertEqual(planned["payment_from"], "remembered")
        self.assertEqual(planned["document_payment"], {"payment": "credit", "from": "document_type"})
        self.assertEqual(planned, {**pushed.written(CASH_PAYLOAD, {"payment": "remembered"}, None),
                                   "document_payment": {"payment": "credit", "from": "document_type"}})

    def test_no_document_payment_when_they_agree_or_a_person_chose_it(self):
        pushed = _pushed_module()
        self.assertNotIn("document_payment", pushed.planned(CASH_PAYLOAD, None, None, (True, "explicit")))
        self.assertNotIn("document_payment", pushed.planned(CASH_PAYLOAD, None, None, (None, "")))
        chosen = {**CASH_PAYLOAD, "doctype_src": "manual"}  # 这张票自己选的：本来就是这张的值
        self.assertNotIn("document_payment", pushed.planned(chosen, None, None, (False, "doc_type")))
        self.assertIsNone(pushed.planned({"menu": "purchase"}, None, None, (False, "doc_type")))


class TableRowsTests(unittest.TestCase):
    """2026-10-20 教程录制（ccdemo 生产对话 sesn_016BD3yS3UxCv9AMfeFnePcP 的 agent.message 原文）：问「ส่งครบทั้ง 8 ใบหรือยัง」，
    cowork_push_results 回了 8 张完整的单号与现赊，CC 写的表格第一行却只有「HP690901...」、其余列空（模型自己写的残行，前端照原文
    渲染），还把 RR690903-001（赊购）照先前的说法写成 HP690903-001 现购。每轮都带的说话规矩要求表格每行从这一轮工具结果里
    这张单的那一项抄、写完整。"""

    def test_cc_builds_each_row_from_the_documents_own_entry_and_finishes_it(self):
        guidance = " ".join(tools.GUIDANCE)
        for words in ("build each row from that document's own entry in the latest tool result",
                      "never from your earlier messages", "never leave a row unfinished or cut off with '...'",
                      "When an entry differs from what you said earlier, say so plainly"):
            self.assertIn(words, guidance)


class AutomationWrittenTests(unittest.TestCase):
    """数字会计员第 3 期第 13 条：推送结果的 written 带自动推的类别 / 档位 / 触发与推后核对；单据详情带票上的判定。"""

    def test_written_says_it_was_automatic_and_how_the_write_check_went(self):
        target = {"automation": {"class": "B", "tier": "L2", "trigger": "line", "reasons": ["cc_inferred"],
                                 "hash": "H", "scope": {}, "account_row": {"source_id": "x"}}}
        rows = [{"name": "PR1", "actor": "a@example.com", "status": "success", "reason": "", "external_docnum": "HP1",
                 "result_unknown": 0, "payload_json": json.dumps(CASH_PAYLOAD), "target_json": json.dumps(target),
                 "verify_state": "mismatch", "verify_json": json.dumps({"state": "mismatch", "fields": ["refnum"],
                                                                        "party": {"tax_id": "1"}})},
                {"name": "PR2", "actor": "a@example.com", "status": "success", "reason": "", "external_docnum": "HP2",
                 "result_unknown": 0, "payload_json": json.dumps(CASH_PAYLOAD), "target_json": "{}",
                 "verify_state": "unverified", "verify_json": "{}"}]
        service, queries = _push_service(rows)
        found = service.written(["PR1", "PR2"])
        self.assertEqual(found["PR1"]["automation"], {"class": "B", "tier": "L2", "trigger": "line",
                                                      "reasons": ["cc_inferred"]})
        self.assertEqual(found["PR1"]["verify"], {"state": "mismatch", "fields": ["refnum"]})  # 不带对方档的原值
        self.assertNotIn("automation", found["PR2"])
        self.assertEqual(found["PR2"]["verify"], {"state": "unverified", "fields": []})
        self.assertIn("verify_state, verify_json", queries[0][0])
        self.assertEqual(service.outcomes(["PR1"])["PR1"]["written"]["automation"]["class"], "B")

    def test_the_detail_carries_the_judgement_on_the_ticket(self):
        found = {"auto_class": "B", "auto_tier": "L0", "auto_reasons": "tier,cc_inferred", "auto_proposal": "{}"}
        with mock.patch.object(frappe.db, "get_value", lambda *a, **k: found, create=True), \
                mock.patch.object(tools.application, "written", lambda records: {}, create=True):
            detail = tools._detail({"name": "D1", "push_connection": "EXP1", "pages": []})
        self.assertEqual(detail["automation"], {"class": "B", "tier": "L0", "reasons": ["tier", "cc_inferred"],
                                                "proposal": True})
        with mock.patch.object(frappe.db, "get_value", lambda *a, **k: {"auto_class": ""}, create=True):
            self.assertNotIn("automation", tools._detail({"name": "D2", "push_connection": "EXP1", "pages": []}))


class PushRuleReadbackTests(unittest.TestCase):
    """2026-10-16 测试：SD-6909-1010 按一条后来删掉的สะอาดดี规则入账，CC 把说明里仅剩的ซ่อมไว那条说成它的规则。written 读回
    冻结的是哪一条（对象、税号、值），并经钩子一次查完现在还在不在；查不到不挡回读，只是不说还在不在。"""

    RULES = [{"id": "R-CLEAN", "kind": "account", "subject": "purchase|0105562012340",
              "label": "บริษัท สะอาดดี คลีนนิ่ง เซอร์วิส จำกัด", "value": "53-05-02-00", "value_label": "", "branch": ""}]

    def rows(self):
        target = json.dumps({"decided_by": {"account": "company_rule"}, "company_rules": self.RULES})
        payload = json.dumps({**CASH_PAYLOAD, "account_source": "company_rule"})
        return [{"name": "PR1", "actor": "a@example.com", "status": "success", "reason": "", "result_unknown": 0,
                 "external_docnum": "HP690920-001", "payload_json": payload, "target_json": target},
                {"name": "PR2", "actor": "a@example.com", "status": "success", "reason": "", "result_unknown": 0,
                 "external_docnum": "HP690920-002", "payload_json": payload, "target_json": target}]

    def service(self, values_now):
        service, queries = _push_service(self.rows())
        asked, logged = [], []

        def provider(ids):
            asked.append(ids)
            if isinstance(values_now, Exception):
                raise values_now
            return values_now

        service.frappe.get_hooks = lambda name: ["p.saved"] if name == "cowork_push_company_choices_saved" else []
        service.frappe.get_attr = lambda path: provider
        service.frappe.log_error = lambda **kw: logged.append(kw.get("title"))
        service.frappe.get_traceback = lambda: ""
        service.frappe.clear_messages = lambda: None
        return service, asked, logged

    def test_the_rule_that_decided_it_is_named_and_checked_once(self):
        service, asked, _logged = self.service({})  # 规则已删
        found = service.written(["PR1", "PR2"])
        rule = {"kind": "account", "for": "บริษัท สะอาดดี คลีนนิ่ง เซอร์วิส จำกัด", "value": "53-05-02-00",
                "tax_id": "0105562012340", "branch": "whole company", "still_saved": False}
        self.assertEqual(found["PR1"]["company_rules"], [rule])
        self.assertEqual(found["PR1"]["account_from"], "company_rule")
        self.assertEqual(asked, [["R-CLEAN"]])  # 几条记录一次查完
        service, asked, _logged = self.service({"R-CLEAN": "53-05-02-00"})
        self.assertTrue(service.outcomes(["PR1"])["PR1"]["written"]["company_rules"][0]["still_saved"])
        service, _asked, logged = self.service(RuntimeError("db"))
        self.assertNotIn("still_saved", service.written(["PR1"])["PR1"]["company_rules"][0])
        self.assertEqual(logged, ["Cowork push company choices state failed"])

    def test_one_entered_record_carries_both_the_computer_and_the_rule_state(self):
        # 并入外壳（10-17）：``outcomes`` / ``written`` 同时经 ``_with_writers``（多电脑：由哪台电脑写入）与
        # ``_entered(row, _rules_now(...))``（外壳：公司规则现在还在不在）；以后再合并覆盖掉其中一个，这里报出来
        rows = [{**row, "written_by_device": "CCD-2"} for row in self.rows()]
        service, _queries = _push_service(rows)
        hooks = {"cowork_device_labels": ["d.labels"], "cowork_push_company_choices_saved": ["p.saved"]}
        providers = {"d.labels": lambda names: {"CCD-2": "ACC-02"},
                     "p.saved": lambda ids: {"R-CLEAN": "53-05-02-00"}}
        service.frappe.get_hooks = lambda name: hooks.get(name, [])
        service.frappe.get_attr = lambda path: providers[path]
        for found in (service.written(["PR1"])["PR1"], service.outcomes(["PR1"])["PR1"]["written"]):
            self.assertEqual(found["writer"], "ACC-02")
            self.assertEqual(found["docnum"], "HP690920-001")
            self.assertTrue(found["company_rules"][0]["still_saved"])
            self.assertEqual(found["account_from"], "company_rule")

    def test_cc_is_told_which_computer_wrote_it(self):
        self.assertIn("written.writer, when present, is the name of the computer whose CC Desktop wrote it into "
                      "Express", tools.WRITTEN_NOTE)

    def test_cc_is_told_to_name_the_rule_from_written_never_from_client_choices(self):
        note = tools.WRITTEN_NOTE
        self.assertNotIn("see <client_choices>", note)
        self.assertIn("company_rule (a client company choice, see written.company_rules)", note)
        self.assertIn("name the choice from written.company_rules only; when it is missing, say only that it was the "
                      "company's choice", note)
        self.assertIn("Never take a choice from <client_choices> or the team notes as the one that decided an entered "
                      "document", note)
        for text in (tools.ENTERED_NOTE, tools.ENTERED_RESULT):
            self.assertIn(tools.RULE_SUBJECT_NOTE, text)
        self.assertIn("Such a rule is always for that document's own party: its seller (its buyer for a sales "
                      "customer), named exactly as on that document", tools.RULE_SUBJECT_NOTE)
        self.assertIn("pass that same document as document and that party's tax ID (or its name when it has none) as "
                      "expect_party", tools.RULE_SUBJECT_NOTE)


class WrittenFactsTests(unittest.TestCase):
    """推送记录冻结的 Express 载荷 → 怎么写进去的（验收 F19）：现 / 赊按单据类型，来源照 doctype_src 一一对应。"""

    def setUp(self):
        self.pushed = _pushed_module()

    def test_each_source_maps_to_one_word_and_unknown_ones_are_left_out(self):
        expected = {"manual": "chosen", "remembered": "remembered", "task_default": "task_default",
                    "explicit": "document", "doc_type": "document_type", "profile": "supplier_profile",
                    "bank": "bank", "config_default": "default"}
        for source, word in expected.items():
            self.assertEqual(self.pushed.written({**CASH_PAYLOAD, "doctype_src": source})["payment_from"], word)
        self.assertNotIn("payment_from", self.pushed.written({**CASH_PAYLOAD, "doctype_src": "something_new"}))

    def test_the_account_says_where_it_came_from_and_older_records_leave_it_out(self):
        # 测试窗口第 2 轮：科目也要说清哪来的（载荷 account_source），一一对应；旧记录（笼统的 choice、没有这项）不给
        expected = {"chosen": "chosen", "remembered": "remembered", "task_default": "task_default",
                    "express_history": "express_history", "company_rule": "company_rule", "category_map": "matched",
                    "config_default": "default"}
        for source, word in expected.items():
            out = self.pushed.written({**CASH_PAYLOAD, "account_source": source})
            self.assertEqual((out["debit_account"], out["account_from"]), ("53-05-02-00", word))
        for source in ("choice", "", None, "something_new"):
            self.assertNotIn("account_from", self.pushed.written({**CASH_PAYLOAD, "account_source": source}))
        self.assertNotIn("account_from", self.pushed.written(CASH_PAYLOAD))
        sale = {"direction": "sales", "doctype": "IV", "items_account": "41-01-00-00", "account_source": "category_map"}
        self.assertEqual(self.pushed.written(sale), {"payment": "credit", "revenue_account": "41-01-00-00",
                                                     "account_from": "matched"})
        # 没有科目就不说科目的来源
        self.assertNotIn("account_from", self.pushed.written({**CASH_PAYLOAD, "items_account": "",
                                                              "account_source": "config_default"}))

    def test_sales_vat_handling_and_what_is_not_express(self):
        sale = {"direction": "sales", "doctype": "HS", "doctype_src": "bank", "items_account": "41-01-00-00"}
        self.assertEqual(self.pushed.written(sale),
                         {"payment": "cash", "payment_from": "bank", "revenue_account": "41-01-00-00"})
        self.assertEqual(self.pushed.written({**sale, "doctype": "IV", "doctype_src": "config_default"})["payment"],
                         "credit")
        self.assertEqual(self.pushed.written({**sale, "pos": {"transfers": []}, "doctype_src": "manual"})["payment_from"],
                         "pos_summary")
        expense = {**CASH_PAYLOAD, "doc_lane": "expense", "vat_amount": "0.00", "vat_capitalized": "7.00"}
        self.assertEqual(self.pushed.written(expense)["vat"], "added_to_cost")
        self.assertEqual(self.pushed.written({**CASH_PAYLOAD, "vat_amount": "0.00"})["vat"], "none")
        for payload in (None, {}, {"direction": "purchase", "doctype": "IV"}, {"direction": "x", "doctype": "HP"}):
            self.assertIsNone(self.pushed.written(payload))


def _history_row(name, direction, kind, subtotal, vat, total):
    fields = {"direction": direction, "document_type": kind, "subtotal": subtotal, "vat": vat}
    return {"name": name, "total_amount": total, "push_connection": "EXP1", "pages": json.dumps([{"fields": fields}])}


class ListAndRunsTests(unittest.TestCase):
    """单据列表：翻页、按连接 / 账套筛、每行带识别出的税前额与税额、按方向筛与 Decimal 合计；运行记录带推送统计。"""

    def setUp(self):
        history = types.ModuleType("pearnly_core.express_rules.contracts.history")
        history.primary_page_fields = lambda pages: (pages[0].get("fields") or {}) if pages else {}
        push = types.ModuleType("pearnly_core.express_rules.contracts.push")
        push.clean_tax_id = str  # 共用规则层 `push.field_clean` 顶上导入
        push.normalize_direction = lambda value: value if value in ("purchase", "sales") else None
        contracts = sys.modules.setdefault("pearnly_cowork.contracts", types.ModuleType("pearnly_cowork.contracts"))
        patcher = mock.patch.dict(sys.modules, {"pearnly_core.express_rules.contracts.history": history,
                                                "pearnly_core.express_rules.contracts.push": push})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name, module in (("history", history), ("push", push)):
            patcher = mock.patch.object(contracts, name, module, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        frappe.rows = [_history_row("D1", "purchase", "tax_invoice", "1,000.10", "70.00", "1,070.10"),
                       _history_row("D2", "sales", "tax_invoice", "500", "35", "535"),
                       _history_row("D3", "purchase", "credit_note", "100", "7", "107"),
                       _history_row("D4", "", "receipt", "10", "", "10"),
                       _history_row("D5", "purchase", "receipt", "200.20", None, "abc")]
        self.addCleanup(setattr, frappe, "rows", [])
        frappe.calls.clear()

    def test_pages_and_target_filters(self):
        out = json.loads(tools.list_documents({"offset": 2, "limit": 2, "connection": "EXP1",
                                               "account_set_key": "c:\\70exp\\t9"}))
        listed = frappe.calls[0]
        self.assertEqual((listed["limit_start"], listed["limit_page_length"]), (2, 2))
        self.assertEqual((listed["filters"]["push_connection"], listed["filters"]["push_account_set"]),
                         ("EXP1", "c:\\70exp\\t9"))
        self.assertEqual([d["name"] for d in out["documents"]], ["D3", "D4"])
        self.assertEqual((out["total"], out["next_offset"]), (5, 4))  # 这一页装满了才数总数
        self.assertEqual(frappe.calls[1]["fields"], [{"COUNT": "name", "as": "total"}])
        third = out["documents"][0]
        self.assertEqual((third["document_type"], third["direction"], third["subtotal"], third["vat"]),
                         ("credit_note", "purchase", "100", "7"))
        self.assertNotIn("pages", third)
        last = json.loads(tools.list_documents({"offset": 4, "limit": 2}))
        self.assertEqual(([d["name"] for d in last["documents"]], last["total"], last["next_offset"]), (["D5"], 5, None))

    def test_an_undeclared_direction_is_judged_like_the_push(self):
        """Cowork 代录真模型场景第 6 次（11-09）：本公司开出的销售票截图没声明方向，资料区分组与 CC 的单据列表都当成进项（「采购 4」）。
        票上没声明时按推送同一套判据：本方（工作空间）税号是卖方 → 销项、是买方 → 进项；判不出照旧空着。"""
        def resolve(flat, history, *, own_tax_id, account_tax_id):  # 判据本身另有测试（contracts.push）；这里核接线
            fields = flat["fields"]
            for anchor in (own_tax_id, account_tax_id):
                if anchor and fields.get("seller_tax") == anchor:
                    return "sales"
                if anchor and fields.get("buyer_tax") == anchor:
                    return "purchase"
            return None
        sys.modules["pearnly_core.express_rules.contracts.push"].resolve_account_direction = resolve
        own, other = "0105555000011", "0107536000633"
        sold = {"direction": "", "document_type": "tax_invoice", "seller_tax": own, "buyer_tax": other}
        bought = {"direction": "", "document_type": "tax_invoice", "seller_tax": other, "buyer_tax": own}
        frappe.rows = [{"name": "S1", "workspace": "W1", "push_connection": "EXP1", "pages": json.dumps([{"fields": sold}])},
                       {"name": "P1", "workspace": "W1", "push_connection": "EXP1", "pages": json.dumps([{"fields": bought}])},
                       _history_row("D4", "", "receipt", "10", "", "10")]
        taxes = {("Cowork Workspace", "W1"): own}
        with mock.patch.object(frappe.db, "get_value", lambda doctype, name, *a, **k: taxes.get((doctype, name), "")):
            out = json.loads(tools.list_documents({}))
            self.assertEqual({d["name"]: d["direction"] for d in out["documents"]}, {"S1": "sales", "P1": "purchase",
                                                                                     "D4": None})
            self.assertNotIn("workspace", out["documents"][0])
            self.assertEqual([d["name"] for d in json.loads(tools.list_documents({"direction": "sales"}))["documents"]],
                             ["S1"])

    def test_direction_and_totals_are_summed_with_decimal(self):
        out = json.loads(tools.list_documents({"direction": "purchase", "totals": True, "limit": 1}))
        self.assertEqual(([d["name"] for d in out["documents"]], out["total"], out["next_offset"]), (["D1"], 3, 1))
        self.assertEqual(out["without_direction"], 1)
        self.assertEqual(out["totals"]["documents"], {"count": 2, "subtotal": "1200.30", "vat": "70.00",
                                                      "total_amount": "1070.10",
                                                      "without_value": {"vat": 1, "total_amount": 1}})
        self.assertEqual(out["totals"]["credit_notes"], {"count": 1, "subtotal": "100.00", "vat": "7.00",
                                                         "total_amount": "107.00"})
        self.assertNotIn("complete", out)

    def test_only_the_newest_documents_are_scanned(self):
        with mock.patch.object(tools, "LIST_SCAN_MAX", 4), mock.patch.object(tools, "LIST_SCAN_PAGE", 2):
            out = json.loads(tools.list_documents({"totals": True}))
        self.assertEqual((out["total"], out["complete"]), (4, False))
        self.assertIn("newest 4", out["note"])

    def test_failed_and_search_are_filtered_after_reading(self):
        frappe.rows[1]["last_push_reason"] = "choice_needed:account"
        out = json.loads(tools.list_documents({"search": "Ice", "push_state": "failed"}))
        self.assertEqual([d["name"] for d in out["documents"]], ["D2"])
        # 筛选按库里的原值，交给模型的是按用户语言翻好的那句（同网页与结果表格）
        self.assertEqual(out["documents"][0]["last_push_reason"], "said:choice_needed:account")

    def test_a_choice_found_while_pushing_reaches_the_model_in_the_users_words(self):
        """测试机1 11-12：推送时才发现要人选，回包原样给「choice_needed:account,party」，模型照着把码说给用户。交给模型的原因换成
        用户语言的那句（同列单），要选的几类另给 choose；票上记的仍是原码（待处理页、代录按它认）。"""
        stopped = {"document": "D1", "status": "needs_choice", "reason": "choice_needed:account,party"}
        with mock.patch.object(tools, "_push_listed", lambda name, *a: dict(stopped)), \
                mock.patch.object(tools.direct_push, "permitted", lambda names: (list(names), [])):
            item = json.loads(tools.push_documents({"documents": ["D1"]}))["results"][0]
        self.assertEqual((item["status"], item["reason"], item["choose"]),
                         ("needs_choice", "said:choice_needed:account,party", ["account", "party"]))
        # 已经是话的（MR.ERP 菜单要选、账套没选）不再翻
        stopped.update(reason="account_set_not_chosen")
        with mock.patch.object(tools, "_push_listed", lambda name, *a: dict(stopped)), \
                mock.patch.object(tools.direct_push, "permitted", lambda names: (list(names), [])):
            item = json.loads(tools.push_documents({"documents": ["D1"]}))["results"][0]
        self.assertEqual((item["reason"], "choose" in item), ("account_set_not_chosen", False))

    def test_operator_task_reasons_reach_the_model_in_the_users_words(self):
        # express_operator_status 交给模型的原因（共用层 products.reason_text）：Cowork 声明的就是列单同一句话
        hooks = (ROOT / "apps/pearnly_cowork/pearnly_cowork/hooks.py").read_text(encoding="utf-8")
        self.assertIn('"reason_text": "pearnly_cowork.push.export_facts.reason_text",', hooks)

    def test_push_reasons_reach_the_model_in_the_users_words(self):
        # 存的是码或 10-12 前的旧英文原句（里面还是旧称）；交给模型前翻成用户语言，模型就不会照着说旧称
        frappe.rows[0]["last_push_reason"] = "push.companion_account_unreported"
        docs = json.loads(tools.list_documents({"limit": 2}))["documents"]
        self.assertEqual([d["last_push_reason"] for d in docs], ["said:push.companion_account_unreported", None])
        detail = tools._detail({"name": "D1", "last_push_reason": "document_policy_needed_transfer_slip",
                                "push_connection": "EXP1", "pages": []})
        self.assertEqual(detail["push_reason"], "said:document_policy_needed_transfer_slip")
        self.assertEqual(detail["handling_choice_needed"], "transfer_slip")  # 认码仍按原值
        # 永续库存账套的商品单没声明入账类型：这家公司选一次走库存 / 记费用（同一个工具，10-16）
        detail = tools._detail({"name": "D1", "last_push_reason": "posting_needs_review:perpetual",
                                "push_connection": "EXP1", "pages": []})
        self.assertEqual(detail["handling_choice_needed"], "goods_posting")
        schema = next(tool for tool in tools.TOOLS if tool["name"] == "cowork_choose_document_policy")["input_schema"]
        self.assertEqual(schema["properties"]["value"]["enum"], ["enter", "skip", "stock", "service", "current_book"])

    def test_two_account_sets_for_the_same_dates_ask_once_which_one_is_in_use(self):
        """用户 10-17：真有两份同期账套时按公司按这一组问一次哪份是现用的（同一个工具，值 current_book 带候选里的账套键）。
        第五轮后审查：停下的单与待处理当场换账套同一条 `pending_api.choose_account_set`（推往选的那份、推成了才记住），工具不另记、
        CC 不用再推；键算不出（只有一份、跨分店、认不出公司）不问；已经记住、不再停下的单只改记（`rechoose_current_book`，不推）。"""
        books = [{"key": "s:\\68exp\\a", "label": "A 2568"}, {"key": "s:\\69exp\\a", "label": "A 2569"}]
        shown, stopped, chosen, rechosen = {"books": books}, {"value": True}, [], []
        pending = types.SimpleNamespace(account_set_stop=lambda doc: stopped["value"],
                                        account_set_options=lambda doc: {"account_sets": list(shown["books"]),
                                                                         "current": ""},
                                        current_book_options=lambda doc: list(shown["books"]))
        keys = {item["key"] for item in books}

        def push_to_account_set(name, key):
            chosen.append((name, key))
            if key not in keys:
                return {"document": name, "status": "stale"}, {}
            if key.endswith("68exp\\a"):
                return {"document": name, "status": "failed", "reason": "account_match:period"}, {}
            return {"document": name, "status": "sent", "current_book": key, "settled": 2}, {}

        # 同组还停着的单按记住的那份接着判了几张（``settled``，2026-10-19 验收）：照实带回给 CC
        pending_api = types.SimpleNamespace(
            push_to_account_set=push_to_account_set,
            rechoose_current_book=lambda doc, key: rechosen.append((doc["name"], key)) or (
                {"current_book": key, "settled": 1} if key in keys else None))
        modules = {"pearnly_cowork.companies": types.SimpleNamespace(pending=pending),
                   "pearnly_cowork.companies.pending": pending,
                   "pearnly_cowork.assistant": types.SimpleNamespace(pending_api=pending_api),
                   "pearnly_cowork.assistant.pending_api": pending_api,
                   "pearnly_cowork.history.document_policy": types.SimpleNamespace(),
                   "pearnly_cowork.push.application.goods_posting": types.SimpleNamespace()}
        with mock.patch.dict(sys.modules, modules), \
                mock.patch.object(tools.storage, "read", lambda name: {
                    "name": name, "push_connection": "EXP1", "last_push_reason": "cowork.folder.account_set_ambiguous"}), \
                mock.patch.object(tools.storage, "project", lambda doc: doc, create=True), \
                mock.patch.object(tools, "_account_names", lambda cache, connection: {"s:\\other": ""}):
            detail = tools._detail({"name": "D1", "last_push_reason": "cowork.folder.account_set_ambiguous",
                                    "push_connection": "EXP1", "pages": []})
            self.assertEqual((detail["handling_choice_needed"], detail["current_book_options"]), ("current_book", books))
            # 自动推前判出多份同期（C 类，``book_many``）同样问
            detail = tools._detail({"name": "D1", "auto_class": "C", "auto_reasons": "book_many,amount_math",
                                    "push_connection": "EXP1", "pages": []})
            self.assertEqual(detail["handling_choice_needed"], "current_book")
            shown["books"] = []  # 键算不出：不问
            self.assertNotIn("handling_choice_needed", tools._detail({
                "name": "D1", "last_push_reason": "cowork.folder.account_set_ambiguous", "push_connection": "EXP1",
                "pages": []}))
            shown["books"] = books
            out = json.loads(tools.choose_document_policy({"document": "D1", "value": "current_book",
                                                           "account_set_key": "s:\\69exp\\a"}))
            group = {"count": 2, "account_set": "A 2569", "documents": [], "pushed": False}  # 名称同候选里的
            self.assertEqual(out, {"document": "D1", "status": "saved", "push_status": "sent",
                                   "current_book": "s:\\69exp\\a", "settled": 2, "same_group": group,
                                   "same_group_note": tools._same_group_note(group)})
            self.assertEqual(chosen, [("D1", "s:\\69exp\\a")])
            # 推不成：没记住，原因照实回
            out = json.loads(tools.choose_document_policy({"document": "D1", "value": "current_book",
                                                           "account_set_key": "s:\\68exp\\a"}))
            self.assertEqual(out, {"document": "D1", "status": "not_saved", "push_status": "failed",
                                   "reason": "account_match:period"})
            out = json.loads(tools.choose_document_policy({"document": "D1", "value": "current_book",
                                                           "account_set_key": "s:\\nope"}))
            self.assertEqual(out["status"], "not_saved")
            # 已经记住、不再停下的单：只改记，不推
            stopped["value"], chosen[:] = False, []
            out = json.loads(tools.choose_document_policy({"document": "D2", "value": "current_book",
                                                           "account_set_key": "s:\\68exp\\a"}))
            group = {"count": 1, "account_set": "s:\\68exp\\a", "documents": [], "pushed": False}  # 名称读不到：键
            self.assertEqual(out, {"document": "D2", "status": "saved", "current_book": "s:\\68exp\\a", "settled": 1,
                                   "same_group": group, "same_group_note": tools._same_group_note(group)})
            self.assertEqual((chosen, rechosen), ([], [("D2", "s:\\68exp\\a")]))
            out = json.loads(tools.choose_document_policy({"document": "D2", "value": "current_book",
                                                           "account_set_key": "s:\\nope"}))
            self.assertEqual(out["status"], "not_saved")
            # 审批卡片：问「设为现用账套」，预览写选的那份的名称，认不出的原样写键
            stopped["value"], shown["books"] = True, books
            tool = next(t for t in tools.TOOLS if t["name"] == "cowork_choose_document_policy")
            self.assertEqual(tool["ask_when"], {"account_set_key": "Set as the account set in use?"})
            rows = tools.preview_choose_document_policy({"document": "D1", "value": "current_book",
                                                         "account_set_key": "s:\\69exp\\a"})
            self.assertEqual([(row["field"], row["after"]) for row in rows], [("Account Set", "A 2569")])
            rows = tools.preview_choose_document_policy({"document": "D1", "value": "current_book",
                                                         "account_set_key": "s:\\other"})
            self.assertEqual([row["after"] for row in rows], ["s:\\other"])
        # 别的单不读账套目录（不导入 companies）
        self.assertNotIn("current_book_options", tools._detail({"name": "D1", "push_connection": "EXP1", "pages": []}))

    def test_entered_rows_say_how_they_were_written_without_the_record_name(self):
        # cowork_push_results（push_state success）：每张入账的票带 written，推送记录名只用来查、不给模型（验收 F19）
        frappe.rows[0].update(last_push_status="success", last_push_record="PR9")
        frappe.rows[1].update(last_push_status="failed", last_push_record="PR8")
        frappe.rows[2].update(last_push_status="success", last_push_record="PR7")  # 旧记录 / MR.ERP：查不到就不给
        asked = []
        cash = {"payment": "cash", "payment_from": "remembered", "debit_account": "53-05-02-00"}

        def written(records):
            asked.append(sorted(records))
            return {"PR9": cash}

        with mock.patch.object(tools.application, "written", written, create=True):
            docs = json.loads(tools.list_documents({"push_state": "success", "limit": 5}))["documents"]
        self.assertEqual(asked, [["PR7", "PR9"]])
        self.assertIn("last_push_record", frappe.calls[0]["fields"])
        self.assertEqual([d.get("written") for d in docs], [cash, None, None, None, None])
        self.assertFalse(any("last_push_record" in d for d in docs))
        description = next(t for t in tools.TOOLS if t["name"] == "cowork_push_results")["description"]
        self.assertIn("never ask the user to check Express", description)

    def test_pending_rows_waiting_for_express_to_close_say_so(self):
        # cowork_push_results（push_state pending）：在等 Express 关闭的那张带 waiting（现成那句）；一次查完，只问「录入中」的，
        # 票上的失败原因栏不动，推送记录名不给模型
        frappe.rows[0].update(last_push_status="pending", last_push_record="PR9")
        frappe.rows[1].update(last_push_status="pending", last_push_record="PR8")
        frappe.rows[2].update(last_push_status="manual", last_push_record="PR7", last_push_reason="X")
        asked = []

        def many(names, moment=None):
            asked.append(sorted(names))
            return {"PR9": datetime(2026, 11, 12, 3, 0, 0)}

        with mock.patch.object(sys.modules["pearnly_cowork.push.express_wait"], "many", many), \
                mock.patch.object(tools.application, "written", lambda records: {}, create=True):
            docs = json.loads(tools.list_documents({"push_state": "pending", "limit": 5}))["documents"]
        self.assertEqual(asked, [["PR8", "PR9"]])
        self.assertEqual([d.get("waiting") for d in docs], ["said:ACCOUNT_BUSY_LOCKED", None, None, None, None])
        self.assertEqual([d.get("last_push_status") for d in docs][:3], ["pending", "pending", "manual"])
        self.assertEqual((docs[0]["last_push_reason"], docs[2]["last_push_reason"]), (None, "said:X"))
        self.assertFalse(any("last_push_record" in d for d in docs))

    def test_the_detail_of_an_entered_document_says_how_it_was_written(self):
        # 复审 M1：用户问「这张是不是现金」CC 最常查详情；入账的带 written，没入账的不查，记录名不给
        cash = {"payment": "cash", "payment_from": "remembered", "debit_account": "53-05-02-00", "vat": "claimed"}
        asked = []

        def written(records):
            asked.append(list(records))
            return {"PR9": cash}

        with mock.patch.object(tools.application, "written", written, create=True):
            entered = tools._detail({"name": "D1", "last_push_status": "success", "last_push_record": "PR9",
                                     "push_connection": "EXP1", "pages": []})
            failed = tools._detail({"name": "D2", "last_push_status": "manual", "last_push_record": "PR8",
                                    "push_connection": "EXP1", "pages": []})
            older = tools._detail({"name": "D3", "last_push_status": "success", "last_push_record": "PR7",
                                   "push_connection": "EXP1", "pages": []})
        self.assertEqual(entered["written"], cash)
        self.assertNotIn("written", failed)
        self.assertNotIn("written", older)  # 旧记录 / MR.ERP：查不到就不给
        self.assertEqual(asked, [["PR9"], ["PR7"]])
        self.assertFalse(any("last_push_record" in out or "PR9" in json.dumps(out) for out in (entered, failed, older)))
        description = next(t for t in tools.TOOLS if t["name"] == "cowork_document_detail")["description"]
        self.assertIn("never ask the user to check Express", description)

    def test_entered_documents_carry_the_erp_number_and_cc_speaks_the_users_words(self):
        # 测试窗口第 3 轮：待处理页当场选完重推的票，CC 查详情时没有 Express 单号；写的是「元」；把 remembered 原样念出来、
        # 说完还叫人去 Express 看。written 带 docnum（服务端从推送记录取，见 PushOutcomeServiceTests），说明讲清这几条
        entered = {"payment": "credit", "payment_from": "chosen", "debit_account": "53-05-02-00", "docnum": "RR691015-004"}
        with mock.patch.object(tools.application, "written", lambda records: {"PR9": entered}, create=True):
            detail = tools._detail({"name": "D1", "last_push_status": "success", "last_push_record": "PR9",
                                    "push_connection": "EXP1", "pages": []})
        self.assertEqual(detail["written"]["docnum"], "RR691015-004")
        note = tools.WRITTEN_NOTE
        self.assertIn("written.docnum is the document number it got in the accounting program it went into "
                      "(Express, or MR.ERP for an MR.ERP account set)", note)
        self.assertNotIn("ERP document number", note)
        self.assertIn("An entered document is done: it is no longer on the pending page", note)
        self.assertIn("from the pending page or by a scheduled task", note)
        self.assertIn("never show the codes", note)
        self.assertIn("never end with a suggestion to check or confirm in Express", note)
        guidance = " ".join(tools.GUIDANCE)
        self.assertIn("Amounts in tool results are Thai baht", guidance)
        self.assertIn("never call it yuan", guidance)
        # 第 5 轮测试 8：程序按名字说（Express / MR.ERP），已入账的不指去待处理页 / 复核页
        self.assertIn("Call the accounting program by its name, Express or MR.ERP", guidance)
        self.assertIn("never suggest checking or changing it on the pending page or the review page", guidance)
        # 第 5 轮审查：CC 读到的工具说明与结果提示都按名字说 Express / MR.ERP，不留「the ERP」让 CC 照抄成「ใน ERP」
        # （只有「never say 'the ERP'」这条禁令本身带这个词）；改单说明不再叫人去那个程序改已入账的单
        said = " ".join([tool["description"] for tool in tools.TOOLS] + [tools.PUSH_QUEUED_NOTE, note, guidance])
        said = said.replace("'the ERP'", "").replace("'ERP'", "")
        for words in ("the ERP", "an ERP", "ERP's", "target ERP", "ERP document"):
            self.assertNotIn(words, said)
        edit = next(tool["description"] for tool in tools.TOOLS if tool["name"] == "cowork_edit_document")
        self.assertIn(tools.ENTERED_NOTE, edit)
        self.assertNotIn("only a person can change it", edit)
        self.assertIn("cowork_list_documents search set to its invoice number", guidance)

    def test_the_document_kind_choice_is_given_the_record_name(self):
        """第 7 批 B7（10-18 lab）：cowork_choose_document_policy 的 document 没写说明，CC 把类别名当单据交，两次都存不上。"""
        tool = next(t for t in tools.TOOLS if t["name"] == "cowork_choose_document_policy")
        described = tool["input_schema"]["properties"]["document"]["description"]
        self.assertIn("record name of the document whose push waits for this choice", described)
        self.assertIn("not the kind of document", described)

    def test_a_queued_push_is_never_called_entered(self):
        """第 7 批 B6（2026-10-18 lab）：录制机关着，新成员的单排队，CC 回「已录入「นิภา…」的收据……目前状态是已排队」，
        前后矛盾。排队的说明写明还没入账，回复开头也不说已录入。"""
        note = tools.PUSH_QUEUED_NOTE
        self.assertIn("Tell the user it is queued", note)
        self.assertIn("A queued document is not entered yet", note)
        self.assertIn("never say it was entered or recorded into Express or MR.ERP, not even at the start", note)

    def test_an_entered_document_that_cannot_be_changed_is_never_sent_to_express(self):
        """第 5 轮测试：让 CC 把已入账的 SD-6909-1010 改科目，它答改不了，又给「自己去 Express 改 HP690920-001，我再回读」
        的选项。F19 验收口径：不叫人去 Express（或 MR.ERP、待处理页、复核页）改已入账的单；只说明改不到，给单号、泰铢、
        当地时间；回读照常可以提。说明（GUIDANCE、WRITTEN_NOTE、改单 / 推送 / 回读）与改单、选项工具的结果提示同一口径。"""
        note = tools.ENTERED_NOTE
        for words in ("CC cannot change a document that is already entered into Express or MR.ERP",
                      "say plainly that it cannot be changed from here",
                      "docnum), amounts in baht and times in local time",
                      "Do not suggest, as an option or a next step, that the user changes it in Express or MR.ERP",
                      "nor offer to check it after they have",
                      "Offering a readback of that month (cowork_express_readback) to show what Express holds is fine"):
            self.assertIn(words, note)
        by_name = {tool["name"]: tool["description"] for tool in tools.TOOLS}
        self.assertIn(note, " ".join(tools.GUIDANCE))
        self.assertIn(note, tools.WRITTEN_NOTE)
        for name in ("cowork_edit_document", "cowork_push_documents", "cowork_document_detail", "cowork_push_results"):
            self.assertIn(note, by_name[name], name)
        # 说明文字（CC 读到的全部说明与结果提示）里不再有引导人去 Express / MR.ERP 改已入账单的写法
        said = " ".join(list(by_name.values()) + list(tools.GUIDANCE) + [tools.WRITTEN_NOTE, tools.ENTERED_RESULT,
                                                                         tools.PUSH_QUEUED_NOTE])
        said = said.replace(note, "").replace(tools.ENTERED_RESULT, "")
        for words in ("can only be changed by a person in Express", "changed by a person in Express",
                      "corrected a pushed document in Express", "read it back afterwards",
                      "change it in Express", "change it in MR.ERP", "fix it in Express", "correct it in Express",
                      "edit it in Express", "then read back", "then read it back"):
            self.assertNotIn(words, said)
        self.assertNotRegex(said, r"(?i)(change|correct|fix|edit)[^.]{0,60}\bin (Express|MR\.ERP)[^.]{0,60}(then|and)"
                                  r"[^.]{0,30}read")
        self.assertIn("do not suggest changing it in Express or MR.ERP", tools.ENTERED_RESULT)
        # 结果提示：已入账的单改了 Pearnly 里的记录时带上 entered_note；没入账的不带
        self.assertEqual(tools._entered_note("success"), {"entered_note": tools.ENTERED_RESULT})
        for status in (None, "", "pending", "failed", "manual"):
            self.assertEqual(tools._entered_note(status), {})
        source = (ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/tools.py").read_text(encoding="utf-8")
        self.assertIn('return _json({"status": "saved", **out, **_entered_note(out.get("push_status"))})', source)

    def test_entered_documents_are_never_sent_anywhere_to_be_changed_in_any_language(self):
        """第 6 轮测试：改已入账的 SD-6909-1010 科目，CC 说了改不了、给了单号泰铢时间，最后一句仍是「ถ้าต้องการให้ใบนี้ลงบัญชี
        53-05-28-00 ต้องแก้ใน Express โดยตรง」（条件句：要记到那个科目就得在 Express 里直接改）。说明里点明：条件句、收尾句同样
        不许说「需要 / 可以在 Express（或任何地方）改」，不指引去任何地方、任何人改；三种语言各给反例；可以提议把以后的同类单记成
        规则（存规则要用户允许）。只检查给模型的说明，不做输出过滤。"""
        note = tools.ENTERED_NOTE
        for words in ("Never say either that it needs to be, has to be or can be changed in Express or MR.ERP or anywhere else",
                      "not even as a condition or a closing sentence",
                      "'if you want it under account X, it has to be changed in Express directly' is just as wrong",
                      "never point to any place, program, page or person to change it",
                      "That holds in every language",
                      "nothing like '" + "ต้องแก้ใน Express โดยตรง" + "' or '" + "ไปแก้ใน Express" + "' in Thai",
                      "nothing like '" + "需要在 Express 里直接改" + "' or '" + "去 Express 改" + "' in Chinese",
                      "What you may offer instead is to save a rule so that later documents of the same kind go the way "
                      "the user wants (cowork_company_choice_save for the whole company; the user allows it first)"):
            self.assertIn(words, note)
        # 存规则的工具确实要用户「允许」
        company = (ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/company_tools.py").read_text(encoding="utf-8")
        save = company.split('{"name": "cowork_company_choice_save"', 1)[1].split('{"name": ', 1)[0]
        self.assertIn('"approval": True,', save)
        # 改单工具的说明、结果提示与总说明都带同一口径
        by_name = {tool["name"]: tool["description"] for tool in tools.TOOLS}
        self.assertIn(note, by_name["cowork_edit_document"])
        self.assertIn(note, " ".join(tools.GUIDANCE))
        result = tools.ENTERED_RESULT
        for words in ("Never say it needs to be or can be changed in Express, MR.ERP or anywhere else",
                      "not even as a condition or a closing sentence, in any language",
                      "You may offer to save a rule for later documents of the same kind (cowork_company_choice_save; "
                      "the user allows it first)"):
            self.assertIn(words, result)
        self.assertEqual(tools._entered_note("success"), {"entered_note": result})

    def test_runs_and_tasks_carry_results(self):
        run = {"name": "RUN1", "trigger": "schedule", "found": 3, "results": {"entered": 2, "attention": 1, "moving": 0},
               "states": {"done": 3}}
        task = {"name": "R1", "defaults": {"vat": "claim"}, "remind": 1, "include_existing": 1, "waiting": 5,
                "remind_times": [{"days_before": 1, "time": "08:00"}],
                "waiting_partial": True, "rule_owner": "x@example.com"}
        with mock.patch.object(tools.rules, "runs", lambda name: {"rule": {"name": name}, "runs": [run]}), \
                mock.patch.object(tools.rules, "listing", lambda: {"rules": [task]}):
            runs = json.loads(tools.folder_task_runs({"task": "R1"}))["runs"][0]
            listed = json.loads(tools.folder_tasks({}))["tasks"][0]
        self.assertEqual((runs["results"], runs["states"]), (run["results"], run["states"]))
        self.assertNotIn("name", runs)
        keys = ("defaults", "remind", "remind_times", "include_existing", "waiting", "waiting_partial")
        self.assertEqual({key: listed[key] for key in keys}, {key: task[key] for key in keys})
        self.assertNotIn("rule_owner", listed)

    def test_a_task_with_documents_waiting_for_express_to_close_says_so_in_its_results(self):
        # cowork_folder_tasks：任务还有在路上的票、而它写往的账套此刻在等 Express 关闭 → 结果里另带 waiting（现成那句）。
        # 读的时候算（任务服务给的结果有缓存，不往里写）；同一连接同一账套只问一次；没有在路上的、MR.ERP 的不问；
        # 其余字段（含任务上原有的 waiting：文件夹里还没处理的文件数）不变，不算进 attention
        def task(name, moving, **more):
            return {"name": name, "adapter": "express", "connection": "EXP1", "account_set_key": "S:\\69EXP\\69SINCER",
                    "remind": 0, "waiting": 3, "results": {"entered": 4, "attention": 1, "moving": moving}, **more}

        listed = [task("R1", 2), task("R2", 1, account_set_key="s:/69exp/69sincer/"), task("R3", 0),
                  task("R4", 1, adapter="mrerp"), task("R5", 1, account_set_key="S:\\69EXP\\DEMO01"),
                  task("R6", 1, account_set_key="S:\\69EXP\\DEMO01"), {"name": "R7", "remind": 0}]
        listed[5]["results"]["account_sets"] = [{"account_set_key": "S:\\70EXP\\70SINCER", "account_label": "70", "tickets": 1}]
        before = json.loads(json.dumps(listed))
        asked = []

        def account(connection, account_key, moment=None):
            asked.append((connection, account_key))
            return account_key in ("s:\\69exp\\69sincer", "s:\\70exp\\70sincer")

        with mock.patch.object(sys.modules["pearnly_cowork.push.express_wait"], "account", account), \
                mock.patch.object(tools.rules, "listing", lambda: {"rules": listed}):
            out = {row["name"]: row for row in json.loads(tools.folder_tasks({}))["tasks"]}
        self.assertEqual(asked, [("EXP1", "s:\\69exp\\69sincer"), ("EXP1", "s:\\69exp\\demo01"),
                                 ("EXP1", "s:\\70exp\\70sincer")])
        self.assertEqual({name: (row["results"] or {}).get("waiting") for name, row in out.items()},
                         {"R1": "said:ACCOUNT_BUSY_LOCKED", "R2": "said:ACCOUNT_BUSY_LOCKED", "R3": None, "R4": None,
                          "R5": None, "R6": "said:ACCOUNT_BUSY_LOCKED", "R7": None})
        self.assertEqual(out["R1"]["results"], {"entered": 4, "attention": 1, "moving": 2,
                                                "waiting": "said:ACCOUNT_BUSY_LOCKED"})
        self.assertEqual((out["R1"]["waiting"], out["R3"]["results"]), (3, before[2]["results"]))
        self.assertEqual(listed, before)   # 任务服务给的（缓存里的）结果不被改写
        description = next(t for t in tools.TOOLS if t["name"] == "cowork_folder_tasks")["description"]
        self.assertIn("results.waiting", description)
        self.assertIn(tools.EXPRESS_WAIT_NOTE, description)

    def test_reminder_times_are_only_given_when_the_reminder_is_on(self):
        """2026-10-13 测试机：任务服务关着提醒也回生效的时刻（默认前一天 08:00、14:00），CC 把 remind=0 的任务说成
        提醒开着。列表、保存（单个 / 批量）、开关的结果都只在提醒开着时给时刻。"""
        times = [{"days_before": 1, "time": "08:00"}, {"days_before": 1, "time": "14:00"}]
        off = {"name": "R2", "title": "Bills", "enabled": 1, "remind": 0, "remind_times": times, "defaults": {}}
        on = {**off, "name": "R3", "remind": 1}
        with mock.patch.object(tools.rules, "listing", lambda: {"rules": [off, on]}):
            listed = json.loads(tools.folder_tasks({}))["tasks"]
        self.assertEqual([(row["remind"], "remind_times" in row) for row in listed], [(0, False), (1, True)])
        with mock.patch.object(tools.rules, "save", lambda values, cc_session=None: dict(off), create=True):
            saved = json.loads(tools.save_folder_task({"name": "R2", "title": "Bills"}))
        self.assertEqual((saved["remind"], "remind_times" in saved), (0, False))
        with mock.patch.object(tools.rules, "save_many", lambda values, cc_session=None: {"saved": [dict(off), dict(on)]},
                               create=True), mock.patch.object(tools, "_task_rows", lambda items: {}):
            batch = json.loads(tools.save_folder_tasks({"tasks": [{"name": "R2"}, {"name": "R3"}]}))["tasks"]
        self.assertEqual([(row["remind"], row.get("remind_times")) for row in batch], [(0, None), (1, times)])
        with mock.patch.object(tools.rules, "set_enabled", lambda name, enabled=None, remind=None, cc_session=None:
                               dict(off), create=True):
            switched = json.loads(tools.set_folder_task_enabled({"task": "R2", "remind": False}))
        self.assertEqual(switched, {"status": "saved", "task": "R2", "enabled": 1, "remind": 0})


class WaitingDocumentTests(unittest.TestCase):
    """2026-10-13 录屏（testcowork，泰文界面）：问「卡住的票，给我看第一张」，CC 先挑了已推送成功的 ABB6909-00007（ดาวเหนือ）。
    原因：「等复核」按 DocType 的草稿标记 staged 筛，可录入没有「确认」这一步，推送成功的票也一直是草稿；列表行还带着
    staged=1 与识别完整度 pending。现在「等着录入」按推送状态：没推过或推送失败，推送成功、在途的都不算。"""

    def setUp(self):
        frappe.calls.clear()

    def test_waiting_means_not_entered_yet_and_never_pushed_successfully(self):
        tools.list_documents({"push_state": "waiting"})
        call = frappe.calls[-1]
        self.assertEqual(call["filters"]["last_push_status"], ["not in", ["pending", "success"]])
        self.assertNotIn("staged", call["filters"])
        self.assertIsNone(call["or_filters"])
        # 与搜索一起用：搜索是 or 那组，「等着录入」仍是并列的条件，推送成功的照样排除
        tools.list_documents({"push_state": "waiting", "search": "ดาวเหนือ"})
        call = frappe.calls[-1]
        self.assertEqual(call["filters"]["last_push_status"], ["not in", ["pending", "success"]])
        self.assertIn(["seller_name", "like", "%ดาวเหนือ%"], call["or_filters"])

    def test_the_old_waiting_review_flag_from_open_chats_means_the_same(self):
        tools.list_documents({"waiting_review": True})
        self.assertEqual(frappe.calls[-1]["filters"], {"last_push_status": ["not in", ["pending", "success"]], "guide_rejected": 0})
        tools.list_documents({"waiting_review": False})
        self.assertEqual(frappe.calls[-1]["filters"], {})  # 旧的「已完成（非草稿）」没有对应的意思：不再按草稿筛

    def test_rows_do_not_carry_flags_that_read_as_waiting(self):
        tools.list_documents({})
        fields = frappe.calls[-1]["fields"]
        for hidden in ("staged", "quality_status"):
            self.assertNotIn(hidden, fields)
        for shown in ("last_push_status", "last_push_reason", "last_pushed_at"):
            self.assertIn(shown, fields)

    def test_descriptions_say_what_waiting_means(self):
        declared = {tool["name"]: tool for tool in tools.TOOLS}
        listing = declared["cowork_list_documents"]
        properties = listing["input_schema"]["properties"]
        self.assertIn("waiting", properties["push_state"]["enum"])
        self.assertNotIn("waiting_review", properties)
        self.assertIn("waiting = not in Express or MR.ERP yet: never pushed or the push failed", listing["description"])
        self.assertIn("pushed successfully or on its way is never waiting", listing["description"])
        self.assertNotIn("waiting for review", listing["description"])
        self.assertIn("push_state waiting in cowork_list_documents", declared["cowork_push_results"]["description"])


def _filed_row(name, connection, account_set):
    return {"name": name, "push_connection": connection, "push_account_set": account_set,
            "last_push_status": "success", "pages": json.dumps([{"fields": {"direction": "purchase"}}])}


class ConversationDocumentsTests(unittest.TestCase):
    """11-10 线上压测 S1：10 月的公司对话里放 6–7 月的 4 份 PDF、识别出 90 张，再问「到哪了」，CC 按对话月份筛日期，说「查不到」。
    ``this_conversation`` 只列本对话附件识别出的单（各次重试、代录放进输入框交给任务的那份都算），不加日期、不按公司账套筛。"""

    def setUp(self):
        chat = types.ModuleType("pearnly_core.assistant.files")
        chat.attachments = lambda: [{"file_id": "file_a", "filename": "june.pdf"}, {"file_id": "file_b", "filename": "july.pdf"},
                                    {"file_id": "file_t", "filename": "page.png", "origin": "tool"}]
        chat.taken = lambda fid: "B-TASK" if fid == "file_b" else ""
        chat.operator_refused = lambda: ""
        self.asked = []
        ocr = types.SimpleNamespace(detail=lambda batch: {"history_records": {"B-A": ["D1", "D2"], "B-A2": ["D3"],
                                                                              "B-TASK": ["D4"]}.get(batch, [])})
        batches = [{"name": "B-A", "request_key": "assistant:file_a"}, {"name": "B-A2", "request_key": "assistant:file_a:2"},
                   {"name": "B-X", "request_key": "assistant:file_x"}]

        def get_all(doctype, filters=None, **kwargs):
            self.asked.append((doctype, filters))
            keys = set((filters or {}).get("request_key", ["in", []])[1])
            return [row["name"] for row in batches if row["request_key"] in keys]

        access = types.ModuleType("pearnly_cowork.ocr.execution.access")
        access.DOCTYPE = "Cowork OCR Batch"
        execution = types.ModuleType("pearnly_cowork.ocr.execution")
        execution.access = access
        patches = [mock.patch.dict(sys.modules, {"pearnly_core.assistant.files": chat,
                                                 "pearnly_cowork.ocr": types.ModuleType("pearnly_cowork.ocr"),
                                                 "pearnly_cowork.ocr.execution": execution,
                                                 "pearnly_cowork.ocr.execution.access": access}),
                   mock.patch.object(sys.modules["pearnly_core.assistant"], "files", chat, create=True),
                   mock.patch.object(tools, "_recognition", lambda: ocr),
                   mock.patch.object(frappe, "get_all", get_all, create=True),
                   mock.patch.object(tools, "_company_scope", lambda *a, **k: self.fail("this_conversation is not company-scoped"))]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        frappe.rows = [_filed_row("D1", "EXP1", ""), _filed_row("D2", "EXP1", ""), _filed_row("D3", "EXP1", ""),
                       _filed_row("D4", "EXP1", "")]
        self.addCleanup(setattr, frappe, "rows", [])
        frappe.calls.clear()
        frappe.local.pearnly_assistant = {"session_id": "sesn_1"}
        self.addCleanup(setattr, frappe.local, "pearnly_assistant", None)

    def test_documents_recognized_in_this_conversation_are_found_whatever_their_date(self):
        out = json.loads(tools.list_documents({"this_conversation": True}))
        filters = frappe.calls[0]["filters"]
        self.assertEqual(filters["name"], ["in", ["D1", "D2", "D3", "D4"]])
        self.assertNotIn("invoice_date", filters)
        self.assertEqual(self.asked[0][1]["actor"], frappe.session.user)  # 只看本人的识别批次
        self.assertNotIn("assistant:file_t", self.asked[0][1]["request_key"][1])  # 工具生成的文件不是票
        self.assertEqual(out["scope"], {"this_conversation": True})
        declared = next(t for t in tools.TOOLS if t["name"] == "cowork_list_documents")
        self.assertIn("this_conversation", declared["input_schema"]["properties"])
        self.assertIn("never filter them by the work month", declared["description"])

    def test_more_than_five_hundred_documents_are_all_found(self):
        # 限制整改 M29：原来只取前 500 张、不说
        many = [f"M{n}" for n in range(620)]
        with mock.patch.object(tools, "_recognition", lambda: types.SimpleNamespace(detail=lambda batch: {
                "history_records": many if batch == "B-A" else []})):
            self.assertEqual(tools._conversation_documents(), many)

    def test_nothing_recognized_here_lists_nothing(self):
        frappe.calls.clear()
        with mock.patch.object(tools, "_recognition", lambda: types.SimpleNamespace(detail=lambda batch: {})):
            out = json.loads(tools.list_documents({"this_conversation": True}))
        self.assertEqual((out["documents"], out["total"]), ([], 0))


class CompanyScopeTests(unittest.TestCase):
    """2026-10-15 测试机：在公司主档「T.8 ซินเซียร์ไอซ์」的 9 月对话里问「这个月哪些单进了 Express」，CC 调 cowork_list_documents
    没带账套，答出整个工作空间 9 月推送的 128 张（别家三份账套的）。公司对话里不带账套 / 连接 / 公司的调用，服务端默认只取
    这家的账套（`company_tools.default_scope` 给），all_companies 放开；没挂公司、点了账套的照旧。"""

    SETS = [{"connection": "EXP1", "key": "s:\\69exp\\69sincer", "branch": "00000"},
            {"connection": "EXP1", "key": "s:\\68exp\\68sincer", "branch": "00000"},
            {"connection": "EXP1", "key": "s:\\69exp\\69sincer01", "branch": "00001"}]
    SCOPE = {"company": "T.8", "company_id": "CO-1", "conversation_company": True, "account_sets": 3}

    def setUp(self):
        history = types.ModuleType("pearnly_core.express_rules.contracts.history")
        history.primary_page_fields = lambda pages: (pages[0].get("fields") or {}) if pages else {}
        push = types.ModuleType("pearnly_core.express_rules.contracts.push")
        push.clean_tax_id = str  # 共用规则层 `push.field_clean` 顶上导入
        push.normalize_direction = lambda value: value if value in ("purchase", "sales") else None
        contracts = sys.modules.setdefault("pearnly_cowork.contracts", types.ModuleType("pearnly_cowork.contracts"))
        self.asked = []
        self.answer = None
        company_tools = types.ModuleType("pearnly_cowork.assistant.company_tools")
        company_tools.default_scope = lambda tool_input: self.asked.append(dict(tool_input)) or self.answer
        package = types.ModuleType("pearnly_cowork.assistant")
        package.company_tools = company_tools
        patcher = mock.patch.dict(sys.modules, {"pearnly_core.express_rules.contracts.history": history,
                                                "pearnly_core.express_rules.contracts.push": push,
                                                "pearnly_cowork.assistant": package,
                                                "pearnly_cowork.assistant.company_tools": company_tools})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name, module in (("history", history), ("push", push)):
            patcher = mock.patch.object(contracts, name, module, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        frappe.rows = [_filed_row("D1", "EXP1", "S:\\69EXP\\69SINCER"), _filed_row("D2", "EXP1", "S:\\69EXP\\DEMO01"),
                       _filed_row("D3", "EXP1", "S:\\69EXP\\69SINCER01")]
        self.addCleanup(setattr, frappe, "rows", [])
        frappe.calls.clear()
        frappe.grouped.clear()
        frappe.local.pearnly_assistant = {"session_id": "sesn_1"}
        self.addCleanup(setattr, frappe.local, "pearnly_assistant", None)

    def test_a_company_conversation_only_sees_that_companys_account_sets(self):
        self.answer = {"scope": dict(self.SCOPE), "sets": [dict(item) for item in self.SETS]}
        out = json.loads(tools.list_documents({"push_state": "success", "invoice_date_from": "2026-09-01",
                                               "invoice_date_to": "2026-09-30"}))
        filters = frappe.calls[0]["filters"]
        self.assertEqual(filters["push_connection"], ["in", ["EXP1"]])
        # 两个年度、两个分店的账套都在
        self.assertEqual(filters["push_account_set"], ["in", sorted(item["key"] for item in self.SETS)])
        self.assertEqual(filters["invoice_date"], ["between", ["2026-09-01", "2026-09-30"]])
        self.assertEqual(out["scope"], self.SCOPE)
        # 各账套几张也只在这家的账套里数
        self.assertTrue(frappe.grouped)
        for call in frappe.grouped:
            self.assertEqual(call["filters"]["push_account_set"], ["in", sorted(item["key"] for item in self.SETS)])
        # 推送结果是同一个处理函数，同样带上范围
        frappe.calls.clear()
        json.loads(tools.list_documents({"push_state": "failed"}))
        self.assertEqual(frappe.calls[0]["filters"]["push_connection"], ["in", ["EXP1"]])

    def test_a_work_branch_narrows_to_its_account_sets(self):
        branch = [item for item in self.SETS if item["branch"] == "00001"]
        self.answer = {"scope": {**self.SCOPE, "account_sets": 1, "branch": "00001"}, "sets": branch}
        out = json.loads(tools.list_documents({}))
        self.assertEqual(frappe.calls[0]["filters"]["push_account_set"], ["in", ["s:\\69exp\\69sincer01"]])
        self.assertEqual(out["scope"]["branch"], "00001")

    def test_all_companies_lifts_the_default_and_answers_company_by_company(self):
        self.answer = {"scope": {"all_companies": True}, "sets": None}
        out = json.loads(tools.list_documents({"all_companies": True, "push_state": "success"}))
        filters = frappe.calls[0]["filters"]
        self.assertNotIn("push_connection", filters)
        self.assertNotIn("push_account_set", filters)
        self.assertEqual(out["scope"], {"all_companies": True})
        self.assertEqual({row["account_set_key"] for row in out["by_account_set"]},
                         {row["push_account_set"] for row in frappe.rows})  # 逐家列

    def test_an_account_set_the_call_names_is_not_overridden(self):
        self.answer = {"scope": dict(self.SCOPE), "sets": [dict(item) for item in self.SETS]}
        out = json.loads(tools.list_documents({"connection": "EXP1", "account_set_key": "S:\\69EXP\\DEMO01"}))
        self.assertEqual(self.asked, [])
        self.assertEqual((frappe.calls[0]["filters"]["push_connection"], frappe.calls[0]["filters"]["push_account_set"]),
                         ("EXP1", "S:\\69EXP\\DEMO01"))
        self.assertNotIn("scope", out)

    def test_a_connection_alone_does_not_lift_the_company_scope(self):
        # 2026-10-15 测试机：模型把说明里的连接照抄进来，旧代码因此不按公司筛，列出了别家 128 张
        self.answer = {"scope": dict(self.SCOPE), "sets": [{"connection": "EXP1", "key": "s:\\69exp\\69sincer"},
                                                           {"connection": "EXP2", "key": "s:\\69exp\\demo01"}]}
        out = json.loads(tools.list_documents({"connection": "EXP1", "push_state": "success"}))
        self.assertEqual(len(self.asked), 1)
        filters = frappe.calls[0]["filters"]
        self.assertEqual((filters["push_connection"], filters["push_account_set"]), (["in", ["EXP1"]], ["in", ["s:\\69exp\\69sincer"]]))
        self.assertEqual(out["scope"], self.SCOPE)
        # 这家在点的连接上没有账套：回空，不放开
        frappe.calls.clear()
        out = json.loads(tools.list_documents({"connection": "EXP9", "push_state": "success"}))
        self.assertEqual((out["count"], frappe.calls), (0, []))

    def test_outside_a_company_conversation_nothing_changes(self):
        frappe.local.pearnly_assistant = None
        out = json.loads(tools.list_documents({"push_state": "success"}))
        self.assertEqual(self.asked, [])  # 不在 CC 对话里：不碰主档
        self.assertEqual(frappe.calls[0]["filters"], {"last_push_status": "success"})
        self.assertNotIn("scope", out)
        frappe.local.pearnly_assistant = {"session_id": "sesn_2"}
        self.answer = None  # 对话没挂公司
        frappe.calls.clear()
        out = json.loads(tools.list_documents({"push_state": "success"}))
        self.assertEqual(frappe.calls[0]["filters"], {"last_push_status": "success"})
        self.assertNotIn("scope", out)
        self.assertEqual(len(out["by_account_set"]), 3)

    def test_sets_on_two_connections_are_matched_pair_by_pair(self):
        # 两条连接上的账套不一样：两列分别筛会多圈进 EXP1 上的 DEMO01（它的键在 EXP2 上属于这家），取回后逐对核对
        frappe.rows.append(_filed_row("D4", "EXP2", "S:\\69EXP\\DEMO01"))
        self.answer = {"scope": dict(self.SCOPE), "sets": [{"connection": "EXP1", "key": "s:\\69exp\\69sincer"},
                                                           {"connection": "EXP2", "key": "s:\\69exp\\demo01"}]}
        out = json.loads(tools.list_documents({}))
        self.assertEqual([row["name"] for row in out["documents"]], ["D1", "D4"])
        self.assertEqual(out["total"], 2)
        self.assertEqual({(row["connection"], row["account_set_key"]) for row in out["by_account_set"]},
                         {("EXP1", "S:\\69EXP\\69SINCER"), ("EXP2", "S:\\69EXP\\DEMO01")})

    def test_a_company_without_account_sets_lists_nothing_and_a_wrong_company_fails(self):
        self.answer = {"scope": {**self.SCOPE, "account_sets": 0}, "sets": []}
        out = json.loads(tools.list_documents({}))
        self.assertEqual((out["documents"], out["total"], out["scope"]["account_sets"]), ([], 0, 0))
        self.assertEqual(frappe.calls, [])
        self.answer = {"failed": "unknown company: pass an id from cowork_companies"}
        self.assertEqual(json.loads(tools.list_documents({"company": "nope"}))["status"], "failed")
        frappe.local.pearnly_assistant = None
        self.asked.clear()
        tools.list_documents({"company": "CO-2"})  # 没挂公司也能点名查一家
        self.assertEqual(self.asked, [{"company": "CO-2"}])

    def test_scheduled_tasks_follow_the_same_scope(self):
        rules = [{"name": "R1", "connection": "EXP1", "account_set_key": "S:\\69EXP\\69SINCER", "remind": 0},
                 {"name": "R2", "connection": "EXP1", "account_set_key": "S:\\69EXP\\DEMO01", "remind": 0}]
        self.answer = {"scope": dict(self.SCOPE), "sets": [dict(item) for item in self.SETS]}
        with mock.patch.object(tools.rules, "listing", lambda: {"rules": [dict(row) for row in rules]}):
            out = json.loads(tools.folder_tasks({}))
            self.assertEqual(([task["name"] for task in out["tasks"]], out["scope"]), (["R1"], self.SCOPE))
            self.answer = {"scope": {"all_companies": True}, "sets": None}
            out = json.loads(tools.folder_tasks({"all_companies": True}))
            self.assertEqual([task["name"] for task in out["tasks"]], ["R1", "R2"])
            frappe.local.pearnly_assistant = None
            out = json.loads(tools.folder_tasks({}))
            self.assertEqual(([task["name"] for task in out["tasks"]], "scope" in out), (["R1", "R2"], False))

    def test_a_task_of_another_company_is_not_run_switched_deleted_or_read_from_here(self):
        """A 线 11-15（P3 盘点）：公司对话里给出别家公司的任务名，运行 / 启停 / 删除 / 看运行记录都拒，回「这是 X 公司的任务」，
        不碰任务服务；判据同保存任务（`_task_scope`）。不在 CC 对话里（网页由人点）照旧。"""
        rules = [{"name": "R1", "title": "Mine", "connection": "EXP1", "account_set_key": "S:\\69EXP\\69SINCER",
                  "company": "CO-1", "enabled": 1, "remind": 0},
                 {"name": "R2", "title": "Theirs", "connection": "EXP1", "account_set_key": "S:\\69EXP\\DEMO01",
                  "company": "CO-9", "enabled": 1, "remind": 0}]
        touched = []
        scoped = lambda values: None if values["account_set_key"].endswith("69SINCER") else {
            "reason": "not_this_company_book"}
        stub = types.SimpleNamespace(
            listing=lambda: {"rules": [dict(row) for row in rules]},
            run_now=lambda name: touched.append(("run", name)) or {"name": name, "title": name},
            runs=lambda name: touched.append(("runs", name)) or {"rule": {"name": name}, "runs": []},
            set_enabled=lambda name, enabled=None, **kw: touched.append(("switch", name)) or {"name": name, "enabled": enabled},
            delete=lambda names: touched.append(("delete", json.loads(names))) or {"deleted": len(json.loads(names))})
        titles = {"CO-9": "บริษัท อื่น จำกัด"}
        with mock.patch.object(tools, "rules", stub), mock.patch.object(tools, "_task_scope", scoped), \
                mock.patch.object(frappe.db, "get_value", lambda doctype, name, field=None, *a, **k: titles.get(name),
                                  create=True), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True):
            calls = [(tools.run_folder_task, {"task": "R2"}), (tools.folder_task_runs, {"task": "R2"}),
                     (tools.set_folder_task_enabled, {"task": "R2", "enabled": 0}),
                     (tools.set_folder_tasks_enabled, {"tasks": [{"task": "R1", "enabled": 0}, {"task": "R2", "enabled": 0}]}),
                     (tools.delete_folder_tasks, {"tasks": ["R1", "R2"]})]
            for handler, given in calls:
                out = json.loads(handler(given))
                self.assertEqual((out["status"], out["reason"], out["task"], out["task_company"]),
                                 ("refused", "not_this_company_task", "R2", "บริษัท อื่น จำกัด"), handler.__name__)
            self.assertEqual(touched, [])  # 一个都没动（批量里有一个别家的整批不做）
            # 「允许」卡片之前就拒（不出卡片）；本公司的照常出卡片
            self.assertEqual(json.loads(tools.folder_task_company_refusal({"task": "R2"}))["reason"], "not_this_company_task")
            self.assertIsNone(tools.folder_task_company_refusal({"task": "R1"}))
            self.assertIsNone(tools.folder_task_company_refusal({"tasks": ["R1"]}))
            self.assertEqual(json.loads(tools.run_folder_task({"task": "R1"}))["task"], "R1")
            self.assertEqual(touched, [("run", "R1")])
            # 没归公司的对话（主会话 11-16「要人定的事问用户、别拒绝」）：用户有多家公司时不拒，先问是哪家（不出卡片、不碰任务）；
            # 只有一家时按那家判，是那家的照常出卡片、别家的照样拒；看运行记录照旧可以
            scope = sys.modules["pearnly_cowork.assistant.write_scope"]
            with mock.patch.object(tools, "_task_scope", lambda values: {"reason": "no_company"}):
                out = json.loads(tools.folder_task_company_refusal({"task": "R1"}))
                self.assertEqual((out["status"], out["reason"], out["task"]), ("needs_company", "no_company", "R1"))
                self.assertIn("Ask the user", out["note"])
                self.assertEqual(json.loads(tools.run_folder_task({"task": "R1"}))["status"], "needs_company")
                self.assertEqual(touched, [("run", "R1")])
                json.loads(tools.folder_task_runs({"task": "R1"}))
                self.assertEqual(touched[-1], ("runs", "R1"))
                only = lambda connection, key, company=None, whole_company=False, **kw: None if (
                    company == "CO-1" and key.endswith("69SINCER")) else {"reason": "not_this_company_book"}
                with mock.patch.object(scope, "only_company", lambda: "CO-1"), mock.patch.object(scope, "check", only):
                    self.assertIsNone(tools.folder_task_company_refusal({"task": "R1"}))
                    out = json.loads(tools.folder_task_company_refusal({"task": "R2"}))
                    self.assertEqual((out["reason"], out["task_company"]), ("not_this_company_task", "บริษัท อื่น จำกัด"))
            frappe.local.pearnly_assistant = None  # 网页由人点：不经这里限
            json.loads(tools.run_folder_task({"task": "R2"}))
            self.assertEqual(touched[-1], ("run", "R2"))
        declared = {tool["name"]: tool for tool in tools.TOOLS}
        for name in ("cowork_run_folder_task", "cowork_set_folder_task_enabled", "cowork_set_folder_tasks_enabled",
                     "cowork_delete_folder_tasks"):
            self.assertEqual(declared[name]["refuse"], "pearnly_cowork.assistant.tools.folder_task_company_refusal", name)
            self.assertTrue(declared[name]["approval"], name)
        self.assertIn("never do it from here", tools.TASK_OTHER_COMPANY_NOTE)

    def test_every_write_delete_or_task_tool_refuses_what_belongs_to_another_company(self):
        """A 线 11-15 按类：凡按名字 / 记录号给对象、会写 / 会删 / 会排任务的工具，对象推往的账套不在对话选中公司名下就拒，回是哪家；
        没归公司的对话里先问用户是哪家（只有一家按那家判）；对象还没有去向（只识别）的照旧。判据同写入闸（`write_scope.allowed`）。"""
        scope = sys.modules["pearnly_cowork.assistant.write_scope"]
        mine, theirs = ("EXP1", "S:\\69EXP\\69SINCER"), ("EXP1", "S:\\69EXP\\DEMO01")
        allowed = {"company": "CO-1", "sets": [], "pairs": {(mine[0], mine[1].casefold())}}
        docs = {"MINE": mine, "THEIRS": theirs, "BARE": ("", "")}
        records = {("Cowork Express Readback", "RB-THEIRS"): theirs, ("Cowork Tax Draft", "TD-THEIRS"): theirs,
                   ("Cowork Express Readback", "RB-MINE"): mine}
        touched = []

        def get_all(doctype, filters=None, fields=None, **kw):
            if doctype != "Cowork OCR History":
                return []
            return [types.SimpleNamespace(name=name, invoice_no=f"IV-{name}", push_connection=docs[name][0],
                                          push_account_set=docs[name][1]) for name in filters["name"][1] if name in docs]

        def get_value(doctype, name, field=None, *a, **k):
            if doctype == "Cowork Company":
                return {"CO-9": "บริษัท อื่น จำกัด"}.get(name) if field == "title" else "0105500000001"
            return records.get((doctype, name))

        company_tasks = types.SimpleNamespace(company_of=lambda connection, key: {"company": "CO-9"})
        stub_rules = types.SimpleNamespace(pos_file=lambda name: {"title": "POS", "connection": theirs[0],
                                                                  "account_set_key": theirs[1], "source_file": "f",
                                                                  "workspace": "W", "posting_kind": "", "filename": "x"})
        storage = types.SimpleNamespace(read=lambda name: touched.append(("read", name)) or self.fail("must not read"))
        calls = [(tools.edit_document, {"document": "THEIRS", "changes": {"seller_name": "x"}, "version": 1}),
                 (tools.recognize_attachments, {"files": ["f1"], "into_document": "THEIRS"}),
                 (tools.resolve_push_result, {"document": "THEIRS", "entered": 0}),
                 (tools.delete_documents, {"documents": ["MINE", "THEIRS"]}),
                 (tools.choose_document_policy, {"document": "THEIRS", "value": "stock"}),
                 (tools.pos_layout, {"folder_file": "FF-1", "answers": []}),
                 (tools.express_readback_delete, {"readback": "RB-THEIRS"}),
                 (tools.tax_draft_delete, {"drafts": ["TD-THEIRS"]})]
        with mock.patch.object(scope, "allowed", lambda company=None: allowed), \
                mock.patch.object(frappe, "get_all", get_all, create=True), \
                mock.patch.object(frappe.db, "get_value", get_value, create=True), \
                mock.patch.dict(sys.modules, {"pearnly_cowork.companies.tasks": company_tasks,
                                              "pearnly_cowork.companies": types.SimpleNamespace(tasks=company_tasks),
                                              "pearnly_cowork.history.removal": types.SimpleNamespace(
                                                  delete=lambda names: self.fail("must not delete")),
                                              "pearnly_cowork.tax.service": types.SimpleNamespace(
                                                  delete=lambda names: self.fail("must not delete")),
                                              "pearnly_cowork.readback.service": types.SimpleNamespace(
                                                  delete=lambda name: self.fail("must not delete")),
                                              "pearnly_cowork.assistant.pending_api": types.SimpleNamespace(),
                                              "pearnly_cowork.history.document_policy": types.SimpleNamespace(),
                                              "pearnly_cowork.push.application.goods_posting": types.SimpleNamespace(
                                                  choose=lambda name, value: self.fail("must not choose"))}), \
                mock.patch.object(tools, "rules", stub_rules), mock.patch.object(tools, "storage", storage), \
                mock.patch.object(tools, "_book_defaults", lambda tool_input, **k: (tool_input, None)), \
                mock.patch.object(tools, "_pos_answers", lambda tool_input: []):
            for handler, given in calls:
                out = json.loads(handler(given))
                self.assertEqual((out["status"], out["reason"], out["record_company"]),
                                 ("refused", "not_this_company_record", "บริษัท อื่น จำกัด"), handler.__name__)
            self.assertEqual(touched, [])
            # 允许卡片之前就拒（不出卡片）；本公司的、还没有去向的放行
            for refuse, given in ((tools.documents_company_refusal, {"documents": ["THEIRS"]}),
                                  (tools.readback_company_refusal, {"readback": "RB-THEIRS"}),
                                  (tools.tax_drafts_company_refusal, {"drafts": ["TD-THEIRS"]})):
                self.assertEqual(json.loads(refuse(given))["reason"], "not_this_company_record", refuse.__name__)
            self.assertIsNone(tools.documents_company_refusal({"documents": ["MINE", "BARE"]}))
            self.assertIsNone(tools.readback_company_refusal({"readback": "RB-MINE"}))
            # 没归公司的对话（主会话 11-16「要人定的事问用户、别拒绝」）：用户有多家公司时不拒，先问是哪家（回对象属于哪家）；
            # 只有一家时按那家判：那家的放行（出卡片），别家的照样拒；还没有去向的照旧放行
            unfiled = {"company": "", "sets": [], "pairs": set()}
            with mock.patch.object(scope, "allowed", lambda company=None: allowed if company == "CO-1" else unfiled):
                out = json.loads(tools.delete_documents({"documents": ["MINE"]}))
                self.assertEqual((out["status"], out["reason"], out["record"]), ("needs_company", "no_company", "IV-MINE"))
                self.assertEqual(json.loads(tools.documents_company_refusal({"documents": ["MINE"]}))["status"],
                                 "needs_company")
                self.assertIsNone(tools.documents_company_refusal({"documents": ["BARE"]}))
                with mock.patch.object(scope, "only_company", lambda: "CO-1"):
                    self.assertIsNone(tools.documents_company_refusal({"documents": ["MINE", "BARE"]}))
                    out = json.loads(tools.documents_company_refusal({"documents": ["THEIRS"]}))
                    self.assertEqual((out["reason"], out["record_company"]), ("not_this_company_record", "บริษัท อื่น จำกัด"))
            # 预扣税草稿：公司对话里给了别家的税号不做
            allowed.update(company="CO-1")
            with mock.patch.object(tools.projects, "of_session", lambda session: ("CO-1", "2026-10", ""), create=True):
                out = json.loads(tools.wht_draft({"company_tax_id": "0999999999999", "period": "2026-10"}))
            self.assertEqual((out["status"], out["reason"]), ("refused", "not_this_company_record"))
        declared = {tool["name"]: tool for tool in tools.TOOLS}
        for name, refuse in (("cowork_delete_documents", "documents_company_refusal"),
                             ("cowork_express_readback_delete", "readback_company_refusal"),
                             ("cowork_tax_draft_delete", "tax_drafts_company_refusal")):
            self.assertEqual(declared[name]["refuse"], f"pearnly_cowork.assistant.tools.{refuse}", name)

    def test_irreversible_steps_ask_first_and_a_push_keeps_the_planned_posting_kind(self):
        """A 线 11-15 分支二：推送时另给的入账类型与单据自己的（写入计划按它复述的）不同就不推、回到计划；结果不明核对与补页
        都先出「允许」卡片（补页只在带了 into_document 时）；核对的 ERP 单号只认用户在最近一张提问卡上打的。"""
        pushed = []
        kinds = {"D1": "stock", "D2": None}
        with mock.patch.object(tools.direct_push, "permitted", lambda names: (list(names), [])), \
                mock.patch.object(frappe, "get_all", lambda doctype, filters=None, **kw: [
                    types.SimpleNamespace(name=name, posting_kind=kinds[name]) for name in filters["name"][1]],
                    create=True), \
                mock.patch.object(tools, "_push_listed", lambda name, *a: pushed.append((name, a[-1])) or {
                    "document": name, "status": "queued"}), \
                mock.patch.object(tools, "_settle", lambda results: None):
            out = json.loads(tools.push_documents({"documents": ["D1", "D2"], "posting_kind": "stock"}))
            by = {item["document"]: item for item in out["results"]}
            self.assertEqual(by["D2"]["reason"], "posting_kind_changed")  # 单据没定、计划按没定复述的：不推
            self.assertEqual(pushed, [("D1", "stock")])
            json.loads(tools.push_documents({"documents": ["D2"]}))  # 不另给：照计划推
            self.assertEqual(pushed[-1], ("D2", None))
        answers = {"value": None}
        fake_ask = types.SimpleNamespace(names_one_of=lambda texts, names: any(text in names for text in texts or ()))
        fake_toolrun = types.SimpleNamespace(last_answers=lambda session: answers["value"])
        with mock.patch.dict(sys.modules, {"pearnly_core.assistant.ask": fake_ask,
                                           "pearnly_core.assistant.toolrun": fake_toolrun}):
            refused = json.loads(tools.resolve_company_refusal({"document": "BARE", "entered": 1, "docnum": "PI69-0007"}))
            self.assertEqual(refused["reason"], "docnum_not_from_user")
            answers["value"] = ["PI69-0007"]
            self.assertIsNone(tools._docnum_refusal({"document": "BARE", "entered": 1, "docnum": "PI69-0007"}))
            self.assertIsNone(tools._docnum_refusal({"document": "BARE", "entered": 0}))
        declared = {tool["name"]: tool for tool in tools.TOOLS}
        self.assertIs(declared["cowork_resolve_push_result"]["approval"], True)
        self.assertEqual(declared["cowork_resolve_push_result"]["refuse"],
                         "pearnly_cowork.assistant.tools.resolve_company_refusal")
        self.assertEqual(declared["cowork_recognize_attachments"]["approval"], ["into_document"])
        self.assertEqual(declared["cowork_recognize_attachments"]["ask_when"],
                         {"into_document": "Add this file to this document?"})
        with mock.patch.object(tools, "preview_delete_documents", lambda given: [{"after": "IV-1 · Makro · 1,070.00"}]):
            rows = tools.preview_resolve_push_result({"document": "D1", "entered": 0})
            self.assertEqual([row["after"] for row in rows][:1], ["IV-1 · Makro · 1,070.00"])
            self.assertEqual(len(rows), 2)  # 没给单号不出那一行
            fake_files = types.SimpleNamespace(attachments=lambda: [{"file_id": "f1", "filename": "page2.jpg"}])
            with mock.patch.dict(sys.modules, {"pearnly_core.assistant.files": fake_files}), \
                    mock.patch.object(sys.modules["pearnly_core.assistant"], "files", fake_files, create=True):
                rows = tools.preview_into_document({"into_document": "D1", "files": ["f1"]})
            self.assertEqual([row["after"] for row in rows][:2], ["IV-1 · Makro · 1,070.00", "page2.jpg"])
            self.assertEqual(rows[-1]["after"], tools.INTO_DOCUMENT_FACT)

    def test_cc_withdraws_only_queued_pushes_of_this_company_after_allow(self):
        """A 线 11-15 撤回后半：CC 撤回排队中的推送走录入详情页同一个服务（`push.application.service.withdraw`），先出「允许」
        卡片；不在排队的、电脑正在写的照实回原因；别家公司的不出卡片直接拒（同分支一的判据）。"""
        rows = {"Q1": ("pending", "CWP-1", "IV-1"), "Q2": ("pending", "CWP-2", "IV-2"), "S1": ("success", "CWP-3", "IV-3")}
        withdrawn = []

        class Writing(frappe.ValidationError):
            pass

        def withdraw(record):
            if record == "CWP-2":
                raise Writing("Writing now. Cannot withdraw.")
            withdrawn.append(record)

        service = types.SimpleNamespace(withdraw=withdraw)
        get_all = lambda doctype, filters=None, **kw: [types.SimpleNamespace(
            name=name, invoice_no=rows[name][2], last_push_status=rows[name][0], last_push_record=rows[name][1],
            push_connection="", push_account_set="") for name in filters["name"][1] if name in rows]
        with mock.patch.dict(sys.modules, {"pearnly_cowork.push.application.service": service,
                                           "pearnly_cowork.push.application": types.SimpleNamespace(service=service)}), \
                mock.patch.object(frappe, "get_all", get_all, create=True), \
                mock.patch.object(frappe.db, "savepoint", lambda name: None, create=True), \
                mock.patch.object(frappe.db, "rollback", lambda **kw: None, create=True), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True):
            out = json.loads(tools.withdraw_push({"documents": ["Q1", "Q2", "S1", "nope", *(f"X{n}" for n in range(20))]}))
        by = {item["document"]: item for item in out["results"]}
        self.assertEqual(by["Q1"]["status"], "withdrawn")
        self.assertEqual((by["Q2"]["status"], by["Q2"]["reason"]), ("not_withdrawn", "Writing now. Cannot withdraw."))
        self.assertEqual((by["S1"]["status"], by["S1"]["reason"]), ("not_withdrawn", "not_queued"))
        self.assertEqual(by["nope"]["status"], "not_found")
        self.assertEqual((by["X19"]["status"], by["X19"]["reason"]), ("not_withdrawn", "too_many"))
        self.assertEqual(withdrawn, ["CWP-1"])
        tool = next(item for item in tools.TOOLS if item["name"] == "cowork_withdraw_push")
        self.assertIs(tool["approval"], True)
        self.assertEqual(tool["refuse"], "pearnly_cowork.assistant.tools.documents_company_refusal")
        push = next(item for item in tools.TOOLS if item["name"] == "cowork_push_documents")
        self.assertIn("cowork_withdraw_push", push["description"])  # 推送中的不再说「CC 改不了」

    def test_the_scope_tools_offer_the_lift_and_the_guidance_says_when(self):
        declared = {tool["name"]: tool for tool in tools.TOOLS}
        for name in ("cowork_list_documents", "cowork_push_results", "cowork_folder_tasks"):
            properties = declared[name]["input_schema"]["properties"]
            self.assertEqual(properties["all_companies"]["type"], "boolean", name)
            self.assertIn("company", properties, name)
        self.assertTrue(any("all_companies true" in line for line in tools.GUIDANCE))


class ReconPresetAndFolderTaskTests(unittest.TestCase):
    """对账记住的口径（列、改、删）与回答对账问题、立即跑文件夹任务、盘点模板与差异表：调页面同一个服务，业务拒绝回原因。"""

    def setUp(self):
        LocalTimeTests.setUp(self)

    def _module(self, name, **attrs):
        return LocalTimeTests._module(self, name, **attrs)

    def test_presets_list_change_and_remove_go_to_the_preset_service(self):
        calls = []
        self._module("pearnly_cowork.recon_center.presets",
                     listing=lambda kind: calls.append(("list", kind)) or [{"rule": "card_fee", "value": "no"}],
                     change=lambda kind, key, rule, value: calls.append(("change", kind, key, rule, value)) or [],
                     remove=lambda kind, key, rule: calls.append(("remove", kind, key, rule)) or [])
        out = json.loads(tools.recon_presets({"kind": "bank"}))
        self.assertEqual((out["kind"], out["presets"]), ("bank", [{"rule": "card_fee", "value": "no"}]))
        tools.recon_presets({"kind": "income", "action": "change", "scope_key": "income:9", "rule": "fee", "value": "yes"})
        tools.recon_presets({"kind": "vat", "action": "remove", "scope_key": "vat:9", "rule": "fee"})
        self.assertEqual(calls, [("list", "bank"), ("change", "income", "income:9", "fee", "yes"),
                                 ("remove", "vat", "vat:9", "fee")])

    def test_a_refused_preset_change_is_returned_not_raised(self):
        def refuse(*args):
            frappe.throw("recon.preset.not_owner")

        self._module("pearnly_cowork.recon_center.presets", change=refuse)
        out = json.loads(tools.recon_presets({"kind": "bank", "action": "change", "scope_key": "k", "rule": "r", "value": "v"}))
        self.assertEqual(out["status"], "not_saved")
        self.assertIn("recon.preset.not_owner", out["reason"])

    def test_an_answer_reruns_or_returns_the_remaining_questions(self):
        answers = []
        presets = self._module("pearnly_cowork.recon_center.presets", answer=lambda kind, task, rule, value, subject, lang: (
            answers.append((kind, task, rule, value, subject)) or {"job": "J9"}))
        out = json.loads(tools.recon_answer({"kind": "bank", "task": "T1", "rule": "card_fee", "value": "no"}))
        self.assertEqual((out["status"], out["rerun_job"]), ("saved", "J9"))
        self.assertEqual(answers, [("bank", "T1", "card_fee", "no", None)])
        presets.answer = lambda *args: {"task": {"name": "T1", "questions": [{"rule": "fx"}], "notes": []}}
        out = json.loads(tools.recon_answer({"kind": "bank", "task": "T1", "rule": "card_fee", "value": "no"}))
        self.assertEqual((out["task"], out["questions"]), ("T1", [{"rule": "fx"}]))

        def refuse(*args):
            frappe.throw("recon.answer.invalid")

        presets.answer = refuse
        out = json.loads(tools.recon_answer({"kind": "bank", "task": "T1", "rule": "x", "value": "y"}))
        self.assertEqual(out["status"], "not_saved")

    def test_run_now_asks_the_task_service_and_says_cc_desktop_picks_it_up(self):
        asked = []
        with mock.patch.object(tools.rules, "run_now", lambda name: asked.append(name) or {"name": name, "title": "Ice"},
                               create=True):
            out = json.loads(tools.run_folder_task({"task": "R1"}))
        self.assertEqual(asked, ["R1"])
        self.assertEqual((out["task"], out["title"], out["requested"]), ("R1", "Ice", True))

    def test_the_stocktake_template_and_variance_workbook_go_into_the_conversation(self):
        added = []
        chat = types.ModuleType("pearnly_core.assistant.files")
        chat.add_to_conversation = lambda name, content, mime: added.append((name, content, mime)) or "/mnt/x/" + name
        self._module("pearnly_core.assistant.files", **chat.__dict__)
        self._module("pearnly_cowork.stocktake.upload", template=lambda: b"PK-template")
        exported = []
        self._module("pearnly_cowork.stocktake.service", export=lambda count: exported.append(count) or b"PK-variance")
        out = json.loads(tools.stocktake_template({}))
        self.assertEqual((out["status"], out["file"], out["files_added_to_chat"]), ("ready", "/mnt/x/stocktake-template.xlsx", True))
        site_now = datetime(2026, 11, 7, 9, 30)
        with mock.patch.object(tools.frappe, "db", types.SimpleNamespace(get_value=lambda *a, **k: 'March: shop/1'), create=True), \
                mock.patch.object(tools.frappe, "utils", types.SimpleNamespace(now_datetime=lambda: site_now), create=True):
            out = json.loads(tools.stocktake_export({"count": "S1"}))
        self.assertEqual(exported, ["S1"])
        # 文件名用盘点名称 + 日期，不能放进文件名的字符换成「-」
        self.assertEqual(added[-1][:2], ("March- shop-1-20261107.xlsx", b"PK-variance"))
        self.assertEqual((out["status"], out["files_added_to_chat"]), ("exported", True))


class LocalTimeTests(unittest.TestCase):
    """2026-10-13 录屏（testcowork，泰文界面、曼谷用户）：推送时间按 UTC 原样交给模型，CC 把 15:40 推送成功说成「今天 08:40」。
    工具结果里的时间点一律是站点时区的 YYYY-MM-DD HH:MM：存 UTC 的字段由工具点名、换算一次；存站点时区的只换格式（不再偏）；
    只有日期的照旧；当版本号原样交回的字符串不动。"""

    def setUp(self):
        ListAndRunsTests.setUp(self)
        for name, value in (("utils", types.SimpleNamespace(get_system_timezone=lambda: "Asia/Bangkok")),
                            ("db", types.SimpleNamespace(commit=lambda: None, rollback=lambda: None,
                                                         get_value=lambda *a, **k: ("express", 3)))):
            patcher = mock.patch.object(frappe, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _module(self, name, **attrs):
        module = types.ModuleType(name)
        module.__dict__.update(attrs)
        parent, _, child = name.rpartition(".")
        package = sys.modules.setdefault(parent, types.ModuleType(parent))
        # 只换这一个模块（不用 patch.dict 整表还原：那会连带清掉测试期间别处按需导入的模块）
        before = sys.modules.get(name)
        sys.modules[name] = module
        self.addCleanup(lambda: sys.modules.__setitem__(name, before) if before else sys.modules.pop(name, None))
        patcher = mock.patch.object(package, child, module, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        return module

    def test_one_rule_for_every_time(self):
        self.assertEqual(tools._local_time(datetime(2026, 10, 13, 8, 40, 12, 345678), utc=True), "2026-10-13 15:40")
        self.assertEqual(tools._local_time(datetime(2026, 10, 13, 15, 40, 12)), "2026-10-13 15:40")  # 站点时区：不再偏
        self.assertEqual(tools._local_time(datetime(2026, 10, 13, 20, 30, tzinfo=timezone.utc)), "2026-10-14 03:30")
        self.assertEqual(tools._local_time("2026-10-13T08:40:12Z"), "2026-10-13 15:40")  # 带 Z 的本身就说了是 UTC
        self.assertEqual(tools._local_time("2026-10-13T08:40:12.5", utc=True), "2026-10-13 15:40")
        self.assertEqual(tools._local_time("2026-10-13 15:40:12.123456"), "2026-10-13 15:40")
        for kept in ("2026-10-13", "", "soon", None, date(2026, 10, 13)):
            self.assertEqual(tools._local_time(kept, utc=True), kept)
        with mock.patch.object(frappe, "utils", types.SimpleNamespace(get_system_timezone=lambda: "Asia/Tokyo")):
            self.assertEqual(tools._local_time(datetime(2026, 10, 13, 8, 40), utc=True), "2026-10-13 17:40")

    def test_the_push_time_from_the_recording_is_said_in_bangkok_time(self):
        frappe.rows[0].update(last_push_status="success", last_pushed_at=datetime(2026, 10, 13, 8, 40, 5),
                              creation=datetime(2026, 10, 13, 15, 30, 9, 120000), invoice_date=date(2026, 10, 1))
        doc = json.loads(tools.list_documents({"limit": 1}))["documents"][0]
        self.assertEqual((doc["last_pushed_at"], doc["creation"], doc["invoice_date"]),
                         ("2026-10-13 15:40", "2026-10-13 15:30", "2026-10-01"))
        pushed = json.loads(tools.list_documents({"push_state": "success", "totals": True, "limit": 1}))["documents"]
        self.assertEqual(pushed[0]["last_pushed_at"], "2026-10-13 15:40")  # 按页看、算合计的那条路也一样

    def test_only_named_strings_change_and_version_tokens_stay(self):
        out = json.loads(tools._json({
            "card": {"modified": "2026-10-13 15:40:12.123456", "creation": datetime(2026, 10, 13, 15, 41, 2),
                     "activity": [{"creation": datetime(2026, 10, 13, 15, 42)}], "due_date": date(2026, 10, 20)},
            "archived_at": datetime(2026, 10, 13, 8, 43), "presets": [{"set_at": "2026-10-13 15:44:59.5"}],
            "remind_times": [{"days_before": 1, "time": "08:00"}], "read_at": "2026-10-13 15:45"},
            utc=("archived_at",), local=("set_at",)))
        self.assertEqual(out["card"]["modified"], "2026-10-13 15:40:12.123456")  # 改卡片要原样交回
        self.assertEqual((out["card"]["creation"], out["card"]["activity"][0]["creation"], out["card"]["due_date"]),
                         ("2026-10-13 15:41", "2026-10-13 15:42", "2026-10-20"))
        self.assertEqual((out["archived_at"], out["presets"][0]["set_at"]), ("2026-10-13 15:43", "2026-10-13 15:44"))
        self.assertEqual((out["remind_times"], out["read_at"]), ([{"days_before": 1, "time": "08:00"}], "2026-10-13 15:45"))

    def test_tools_name_the_fields_stored_in_utc(self):
        self._module("pearnly_cowork.stocktake.desk_api", api_list_stock_counts=lambda start, limit: [
            {"name": "S1", "title": "March", "creation": datetime(2026, 10, 13, 2, 0)}])
        self._module("pearnly_cowork.work.api", boards_list=lambda: [
            {"name": "B1", "archived_at": datetime(2026, 10, 12, 18, 30)}])
        self.assertEqual(json.loads(tools.stocktake_list({}))["result"][0]["creation"], "2026-10-13 09:00")
        self.assertEqual(json.loads(tools.work_boards({}))["result"][0]["archived_at"], "2026-10-13 01:30")
        menu = {"account_set_key": "K", "observed_at": "2026-10-13T08:40:00.123456", "error_at": None, "kinds": {},
                "defaults": {"observed_at": "2026-10-13T01:00:00", "error_at": "2026-10-13T02:00:00", "fields": {}}}
        with mock.patch.object(tools.connections_api, "mrerp_menu", lambda name, key: json.loads(json.dumps(menu)),
                               create=True):
            out = json.loads(tools.mrerp_setup({"connection": "M1", "account_set_key": "K"}))
        self.assertEqual((out["observed_at"], out["error_at"]), ("2026-10-13 15:40", None))
        self.assertEqual((out["defaults"]["observed_at"], out["defaults"]["error_at"]),
                         ("2026-10-13 08:00", "2026-10-13 09:00"))

    def test_vat_draft_says_when_the_books_were_read_in_local_time(self):
        self._module("pearnly_cowork.tax.service", vat_draft=lambda *args: {
            "status": "drafted", "draft": "CTD-1", "period": "2026-09", "boxes": {},
            "readback": {"ref": "RB1", "read_at": "2026-10-13T08:40:12Z"}, "deadlines": {"paper": "2026-10-15"}})
        out = json.loads(tools.vat_draft({"connection": "C", "account_set_key": "K", "period": "2026-09",
                                          "workbook": False}))
        self.assertEqual(out["readback"], {"ref": "RB1", "read_at": "2026-10-13 15:40"})
        self.assertEqual(out["deadlines"], {"paper": "2026-10-15"})

    def test_times_stored_in_site_time_are_only_reformatted(self):
        run = {"name": "RUN1", "trigger": "schedule", "started_at": datetime(2026, 10, 13, 9, 0, 4, 5),
               "scanned_at": datetime(2026, 10, 13, 9, 1, 30)}
        rule = {"name": "R1", "active_since": datetime(2026, 10, 1, 8, 15, 59)}
        task = {"name": "R1", "last_run": {"started_at": datetime(2026, 10, 13, 9, 0, 4), "found": 3}}
        with mock.patch.object(tools.rules, "runs", lambda name: {"rule": dict(rule), "runs": [run]}), \
                mock.patch.object(tools.rules, "listing", lambda: {"rules": [task]}):
            runs = json.loads(tools.folder_task_runs({"task": "R1"}))
            listed = json.loads(tools.folder_tasks({}))["tasks"][0]
        self.assertEqual((runs["runs"][0]["started_at"], runs["runs"][0]["scanned_at"], runs["task"]["active_since"]),
                         ("2026-10-13 09:00", "2026-10-13 09:01", "2026-10-01 08:15"))
        self.assertEqual(listed["last_run"]["started_at"], "2026-10-13 09:00")
        self._module("pearnly_cowork.recon_center.presets", listing=lambda kind: [
            {"scope": "bank:1", "rule": "card_fee", "value": "no", "set_at": "2026-10-13 15:40:12.654321"}])
        presets = json.loads(tools.recon_presets({"kind": "bank"}))["presets"]
        self.assertEqual(presets[0]["set_at"], "2026-10-13 15:40")

    def test_cc_is_told_the_times_are_local(self):
        self.assertIn("Times in tool results are already the user's local time", " ".join(tools.GUIDANCE))


class FolderTaskDeclarationTests(unittest.TestCase):
    """工具说明与参数：默认值各类与任务规则同一组、批量上限不超过卡片行数、改字段说明与推送行为一致。"""

    def _tool(self, name):
        return next(t for t in tools.TOOLS if t["name"] == name)

    def test_default_kinds_match_the_task_rules_on_both_save_tools(self):
        single = self._tool("cowork_save_folder_task")["input_schema"]["properties"]["defaults"]
        batch = self._tool("cowork_save_folder_tasks")["input_schema"]["properties"]["tasks"]["items"]["properties"]
        for defaults in (single, batch["defaults"]):
            self.assertEqual(set(defaults["properties"]), set(tools.folder_contracts.KINDS))
            self.assertFalse(defaults["additionalProperties"])
        self.assertIn("remind", batch)

    def test_the_batch_fits_on_one_card(self):
        import re

        core = (ROOT / "apps/pearnly_core/pearnly_core/assistant/tools.py").read_text(encoding="utf-8")
        rows = int(re.search(r"^PREVIEW_ROWS = (\d+)", core, re.M).group(1))
        tool = self._tool("cowork_save_folder_tasks")
        self.assertEqual(tool["input_schema"]["properties"]["tasks"]["maxItems"], tools.FOLDER_BATCH_MAX)
        self.assertLessEqual(tools.FOLDER_BATCH_MAX, rows)
        self.assertTrue(tool["approval"])
        self.assertTrue(callable(getattr(tools, tool["preview"].rpartition(".")[2])))
        switch = self._tool("cowork_set_folder_task_enabled")["input_schema"]
        self.assertEqual((switch["required"], "remind" in switch["properties"]), (["task"], True))

    def test_reminder_times_are_declared_on_every_task_tool(self):
        """2026-10-13：最多 3 个「运行日前 0–7 天 + HH:MM」，单个、批量保存与启停三个工具同一份说明。"""
        single = self._tool("cowork_save_folder_task")["input_schema"]["properties"]["remind_times"]
        batch = self._tool("cowork_save_folder_tasks")["input_schema"]["properties"]["tasks"]["items"]["properties"]
        switch = self._tool("cowork_set_folder_task_enabled")["input_schema"]["properties"]["remind_times"]
        self.assertIs(single, batch["remind_times"])
        self.assertIs(single, switch)
        self.assertEqual((single["type"], single["maxItems"]), ("array", tools.folder_contracts.REMIND_MAX))
        item = single["items"]
        self.assertEqual((item["required"], item["additionalProperties"]), (["days_before", "time"], False))
        self.assertEqual((item["properties"]["days_before"]["minimum"], item["properties"]["days_before"]["maximum"]),
                         (0, tools.folder_contracts.REMIND_DAYS))
        for text in ("Bangkok", "turns the reminder on", "keeps the current times", "earlier than run_time"):
            self.assertIn(text, single["description"])
        self.assertNotIn("08:00 and 14:00 Bangkok time, to put", batch["remind"]["description"])
        self.assertIn("remind_times", self._tool("cowork_set_folder_task_enabled")["description"])

    def test_descriptions_match_what_the_tools_do(self):
        edit = self._tool("cowork_edit_document")["description"]
        self.assertNotIn("must be pushed again", edit)
        self.assertIn("not pushed again", edit)
        self.assertIn("already_success", self._tool("cowork_push_documents")["description"])
        # 推前「会怎么写」：照 pearnly_precheck 的 planned 说（2026-10-20 教程录制：推前说赊购，写进去是现购）
        push = self._tool("cowork_push_documents")["description"]
        for words in ("planned in pearnly_precheck", "never from the document type", "document_payment",
                      "pearnly_precheck_answer"):
            self.assertIn(words, push)
        self.assertNotIn("cowork_push_choices", json.dumps(tools.TOOLS))
        # 新任务处理文件夹里还没处理过的，包括建任务前已有的（不再说只收新放入的）
        self.assertNotIn("new photos", self._tool("cowork_save_folder_task")["description"])
        self.assertNotIn("only handles files put in the folder after now",
                         self._tool("cowork_set_folder_task_enabled")["description"])


class FolderFilesTests(unittest.TestCase):
    """L2：CC 从电脑上已授权的文件夹列文件、取文件进对话；只走 `folder_intake.fetch` 的公开入口，取来的文件标「从文件夹」，
    电脑离线或版本太旧时照实说，还在读时不干等。"""

    def setUp(self):
        self.calls, self.cache = [], {}
        self.states, self.listings, self.contents = {}, {}, {}
        self.made = {}
        fetch = types.ModuleType("pearnly_cowork.folder_intake.fetch")
        fetch.files = lambda reader, root, folder="", **kw: self.calls.append(("files", reader, root, folder, kw)) \
            or self.made.get("files", {"request": "L1", "status": "requested"})
        fetch.fetch = lambda reader, root, path, **kw: self.calls.append(("fetch", reader, root, path, kw)) \
            or self.made.get(path, {"request": "F-" + path, "status": "requested"})
        fetch.state = lambda request: self.states.get(request, {"request": request, "status": "done", "code": ""})
        fetch.listing = lambda request: self.calls.append(("listing", request)) or self.listings[request]
        fetch.content = lambda request: self.calls.append(("content", request)) or self.contents[request]
        sys.modules["pearnly_cowork.folder_intake.fetch"] = fetch
        sys.modules["pearnly_cowork.folder_intake"].fetch = fetch
        chat = sys.modules.setdefault("pearnly_core.assistant.files", types.ModuleType("pearnly_core.assistant.files"))
        self.chat = chat
        chat.add_to_conversation = lambda name, content, mime, origin="tool": self.calls.append(
            ("attach", name, content, mime, origin)) or f"/mnt/session/uploads/file_{len(self.calls)}/{name}"
        sys.modules.setdefault("pearnly_core", _core_stub())
        sys.modules.setdefault("pearnly_core.assistant", types.ModuleType("pearnly_core.assistant")).files = chat
        toolrun = types.ModuleType("pearnly_core.assistant.toolrun")
        toolrun.fresh = lambda: self.calls.append(("fresh",))
        sys.modules["pearnly_core.assistant.toolrun"] = toolrun
        sys.modules["pearnly_core.assistant"].toolrun = toolrun
        frappe.cache = types.SimpleNamespace(get_value=self.cache.get,
                                             set_value=lambda key, value, expires_in_sec=None: self.cache.__setitem__(key, value),
                                             delete_value=lambda key: self.cache.pop(key, None))
        frappe.local.pearnly_assistant = {"session_id": "sesn_1"}

    def tearDown(self):
        frappe.local.pearnly_assistant = None

    def _listing(self, count):
        return {"files": [{"path": f"ACME\\f{n}.pdf", "name": f"f{n}.pdf", "size": n, "modified": "2026-10-13 09:00",
                           "result_folder": n == 0} for n in range(count)], "truncated": True, "scanned": count}

    def test_files_are_listed_once_and_paged_from_the_same_listing(self):
        self.listings["L1"] = self._listing(150)
        out = json.loads(tools.folder_files({"reader": "C1", "root_id": "r1", "folder": "ACME", "search": "f",
                                             "extensions": [".pdf"]}))
        self.assertEqual(self.calls[0], ("files", "C1", "r1", "ACME", {"search": "f", "extensions": [".pdf"],
                                                                         "scope": "sesn_1"}))
        self.assertEqual((len(out["files"]), out["total"], out["next_offset"], out["truncated"]), (100, 150, 100, True))
        self.assertEqual(out["files"][0], {"path": "ACME\\f0.pdf", "name": "f0.pdf", "size_bytes": 0,
                                           "modified": "2026-10-13 09:00", "result_folder": True})
        self.calls.clear()
        page = json.loads(tools.folder_files({"reader": "C1", "root_id": "r1", "folder": "ACME", "search": "f",
                                              "extensions": [".pdf"], "offset": 100}))
        self.assertEqual(self.calls, [])  # 翻页不再请电脑重列
        self.assertEqual((len(page["files"]), page["next_offset"]), (50, None))

    def test_an_offline_computer_or_a_slow_listing_is_reported_without_waiting_forever(self):
        self.made["files"] = {"status": "waiting_for_cc", "reason": "offline"}
        out = json.loads(tools.folder_files({"reader": "C1", "root_id": "r1"}))
        self.assertEqual((out["status"], out["reason"]), ("waiting_for_cc", "offline"))
        self.assertIn("offline", out["note"])
        self.made.pop("files")
        self.states["L1"] = {"request": "L1", "status": "leased", "code": ""}
        with mock.patch.object(tools, "FOLDER_LIST_WAIT_SECONDS", 0), mock.patch.object(tools.time, "sleep"):
            out = json.loads(tools.folder_files({"reader": "C1", "root_id": "r1"}))
        self.assertEqual(out["status"], "reading")
        self.assertIn("same input", out["note"])
        self.states["L1"] = {"request": "L1", "status": "failed", "code": "folder_missing"}
        self.assertEqual(json.loads(tools.folder_files({"reader": "C1", "root_id": "r1"})),
                         {"status": "failed", "reason": "folder_missing"})

    def test_fetched_files_join_the_chat_as_folder_files(self):
        self.contents["F-ACME\\kbank.pdf"] = ("kbank.pdf", b"%PDF")
        self.contents["F-ACME\\gl.xlsx"] = ("gl.xlsx", b"PK")
        self.states["F-ACME\\gone.pdf"] = {"request": "F-ACME\\gone.pdf", "status": "failed", "code": "not_found"}
        out = json.loads(tools.folder_fetch({"reader": "C1", "root_id": "r1",
                                             "paths": ["ACME\\kbank.pdf", "ACME\\gl.xlsx", "ACME\\gone.pdf",
                                                       "ACME\\kbank.pdf"]}))
        attached = [call for call in self.calls if call[0] == "attach"]
        self.assertEqual([call[1:] for call in attached], [
            ("kbank.pdf", b"%PDF", "application/pdf", "folder"),
            ("gl.xlsx", b"PK", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "folder")])
        files = out["files"]
        self.assertEqual([row["status"] for row in files], ["added", "added", "failed"])
        self.assertTrue(files[0]["file"].startswith("/mnt/session/uploads/") and files[0]["filename"] == "kbank.pdf")
        self.assertEqual((files[0]["size_bytes"], files[2]["reason"]), (4, "not_found"))
        self.assertEqual([call[4]["scope"] for call in self.calls if call[0] == "fetch"], ["sesn_1"] * 3)
        self.assertEqual((out["files_added_to_chat"], out["files_note"]), (True, tools.FILES_ADDED_NOTE))

    def test_a_file_over_the_limit_says_the_limit_of_that_computer(self):
        """M45（12-24）：上限 44MB；那台电脑的 CC 桌面版还没更新时只交得了 40MB，照实说它的数与更新后的数。"""
        mib = 1024 * 1024
        for limit, note in ((44 * mib, False), (40 * mib, True)):
            self.states["F-ACME\\big.pdf"] = {"request": "F-ACME\\big.pdf", "status": "failed", "code": "too_large",
                                             "limit_bytes": limit}
            row = json.loads(tools.folder_fetch({"reader": "C1", "root_id": "r1", "paths": ["ACME\\big.pdf"]}))["files"][0]
            self.assertEqual((row["status"], row["reason"], row["limit_mb"]), ("failed", "too_large", limit // mib))
            self.assertEqual("44 MB" in row.get("note", ""), note)

    def test_two_spellings_of_one_file_are_fetched_once(self):
        for spelling in ("ACME/x.pdf", "ACME\\x.pdf"):
            self.made[spelling] = {"request": "F-X", "status": "requested"}
        self.contents["F-X"] = ("x.pdf", b"%PDF")
        out = json.loads(tools.folder_fetch({"reader": "C1", "root_id": "r1", "paths": ["ACME/x.pdf", "ACME\\x.pdf"]}))
        self.assertEqual([row["status"] for row in out["files"]], ["added", "added"])
        self.assertEqual([call[0] for call in self.calls if call[0] in ("content", "attach")], ["content", "attach"])

    def test_calling_again_while_some_are_still_reading_does_not_bring_the_added_ones_twice(self):
        """一次取两份，一份已取进对话、一份还在传：按提示原样重调时，已取进的那份直接回原来的编号，电脑不再读、对话里
        不多一份（识别按编号扣费，两份编号会扣两次）；都读完以后再要是重新取（文件可能改过）。"""
        self.contents["F-ACME\\a.pdf"] = ("a.pdf", b"%PDF-a")
        self.states["F-ACME\\b.pdf"] = {"request": "F-ACME\\b.pdf", "status": "leased", "code": ""}
        ask = {"reader": "C1", "root_id": "r1", "paths": ["ACME\\a.pdf", "ACME\\b.pdf"]}
        with mock.patch.object(tools, "FOLDER_FETCH_WAIT_SECONDS", 0), mock.patch.object(tools.time, "sleep"):
            first = json.loads(tools.folder_fetch(ask))["files"]
        self.assertEqual([row["status"] for row in first], ["added", "reading"])
        self.assertIn("same input", tools.FOLDER_STILL_READING)
        self.calls.clear()
        self.states.pop("F-ACME\\b.pdf")
        self.contents["F-ACME\\b.pdf"] = ("b.pdf", b"%PDF-b")
        again = json.loads(tools.folder_fetch({**ask, "paths": ["ACME/a.pdf", "ACME\\b.pdf"]}))["files"]
        self.assertEqual([row["status"] for row in again], ["added", "added"])
        self.assertEqual({k: v for k, v in again[0].items() if k != "path"},
                         {k: v for k, v in first[0].items() if k != "path"})  # 原来那份的编号
        self.assertEqual([call[3] for call in self.calls if call[0] == "fetch"], ["ACME\\b.pdf"])
        self.assertEqual([call[1] for call in self.calls if call[0] == "attach"], ["b.pdf"])
        self.assertEqual(self.cache, {})  # 都读完了：不再记
        self.calls.clear()
        json.loads(tools.folder_fetch(ask))
        self.assertEqual([call[3] for call in self.calls if call[0] == "fetch"], ["ACME\\a.pdf", "ACME\\b.pdf"])

    def test_fetch_stops_when_the_computer_cannot_take_it(self):
        self.made["ACME\\a.pdf"] = {"status": "waiting_for_cc", "reason": "update_needed", "version": "1.4.4",
                                    "minimum": "1.5.0"}
        out = json.loads(tools.folder_fetch({"reader": "C1", "root_id": "r1", "paths": ["ACME\\a.pdf", "ACME\\b.pdf"]}))
        self.assertEqual((out["status"], out["reason"], out["version"]), ("waiting_for_cc", "update_needed", "1.4.4"))
        self.assertEqual([call[0] for call in self.calls], ["fetch"])
        with self.assertRaises(frappe.ValidationError):
            tools.folder_fetch({"reader": "C1", "root_id": "r1", "paths": []})

    def test_declarations_point_the_agent_to_the_next_tools(self):
        by_name = {tool["name"]: tool for tool in tools.TOOLS}
        files, fetch = by_name["cowork_folder_files"], by_name["cowork_folder_fetch"]
        self.assertEqual(files["input_schema"]["required"], ["reader", "root_id"])
        self.assertEqual(fetch["input_schema"]["properties"]["paths"]["maxItems"], tools.FOLDER_FETCH_MAX)
        for name in ("cowork_recon_start", "cowork_recognize_attachments", "cowork_stocktake_create"):
            self.assertIn(name, fetch["description"])
        self.assertIn("cowork_folder_fetch", by_name["cowork_recon_start"]["description"])
        self.assertIn("not charged", fetch["description"])
        self.assertNotIn("approval", files)
        self.assertNotIn("approval", fetch)  # 只读、不扣费：不弹「允许」卡
        names = [tool["name"] for tool in tools.TOOLS]
        self.assertEqual(names.index("cowork_folder_files"), names.index("cowork_folder_task_options") + 1)
        # 每种能取的类型都有自己的 mime（容器里没有系统 mime 表时 xlsx / docx 也不变成 octet-stream）
        self.assertEqual(set(tools.FOLDER_FILE_TYPES), set(tools.folder_contracts.FETCH_EXTENSIONS))


class ReadbackTests(unittest.TestCase):
    """L1：回读 Express 账套只走 `readback.service` 的公开入口；读完把四份工作簿以「工具生成」放进对话（同一段对话、同一份
    回读只放一次），还在读时不干等，电脑离线 / 版本太旧照实说；推送成功的单只能由人在 Express 里改、改完回读（L7）。"""

    def setUp(self):
        self.calls, self.cache, self.states = [], {}, []
        service = types.ModuleType("pearnly_cowork.readback.service")
        service.request = lambda *args: self.calls.append(("request", args)) or dict(self.made)
        service.status = lambda name: self.calls.append(("status", name)) or (
            self.states.pop(0) if len(self.states) > 1 else dict(self.states[0]))
        service.file = lambda name, kind: self.calls.append(("file", name, kind)) or (f"T9-{kind}-2026-05.xlsx", b"PK")
        service.delete = lambda name: self.calls.append(("delete", name)) or {"readback": name, "deleted": True}
        package = sys.modules.setdefault("pearnly_cowork.readback", types.ModuleType("pearnly_cowork.readback"))
        package.service = service
        sys.modules["pearnly_cowork.readback.service"] = service
        # 放进对话的那一段在 `assistant.readback_files`（工具与读回引导共用）：用真模块，它取上面的替身服务与对话文件
        spec = importlib.util.spec_from_file_location(
            "pearnly_cowork.assistant.readback_files", ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/readback_files.py")
        shared = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(shared)
        sys.modules["pearnly_cowork.assistant.readback_files"] = shared
        chat = sys.modules.setdefault("pearnly_core.assistant.files", types.ModuleType("pearnly_core.assistant.files"))
        chat.add_to_conversation = lambda name, content, mime, origin="tool": self.calls.append(
            ("attach", name, mime, origin)) or f"/mnt/session/uploads/file_{len(self.calls)}/{name}"
        sys.modules.setdefault("pearnly_core", _core_stub())
        sys.modules.setdefault("pearnly_core.assistant", types.ModuleType("pearnly_core.assistant")).files = chat
        toolrun = types.ModuleType("pearnly_core.assistant.toolrun")
        toolrun.fresh = lambda: self.calls.append(("fresh",))
        sys.modules["pearnly_core.assistant.toolrun"] = toolrun
        sys.modules["pearnly_core.assistant"].toolrun = toolrun
        frappe.cache = types.SimpleNamespace(
            get_value=self.cache.get,
            set_value=lambda key, value, expires_in_sec=None: self.cache.__setitem__(key, dict(value)))
        frappe.local.pearnly_assistant = {"session_id": "sesn_1"}
        self.made = {"readback": "r" * 32, "status": "reading", "period": "2026-05", "account_set": "T9SINCER"}
        sleeper = mock.patch.object(tools.time, "sleep", lambda _s: None)
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def tearDown(self):
        frappe.local.pearnly_assistant = None

    def _ready(self, changes=1):
        return {"readback": "r" * 32, "status": "ready", "period": "2026-05", "account_set": "T9SINCER",
                "summary": {"sales_vat": {"count": 3}}, "files": ["changes", "general_ledger", "purchase_vat",
                                                                   "sales_vat"],
                "changes": [{"docnum": f"RR690502-{n:03d}", "change": "changed", "field": "total"}
                            for n in range(changes)], "direct": []}

    def test_a_finished_readback_puts_the_four_workbooks_in_the_chat_once(self):
        self.states = [{**self.made}, self._ready(changes=25)]
        out = json.loads(tools.express_readback({"connection": "EXP1", "account_set_key": "S:\\EXP69\\T9",
                                                 "period": "2026-05", "accounts": ["11-01"]}))
        self.assertEqual(self.calls[0], ("request", ("EXP1", "S:\\EXP69\\T9", "2026-05", ["11-01"])))
        attached = [call for call in self.calls if call[0] == "attach"]
        self.assertEqual(sorted(call[1] for call in attached), [
            "T9-changes-2026-05.xlsx", "T9-general_ledger-2026-05.xlsx", "T9-purchase_vat-2026-05.xlsx",
            "T9-sales_vat-2026-05.xlsx"])
        self.assertEqual({call[3] for call in attached}, {"tool"})  # 工具生成：识别工具不收、对账工具能取
        self.assertEqual({call[2] for call in attached}, {tools.XLSX})
        self.assertEqual(set(out["files"]), {"general_ledger", "sales_vat", "purchase_vat", "changes"})
        self.assertTrue(out["files"]["general_ledger"].startswith("/mnt/session/uploads/"))
        self.assertEqual((out["status"], len(out["changes"]), out["changes_not_shown"]), ("ready", 20, 5))
        # 明说放进了这段对话、不在电脑上的哪个文件夹（2026-10-13 测试机：CC 说放进了「结果文件夹」）
        self.assertEqual((out["files_added_to_chat"], out["files_note"]), (True, tools.FILES_ADDED_NOTE))
        self.assertIn("not saved to any folder", tools.FILES_ADDED_NOTE)
        self.calls.clear()
        again = json.loads(tools.express_readback_status({"readback": "r" * 32}))
        self.assertEqual([call for call in self.calls if call[0] in ("attach", "file")], [])
        self.assertEqual(again["files"], out["files"])

    def test_still_reading_or_waiting_for_the_computer_is_said_without_waiting_forever(self):
        self.states = [dict(self.made)]
        with mock.patch.object(tools, "READBACK_WAIT_SECONDS", 0):
            out = json.loads(tools.express_readback({"connection": "EXP1", "account_set_key": "K", "period": "2026-05"}))
        self.assertEqual(out["status"], "reading")
        self.assertIn("cowork_express_readback_status", out["note"])
        self.assertNotIn("files_added_to_chat", out)
        self.made = {"status": "waiting_for_cc", "reason": "update_needed", "version": "1.4.4", "minimum": "1.5.0"}
        self.calls.clear()
        out = json.loads(tools.express_readback({"connection": "EXP1", "account_set_key": "K", "period": "2026-05"}))
        self.assertEqual((out["status"], out["version"]), ("waiting_for_cc", "1.4.4"))
        self.assertIn("updated", out["note"])
        self.assertEqual([call[0] for call in self.calls], ["request"])  # 电脑领不了：不等、不查
        # 10-16 审查：发起人一台登录过 CC 的电脑都没有是「还没连 CC 桌面版」，不叫他去把哪台电脑开机
        self.made = {"status": "waiting_for_cc", "reason": "missing"}
        out = json.loads(tools.express_readback({"connection": "EXP1", "account_set_key": "K", "period": "2026-05"}))
        self.assertEqual(out["note"], tools.READBACK_WAITING["missing"])
        self.assertIn("not connected CC Desktop", out["note"])
        # 11-17 定稿起同事够得到这本的电脑替他读，读回服务不再回 not_yours，说明里也没有这一条
        self.assertNotIn("not_yours", tools.READBACK_WAITING)

    def test_someone_elses_readback_still_reading_is_returned_at_once(self):
        # 能用这条连接的人都看得到回读（用户 2026-10-15 夜定），但还在读的那份只由发起人推进：同事的 CC 不空等 90 秒
        self.states = [{**self.made, "requested_by": "someone.else@example.com"}]
        out = json.loads(tools.express_readback_status({"readback": "r" * 32}))
        self.assertEqual(out["status"], "reading")
        self.assertEqual([call[0] for call in self.calls if call[0] == "status"], ["status"])

    def test_refusals_come_back_as_reasons_and_delete_goes_through_the_service(self):
        def refuse(*args):
            raise frappe.ValidationError("cowork.readback.account_missing")

        sys.modules["pearnly_cowork.readback.service"].request = refuse
        out = json.loads(tools.express_readback({"connection": "EXP1", "account_set_key": "K", "period": "2026-5"}))
        self.assertEqual(out, {"status": "not_started", "reason": "cowork.readback.account_missing"})
        self.assertEqual(json.loads(tools.express_readback_delete({"readback": "r" * 32})),
                         {"readback": "r" * 32, "deleted": True})

    def test_declarations_say_which_file_feeds_which_reconciliation(self):
        by_name = {tool["name"]: tool for tool in tools.TOOLS}
        readback = by_name["cowork_express_readback"]
        self.assertEqual(readback["input_schema"]["required"], ["connection", "account_set_key", "period"])
        for words in ("general_ledger (bank reconciliation right_files; income reconciliation left_files)",
                      "sales_vat (income reconciliation right_files; output VAT check left_files)", "Read-only",
                      "nothing is recognized or charged", "waiting_for_cc", "cowork_express_readback_status"):
            self.assertIn(words, readback["description"])
        for name in ("cowork_express_readback", "cowork_express_readback_status"):
            self.assertNotIn("approval", by_name[name])  # 只读、不扣费：不弹「允许」卡
        self.assertIs(by_name["cowork_express_readback_delete"]["approval"], True)  # 删除先点「允许」（用户 11-12）
        names = [tool["name"] for tool in tools.TOOLS]
        self.assertEqual(names.index("cowork_express_readback"), names.index("cowork_folder_fetch") + 1)
        # L7：推送成功的单 Pearnly 改不到，改完用回读看；第 5 轮审查：同 WRITTEN_NOTE，不再叫人去那个程序改已入账的单
        self.assertIn("cowork_express_readback", by_name["cowork_edit_document"]["description"])
        self.assertIn("is not changed there and is not pushed again", by_name["cowork_edit_document"]["description"])
        self.assertIn("cowork_express_readback", by_name["cowork_push_documents"]["description"])
        self.assertIn("cowork_express_readback", by_name["cowork_recon_start"]["description"])


class AccountSetNameTests(unittest.TestCase):
    """2026-10-13 录屏（泰文界面）：CC 对会计说账套「demo02」——Express 数据文件夹名。会计认公司，不认文件夹代码：
    点了某份账套的结果都在键前面带上给人看的名字（同录入下拉），Cowork 的说明里也写明按公司名说、键只用在调工具。"""

    KEY = "C:\\ExpressI\\70EXP\\demo02"
    LABEL = "70EXP · T.9 บริษัท ตัวอย่าง จำกัด"
    CATALOG = {"account_sets": [
        {"source_id": KEY, "label": "T.9 บริษัท ตัวอย่าง จำกัด", "attributes": {"root_label": "70EXP"}},
        {"source_id": "C:\\ExpressI\\70EXP\\audit", "label": "Audit copy", "attributes": {"root_label": "70EXP"}},
        {"source_id": "C:\\ExpressI\\69EXP\\old", "label": "Old Co", "active": False}],
        "groups": [{"value": "c:\\expressi\\70exp", "label": "70EXP", "items": [
            {"value": KEY, "label": "T.9 บริษัท ตัวอย่าง จำกัด", "description": ""},
            {"value": "C:\\ExpressI\\70EXP\\audit", "label": "Audit copy", "description": "บริษัท ตัวอย่าง จำกัด"}]}]}

    def setUp(self):
        ListAndRunsTests.setUp(self)
        self.reads = []
        patcher = mock.patch.object(tools.connections, "targets",
                                    lambda name: self.reads.append(name) or json.loads(json.dumps(self.CATALOG)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def assertNamedFirst(self, out, key_field, label=None):
        self.assertEqual(out["account_label"], label or self.LABEL)
        self.assertLess(list(out).index("account_label"), list(out).index(key_field))

    def test_cowork_tells_cc_to_name_account_sets_by_company(self):
        self.assertEqual(tools.GUIDANCE[0],
            "When you talk to the user, name an account set by its company name (the label or account_label in tool "
            "results), never by its folder code, path or key; use keys only in tool calls.")
        hooks = (COWORK / "hooks.py").read_text(encoding="utf-8")
        self.assertRegex(hooks, r'pearnly_assistant_guidance = \["pearnly_cowork\.assistant\.tools\.GUIDANCE"[,\]]')

    def test_names_follow_the_intake_list(self):
        names = tools._catalog_names(self.CATALOG)
        self.assertEqual(names[tools._account_key("c:/expressi/70exp/DEMO02/")], self.LABEL)  # 大小写、分隔符不计
        self.assertEqual(names[tools._account_key("C:\\ExpressI\\70EXP\\audit")],
                         "70EXP · Audit copy（บริษัท ตัวอย่าง จำกัด）")
        self.assertEqual(names[tools._account_key("C:\\ExpressI\\69EXP\\old")], "Old Co")  # 下拉里没有的用目录里的名字

    def test_document_lists_and_details_name_the_account_set_first(self):
        for row in frappe.rows:
            row["push_account_set"] = self.KEY.lower()
        docs = json.loads(tools.list_documents({"limit": 5}))["documents"]
        for doc in docs:
            self.assertNamedFirst(doc, "push_account_set")
        self.assertEqual(self.reads, ["EXP1"])  # 一次调用每条连接只读一次目录
        detail = tools._detail({"name": "D1", "push_connection": "EXP1", "push_account_set": self.KEY, "pages": []})
        self.assertNamedFirst(detail, "push_account_set")
        with mock.patch.object(tools.storage, "read", lambda name: name), \
                mock.patch.object(tools.storage, "project", create=True,
                                  new=lambda name: {"name": name, "push_connection": "EXP1",
                                                    "push_account_set": self.KEY, "pages": [{"fields": {}}]}):
            self.assertNamedFirst(tools._document("H1"), "push_account_set")

    def test_stock_group_and_task_runs_name_the_account_set(self):
        with mock.patch.object(tools.connections_api, "stock_acc_group", create=True,
                               new=lambda name, key: {"account_set_key": key.lower(), "known": True, "groups": []}):
            self.assertNamedFirst(json.loads(tools.stock_group({"connection": "EXP1", "account_set_key": self.KEY})),
                                  "account_set_key")
        # 任务上存着的名字挪到键前面，不再读目录
        self.reads.clear()
        rule = {"name": "R1", "connection": "EXP1", "account_set_key": self.KEY, "account_label": "70EXP · Saved name"}
        with mock.patch.object(tools.rules, "runs", lambda name: {"rule": dict(rule), "runs": []}):
            task = json.loads(tools.folder_task_runs({"task": "R1"}))["task"]
        self.assertNamedFirst(task, "account_set_key", "70EXP · Saved name")
        self.assertEqual(self.reads, [])

    def test_an_unreadable_catalogue_leaves_the_key_alone(self):
        def refuse(name):
            raise frappe.PermissionError("no access")

        tools.connections.targets = refuse
        for row in frappe.rows:
            row["push_account_set"] = self.KEY
        doc = json.loads(tools.list_documents({"limit": 1}))["documents"][0]
        self.assertEqual(doc["push_account_set"], self.KEY)
        self.assertNotIn("account_label", doc)


def _matches(row, filters, or_filters) -> bool:
    """替身库的筛选（只认工具用到的几种写法）：等值（不分大小写）、in、not in、between、>=、is set / not set、like。"""
    def holds(field, condition):
        value = row.get(field)
        if condition == 0 and value is None:
            return True   # 勾选字段（例：引导卡上拒绝的标记）库里默认 0，替身行没写就是 0
        if not isinstance(condition, list):
            return str(value or "").casefold() == str(condition).casefold()
        op, arg = condition
        if op == "not in":
            return (value or "") not in arg
        if op == "in":
            return (value or "") in arg
        if op == "between":
            return value is not None and arg[0] <= value <= arg[1]
        if op == ">=":
            return value is not None and value >= arg
        if op == "=":
            return value == arg
        if op == "is":
            return bool(value) == (arg == "set")
        if op == "like":
            return arg.strip("%").casefold() in str(value or "").casefold()
        raise AssertionError(op)

    return (all(holds(field, condition) for field, condition in (filters or {}).items())
            and (not or_filters or any(holds(field, [op, arg]) for field, op, arg in or_filters)))


class AllCompaniesTests(unittest.TestCase):
    """第 2 条（2026-10-13 录屏 L8，testcowork，泰文界面）：对话一直在谈 แก้วกานดา 9 月的税，会计问「เดือนนี้ยังมีบิลไหนค้าง」，
    CC 按 10 月、带着 แก้วกานดา 的账套查，答「没有」；会计补「เดือน 9 ทุกเจ้าเลย」，CC 回了 3 张——全是 แก้วกานดา 的
    （它的销项贷项单 CN6909-0001、进项贷项单 MK-CN-6909-007、ทองหล่อ 的订金收据 4/0091），也没说只查了一家。
    早上推送后另两家同样卡着的单据（ดาวเหนือ、ภูผาแก้ว 各自的 CN6909-0001、ดาวเหนือ 的美元票）都没出现。

    复现：只查一家的是 cowork_list_documents 的 account_set_key（连同 connection）沿用了上文那家公司；工具照参数筛，
    结果里看不出范围。修法：说明里点明「所有公司」不带公司筛选；没限定公司时结果另给 by_account_set，同一时间范围里
    有单据的账套都列、各几张（0 张也列），按全部符合的单据数，不只这一页。"""

    KEAW, DAO, PHU, SUAN, OLD = (r"c:\account\70exp\dem001", r"c:\account\70exp\dem003", r"c:\account\70exp\dem002",
                                 r"c:\account\70exp\dem004", r"c:\account\70exp\dem005")
    CATALOG = {"account_sets": [
        {"source_id": KEAW, "label": "70EXP · D.1 บริษัท แก้วกานดา บิวตี้ สโตร์ จำกัด"},
        {"source_id": DAO, "label": "70EXP · D.3 บริษัท ดาวเหนือ ไอที ซัพพลาย จำกัด"},
        {"source_id": PHU, "label": "70EXP · D.2 บริษัท ภูผาแก้ว จำกัด"},
        {"source_id": SUAN, "label": "70EXP · D.4 Suan Co"},
        {"source_id": OLD, "label": "70EXP · D.5 Old Co"}]}

    def setUp(self):
        ListAndRunsTests.setUp(self)

        def doc(name, account, day, state, direction, kind="tax_invoice", connection="EXP1"):
            fields = {"direction": direction, "document_type": kind, "subtotal": "100", "vat": "7"}
            return {"name": name, "invoice_no": name, "invoice_date": day, "push_connection": connection if account else "",
                    "push_account_set": account, "last_push_status": state,
                    "last_push_reason": "document.credit_note" if state == "manual" else "", "total_amount": "107",
                    "pages": json.dumps([{"fields": fields}])}

        self.rows = [
            doc("CN6909-0001/KEAW", self.KEAW, "2026-09-22", "manual", "sales", "credit_note"),
            doc("MK-CN-6909-007", self.KEAW, "2026-09-23", "manual", "purchase", "credit_note"),
            doc("4/0091", self.KEAW, "2026-09-06", "", "purchase", "receipt"),
            doc("INV6909-0010", self.KEAW, "2026-09-10", "success", "sales"),
            doc("CN6909-0001/DAO", self.DAO, "2026-09-20", "manual", "sales", "credit_note"),
            doc("NF-2026-091744", self.DAO, "2026-09-17", "manual", "purchase"),
            doc("IV6909-0005", self.DAO, "2026-09-05", "success", "sales"),
            doc("CN6909-0001/PHU", self.PHU, "2026-09-25", "manual", "sales", "credit_note"),
            doc("TT-6909-0087", self.PHU, "2026-09-12", "pending", "purchase"),
            doc("SC6909-0001", self.SUAN, "2026-09-03", "success", "sales"),
            doc("OLD6908-0001", self.OLD, "2026-08-15", "", "purchase"),
            doc("SK-6910-01284", "", "2026-09-30", "", "purchase", "simplified_tax_invoice"),
        ]
        self.grouped = []
        patcher = mock.patch.object(frappe, "get_list", self._get_list)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(tools.connections, "targets", lambda name: json.loads(json.dumps(self.CATALOG)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _get_list(self, doctype, **kwargs):
        found = [dict(row) for row in self.rows if _matches(row, kwargs.get("filters"), kwargs.get("or_filters"))]
        if kwargs.get("group_by"):
            self.grouped.append(kwargs)
            field, counts = kwargs["group_by"], {}
            for row in found:
                counts[row.get(field)] = counts.get(row.get(field), 0) + 1
            return [{field: value, "count": count} for value, count in counts.items()]
        if kwargs.get("fields") and isinstance(kwargs["fields"][0], dict):
            return [{"total": len(found)}]
        start, size = kwargs.get("limit_start") or 0, kwargs.get("limit_page_length")
        return found[start:start + size if size else None]

    SEPTEMBER = {"push_state": "waiting", "invoice_date_from": "2026-09-01", "invoice_date_to": "2026-09-30"}

    def counts(self, out):
        return [(item.get("account_label", item.get("push_target")), item["count"]) for item in out["by_account_set"]]

    def test_the_recorded_call_kept_the_one_company_from_earlier_in_the_chat(self):
        # 录屏里 CC 的那一步：9 月、等着录入，连接与账套还是上文的 แก้วกานดา —— 只回这一家的 3 张
        out = json.loads(tools.list_documents({**self.SEPTEMBER, "connection": "EXP1", "account_set_key": self.KEAW}))
        self.assertEqual(sorted(d["invoice_no"] for d in out["documents"]),
                         ["4/0091", "CN6909-0001/KEAW", "MK-CN-6909-007"])
        self.assertEqual({d["account_label"] for d in out["documents"]},
                         {"70EXP · D.1 บริษัท แก้วกานดา บิวตี้ สโตร์ จำกัด"})
        self.assertNotIn("by_account_set", out)  # 限定了一家：不另列各家
        # 不带公司筛选：三家卡着的都在，另外没选账套的那张手机拍的简易税票也在
        everyone = json.loads(tools.list_documents(self.SEPTEMBER))
        self.assertEqual({d["invoice_no"] for d in everyone["documents"]},
                         {"CN6909-0001/KEAW", "MK-CN-6909-007", "4/0091", "CN6909-0001/DAO", "NF-2026-091744",
                          "CN6909-0001/PHU", "SK-6910-01284"})

    def test_all_companies_are_counted_company_by_company_including_those_with_none(self):
        out = json.loads(tools.list_documents(self.SEPTEMBER))
        self.assertEqual(self.counts(out), [
            ("70EXP · D.1 บริษัท แก้วกานดา บิวตี้ สโตร์ จำกัด", 3),
            ("70EXP · D.3 บริษัท ดาวเหนือ ไอที ซัพพลาย จำกัด", 2),
            ("70EXP · D.2 บริษัท ภูผาแก้ว จำกัด", 1),
            ("not chosen yet", 1),          # 没选账套的另算一行
            ("70EXP · D.4 Suan Co", 0)])    # 9 月有单据、都录好了：说得出「这家没有」
        # 只有 8 月单据的那家不在 9 月的清单里；键仍给，模型调工具要用
        self.assertNotIn(self.OLD, [item.get("account_set_key") for item in out["by_account_set"]])
        self.assertEqual(out["by_account_set"][0]["account_set_key"], self.KEAW)
        self.assertEqual(out["by_account_set"][0]["connection"], "EXP1")
        self.assertEqual(sum(item["count"] for item in out["by_account_set"]), out["total"])
        # 按连接再按账套分组计数（都是单列分组），用的是这次的条件与同一时间范围
        self.assertEqual({call["group_by"] for call in self.grouped}, {"push_connection", "push_account_set"})
        self.assertIn(["not in", ["pending", "success"]],
                      [call["filters"].get("last_push_status") for call in self.grouped])
        self.assertTrue(all(call["filters"]["invoice_date"] == ["between", ["2026-09-01", "2026-09-30"]]
                            for call in self.grouped))

    def test_a_plain_date_range_is_counted_once(self):
        # 只有时间范围、没有别的条件：在这段时间有单据的各家就是答案，分组计数只查一遍（按连接一次、连接里按账套一次）
        out = json.loads(tools.list_documents({"invoice_date_from": "2026-09-01", "invoice_date_to": "2026-09-30"}))
        self.assertEqual(self.counts(out), [
            ("70EXP · D.1 บริษัท แก้วกานดา บิวตี้ สโตร์ จำกัด", 4),
            ("70EXP · D.3 บริษัท ดาวเหนือ ไอที ซัพพลาย จำกัด", 3),
            ("70EXP · D.2 บริษัท ภูผาแก้ว จำกัด", 2),
            ("70EXP · D.4 Suan Co", 1),
            ("not chosen yet", 1)])
        # 另两次按连接分组数停在「待选账套」的（定时任务 T1 一组、自动推判出 book_many 一组；这里一张都没有，不再往下按账套分）
        self.assertEqual([call["group_by"] for call in self.grouped],
                         ["push_connection", "push_account_set", "push_connection", "push_connection"])

    def test_counts_cover_every_matching_document_not_only_this_page(self):
        out = json.loads(tools.list_documents({**self.SEPTEMBER, "limit": 2}))
        self.assertEqual((out["count"], out["total"], out["next_offset"]), (2, 7, 2))
        self.assertEqual(sum(item["count"] for item in out["by_account_set"]), 7)

    def test_filters_read_after_fetching_count_the_rows_that_matched(self):
        # 按方向筛走「取回后再筛」那条路：各家按筛完的行数；ภูผาแก้ว 9 月等着录入的只有销项，进项记 0
        out = json.loads(tools.list_documents({**self.SEPTEMBER, "direction": "purchase", "totals": True}))
        self.assertEqual(self.counts(out), [
            ("70EXP · D.1 บริษัท แก้วกานดา บิวตี้ สโตร์ จำกัด", 2),
            ("70EXP · D.3 บริษัท ดาวเหนือ ไอที ซัพพลาย จำกัด", 1),
            ("not chosen yet", 1),
            ("70EXP · D.2 บริษัท ภูผาแก้ว จำกัด", 0),
            ("70EXP · D.4 Suan Co", 0)])

    def test_a_truncated_scan_never_counts_an_unreached_company_as_none(self):
        """审查 2026-10-15：取回后再筛只看最新的 LIST_SCAN_MAX 张时，没看到的账套原来记 0，模型会答「这家没有」。"""
        # 只看了最新的两张，都是 แก้วกานดา 的（一张销项、一张进项）；ดาวเหนือ 与没选账套的进项排在后面、没看到
        with mock.patch.object(tools, "LIST_SCAN_MAX", 2), mock.patch.object(tools, "LIST_SCAN_PAGE", 2):
            out = json.loads(tools.list_documents({**self.SEPTEMBER, "direction": "purchase"}))
        self.assertIs(out["complete"], False)
        self.assertIs(out["by_account_set_complete"], False)
        rows = {item.get("account_label", item.get("push_target")): item for item in out["by_account_set"]}
        self.assertEqual(rows["70EXP · D.1 บริษัท แก้วกานดา บิวตี้ สโตร์ จำกัด"]["count"], 1)  # 看到的张数：下限
        self.assertNotIn("not chosen yet", rows)
        for name in ("70EXP · D.3 บริษัท ดาวเหนือ ไอที ซัพพลาย จำกัด", "70EXP · D.2 บริษัท ภูผาแก้ว จำกัด",
                     "70EXP · D.4 Suan Co"):
            self.assertIsNone(rows[name]["count"], name)  # 没看到：不给 0
        self.assertTrue(all(item["partial"] for item in out["by_account_set"]))
        self.assertNotIn(0, [item["count"] for item in out["by_account_set"]])
        self.assertIn("never say a company has none", out["note"])
        # 看完了的照旧：0 张也列、不标 partial
        whole = json.loads(tools.list_documents({**self.SEPTEMBER, "direction": "purchase"}))
        self.assertNotIn("by_account_set_complete", whole)
        self.assertFalse(any("partial" in item for item in whole["by_account_set"]))
        self.assertIn(0, [item["count"] for item in whole["by_account_set"]])
        listing = {tool["name"]: tool for tool in tools.TOOLS}["cowork_list_documents"]["description"]
        self.assertIn("When complete is false", listing)
        self.assertIn("never say it has none", listing)

    def test_a_search_or_one_account_set_gives_no_company_list(self):
        self.assertNotIn("by_account_set", json.loads(tools.list_documents({**self.SEPTEMBER, "search": "CN6909"})))
        self.rows = [row for row in self.rows if not row["push_account_set"]]
        self.assertNotIn("by_account_set", json.loads(tools.list_documents(self.SEPTEMBER)))  # 全没选账套：没有可分的

    def test_cc_is_told_what_all_companies_means(self):
        guidance = " ".join(tools.GUIDANCE)
        self.assertIn("When the user asks about all companies (ทุกเจ้า, all clients), leave out connection, "
                      "account_set_key and search even if the conversation was about one company", guidance)
        self.assertIn("by_account_set", guidance)
        listing = {tool["name"]: tool for tool in tools.TOOLS}["cowork_list_documents"]["description"]
        self.assertIn("Without account_set_key and search, by_account_set gives every account set (company)", listing)

    def _stopped_rows(self, current=""):
        """2026-10-19 验收：同一家两份同期账套（T.7 / 67NIEXCP）停下的单，票上记的是定时任务的默认账套（这里 ดาวเหนือ 那份），
        一张定时任务 T1 停下（多于一份），一张自动推前判出 ``book_many``（票上是 ภูผาแก้ว 那份）。"""
        self.rows += [
            {"name": "T1STOP", "invoice_no": "T1STOP", "invoice_date": "2026-09-08", "push_connection": "EXP1",
             "push_account_set": self.DAO, "last_push_status": "", "last_push_reason": "cowork.folder.account_set_ambiguous",
             "total_amount": "107", "pages": json.dumps([{"fields": {"direction": "purchase"}}])},
            {"name": "MANY", "invoice_no": "MANY", "invoice_date": "2026-09-09", "push_connection": "EXP1",
             "push_account_set": self.PHU, "last_push_status": "", "last_push_reason": "", "auto_class": "C",
             "auto_reasons": "book_many,amount_math", "total_amount": "107",
             "pages": json.dumps([{"fields": {"direction": "purchase"}}])}]
        books = [{"key": "s:\\68exp\\t7", "label": "T.7 ตัวอย่าง"}, {"key": "s:\\68exp\\67niexcp", "label": "67NIEXCP ตัวอย่าง"}]
        pending = types.SimpleNamespace(
            account_set_stop=lambda row: row.get("last_push_reason") == "cowork.folder.account_set_ambiguous" or (
                "book_many" in str(row.get("auto_reasons") or "") and not row.get("last_push_status")),
            account_set_options=lambda row: {"account_sets": books, "current": current})
        patcher = mock.patch.dict(sys.modules, {"pearnly_cowork.companies": types.SimpleNamespace(pending=pending),
                                                "pearnly_cowork.companies.pending": pending})
        patcher.start()
        self.addCleanup(patcher.stop)
        return books

    def test_documents_stopped_at_the_account_set_are_not_reported_under_the_stored_one(self):
        books = self._stopped_rows()
        dao, phu = "70EXP · D.3 บริษัท ดาวเหนือ ไอที ซัพพลาย จำกัด", "70EXP · D.2 บริษัท ภูผาแก้ว จำกัด"
        # 库里数（只有时间范围 / 带条件）、取回后再筛两条路；票上那两份账套的张数与没有这两张时一样
        for call, unchanged in (({"invoice_date_from": "2026-09-01", "invoice_date_to": "2026-09-30", "limit": 50},
                                 {dao: 3, phu: 2}),
                                ({**self.SEPTEMBER, "limit": 50}, {dao: 2, phu: 1}),
                                ({**self.SEPTEMBER, "direction": "purchase", "totals": True, "limit": 50},
                                 {dao: 1, phu: 0})):
            out = json.loads(tools.list_documents(call))
            docs = {doc["name"]: doc for doc in out["documents"]}
            for name in ("T1STOP", "MANY"):
                doc = docs[name]
                self.assertNotIn("push_account_set", doc)
                self.assertNotIn("account_label", doc)
                self.assertEqual((doc["push_target"], doc["account_set_options"]), ("account set not chosen yet", books))
                self.assertNotIn("auto_reasons", doc)
                self.assertNotIn(dao, json.dumps(doc, ensure_ascii=False))
                self.assertNotIn(phu, json.dumps(doc, ensure_ascii=False))
            # 普通单照旧按票上的账套报
            self.assertEqual(docs["NF-2026-091744"]["account_label"], dao)
            counts = dict(self.counts(out))
            self.assertEqual(counts["account set not chosen yet"], 2, call)
            self.assertEqual({name: counts[name] for name in unchanged}, unchanged, call)
            self.assertEqual(sum(item["count"] or 0 for item in out["by_account_set"]), out["total"], call)

    def test_a_remembered_account_set_in_use_is_reported_for_a_stopped_document(self):
        self._stopped_rows(current="s:\\68exp\\t7")
        docs = {doc["name"]: doc for doc in json.loads(tools.list_documents({**self.SEPTEMBER, "limit": 50}))["documents"]}
        for name in ("T1STOP", "MANY"):
            doc = docs[name]
            self.assertEqual((doc["account_label"], doc["push_account_set"], doc["account_set_remembered"]),
                             ("T.7 ตัวอย่าง", "s:\\68exp\\t7", True))
            self.assertLess(list(doc).index("account_label"), list(doc).index("push_account_set"))
            self.assertNotIn("push_target", doc)


class ThisMonthTests(unittest.TestCase):
    """第 2 条之一（2026-10-13 录屏 L8）：CC 自己刚说「这个月的报表在对话里」（9 月），会计接着问「这个月还有哪些票卡着」，
    CC 按 10 月查、答「没有」；之前「แก้วกานดาเดือนนี้ภาษีขายภาษีซื้อเท่าไหร่」也先答了 10 月的 0。会计说的这个月是在做的那期。"""

    def test_this_month_follows_the_month_being_filed_and_is_confirmed_when_unsure(self):
        line = next(line for line in tools.GUIDANCE if line.startswith("'This month'"))
        self.assertIn("a month already being discussed in this conversation is the one meant", line)
        self.assertIn("early in a month it is usually last month's filing", line)
        self.assertIn("confirm the month in one short question before looking anything up", line)


class CompanyNamedForADocumentTests(unittest.TestCase):
    """第 4 条（2026-10-13 录屏 phone-09）：手机拍了简易税票（ศรีกรุง เครื่องเขียน SK-6910-01284，642.00），同一句写
    「อันนี้ของดาวเหนือ ค่าเครื่องเขียน」。CC 只识别了（一步），答「票上没有 ดาวเหนือ 的名字，所以还没认定是他的费用；要送进
    Express 请告诉公司名」。

    查清拦在哪一层：推送的服务端规则（`targets.account_match`）对没有买方的票不拦，按用户选的账套推；识别不做公司归属；
    拦住的是 CC 的说法（只在「要录进 ERP 且没说去哪」时才去选账套，把会计员说的公司当成待核实）。修法：说明写口径
    （会计员说了是哪家公司的就录进那家的账套、简易税票没有买方不必有公司名、票面买方是别家才提），规则不变并钉住；
    照片先「仅识别」、会计员随后才说公司时，再交同一个附件拿回原来那份并指向按账套推送（推送指定账套见 PushTargetTests）。"""

    OWN_TAX, OTHER_TAX = "0105551234567", "0105559999996"  # 校验位都对
    # 对话附件与识别服务的替身同 RecognizeAttachmentTests（不继承：免得把那边的测试再跑一遍）
    setUp, _attachment, _submit = (RecognizeAttachmentTests.setUp, RecognizeAttachmentTests._attachment,
                                   RecognizeAttachmentTests._submit)

    def _rule(self):
        spec = importlib.util.spec_from_file_location("cowork_account_match", Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/express_rules/targets/account_match.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_the_push_rule_takes_a_document_with_no_buyer_to_the_company_named(self):
        rule = self._rule()
        account = {"source_id": r"c:\account\70exp\dem003", "attributes": {
            "tax_id": self.OWN_TAX, "period_start": "2025-11-01", "period_end": "2026-10-31", "next_end": "2027-10-31"}}
        abb = {"document_type": "simplified_tax_invoice", "seller_name": "บริษัท ศรีกรุง เครื่องเขียน จำกัด",
               "seller_tax": "0105599220311", "date": "2026-10-13", "total_amount": "642.00"}
        self.assertEqual(rule.conflict("express", account, fields=abb), "")
        # 有买方的也照推（用户 2026-11-04：Express 不按单据本方税号拦）：买方是别家、是这家都过
        self.assertEqual(rule.conflict("express", account, fields={**abb, "buyer_tax": self.OTHER_TAX}), "")
        self.assertEqual(rule.conflict("express", account, fields={**abb, "buyer_tax": self.OWN_TAX}), "")
        courier = {"document_type": "simplified_tax_invoice", "seller_name": "บริษัท ด่วนจี่ เอ็กซ์เพรส",
                   "seller_tax": "0105599220248", "buyer_name": "", "buyer_tax": "", "date": "2026-10-14",
                   "total_amount": "285.00", "vat": "18.64"}
        self.assertEqual(rule.conflict("express", account, fields=courier), "")
        self.assertEqual(rule.conflict("express", account, fields={**courier, "buyer_tax": self.OTHER_TAX}), "")
        # 只拦日期落在账套整个会计期间（含次年段）之外的
        self.assertEqual(rule.conflict("express", account, fields={**abb, "date": "2027-11-01"}), rule.PERIOD_MISMATCH)

    def test_cc_is_told_the_users_word_names_the_company(self):
        line = next(line for line in tools.GUIDANCE if line.startswith("When the user says which company"))
        self.assertIn("enter it into that company's account set (find it with cowork_intake_options search) without "
                      "asking for the company again", line)
        self.assertIn("Abbreviated tax invoices and receipts often name no buyer: the user's word is enough", line)
        self.assertIn("Point out a conflict only when the document names a different buyer", line)
        recognize = {tool["name"]: tool for tool in tools.TOOLS}["cowork_recognize_attachments"]["description"]
        self.assertIn("a company the user names is where: its account set, found there with search", recognize)

    def _refuse_other_choices(self, earlier="saved", taken=()):
        """识别服务的口径：同一份原件第一次交的参数定了，再交不同参数就拒（`ocr.execution.service._admitted`）。
        ``taken``：这些请求号早先已按别的口径交过；``earlier``：早先那份的状态（None = 没交过）。"""
        first = {key: {"earlier": True} for key in taken}

        def submit(source, key, **choices):
            self.submitted.append((source, key, choices))
            if first.setdefault(key, choices) != choices:
                raise frappe.ValidationError("This original already has a recognition task with different parameters.")
            return {"name": "B-" + key, "state": "saved"}

        ocr = sys.modules["pearnly_cowork.ocr.execution.service"]
        ocr.submit = submit
        ocr.recognized = lambda source: {"name": "B-earlier", "state": earlier} if earlier else None
        return ocr

    def test_naming_the_company_after_recognizing_gives_back_the_earlier_result_to_push(self):
        self._refuse_other_choices()
        first = json.loads(tools.recognize_attachments({"files": ["file_abc"], "direction": "purchase"}))["results"][0]
        self.assertNotIn("recognized_before", first)
        again = json.loads(tools.recognize_attachments({
            "files": ["file_abc"], "direction": "purchase", "target": "express", "connection": "C1",
            "account_set_key": "K"}))["results"][0]
        self.assertEqual((again["batch"], again["state"], again["recognized_before"]), ("B-earlier", "saved", True))
        self.assertIn("cowork_push_documents with connection and account_set_key", again["note"])
        self.assertIn("not recognized or charged again", again["note"])
        self.assertEqual(again["documents"][0]["invoice_no"], "R308")
        self.assertNotIn("status", again)
        self.assertEqual([key for _name, _content, key in self.created], ["assistant:file_abc"] * 2)

    def _declared(self):
        declared = []
        tools.storage.declare_direction = lambda names, direction: declared.append((list(names), direction)) or names
        self.addCleanup(setattr, tools.storage, "declare_direction", lambda names, direction: [])
        return declared

    def test_the_direction_said_after_recognizing_lands_on_the_recognized_documents(self):
        """2026-10-15 testcowork：先「仅识别」，会计员说「ค่าขนส่ง ส่งเข้า Express」后 CC 带 direction=purchase 再交，
        识别服务按第一次的口径拿回原来那份，票上方向空着。现在把这次说明的方向写到识别出的票上（已有方向的由存储层保留）。"""
        self._refuse_other_choices()
        declared = self._declared()
        commits = frappe.commits
        json.loads(tools.recognize_attachments({"files": ["file_abc"], "target": "none"}))
        self.assertEqual(declared, [])  # 第一次照常按批次口径识别，没有要补的
        again = json.loads(tools.recognize_attachments({
            "files": ["file_abc"], "direction": "purchase", "target": "express", "connection": "C1",
            "account_set_key": "K"}))["results"][0]
        self.assertTrue(again["recognized_before"])
        self.assertEqual(declared, [(["H1"], "purchase")])
        self.assertGreater(frappe.commits, commits)

    def test_no_direction_or_a_fresh_recognition_writes_nothing(self):
        self._refuse_other_choices()
        declared = self._declared()
        tools.recognize_attachments({"files": ["file_abc"], "direction": "purchase"})  # 第一次：方向随批次落到票上
        tools.recognize_attachments({"files": ["file_abc"], "target": "express", "connection": "C1",
                                     "account_set_key": "K"})  # 再交没说方向
        self.assertEqual(declared, [])

    def test_a_direction_that_cannot_be_written_does_not_fail_the_recognition(self):
        self._refuse_other_choices()
        tools.recognize_attachments({"files": ["file_abc"]})

        def refuse(names, direction):
            raise frappe.ValidationError("The record changed. Reload it before saving.")

        tools.storage.declare_direction = refuse
        self.addCleanup(setattr, tools.storage, "declare_direction", lambda names, direction: [])
        rollbacks = frappe.rollbacks
        out = json.loads(tools.recognize_attachments({"files": ["file_abc"], "direction": "sales", "target": "express",
                                                      "connection": "C1", "account_set_key": "K"}))["results"][0]
        self.assertEqual((out["state"], out["recognized_before"]), ("saved", True))
        self.assertGreater(frappe.rollbacks, rollbacks)

    def test_an_earlier_failed_recognition_is_tried_again_with_the_new_choices(self):
        self._refuse_other_choices("failed", taken=("assistant:file_f",))
        out = json.loads(tools.recognize_attachments({"files": ["file_f"], "target": "express", "connection": "C1",
                                                      "account_set_key": "K"}))["results"][0]
        self.assertEqual((out["batch"], out["attempt"]), ("B-assistant:file_f:2", 2))
        self.assertNotIn("recognized_before", out)
        self.assertEqual(self.submitted[-1][2]["account_set_key"], "K")

    def test_a_refusal_without_an_earlier_recognition_is_still_reported(self):
        ocr = self._refuse_other_choices(None)
        ocr.submit = lambda source, key, **choices: (_ for _ in ()).throw(frappe.ValidationError("Invalid push target."))
        out = json.loads(tools.recognize_attachments({"files": ["file_abc"]}))["results"][0]
        self.assertEqual(out, {"file": "file_abc", "status": "not_started", "reason": "Invalid push target."})


class StoppedAccountSetTests(unittest.TestCase):
    """2026-10-19 验收：一张单停在「该公司有多份账套覆盖单据日期」（候选 T.7 / 67NIEXCP），票上的 push_account_set 是定时任务的
    默认账套 t9niexcp，CC 在对话里把它说成「T.9 账套」。详情、识别结果、推送要选的项与推送都不按票上那份报 / 用：没定说还没定、
    给候选；记住了现用账套、仍算数的报记住的那份；普通单照旧。"""

    T9 = "c:\\70exp\\t9niexcp"
    BOOKS = [{"key": "s:\\68exp\\t7", "label": "T.7 ตัวอย่าง"}, {"key": "s:\\68exp\\67niexcp", "label": "67NIEXCP ตัวอย่าง"}]

    def setUp(self):
        self.current, self.pushed, self.chosen = "", [], []
        pending = types.SimpleNamespace(
            account_set_stop=lambda row: row.get("last_push_reason") == "cowork.folder.account_set_ambiguous",
            account_set_options=lambda row: {"account_sets": list(self.BOOKS), "current": self.current},
            current_book_options=lambda row: list(self.BOOKS))

        def push_to_account_set(name, key, posting_kind=None):
            self.chosen.append((name, key))
            if key not in {item["key"] for item in self.BOOKS}:
                return {"document": name, "status": "stale"}, {}
            return ({"document": name, "status": "sent", "current_book": key, "settled": 1},
                    {"document": name, "status": "sent", "adapter": "express", "record": "PR1"})

        pending_api = types.SimpleNamespace(push_to_account_set=push_to_account_set)
        history = types.ModuleType("pearnly_core.express_rules.contracts.history")
        history.primary_page_fields = lambda pages: (pages[0].get("fields") or {}) if pages else {}
        history.primary_page = lambda pages: pages[0] if pages else {}
        contracts = sys.modules["pearnly_cowork.contracts"]
        patchers = [mock.patch.dict(sys.modules, {
                        "pearnly_cowork.companies": types.SimpleNamespace(pending=pending),
                        "pearnly_cowork.companies.pending": pending,
                        "pearnly_cowork.assistant": types.SimpleNamespace(pending_api=pending_api),
                        "pearnly_cowork.assistant.pending_api": pending_api,
                        "pearnly_core.express_rules.contracts.history": history}),
                    mock.patch.object(contracts, "history", history, create=True),
                    mock.patch.object(tools, "_account_names",
                                      lambda cache, connection: {tools._account_key(self.T9): "70EXP · T.9 ตัวอย่าง"}),
                    mock.patch.object(tools, "_automation_of", lambda name: None),
                    mock.patch.object(tools, "_settle", lambda results: [
                        item.pop("record", None) and item.update(status="queued") for item in results]),
                    mock.patch.object(tools, "_push_one", lambda *args: self.pushed.append(args) or {"status": "sent"})]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def doc(self, reason="cowork.folder.account_set_ambiguous", **extra):
        return {"name": "H1", "push_connection": "EXP1", "push_account_set": self.T9, "last_push_status": "",
                "last_push_reason": reason, "invoice_date": "2026-09-08", "pages": [{"fields": {}}], **extra}

    def assertNoStoredSet(self, out):
        text = json.dumps(out, ensure_ascii=False)
        self.assertNotIn("t9niexcp", text)
        self.assertNotIn("T.9", text)

    def test_the_detail_and_the_recognition_result_give_the_candidates(self):
        detail = tools._detail(self.doc())
        self.assertNoStoredSet(detail)
        self.assertEqual((detail["push_target"], detail["handling_choice_needed"], detail["current_book_options"]),
                         ("account set not chosen yet", "current_book", self.BOOKS))
        self.assertNotIn("account_set_options", detail)  # 同一组候选不给两遍
        with mock.patch.object(tools.storage, "read", lambda name: name), \
                mock.patch.object(tools.storage, "project", create=True, new=lambda name: self.doc()):
            result = tools._document("H1")
        self.assertNoStoredSet(result)
        self.assertEqual((result["push_target"], result["account_set_options"]), ("account set not chosen yet", self.BOOKS))
        # 记住了现用账套、仍算数：报记住的那份
        self.current = "s:\\68exp\\t7"
        detail = tools._detail(self.doc())
        self.assertNoStoredSet(detail)
        self.assertEqual((detail["account_label"], detail["push_account_set"], detail["account_set_remembered"]),
                         ("T.7 ตัวอย่าง", "s:\\68exp\\t7", True))
        # 普通单照旧
        plain = tools._detail(self.doc(reason=""))
        self.assertEqual((plain["account_label"], plain["push_account_set"]), ("70EXP · T.9 ตัวอย่าง", self.T9))
        self.assertNotIn("push_target", plain)

    def test_pushing_does_not_fall_back_to_the_stored_set(self):
        stored = types.SimpleNamespace(**self.doc(), posting_kind="", record_version=1, last_push_record="")
        stored.get = lambda key, default=None: getattr(stored, key, default)
        with mock.patch.object(tools.storage, "read", lambda name: stored), \
                mock.patch.object(tools.storage, "project", create=True, new=lambda doc: self.doc()):
            out = json.loads(tools.push_documents({"documents": ["H1"]}))["results"][0]
            self.assertEqual((out["status"], out["reason"], out["account_set_options"]),
                             ("needs_choice", "account_set_not_chosen", self.BOOKS))
            self.assertEqual((self.pushed, self.chosen), ([], []))
            # 说了候选里的一份：走待处理当场换账套同一条（推成了才抄去向、记现用账套）
            out = json.loads(tools.push_documents({"documents": ["H1"], "account_set_key": "s:\\68exp\\67niexcp"}))
            self.assertEqual(self.chosen, [("H1", "s:\\68exp\\67niexcp")])
            self.assertEqual((out["results"][0]["status"], out["results"][0]["current_book"]),
                             ("queued", "s:\\68exp\\67niexcp"))
            self.assertEqual(out["results"][0]["settled"], 1)  # 同组跟着走了几张，照实交给 CC（10-19 验收「G 不动」）
            # 不在候选里：不推，给候选
            out = json.loads(tools.push_documents({"documents": ["H1"], "account_set_key": self.T9}))["results"][0]
            self.assertEqual((out["status"], out["reason"]), ("needs_choice", "account_set_not_chosen"))
            # 记住了现用账套：推往 / 看记住的那份
            self.current, self.chosen[:] = "s:\\68exp\\t7", []
            json.loads(tools.push_documents({"documents": ["H1"]}))
            self.assertEqual(self.chosen, [("H1", "s:\\68exp\\t7")])
            # 普通单照旧走 _push_one、按票上那份看
            stored.last_push_reason = ""
            json.loads(tools.push_documents({"documents": ["H1"]}))
            self.assertEqual(self.pushed, [("H1", None, None, None)])
        self.assertEqual(self.pushed[-1:], [("H1", None, None, None)])

    def test_cc_is_told_a_stopped_document_has_no_account_set_yet(self):
        declared = {tool["name"]: tool["description"] for tool in tools.TOOLS}
        for name in ("cowork_list_documents", "cowork_document_detail", "cowork_push_documents"):
            self.assertIn("account set not chosen yet", declared[name], name)
            self.assertIn("never name one as its account set", declared[name], name)
        # 推停下的单、记成现用账套时：同组跟着走的张数要告诉用户、它们没被推（10-19 验收：CC 说成「G 不动」）；说明与结果同名
        for name in ("cowork_push_documents", "cowork_choose_document_policy"):
            for field in ("same_group", "same_group_note", "invoice_no", "counterparty", "waits_at", "pushed false"):
                self.assertIn(field, declared[name], (name, field))
            self.assertIn("in the same reply", declared[name].lower(), name)

    def test_the_same_group_is_listed_in_the_result_with_a_note_to_tell_the_user(self):
        """10-19 lab 连续两轮：推 H 用 T.7，同组的 I 也改用 T.7 往下判了，回包只有 ``settled``，CC 只讲 H 要选科目。结果里直接列出
        同组每张（单号、对方、停在哪一步）、``pushed`` False，整体结果带一句转告提示；current_book 同样；没接着判的不带。"""
        stored = types.SimpleNamespace(**self.doc(), posting_kind="", record_version=1, last_push_record="")
        stored.get = lambda key, default=None: getattr(stored, key, default)
        others = {
            "I1": {"name": "I1", "invoice_no": "IV-0091", "seller_name": "ร้าน ก", "buyer_name": "บริษัท เรา",
                   "last_push_reason": "choice_needed:account,party", "auto_class": "", "auto_proposal": "",
                   "pages": json.dumps([{"fields": {"direction": "purchase"}}])},
            "I2": {"name": "I2", "invoice_no": "", "seller_name": "บริษัท เรา", "buyer_name": "ลูกค้า ข",
                   "last_push_reason": "", "auto_class": "B", "auto_proposal": "{\"a\": 1}",
                   "pages": [{"fields": {"direction": "sales", "invoice_number": "SO-7"}}]},
            "I3": {"name": "I3", "invoice_no": "IV-3", "seller_name": "ร้าน ค", "last_push_reason":
                   "document_policy_needed_payment_evidence", "pages": "[]"}}
        settled = {"names": ["I1", "I2", "I3", "GONE"]}

        def read(name):
            if name == "H1":
                return stored
            if name not in others:
                raise frappe.DoesNotExistError(name)
            return others[name]

        def push_to_account_set(name, key, posting_kind=None):
            names = settled["names"]
            return ({"document": name, "status": "needs_choice", "current_book": key, "settled": len(names),
                     **({"settled_documents": names} if names else {})},
                    {"document": name, "status": "needs_choice", "reason": "choice_needed:account"})

        pending_api = sys.modules["pearnly_cowork.assistant.pending_api"]
        push_contracts = types.ModuleType("pearnly_core.express_rules.contracts.push")
        push_contracts.normalize_direction = lambda value: value if value in ("sales", "purchase") else None
        modules = {"pearnly_core.express_rules.contracts.push": push_contracts,
                   "pearnly_cowork.history.document_policy": types.SimpleNamespace(),
                   "pearnly_cowork.push.application.goods_posting": types.SimpleNamespace()}
        with mock.patch.object(tools.storage, "read", read), \
                mock.patch.object(tools.storage, "project", create=True, new=lambda doc: self.doc()), \
                mock.patch.object(pending_api, "push_to_account_set", push_to_account_set), \
                mock.patch.dict(sys.modules, modules):
            out = json.loads(tools.push_documents({"documents": ["H1"], "account_set_key": "s:\\68exp\\t7"}))
            group = out["results"][0]["same_group"]
            self.assertEqual(group, {"count": 4, "account_set": "T.7 ตัวอย่าง", "pushed": False, "documents": [
                {"document": "I1", "invoice_no": "IV-0091", "counterparty": "ร้าน ก",
                 "waits_at": "waits for the user to choose: account, party"},
                {"document": "I2", "invoice_no": "SO-7", "counterparty": "ลูกค้า ข",  # 销项：对方是买方
                 "waits_at": "a proposal is ready; it is pushed only when the user asks"},
                {"document": "I3", "invoice_no": "IV-3", "counterparty": "ร้าน ค",
                 "waits_at": "waits for the handling choice (enter or skip) for payment_evidence documents"}]})
            self.assertEqual(out["same_group_note"],
                             "Tell the user: 4 other documents of the same company and dates now use T.7 ตัวอย่าง too "
                             "and each waits at its next step (same_group lists them); none of them was pushed.")
            self.assertNotIn("settled_documents", json.dumps(out))
            self.assertNoStoredSet(out)
            # current_book 同一口径
            out = json.loads(tools.choose_document_policy({"document": "H1", "value": "current_book",
                                                           "account_set_key": "s:\\68exp\\t7"}))
            self.assertEqual((out["status"], out["same_group"], out["same_group_note"].split(":")[0]),
                             ("saved", group, "Tell the user"))
            self.assertNotIn("settled_documents", out)
            # 只接着判了一张：单数
            settled["names"] = ["I1"]
            out = json.loads(tools.push_documents({"documents": ["H1"], "account_set_key": "s:\\68exp\\t7"}))
            self.assertTrue(out["same_group_note"].startswith("Tell the user: 1 other document of the same company"))
            # 没接着判的：不带
            settled["names"] = []
            out = json.loads(tools.push_documents({"documents": ["H1"], "account_set_key": "s:\\68exp\\t7"}))
            self.assertEqual(out["results"][0]["settled"], 0)
            self.assertNotIn("same_group", out["results"][0])
            self.assertNotIn("same_group_note", out)
            out = json.loads(tools.choose_document_policy({"document": "H1", "value": "current_book",
                                                           "account_set_key": "s:\\68exp\\t7"}))
            self.assertEqual(out["settled"], 0)
            self.assertNotIn("same_group", out)
            self.assertNotIn("same_group_note", out)


def _mrerp_view(menus=(), defaults=(), options=3):
    """MR.ERP 菜单视图（`connections.service.mrerp_menu` 的形状）：``menus`` / ``defaults`` 里的项要人选，其余已选好。"""
    kinds = {kind: {"page": "p", "options": [{"idmenu": "68", "label": "ซื้อ"}, {"idmenu": "454", "label": "ซื้อ2"}],
                    "chosen": None if kind in menus else "68", "reason": None, "needed": kind in menus}
             for kind in ("purchase", "purchase_expense", "sales_credit", "sales_cash")}
    fields = {field: {"options": [{"code": f"{field[:3]}{i:03d}", "name": f"name {i}"} for i in range(options)],
                      "chosen": None if field in defaults else f"{field[:3]}000", "reason": None,
                      "needed": field in defaults}
              for field in ("branch", "dept", "employee", "customer_type", "ar_account", "bank_account", "supplier_type",
                            "ap_account", "expense_account")}
    return {"account_set_key": "12:3", "known": True, "observed_at": "2026-10-19T01:00:00", "kinds": kinds,
            "defaults": {"known": True, "fields": fields}}


class MrErpTests(unittest.TestCase):
    """2026-10-19「cc 全是围绕 exp 在做……让 cc 兼容」：MR.ERP 账套推之前要选的只有导入菜单与默认值（同网页推送前那一步），
    没有按单据选的项；回读 / 报税草稿 / 公司规则只给 Express；CC 的说明讲清两者的差别。"""

    def setUp(self):
        self.failures, self.submitted = [], []
        self.doc = types.SimpleNamespace(
            last_push_status="", push_connection="MR1", push_account_set="12:3", posting_kind="", record_version=1,
            last_push_record="", last_push_reason="", pages=json.dumps([{"fields": {"direction": "purchase"}}]))
        self.view = _mrerp_view(menus=("purchase",))
        history = types.ModuleType("pearnly_core.express_rules.contracts.history")
        history.primary_page_fields = lambda pages: (pages[0].get("fields") or {}) if pages else {}
        history.primary_page = lambda pages: pages[0] if pages else None
        push = types.ModuleType("pearnly_core.express_rules.contracts.push")
        push.clean_tax_id = str  # 共用规则层 `push.field_clean` 顶上导入
        push.normalize_direction = lambda value: value if value in ("purchase", "sales") else None
        contracts = sys.modules.setdefault("pearnly_cowork.contracts", types.ModuleType("pearnly_cowork.contracts"))
        patches = [
            mock.patch.dict(sys.modules, {"pearnly_core.express_rules.contracts.history": history,
                                          "pearnly_core.express_rules.contracts.push": push}),
            mock.patch.object(contracts, "history", history, create=True),
            mock.patch.object(contracts, "push", push, create=True),
            mock.patch.object(frappe, "utils", types.SimpleNamespace(get_system_timezone=lambda: "Asia/Bangkok"),
                              create=True),
            mock.patch.object(frappe.db, "get_value",
                              lambda doctype, name, field, *a, **k: ("mrerp", 3) if isinstance(field, list) else "mrerp"),
            mock.patch.object(tools.storage, "read", lambda name: self.doc, create=True),
            mock.patch.object(tools.push_state, "record_failure",
                              lambda *a, **k: self.failures.append((a, k)), create=True),
            mock.patch.object(tools.application, "choices_view", lambda *a, **k: {"needed": [], "options": {}},
                              create=True),
            mock.patch.object(tools.application, "submit",
                              lambda *a, **k: self.submitted.append(a) or {"status": "failed", "reason": "stop"},
                              create=True),
            mock.patch.object(tools.connections, "mrerp_menu", lambda name, key: json.loads(json.dumps(self.view)),
                              create=True)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self._real_rules()

    def test_a_push_waits_for_the_menu_its_direction_uses_like_the_web(self):
        out = tools._push_one("H1")
        self.assertEqual(out["status"], "needs_choice")
        self.assertEqual(out["mrerp_setup"], {"connection": "MR1", "account_set_key": "12:3", "menus": ["purchase"],
                                              "direction": "purchase"})
        self.assertIn("cowork_mrerp_setup", out["note"])
        self.assertEqual(self.submitted, [])  # 不登录 MR.ERP 去试
        (args, kwargs), = self.failures
        self.assertEqual((args, kwargs), (("H1", "ERR_MRERP_MENU_CHOICE_REQUIRED"),
                                          {"connection": "MR1", "account_set": "12:3"}))
        # 只看这个方向会用到的：销项票不因采购菜单没选而停；默认值要选时同样先停
        self.doc.pages = json.dumps([{"fields": {"direction": "sales"}}])
        self.assertEqual(tools._push_one("H1")["status"], "failed")
        self.assertEqual(len(self.submitted), 1)
        self.view = _mrerp_view(defaults=("ar_account",))
        out = tools._push_one("H1")
        self.assertEqual((out["status"], out["mrerp_setup"]["defaults"]), ("needs_choice", ["ar_account"]))
        self.assertEqual(self.failures[-1][0][1], "ERR_MRERP_DEFAULT_CHOICE_REQUIRED")
        # 菜单还没读过（说不出要不要选）：照旧推，MR.ERP 那边推送时再核对
        self.view = {"known": False, "kinds": {}, "defaults": {"known": False, "fields": {}}}
        tools._push_one("H1")
        self.assertEqual(len(self.submitted), 2)

    def test_a_menu_found_missing_while_pushing_is_a_choice_not_a_failure(self):
        item = {"document": "H1", "status": "queued"}
        self.assertTrue(tools._concluded(item, {"status": "manual", "result_unknown": False,
                                                "reason": "ERR_MRERP_MENU_CHANGED"}))
        self.assertEqual(item["status"], "needs_choice")
        self.assertIn("cowork_mrerp_setup", item["note"])
        other = {"document": "H2"}
        tools._concluded(other, {"status": "manual", "result_unknown": False, "reason": "ERR_BUSINESS: x"})
        self.assertEqual(other["status"], "failed")
        # 详情里停在这一步的单也指去 cowork_mrerp_setup（不是这张单的口径选择）
        found = tools._detail({"name": "H1", "pages": [], "last_push_reason": "ERR_MRERP_DEFAULT_CHANGED"})
        self.assertIn("cowork_mrerp_setup", found["note"])
        self.assertNotIn("handling_choice_needed", found)

    def test_the_setup_view_is_short_and_follows_the_direction(self):
        self.view = _mrerp_view(menus=("purchase",), defaults=("ap_account",), options=200)
        with mock.patch.object(tools.connections_api, "mrerp_menu", lambda name, key: json.loads(json.dumps(self.view)),
                               create=True):
            out = json.loads(tools.mrerp_setup({"connection": "MR1", "account_set_key": "12:3",
                                                "direction": "purchase", "fields": ["dept"]}))
            searched = json.loads(tools.mrerp_setup({"connection": "MR1", "account_set_key": "12:3",
                                                     "search": "ap_007"}))
        self.assertEqual(set(out["kinds"]), {"purchase", "purchase_expense"})
        fields = out["defaults"]["fields"]
        self.assertNotIn("ar_account", fields)  # 采购用不到应收科目
        self.assertEqual((fields["ap_account"]["options_total"], len(fields["ap_account"]["options"])),
                         (200, tools.CHOICE_OPTIONS_SHOWN))
        self.assertEqual(len(fields["dept"]["options"]), tools.CHOICE_OPTIONS_SHOWN)  # 点了名的
        self.assertNotIn("options", fields["employee"])  # 已选好、没点名：只说选了哪个
        self.assertEqual((fields["employee"]["chosen"], fields["employee"]["chosen_name"]), ("emp000", "name 0"))
        self.assertEqual(out["needed"], {"menus": ["purchase"], "defaults": ["ap_account"]})
        self.assertEqual([row["code"] for row in searched["defaults"]["fields"]["ap_account"]["options"]], ["ap_007"])

    def test_the_setup_view_names_menus_and_keeps_ids_for_calls(self):
        # 10-19 lab：CC 回答里说「idmenu 68」。选过的菜单带上菜单名（同默认值的 chosen_name），编号只留给调用；导入页路径不给
        with mock.patch.object(tools.connections_api, "mrerp_menu", lambda name, key: json.loads(json.dumps(self.view)),
                               create=True):
            out = json.loads(tools.mrerp_setup({"connection": "MR1", "account_set_key": "12:3"}))
        chosen = out["kinds"]["purchase_expense"]
        self.assertEqual((chosen["chosen"], chosen["chosen_label"]), ("68", "ซื้อ"))
        self.assertEqual(chosen["options"], [{"idmenu": "68", "label": "ซื้อ"}, {"idmenu": "454", "label": "ซื้อ2"}])
        self.assertNotIn("chosen_label", out["kinds"]["purchase"])  # 还没选
        self.assertTrue(all("page" not in item for item in out["kinds"].values()))
        # 说明里写明编号、类别、字段名、账套键只给调用，对人说名称：工具说明与每轮的 MR.ERP 说明都带
        by_name = {tool["name"]: tool["description"] for tool in tools.TOOLS}
        self.assertIn(tools.MRERP_NAMES_NOTE, by_name["cowork_mrerp_setup"])
        self.assertIn(tools.MRERP_NAMES_NOTE, tools.MRERP_GUIDANCE)
        self.assertIn(tools.MRERP_GUIDANCE, tools.GUIDANCE)
        for words in ("never say idmenu", "chosen_label", "chosen_name", "account_label"):
            self.assertIn(words, tools.MRERP_NAMES_NOTE)

    def test_vat_drafts_and_readbacks_are_for_express_only(self):
        with mock.patch.dict(sys.modules, {"pearnly_cowork.tax.service": types.SimpleNamespace(
                vat_draft=lambda *a: self.fail("an MR.ERP account set has no readback to draft from"))}):
            out = json.loads(tools.vat_draft({"connection": "MR1", "account_set_key": "12:3", "period": "2026-09"}))
        self.assertEqual(out["status"], "not_applicable")
        by_name = {tool["name"]: tool["description"] for tool in tools.TOOLS}
        self.assertIn("an MR.ERP account set cannot be read back here", by_name["cowork_express_readback"])
        self.assertIn("(not MR.ERP)", by_name["cowork_vat_draft"])

    def test_an_mrerp_task_is_not_saved_before_its_menu_is_chosen(self):
        task = {"title": "Buy", "connection": "MR1", "account_set_key": "12:3", "direction": "purchase",
                "payment": "credit", "reader": "PC|MR1", "root_id": "r", "run_day": 0, "run_time": "22:00"}
        refused = json.loads(tools.folder_task_refusal(task))
        self.assertEqual(refused["status"], "not_saved")
        self.assertEqual(refused["mrerp_setup"]["menus"], ["purchase"])
        batch = json.loads(tools.folder_tasks_refusal({"tasks": [task, {**task, "direction": "sales", "title": "Sell"}]}))
        self.assertEqual([item["task"] for item in batch["failed"]], [1])
        self.view = _mrerp_view()
        self.assertIsNone(tools.folder_task_refusal(task))
        declared = {tool["name"]: tool for tool in tools.TOOLS}
        self.assertEqual(declared["cowork_save_folder_task"]["refuse"], "pearnly_cowork.assistant.tools.folder_task_refusal")
        self.assertEqual(declared["cowork_save_folder_tasks"]["refuse"],
                         "pearnly_cowork.assistant.tools.folder_tasks_refusal")
        with mock.patch.object(frappe.db, "get_value", lambda *a, **k: "express"):
            self.view = _mrerp_view(menus=("purchase",))
            self.assertIsNone(tools.folder_task_refusal(task))  # Express 任务不看 MR.ERP 菜单

    def _real_rules(self):
        """推送同一份判据（方向、货 / 费）按文件载入真的：工具的预判要与推送一致。"""
        loaded = {}
        for name, path in (("pearnly_core.tax_documents.amounts", CORE / "tax_documents/amounts.py"),
                           ("pearnly_core.tax_documents.rules", CORE / "tax_documents/rules.py"),
                           ("pearnly_core.tax_documents.payment_terms", CORE / "tax_documents/payment_terms.py"),
                           ("pearnly_core.express_rules.contracts.push", Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/express_rules/contracts/push.py"),
                           ("pearnly_core.express_rules.push.field_clean", Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/express_rules/push/field_clean.py"),
                           ("pearnly_core.express_rules.push.field_corrections", Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/express_rules/push/field_corrections.py"),
                           ("pearnly_core.express_rules.push.field_rules", Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/express_rules/push/field_rules.py")):
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            patch = mock.patch.dict(sys.modules, {name: module, "pearnly_cowork.push.express":
                                                  sys.modules.get("pearnly_cowork.push.express")
                                                  or types.ModuleType("pearnly_cowork.push.express")})
            patch.start()
            self.addCleanup(patch.stop)
            spec.loader.exec_module(module)
            setattr(sys.modules[name.rpartition(".")[0]], name.rpartition(".")[2], module)
            loaded[name] = module
        patch = mock.patch.object(sys.modules["pearnly_cowork.contracts"], "push",
                                  loaded["pearnly_core.express_rules.contracts.push"], create=True)
        patch.start()
        self.addCleanup(patch.stop)

    def _undeclared(self, **fields):
        """没声明方向的票（入口没选进 / 销项）；推往的账套那家公司在 MR.ERP 登记的税号是 0999900019123。"""
        self.doc.pages = json.dumps([{"fields": {"seller_tax": "0105569004563", "seller_name": "เครื่องเขียน", **fields}}])
        facts = {"account_sets": [{"source_id": "12:3", "attributes": {"tax_id": "0999900019123"}}]}
        lookups = {("Cowork ERP Connection", "workspace"): "W1", ("Cowork Workspace", "tax_id"): "0105551234567"}
        for patch in (mock.patch.object(tools.connections, "account_set_facts", lambda name: facts, create=True),
                      mock.patch.object(frappe.db, "get_value", lambda doctype, name, field, *a, **k: (
                          ("mrerp", 3) if isinstance(field, list) else lookups.get((doctype, field), "mrerp")))):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_menu_and_the_choices_follow_the_document_as_the_push_does(self):
        # 10-19 lab 第 3 张：替客户记账、买方是这家公司的完整税票（文具），CC 推前说走「采购（费用）」，实际进了「采购（货品）」。
        # 采购进哪个菜单按票面（可抵进项的完整税票 → 货品，其余 → 费用），与推送同一判据；方向没声明时按公司税号判，
        # 只问这个方向用得到的（不再把销项才用的银行收款科目、应收科目一起问）
        self._undeclared(document_type="tax_invoice", vat="53.90", buyer_tax="0999900019123", buyer_name="บริษัท ทดสอบ")
        self.view = _mrerp_view(defaults=("bank_account", "ar_account", "ap_account", "supplier_type"))
        self.view["kinds"]["purchase_expense"]["chosen"] = "454"
        pushed = tools._push_one("H1")
        self.assertEqual(pushed["mrerp_setup"]["defaults"], ["supplier_type", "ap_account"])
        self.assertIn("ask the user for all of them in one message", pushed["note"])
        # 第 1 张：无买方的简易税票（别家开来的）→ 采购（费用），菜单是 454
        self._undeclared(document_type="simplified_tax_invoice", vat="42.00")
        self.assertEqual(tools._push_one("H1")["mrerp_setup"]["direction"], "purchase")
        # 卖方是这家公司：销项，只问销项用得到的
        self._undeclared(document_type="tax_invoice", vat="315.00", seller_tax="0999900019123", buyer_tax="0105569004563")
        self.assertEqual(tools._push_one("H1")["mrerp_setup"]["defaults"], ["ar_account", "bank_account"])
        # 详情同样带着（还没推的才带）
        detail = {"name": "H1", "pages": [{"fields": {"document_type": "simplified_tax_invoice", "vat": "1",
                                                      "seller_tax": "0105569004563"}}],
                  "push_connection": "MR1", "push_account_set": "12:3", "last_push_status": ""}
        with mock.patch.object(tools.storage, "project", lambda doc: detail, create=True):
            self.assertEqual(json.loads(tools.document_detail({"document": "H1"}))["mrerp_entry"]["entered_as"],
                             "purchase_expense")
            detail["last_push_status"] = "success"
            self.assertNotIn("mrerp_entry", json.loads(tools.document_detail({"document": "H1"})))

    def test_a_choice_found_while_pushing_lists_everything_the_document_still_needs(self):
        # 推送当中才发现的（执行器把这次读到的存回连接后）：同推之前那一步，一次给全
        self.view = _mrerp_view(defaults=("supplier_type", "ap_account"))
        with mock.patch.object(tools, "_push_listed", lambda *a: {"document": "H1", "status": "sent", "record": "R1"}), \
                mock.patch.object(tools.application, "outcomes", lambda names: {"R1": {
                    "status": "manual", "result_unknown": False, "reason": "ERR_MRERP_DEFAULT_CHOICE_REQUIRED"}},
                    create=True):
            out = json.loads(tools.push_documents({"documents": ["H1"]}))
        item, = out["results"]
        self.assertEqual(item["status"], "needs_choice")
        self.assertEqual(item["mrerp_setup"], {"connection": "MR1", "account_set_key": "12:3",
                                               "defaults": ["supplier_type", "ap_account"], "direction": "purchase"})

    def test_the_setup_card_shows_names_not_parameters(self):
        # 10-19 lab：四张「允许」卡片都列出 account_set_key / connection / defaults JSON / direction 原样
        declared = {tool["name"]: tool for tool in tools.TOOLS}
        self.assertEqual(declared["cowork_mrerp_setup"]["preview"], "pearnly_cowork.assistant.tools.preview_mrerp_setup")
        self.view = _mrerp_view()
        self.view["defaults"]["fields"]["expense_account"]["options"].append({"code": "1150-40", "name": "เครื่องเขียน"})
        with mock.patch.object(tools, "_account_names", lambda cache, connection: {"12:3": "บริษัท ทดสอบ · TEST2019"}):
            rows = tools.preview_mrerp_setup({"connection": "MR1", "account_set_key": "12:3", "direction": "purchase",
                                              "menus": {"purchase": "454", "nonsense": "1"},
                                              "defaults": {"expense_account": "1150-40", "bogus": "x"}})
        self.assertEqual(rows, [
            {"field": "intake.target.accountSet", "before": "", "after": "บริษัท ทดสอบ · TEST2019"},
            {"field": "intake.mrerpMenu.purchase", "before": "ซื้อ", "after": "ซื้อ2"},
            {"field": "intake.mrerpDefault.expense_account", "before": "exp000 · name 0", "after": "1150-40 · เครื่องเขียน"}])
        shown = json.dumps(rows, ensure_ascii=False)
        for raw in ("MR1", "12:3", "direction", "{"):
            self.assertNotIn(raw, shown.replace('{"field"', ""))

    def test_a_duplicate_upload_is_information_not_a_question(self):
        # 10-19 lab：CC 先问「Express 已有同号，是否仍要推」。用户定「推送不查重不拦」
        by_name = {tool["name"]: tool["description"] for tool in tools.TOOLS}
        for name in ("cowork_document_detail", "cowork_recognition_results"):
            self.assertIn("never ask whether to push because of it", by_name[name])
            self.assertIn("says nothing about Express or MR.ERP", by_name[name])

    def test_a_refresh_waits_for_the_new_list_before_cc_reads_it(self):
        # 10-19 lab 第 0 步：CC 发了刷新马上读公司资料，用刷新前的目录答「期间是空的」（后台约 1 秒就读完了）
        statuses = ["leased", "succeeded"]
        frappe.local.pearnly_assistant = {"may_wait": True}
        self.addCleanup(setattr, frappe.local, "pearnly_assistant", None)
        with mock.patch.object(tools.connections_api, "request_refresh",
                               lambda *a: {"request_id": "R1", "status": "requested"}, create=True), \
                mock.patch.object(tools.connections_api, "refresh_status",
                                  lambda *a: {"status": statuses.pop(0)}, create=True), \
                mock.patch.object(tools.time, "sleep", lambda seconds: None):
            out = json.loads(tools.refresh_account_sets({"connection": "MR1"}))
        self.assertEqual(out["status"], "succeeded")
        self.assertIn("read company profiles and intake options now", out["note"])
        # 到点还在读：明说别拿旧资料下结论
        clock = iter([0, 0, 100, 100])
        with mock.patch.object(tools.connections_api, "request_refresh",
                               lambda *a: {"request_id": "R1", "status": "requested"}, create=True), \
                mock.patch.object(tools.connections_api, "refresh_status", lambda *a: {"status": "leased"}, create=True), \
                mock.patch.object(tools.time, "sleep", lambda seconds: None), \
                mock.patch.object(tools.time, "monotonic", lambda: next(clock, 100)):
            out = json.loads(tools.refresh_account_sets({"connection": "MR1"}))
        self.assertEqual(out["status"], "leased")
        self.assertIn("do not answer from them now", out["note"])
        description = {tool["name"]: tool["description"] for tool in tools.TOOLS}["cowork_refresh_account_sets"]
        self.assertIn("never in parallel with them", description)

    def test_cc_is_told_what_mrerp_has_and_has_not(self):
        guidance = " ".join(tools.GUIDANCE)
        for words in ("no computer and no CC Desktop are involved in an MR.ERP push",
                      "import menu per document kind and its default values chosen once before pushing",
                      "a purchase is entered paid or on credit", "no readback or VAT draft",
                      "no automatic push tiers or proposals, no company choices"):
            self.assertIn(words, guidance)
        self.assertIn("MR.ERP is written by Pearnly's server", tools.PUSH_QUEUED_NOTE)
        by_name = {tool["name"]: tool["description"] for tool in tools.TOOLS}
        self.assertIn("Express only: MR.ERP is reached by Pearnly's server", by_name["cowork_companion_status"])
        self.assertIn("for MR.ERP it comes with mrerp_setup", by_name["cowork_push_documents"])
        self.assertIn("this is all an MR.ERP account set asks for", by_name["cowork_mrerp_setup"])


class MrErpOperatorSubmitTests(unittest.TestCase):
    """MR.ERP 代录交单（ADR-026 第 3 步，`_submit_one`）。开关是共用层全局常量 ``MRERP_OPERATOR_ENABLED``（默认关）：

    - 关着：与改动前一字不差——MR.ERP 的单交代录照旧 ``operator_express_only``、不做准备、不交；批次信息里写了 ``mrerp`` 也当 Express；
    - 开着（打补丁）：先提交（放锁）再做开录前服务端准备（`push.mrerp.operator.stage`），带 ``mrerp`` 块与选定电脑交 `application.submit`；
      准备失败记在票上、不交；账号被代录占着回「等账号」、不记失败、不交；公司账本与这张单的连接对不上一律拦；直写不受影响。"""

    _real_rules = MrErpTests._real_rules

    def setUp(self):
        MrErpTests.setUp(self)
        from pearnly_core.express_operator import contracts as operator_contracts

        self.contracts = operator_contracts
        self.view = _mrerp_view()
        self.adapter, self.staged, self.stages, self.calls, self.marked = "mrerp", {"block": {"connection": "MR1"}}, [], [], []
        staging = types.ModuleType("pearnly_cowork.push.mrerp.operator")
        staging.stage = lambda name, connection, account_set: self.stages.append((name, connection, account_set)) or \
            dict(self.staged)
        package = types.ModuleType("pearnly_cowork.push.mrerp")
        package.operator = staging
        commits = []
        self.commits = commits
        for patch in (mock.patch.dict(sys.modules, {"pearnly_cowork.push.mrerp": package,
                                                    "pearnly_cowork.push.mrerp.operator": staging}),
                      mock.patch.object(frappe.db, "get_value", lambda doctype, name, field, *a, **k:
                                        (self.adapter, 3) if isinstance(field, list) else self.adapter),
                      mock.patch.object(frappe.db, "commit", lambda: commits.append(len(self.stages)), create=True),
                      mock.patch.object(tools.application, "MRERP_OPERATOR_STAGE", "mrerp", create=True),
                      mock.patch.object(tools.application, "submission_failed",
                                        lambda name, reason: self.marked.append((name, reason)), create=True),
                      mock.patch.object(tools.application, "submit", self._submit, create=True)):
            patch.start()
            self.addCleanup(patch.stop)

    def _submit(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return {"status": "queued", "name": "CWP-1"}

    def operator(self, target="mrerp"):
        batch = {"id": "OPB-1", "index": 1, "total": 1, "start_at": 0}
        return {"batch": batch, **({"target": target} if target else {})}

    def submit(self, operator=None, route_device="CCD-A"):
        return tools._submit_one("H1", None, None, None, route_device, operator=operator)

    def test_the_constant_is_off_for_users(self):
        self.assertFalse(self.contracts.MRERP_OPERATOR_ENABLED)  # 12-22 用户定不做 MR.ERP 代录（11-22 开过）

    def test_with_the_constant_off_an_mrerp_operator_job_stops_as_before(self):
        self.enterContext(mock.patch.object(self.contracts, "MRERP_OPERATOR_ENABLED", False))
        for operator in (self.operator(), self.operator(target=None)):
            with self.subTest(operator=operator):
                self.assertEqual(self.submit(operator), {"document": "H1", "status": "failed",
                                                         "reason": "operator_express_only"})
        self.assertEqual((self.stages, self.calls, self.marked), ([], [], []))
        self.assertEqual(tools._operator_target(self.operator()), "express")

    def test_with_the_constant_on_the_job_is_staged_then_submitted_with_its_block_and_computer(self):
        with mock.patch.object(self.contracts, "MRERP_OPERATOR_ENABLED", True):
            self.assertEqual(tools._operator_target(self.operator()), "mrerp")
            out = self.submit(self.operator())
        self.assertEqual(self.stages, [("H1", "MR1", "12:3")])
        self.assertEqual(self.commits[0], 0)  # 准备前先提交（放开连接 / 票的行锁，之后才对外请求）
        (args, kwargs), = self.calls
        self.assertEqual(args[:2], ("H1", "MR1"))
        self.assertEqual(kwargs["route_device"], "CCD-A")
        self.assertEqual(kwargs["operator"], {**self.operator(), "mrerp": {"connection": "MR1"}})
        self.assertEqual(out["submitted"][:2], ("mrerp", "MR1"))

    def test_a_failed_preparation_is_marked_on_the_document_and_never_submitted(self):
        self.staged = {"status": "failed", "reason": "ERR_AUTH"}
        with mock.patch.object(self.contracts, "MRERP_OPERATOR_ENABLED", True):
            self.assertEqual(self.submit(self.operator()), {"document": "H1", "status": "failed", "reason": "ERR_AUTH"})
        self.assertEqual((self.marked, self.calls), ([("H1", "ERR_AUTH")], []))

    def test_an_account_held_by_a_batch_waits_without_a_failure(self):
        self.staged = {"status": "waiting", "reason": "account_busy"}
        with mock.patch.object(self.contracts, "MRERP_OPERATOR_ENABLED", True):
            self.assertEqual(self.submit(self.operator()),
                             {"document": "H1", "status": "waiting", "reason": "account_busy"})
        self.assertEqual((self.marked, self.calls), ([], []))

    def test_a_company_book_that_does_not_match_the_documents_connection_is_refused(self):
        with mock.patch.object(self.contracts, "MRERP_OPERATOR_ENABLED", True):
            # 公司账本按 Express 交（批次信息没写 mrerp）、单子在 MR.ERP 连接上
            self.assertEqual(self.submit(self.operator(target="express"))["reason"], "operator_express_only")
            # 公司账本是 MR.ERP、单子在 Express 连接上
            self.adapter = "express"
            self.assertEqual(self.submit(self.operator())["reason"], "operator_express_only")
        self.assertEqual((self.stages, self.calls), ([], []))

    def test_direct_writes_are_untouched_either_way(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled), mock.patch.object(self.contracts, "MRERP_OPERATOR_ENABLED", enabled):
                self.calls.clear()
                self.submit(None)
                (args, kwargs), = self.calls
                self.assertEqual((kwargs["route_device"], kwargs["operator"]), ("", None))
        self.assertEqual(self.stages, [])


if __name__ == "__main__":
    unittest.main()
