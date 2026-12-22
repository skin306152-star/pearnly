"""CC 引导声明：形状契约、注册表与闸门（总设计 ``docs/work/2026-11-14-cc-guided-master-design.md`` 2.2、2.4；P0 第 2 个提交）。

断言的是应有状态：
- 一份声明只认登记过的键与取值：多一个键、少一个必填、输入方式不在九种里、依赖了后面的步骤，都说得出哪里不对；
- 按表单的引导必须有步骤与确定后的动作，会改账本的还要有复核；只有开场一句的（chat）不许带步骤，也不算完整引导；
- 注册表：只列这个模式能办、这个人有权限的；坏声明不上菜单也不拖垮别的；同一个 id 声明两次算坏；
- 仓库里现有的声明全部过闸；菜单只来自这些声明（第 1 期的 hooks ``pearnly_guide_businesses`` 已删，主会话 11-17）；
- 闸门认得出：点路径指向不存在的函数、工具不在这个产品里、两个产品同名业务的菜单字不一致。

替身 frappe，不连库。

    python3 tests/test_cc_guide_registry.py
"""
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

HOOKS = {}
LOGGED = []
ATTRS = {}
frappe = types.ModuleType("frappe")
frappe.get_hooks = lambda name: HOOKS.get(name, [])
frappe.get_attr = lambda path: ATTRS[path]
frappe.log_error = lambda title="", message="": LOGGED.append((title, message))
frappe.session = types.SimpleNamespace(user="u@example.com")
sys.modules["frappe"] = frappe

from pearnly_core.assistant.guide import declaration as d, registry  # noqa: E402

UNAVAILABLE = {}   # {公司: 原因码}：代录此刻承接不了的账本（`express_operator.products.unavailable`）
_operator = types.ModuleType("pearnly_core.express_operator")
_operator.products = types.ModuleType("pearnly_core.express_operator.products")
_operator.products.unavailable = lambda company, user: UNAVAILABLE.get(company, "")
sys.modules.update({"pearnly_core.express_operator": _operator, "pearnly_core.express_operator.products": _operator.products})
CLOUD_SESSIONS = {}  # {对话号: 原因码}：选定的账套不能代录（云端 Express）
_ledger = types.ModuleType("pearnly_core.assistant.ledger")
_ledger.operator_refusal_of = lambda session_id="", task="": CLOUD_SESSIONS.get(session_id, "")
sys.modules["pearnly_core.assistant.ledger"] = _ledger
import pearnly_core.assistant as _assistant  # noqa: E402
_assistant.ledger = _ledger

_spec = importlib.util.spec_from_file_location("check_cc_guides", ROOT / "scripts/check-cc-guides.py")
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)

FORM = {"id": "collection", "label_key": "guide.business.collection", "icon": "wallet", "order": 10, "modes": ["chat"],
        "ledgers": ["express_local"], "opening_key": "guide.open.collection", "source": "form", "writes": True,
        "steps": [{"key": "customer", "input": "choice", "rule": "always", "search": True, "options": "app.mod.customers"},
                  {"key": "invoices", "input": "amounts", "rule": "always", "after": ["customer"], "options": "app.mod.invoices"},
                  {"key": "method", "input": "split", "rule": "always", "options": "app.mod.methods"},
                  {"key": "voucher", "input": "file", "rule": "always", "when": {"key": "method", "has": "transfer"}},
                  {"key": "staff", "input": "choice", "rule": "auto", "options": "app.mod.staff", "default": "app.mod.staff_default"}],
        "review": "app.mod.review", "confirm": "app.mod.release", "result": "app.mod.status"}
DOCS = {"id": "purchase", "label_key": "guide.business.purchase", "icon": "shopping-cart", "order": 20, "modes": ["chat", "operator"],
        "ledgers": ["express_local", "mrerp"], "opening_key": "guide.open.purchase", "source": "documents", "writes": True,
        "steps": [{"key": "documents", "input": "file", "rule": "always"}]}
CHAT = {"id": "vat", "label_key": "guide.business.vat", "icon": "percent", "order": 50, "modes": ["chat"],
        "ledgers": ["express_local"], "opening_key": "guide.open.vat", "source": "chat", "writes": False}


def changed(base, **over):
    out = {k: v for k, v in base.items() if over.get(k, 0) is not None}
    out.update({k: v for k, v in over.items() if v is not None})
    return out


class ShapeTests(unittest.TestCase):
    def test_the_three_kinds_of_guide_are_well_formed(self):
        for guide in (FORM, DOCS, CHAT):
            self.assertEqual(d.problems(guide), [], guide["id"])

    def test_an_unknown_key_or_value_is_named(self):
        self.assertIn("collection: unknown key 'colour'", d.problems(changed(FORM, colour="red")))
        self.assertTrue(any("icon" in p for p in d.problems(changed(FORM, icon="rocket"))))
        self.assertTrue(any("modes" in p for p in d.problems(changed(FORM, modes=["chat", "line"]))))
        self.assertTrue(any("ledgers" in p for p in d.problems(changed(FORM, ledgers=[]))))
        self.assertTrue(any("source" in p for p in d.problems(changed(FORM, source="wizard"))))
        self.assertTrue(any("writes" in p for p in d.problems(changed(FORM, writes=None))))
        self.assertEqual(d.problems({"id": "Bad Id"}), ["id 'Bad Id' is not an id"])

    def test_a_step_takes_one_of_the_eleven_inputs_and_names_only_earlier_steps(self):
        self.assertEqual(len(d.INPUTS), 11)
        bad = changed(FORM, steps=[{"key": "customer", "input": "dropdown", "rule": "always"}])
        self.assertTrue(any("input 'dropdown'" in p for p in d.problems(bad)))
        later = changed(FORM, steps=[{"key": "first", "input": "month", "rule": "always", "after": ["second"]},
                                     {"key": "second", "input": "month", "rule": "always"}])
        self.assertTrue(any("step first: after" in p for p in d.problems(later)))
        twice = changed(FORM, steps=[{"key": "first", "input": "month", "rule": "always"}, {"key": "first", "input": "date", "rule": "always"}])
        self.assertTrue(any("used twice" in p for p in d.problems(twice)))
        when = changed(FORM, steps=[{"key": "first", "input": "month", "rule": "always"},
                                    {"key": "second", "input": "file", "rule": "always", "when": {"key": "first", "value": "x", "has": "y"}}])
        self.assertTrue(any("step second: when" in p for p in d.problems(when)))

    def test_options_default_and_remember_follow_the_input_and_the_ask_rule(self):
        no_options = changed(FORM, steps=[{"key": "first", "input": "choice", "rule": "always"}])
        self.assertTrue(any("needs options" in p for p in d.problems(no_options)))
        stray = changed(FORM, steps=[{"key": "first", "input": "month", "rule": "always", "options": "app.mod.fn"}])
        self.assertTrue(any("takes no options" in p for p in d.problems(stray)))
        search = changed(FORM, steps=[{"key": "first", "input": "split", "rule": "always", "options": "app.mod.fn", "search": True}])
        self.assertTrue(any("search" in p for p in d.problems(search)))
        auto = changed(FORM, steps=[{"key": "first", "input": "month", "rule": "auto"}])
        self.assertTrue(any("rule auto needs default" in p for p in d.problems(auto)))
        remember = changed(FORM, steps=[{"key": "first", "input": "month", "rule": "remember"}])
        self.assertTrue(any("rule remember needs remember" in p for p in d.problems(remember)))
        ok = changed(FORM, steps=[{"key": "first", "input": "month", "rule": "remember", "remember": "company"}])
        self.assertEqual(d.problems(ok), [])

    def test_n_capabilities_of_11_16_are_shaped(self):
        """引擎通用能力 N1–N10（约定 11-16）：子题输入要选项来源、零只在金额多选、记住范围有工作空间、允许卡只给写的、追问要有结果。"""
        questions = changed(FORM, steps=[{"key": "layout", "input": "questions", "rule": "always", "options": "app.mod.layout"}])
        self.assertEqual(d.problems(questions), [])
        self.assertTrue(any("needs options" in p for p in d.problems(
            changed(FORM, steps=[{"key": "layout", "input": "questions", "rule": "always"}]))))
        counted = changed(FORM, steps=[{"key": "rows", "input": "amounts", "rule": "always", "options": "app.mod.items",
                                        "search": True, "zero": True}])
        self.assertEqual(d.problems(counted), [])
        self.assertTrue(any("zero" in p for p in d.problems(
            changed(FORM, steps=[{"key": "rows", "input": "split", "rule": "always", "options": "app.mod.x", "zero": True}]))))
        self.assertEqual(d.problems(changed(FORM, steps=[{"key": "rows", "input": "amounts", "rule": "always",
                                                          "options": "app.mod.items", "qty": True}])), [])
        self.assertTrue(any("qty" in p for p in d.problems(   # 数量标记只用在金额多选题上
            changed(FORM, steps=[{"key": "rows", "input": "split", "rule": "always", "options": "app.mod.x", "qty": True}]))))
        self.assertEqual(d.problems(changed(FORM, steps=[{"key": "at", "input": "time", "rule": "always"}])), [])
        self.assertEqual(d.problems(changed(FORM, steps=[{"key": "kind", "input": "month", "rule": "remember",
                                                          "remember": "workspace"}])), [])
        self.assertEqual(d.problems(changed(FORM, consent="allow")), [])
        self.assertTrue(any("consent" in p for p in d.problems(changed(FORM, consent="allow", writes=False))))
        self.assertTrue(any("consent" in p for p in d.problems(changed(FORM, consent="sure"))))
        by_action = {"key": "customer", "in": ["C9"]}
        self.assertEqual(d.problems(changed(FORM, consent=by_action)), [])
        for bad in ({"key": "nowhere", "in": ["x"]}, {"key": "customer"}, {"key": "customer", "in": []},
                    {"key": "customer", "value": "x", "has": "y"}, {"key": "customer", "in": ["x"], "extra": 1}):
            self.assertTrue(any("consent" in p for p in d.problems(changed(FORM, consent=bad))), bad)
        self.assertTrue(any("consent" in p for p in d.problems(changed(FORM, consent=by_action, writes=False))))
        followed = changed(FORM, follow="app.mod.answer")
        self.assertEqual(d.problems(followed), [])
        self.assertIn("app.mod.answer", d.paths(followed))
        self.assertTrue(any("follow needs result" in p for p in d.problems(
            {key: value for key, value in followed.items() if key != "result"})))

    def test_a_form_guide_needs_steps_a_confirm_and_a_review_when_it_writes(self):
        self.assertTrue(any("needs steps" in p for p in d.problems(changed(FORM, steps=[]))))
        self.assertTrue(any("needs confirm" in p for p in d.problems(changed(FORM, confirm=None))))
        self.assertTrue(any("needs review" in p for p in d.problems(changed(FORM, review=None))))
        self.assertEqual(d.problems(changed(FORM, review=None, writes=False)), [])

    def test_a_form_guide_may_edit_a_review_cell_only_with_a_review(self):
        edited = changed(FORM, edit="app.mod.edit")
        self.assertEqual(d.problems(edited), [])
        self.assertIn("app.mod.edit", d.paths(edited))
        self.assertTrue(any("edit on a form guide needs review" in p for p in d.problems(changed(FORM, edit="app.mod.edit",
                                                                                                    review=None, writes=False))))
        self.assertTrue(any("intake and uploads are for documents" in p for p in d.problems(changed(FORM, intake="app.mod.in"))))

    def test_a_documents_guide_declares_only_file_steps_and_a_chat_guide_none(self):
        asked = changed(DOCS, steps=[{"key": "payment", "input": "choice", "rule": "always", "options": "app.mod.fn"}])
        self.assertTrue(any("only declares file steps" in p for p in d.problems(asked)))
        self.assertTrue(any("chat guide has no steps" in p for p in d.problems(changed(CHAT, confirm="app.mod.go"))))
        self.assertTrue(d.complete(FORM) and d.complete(DOCS))
        self.assertFalse(d.complete(CHAT))

    def test_paths_lists_every_dotted_path_of_a_guide(self):
        self.assertEqual(sorted(d.paths(changed(FORM, allowed="app.mod.allowed"))),
                         sorted(["app.mod.allowed", "app.mod.review", "app.mod.release", "app.mod.status", "app.mod.customers",
                                 "app.mod.invoices", "app.mod.methods", "app.mod.staff", "app.mod.staff_default"]))


class RegistryTests(unittest.TestCase):
    def setUp(self):
        HOOKS.clear(), LOGGED.clear(), ATTRS.clear()

    def declare(self, *guides, **attrs):
        HOOKS["pearnly_guides"] = ["app.guides.GUIDES"]
        ATTRS["app.guides.GUIDES"] = list(guides)
        ATTRS.update(attrs)

    def test_the_menu_lists_what_this_mode_can_do_in_order(self):
        self.declare(DOCS, CHAT, changed(FORM, allowed=None))
        self.assertEqual([item["id"] for item in registry.menu("chat")], ["collection", "purchase", "vat"])
        self.assertEqual([item["id"] for item in registry.menu("operator")], ["purchase"])
        self.assertEqual(registry.offered(), {"chat": ["collection", "purchase", "vat"], "operator": ["purchase"]})
        self.assertEqual(registry.menu("chat")[0], {"id": "collection", "label_key": "guide.business.collection", "icon": "wallet",
                                                    "order": 10, "source": "form"})
        self.assertEqual(registry.find("purchase")["source"], "documents")
        self.assertIsNone(registry.find("payment"))

    def test_the_menu_follows_the_ledger_of_the_conversation(self):
        # 11-19：不在声明 ledgers 里的业务不出现（不置灰、不说明）；没接账本的公司一项都不出；还没挂公司 / 判不出不过滤
        express_only = changed(FORM, allowed=None, ledgers=["express_local", "express_cloud"])
        self.declare(express_only, changed(DOCS, ledgers=["express_local", "express_cloud", "mrerp"]))
        HOOKS[registry.LEDGER_HOOK] = ["app.ledger"]
        kind = ["mrerp"]
        ATTRS["app.ledger"] = lambda session_id: kind[0]
        chat = lambda: [item["id"] for item in registry.menu("chat", registry.ledger_of("S1"))]  # noqa: E731
        self.assertEqual(chat(), ["purchase"])
        kind[0] = "express_local"
        self.assertEqual(chat(), ["collection", "purchase"])
        kind[0] = registry.NO_LEDGER
        self.assertEqual(chat(), [])
        kind[0] = "abacus"  # 回了不认识的值：判不出，只出不挑账本的，错误上报（宁可少出不错出）
        self.assertEqual(chat(), ["purchase"])
        self.assertIn("Assistant guide ledger check failed", [title for title, _m in LOGGED])
        kind[0] = registry.NO_COMPANY  # 还没挂公司：一项都不出（先选公司再出菜单，用户 12-02 / 12-22 定）
        self.assertEqual(chat(), [])
        # 打字说要收款仍开得了卡（开出来页面弹「选择公司」）：只放不挑账本的
        self.assertEqual([guide["id"] for guide in registry.declared() if registry.opens_on(guide, registry.NO_COMPANY)], ["purchase"])
        self.assertFalse(registry.opens_on(express_only, "mrerp"))
        LOGGED.clear()
        ATTRS["app.ledger"] = lambda session_id: 1 / 0
        self.assertEqual(registry.ledger_of("S1"), registry.UNKNOWN)
        self.assertEqual(registry.ledger_of(""), registry.NO_COMPANY)
        self.assertIn("Assistant guide ledger check failed", [title for title, _m in LOGGED])
        HOOKS.pop(registry.LEDGER_HOOK)
        self.assertIsNone(registry.ledger_of("S1"))  # 产品没声明：不过滤

    def test_a_guide_that_needs_the_conversation_company_is_not_offered_before_one_is_chosen(self):
        """12-19 真机：没选公司时首页「更多」里有预扣税申报表，点了只问月份、提交被拒、没有出路。``needs_company``（预扣税、公司资料）
        的业务没挂公司时不出，选好公司照常出；声明形状核 bool。"""
        everywhere = ["express_local", "express_cloud", "mrerp"]
        needs = changed(FORM, allowed=None, ledgers=everywhere, needs_company=True)
        self.declare(needs, changed(DOCS, ledgers=everywhere))
        HOOKS[registry.LEDGER_HOOK] = ["app.ledger"]
        kind = [registry.NO_COMPANY]
        ATTRS["app.ledger"] = lambda session_id: kind[0]
        chat = lambda: [item["id"] for item in registry.menu("chat", registry.ledger_of("S1"))]  # noqa: E731
        self.assertEqual(chat(), [])
        self.assertFalse(registry.fits_company(needs, ""))  # 没声明账本判定的产品靠它拦
        kind[0] = "express_local"
        self.assertEqual(chat(), ["collection", "purchase"])
        HOOKS.pop(registry.LEDGER_HOOK)
        self.assertIn("collection: needs_company is a bool", d.problems(changed(FORM, needs_company="yes")))
        self.assertEqual(d.problems(changed(FORM, needs_company=True)), [])

    def test_a_guide_for_handed_documents_opens_but_is_not_on_the_menu_and_other_guides_are_unchanged(self):
        """12-22：待处理里停下的收银日汇总、出入库、盘点交进来的那项：不上菜单、按权限能开；别的业务照旧只认菜单。"""
        hooks = {key: f"app.mod.{key}" for key in d.HANDED_HOOKS}
        posted = {**changed(DOCS, id="posted", modes=["chat"], steps=[], handed=True, allowed="app.may"), **hooks}
        self.assertEqual(d.problems(posted), [])
        may = [True]
        self.declare(DOCS, FORM, posted, **{"app.may": lambda user: may[0]})
        self.assertEqual(registry.offered(), {"chat": ["collection", "purchase"], "operator": ["purchase"]})
        self.assertTrue(registry.opens(posted, "chat"))
        self.assertFalse(registry.opens(posted, "operator"))          # 代录只录采购 / 销售
        self.assertEqual([registry.opens(guide, mode) for guide in (DOCS, FORM) for mode in ("chat", "operator")],
                         [True, True, True, False])
        may[0] = False
        self.assertFalse(registry.opens(posted, "chat"))
        self.assertEqual((d.document_hooks(posted), d.document_hooks(DOCS)), (d.HANDED_HOOKS, d.DOCUMENT_HOOKS))
        for bad in ({**posted, "handed": False}, {**posted, "edit": "app.mod.edit"}, {**posted, "steps": DOCS["steps"]},
                    {key: value for key, value in posted.items() if key != "result"}, {**FORM, "handed": True}):
            self.assertTrue(d.problems(bad), bad)

    def test_the_new_chat_menu_follows_the_company_chosen_on_the_home_page(self):
        # 12-02 真机：首页选了 Express 公司（还没有对话号），「…」里仍没有库存四项——菜单固定按「没挂公司」过滤。
        # 新建页带首页选的公司：本人能用就按它的账本判，不能用当没选；有对话号时只看对话
        from unittest import mock

        from pearnly_core.assistant import guided

        express_only = changed(FORM, allowed=None, ledgers=["express_local", "express_cloud"])
        self.declare(express_only, changed(DOCS, ledgers=["express_local", "express_cloud", "mrerp"]))
        HOOKS[registry.LEDGER_HOOK] = ["app.ledger"]
        seen = []

        def ledger(session_id, project=None):
            seen.append((session_id, project))
            return {"CO-EXP": "express_local", "CO-MR": "mrerp"}.get(project, "express_local" if session_id else "no_company")

        ATTRS["app.ledger"] = ledger
        allowed = {"CO-EXP", "CO-MR"}
        projects = types.SimpleNamespace(allowed=lambda project, user: project in allowed)
        sessions = types.SimpleNamespace(owned=lambda session_id: {"project": "CO-EXP"})  # 本人的对话行（挂的公司）
        with mock.patch.dict(sys.modules, {"pearnly_core.assistant.projects": projects,
                                           "pearnly_core.assistant.sessions": sessions}), \
                mock.patch("pearnly_core.assistant.projects", projects, create=True), \
                mock.patch("pearnly_core.assistant.sessions", sessions, create=True):
            chat = lambda *args: guided.offered_for(*args)["chat"]  # noqa: E731
            self.assertEqual(chat("", ""), [])  # 没选公司：一项都不出
            self.assertEqual(chat("", "CO-EXP"), ["collection", "purchase"])  # 选了 Express 公司：Express 的业务出来
            self.assertEqual(chat("", "CO-MR"), ["purchase"])
            self.assertEqual(chat("", "CO-OTHER"), [])  # 本人不能用：当没选，不问产品
            self.assertNotIn(("", "CO-OTHER"), seen)
            self.assertEqual(chat("S1", "CO-MR"), ["collection", "purchase"])  # 有对话号：只看对话
            self.assertEqual(seen[-1], ("S1", None))
            # 12-22 用户定：代录不含 MR.ERP；直写不受影响
            self.assertEqual(guided.offered_for("", "CO-MR"), {"chat": ["purchase"], "operator": []})
            self.assertEqual(guided.offered_for("", "CO-EXP")["operator"], ["purchase"])
            # 早先选着云端账套的代录对话（公司另有本地账套）：代录一项不出，直写照旧
            self.assertEqual(guided.offered_for("S1")["operator"], ["purchase"])
            CLOUD_SESSIONS["S1"] = "operator_cloud"
            self.assertEqual(guided.offered_for("S1"), {"chat": ["collection", "purchase"], "operator": []})
            CLOUD_SESSIONS.clear()
            self.assertEqual(guided.offered_for("", "")["operator"], [])
            # 产品没声明账本判定（Cowork）：靠产品的 unavailable 拦
            HOOKS.pop(registry.LEDGER_HOOK)
            self.assertEqual(guided.offered_for("", "CO-MR")["operator"], ["purchase"])
            UNAVAILABLE["CO-MR"] = "operator_mrerp"
            self.addCleanup(UNAVAILABLE.clear)
            self.assertEqual(guided.offered_for("", "CO-MR"), {"chat": ["collection", "purchase"], "operator": []})
            HOOKS[registry.LEDGER_HOOK] = ["app.ledger"]
        # 权限与新建页、对话内同一处（声明的 allowed，按账号判）：没勾这项功能的人选了 Express 公司也看不到，勾了才看得到
        ATTRS["app.may_collect"] = lambda user: user == "boss@example.com"
        self.declare(changed(express_only, allowed="app.may_collect"), changed(DOCS, ledgers=["express_local", "express_cloud", "mrerp"]))
        with mock.patch.dict(sys.modules, {"pearnly_core.assistant.projects": projects,
                                           "pearnly_core.assistant.sessions": sessions}), \
                mock.patch("pearnly_core.assistant.projects", projects, create=True), \
                mock.patch("pearnly_core.assistant.sessions", sessions, create=True):
            self.assertEqual(guided.offered_for("", "CO-EXP")["chat"], ["purchase"])
            self.assertEqual(guided.offered_for("S1")["chat"], ["purchase"])
            with mock.patch.object(frappe, "session", types.SimpleNamespace(user="boss@example.com")):
                self.assertEqual(guided.offered_for("", "CO-EXP")["chat"], ["collection", "purchase"])
                self.assertEqual(guided.offered_for("S1")["chat"], ["collection", "purchase"])

    def test_a_guide_that_needs_a_company_waits_for_one_in_a_product_without_a_ledger_check(self):
        """12-20 真机（Cowork）：产品没声明账本判定（``pearnly_guide_ledger``）时，没选公司的新建页「更多」里仍有公司资料，
        点了什么都不出。要公司的业务按挂没挂公司判（`registry.fits_company`），不靠账本判定：新建页没选公司、选的公司本人不能用、
        对话没挂公司都不出；挂了公司照出；不要公司的业务照旧不过滤。"""
        from unittest import mock

        from pearnly_core.assistant import guided

        everywhere = ["express_local", "express_cloud", "mrerp"]
        self.declare(changed(FORM, allowed=None, ledgers=everywhere, needs_company=True),
                     changed(DOCS, ledgers=["express_local"]))  # 只对一种账本的：产品不判账本时照旧不过滤
        HOOKS.pop(registry.LEDGER_HOOK, None)
        filed = {"S1": "CO1", "S2": ""}
        projects = types.SimpleNamespace(allowed=lambda project, user: project == "CO1")
        sessions = types.SimpleNamespace(owned=lambda session_id: {"project": filed[session_id]})
        with mock.patch.dict(sys.modules, {"pearnly_core.assistant.projects": projects,
                                           "pearnly_core.assistant.sessions": sessions}), \
                mock.patch("pearnly_core.assistant.projects", projects, create=True), \
                mock.patch("pearnly_core.assistant.sessions", sessions, create=True):
            chat = lambda *args: guided.offered_for(*args)["chat"]  # noqa: E731
            self.assertEqual(chat("", ""), ["purchase"])             # 新建页没选公司
            self.assertEqual(chat("", "CO-OTHER"), ["purchase"])     # 选的公司本人不能用：当没选
            self.assertEqual(chat("", "CO1"), ["collection", "purchase"])
            self.assertEqual(chat("S2"), ["purchase"])               # 对话没挂公司（「最近」）
            self.assertEqual(chat("S1"), ["collection", "purchase"])
        self.assertFalse(registry.fits_company(changed(FORM, needs_company=True), ""))
        self.assertTrue(registry.fits_company(changed(FORM, needs_company=True), "CO1"))
        self.assertTrue(registry.fits_company(FORM, ""))

    def test_a_business_shows_only_to_people_who_have_that_function(self):
        asked = []
        self.declare(changed(FORM, allowed="app.access.collector"), DOCS,
                     **{"app.access.collector": lambda user: asked.append(user) or False})
        self.assertEqual([item["id"] for item in registry.menu("chat")], ["purchase"])
        self.assertEqual(asked, ["u@example.com"])
        ATTRS["app.access.collector"] = lambda user: True
        self.assertEqual([item["id"] for item in registry.menu("chat")], ["collection", "purchase"])

    def test_a_failing_permission_check_hides_the_business_and_is_logged(self):
        def boom(user):
            raise RuntimeError("down")
        self.declare(changed(FORM, allowed="app.access.collector"), DOCS, **{"app.access.collector": boom})
        self.assertEqual([item["id"] for item in registry.menu("chat")], ["purchase"])
        self.assertEqual(LOGGED[-1][0], "Assistant guide permission check failed")

    def test_a_bad_or_repeated_declaration_stays_off_the_menu_without_breaking_the_rest(self):
        self.declare(DOCS, changed(CHAT, icon="rocket"), dict(DOCS))
        self.assertEqual([guide["id"] for guide in registry.declared()], ["purchase"])
        self.assertIn("vat: icon 'rocket' is not on the icon list", LOGGED[-1][1])
        self.assertIn("purchase: declared twice", LOGGED[-1][1])

    def test_no_declaration_means_no_menu(self):
        self.assertEqual(registry.offered(), {"chat": [], "operator": []})


class RepositoryTests(unittest.TestCase):
    def test_every_declared_guide_passes_the_gate(self):
        self.assertEqual(gate.check(), [])

    def test_the_declarations_are_the_menu(self):
        # 菜单只有这一处来源（主会话 11-17：不再写死第 1 期三项）：每个产品各模式上菜单的 = 声明里这个模式的全部
        guides, errors = gate.load()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(guides), ["pearnly_cowork", "pearnly_erp_portal"])
        menus = {app: {mode: sorted(g["id"] for g in items if mode in g["modes"]) for mode in ("chat", "operator")}
                 for app, items in guides.items()}
        # ERP 直写也上采购 / 销售（主会话 11-23：同 Cowork 直写与 ERP 代录同一份声明形状）；待处理只在直写（交给直写的采购 / 销售卡）
        self.assertTrue({"purchase", "sales", "pending", "collection"} <= set(menus["pearnly_erp_portal"]["chat"]))
        self.assertNotIn("pending", menus["pearnly_erp_portal"]["operator"])
        erp, cowork = ({g["id"]: g for g in guides[app]} for app in ("pearnly_erp_portal", "pearnly_cowork"))
        for business in ("purchase", "sales"):
            # 两产品同一业务：模式、账本、出题源、图标、顺序一样（只产品函数各自的）
            self.assertEqual({k: erp[business][k] for k in ("modes", "ledgers", "source", "icon", "order", "steps", "expires")},
                             {k: cowork[business][k] for k in ("modes", "ledgers", "source", "icon", "order", "steps", "expires")})
        # 代录对话的菜单：采购 / 销售，加单据维护（总表第 14 行，11-25 ERP 段，同 Cowork 直写与代录都开）
        self.assertEqual(menus["pearnly_erp_portal"]["operator"], ["documents", "purchase", "sales"])
        self.assertTrue({"purchase", "sales"} <= set(menus["pearnly_cowork"]["chat"]))

    def test_collection_is_only_in_erp_direct_write_and_asks_for_the_collection_function(self):
        guides, _ = gate.load()
        self.assertFalse([g for g in guides["pearnly_cowork"] if g["id"] == "collection"])
        collection = next(g for g in guides["pearnly_erp_portal"] if g["id"] == "collection")
        self.assertEqual(collection["modes"], ["chat"])
        self.assertEqual(collection["allowed"], "pearnly_erp_portal.collection.cc_guide.allowed")


def _tree(files):
    root = Path(tempfile.mkdtemp())
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _app(name, guides, extra=""):
    return {f"apps/{name}/{name}/hooks.py": f'pearnly_guides = ["{name}.guides.GUIDES"]\n',
            f"apps/{name}/{name}/guides.py": f"GUIDES = {guides!r}\n{extra}",
            f"apps/{name}/{name}/tools.py": 'TOOLS = [{"name": "%s_push", "handler": "x"}]\n' % name}


class GateTests(unittest.TestCase):
    def test_a_path_to_a_missing_function_and_a_tool_of_another_product_are_caught(self):
        guide = changed(FORM, tool="other_push")
        errors = gate.check(_tree(_app("app", [guide], "def customers(ctx):\n    return {}\n")))
        self.assertIn("app: collection: app.mod.invoices does not exist", errors)
        self.assertIn("app: collection: tool other_push is not declared in this product", errors)

    def test_a_guide_whose_functions_and_tool_exist_passes(self):
        guide = changed(CHAT, allowed="app.guides.allowed", tool="app_push")
        self.assertEqual(gate.check(_tree(_app("app", [guide], "def allowed(user):\n    return True\n"))), [])

    def test_a_guide_that_does_something_must_name_who_may_see_it(self):
        # 12-22 真机：采购、销售没写 allowed，没有权限的人也看得到。单据类、表单类都必须写；只有开场一句的可以不写
        for guide in (DOCS, FORM):
            missing = f"app: {guide['id']}: allowed is missing"
            self.assertTrue([e for e in gate.check(_tree(_app("app", [changed(guide, allowed=None)]))) if e.startswith(missing)])
            self.assertFalse([e for e in gate.check(_tree(_app("app", [changed(guide, allowed="app.guides.allowed")]))) if missing in e])
        self.assertFalse([e for e in gate.check(_tree(_app("app", [changed(CHAT, allowed=None)]))) if "allowed is missing" in e])

    def test_the_same_business_in_two_products_shows_the_same_menu_entry(self):
        files = {**_app("one", [DOCS]), **_app("two", [changed(DOCS, label_key="guide.business.buying")])}
        self.assertIn("purchase: label_key differs between one and two", gate.check(_tree(files)))

    def test_an_allow_guide_needs_its_question_in_all_four_languages(self):
        guide = changed(FORM, consent="allow")
        files = _app("app", [guide])
        files["apps/app/app/i18n/messages.tsv"] = "en\tzh\tth\tja\tkey\nRecord it?\t要记下吗\t\t\tguide.consent.collection\n"
        self.assertIn("app: collection: guide.consent.collection is missing in i18n/messages.tsv for th, ja", gate.check(_tree(files)))
        files["apps/app/app/i18n/messages.tsv"] = ("en\tzh\tth\tja\tkey\n"
                                                    "Record it?\t要记下吗\tบันทึกไหม\t記録しますか\tguide.consent.collection\n")
        self.assertFalse([e for e in gate.check(_tree(files)) if "guide.consent" in e])
        # 「确定」卡（没写 consent）不要问句
        self.assertFalse([e for e in gate.check(_tree(_app("app", [FORM]))) if "guide.consent" in e])

    def test_a_guide_that_switches_to_the_allow_card_by_answer_needs_one_question_per_value(self):
        guide = changed(FORM, consent={"key": "method", "in": ["close", "delete"]})
        files = _app("app", [guide])
        files["apps/app/app/i18n/messages.tsv"] = ("en\tzh\tth\tja\tkey\n"
                                                    "Close it?\t要关闭吗\tปิดไหม\t閉じますか\tguide.consent.collection.close\n")
        errors = [e for e in gate.check(_tree(files)) if "guide.consent" in e]
        self.assertEqual(errors, ["app: collection: guide.consent.collection.delete is missing in i18n/messages.tsv for en, zh, th, ja"])

    def test_a_note_is_a_dotted_path_listed_with_the_others(self):
        self.assertIn("app.mod.note", d.paths(changed(FORM, note="app.mod.note")))
        self.assertTrue(any("note is not a dotted path" in p for p in d.problems(changed(FORM, note="nope"))))
        self.assertTrue(any("chat guide has no" in p for p in d.problems(changed(CHAT, note="app.mod.note"))))

    def test_a_declaration_that_is_not_a_plain_literal_is_refused(self):
        files = _app("app", [])
        files["apps/app/app/guides.py"] = "GUIDES = [make()]\n"
        self.assertEqual(gate.check(_tree(files)), ["app: app.guides.GUIDES is not a plain literal"])


if __name__ == "__main__":
    unittest.main()
