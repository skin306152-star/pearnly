"""ERP 公司资料（知识库笔记，总表 ERP-D-CO）与添加公司（ERP-D-ADD）的引导式：`masters.cc_guide` 声明 + `masters.guide` 产品函数，
用共用引擎 `assistant.guide.run` 真实现走一遍。替身 frappe 与公司页服务（`masters.cc_service`、`masters.company_notes`）。

断言的是应有状态：
- 菜单：能写知识库的人见「公司资料」，能建公司的人见「添加公司」；
- 公司资料：公司 = 本对话公司；加笔记只问正文，改 / 删先选这家的笔记；改时正文推荐现文（点了才算）；空正文不收；
  确定转调 `note_save`（来源 cc、带对话）/ `note_delete`；服务拒了退回；对话没挂公司时笔记没有选项、复核卡标出；
- 添加公司：选项来自「从连接添加」同一份目录（按页、搜索）；按标识核；确定一次交 `create_many`（连接 + 账套）；目录里已没有的退回。
- P4（`masters.guide_company`）：能管公司的人多一项改资料（字段同公司页，推荐现值、只交答了的格；接了 Express 的公司名称 / 电话 / 地址不问），
  公司页出同步按钮时多同步 Express / MR.ERP（转调页面同一个函数，结果卡现读同步状态）；只有这几项能力、不写笔记的人也见「公司资料」但没有笔记项；
  「添加公司」来源默认从连接添加（原流程不变），能管公司的人可改成新建公司（公司页「新建公司」同一个 create_company，仓库 / 收银台照表单默认）；
  公司页函数拒绝原句退回；别家公司（对话公司不能用）拒。

    python3 tests/test_erp_company_guide.py
"""
import datetime
import importlib
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_erp_portal"):
    sys.path.insert(0, str(ROOT / "apps" / app))

HOOKS, LOGGED = {}, []
frappe = types.ModuleType("frappe")
frappe._ = lambda text: text
frappe.get_hooks = lambda name: HOOKS.get(name, [])


def _get_attr(path):
    module, _dot, attr = path.rpartition(".")
    return getattr(importlib.import_module(module), attr)


frappe.get_attr = _get_attr
frappe.log_error = lambda title="", message="": LOGGED.append(title)
frappe.session = types.SimpleNamespace(user="a@x")
frappe.local = types.SimpleNamespace(site="s1")
frappe.DoesNotExistError = LookupError
frappe.PermissionError = PermissionError
frappe.ValidationError = ValueError
frappe.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})
frappe.clear_messages = lambda: None


def _throw(message, exc=ValueError):
    raise exc(message)


frappe.throw = _throw
STATE = {}
frappe.db = types.SimpleNamespace(commit=lambda: None, rollback=lambda: STATE["rollbacks"].append(1))
frappe.utils = types.SimpleNamespace(get_datetime=lambda value: value, now_datetime=lambda: datetime.datetime(2026, 11, 16, 10, 5))  # 放太久失效（run._idle）：同测试里的时钟
frappe.publish_realtime = lambda *args, **kwargs: None
sys.modules["frappe"] = frappe


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


_module("pearnly_core.assistant.contracts", REALTIME_EVENT="pearnly_assistant_event")
_module("pearnly_core.assistant.write_plan", _iso=lambda moment: moment.isoformat() + "Z")


def _require_write(user=None):
    if not STATE["write"]:
        raise PermissionError("Not permitted")
    return user


def _note_save(company, text, note=None, *, origin="person", session=""):
    if STATE.get("refuse"):
        raise ValueError(STATE["refuse"])
    STATE["saved"].append((company, text, note, origin, session))
    return {"id": note or "N9", "text": text}


def _pending(search=None, adapter=None, start=0, limit=50):
    rows = [row for row in STATE["catalog"] if not search or search.casefold() in row["title"].casefold()]
    return {"rows": rows[start:start + limit], "adapters": ["express"], "total": len(rows)}


def _create_many(items):
    STATE["created"].append(list(items))
    return [{"id": f"CO-{n}", "title": "x", "created": True} for n, _item in enumerate(items)]


NOTES = [{"id": "N1", "text": "Closes books on the 25th"}, {"id": "N2", "text": "Pays by transfer"}]
_module("pearnly_erp_portal.masters.cc_service", PAGE_MAX=50, require_write=_require_write,
        can_build=lambda user=None: STATE["build"], get=lambda company: types.SimpleNamespace(name=company, company_name="ABC Co"),
        detail=lambda company, period=None: {"notes": [dict(note) for note in STATE["notes"]]},
        note_save=_note_save, note_delete=lambda company, note: STATE["deleted"].append((company, note)) or {"id": note},
        pending=_pending, create_many=_create_many, sync_states=lambda names: {name: STATE["sync"][name] for name in names if name in STATE.get("sync", {})})


def _clean(value):
    text = " ".join(str(value or "").split())
    if not text or len(text) > 500:
        raise ValueError("Note is empty or too long")
    return text


_module("pearnly_erp_portal.masters.company_notes", clean=_clean, INVALID="Note is empty or too long")
_module("pearnly_erp_portal.access.guard", has=lambda capability, user=None: capability in STATE["caps"])


def _acting(company, user=None):
    import contextlib

    @contextlib.contextmanager
    def scope():
        if company and company not in STATE["allowed"]:
            raise PermissionError("Not permitted")
        STATE["acting"].append(company)
        try:
            yield company or None
        finally:
            STATE["acting"].pop()
    return scope()


def _update_company(name, **fields):
    if "company.manage" not in STATE["caps"]:
        raise PermissionError("Not permitted")
    row = STATE["companies"][name]
    if row.get("express_book") and any(key in fields and fields[key] != row.get(key) for key in ("company_name", "phone", "address")):
        raise ValueError("Maintained in Express")
    STATE["updated"].append((name, dict(fields), STATE["acting"][-1] if STATE["acting"] else ""))
    row.update(fields)
    return {"name": name}


def _create_company(*, company_name, warehouse_name=None, warehouses=None, terminals=None, payment_methods=None, **fields):
    if "company.manage" not in STATE["caps"]:
        raise PermissionError("Not permitted")
    STATE["made"].append({"company_name": company_name, "warehouses": warehouses, "terminals": terminals,
                          "payment_methods": payment_methods, **fields})
    return {"name": "CO-NEW", "warehouse": "WH-1"}


_module("pearnly_erp_portal.masters.company", acting=_acting, update_company=_update_company, create_company=_create_company)
_module("pearnly_erp_portal.express.target", books_of=lambda row: STATE.get("books", {}).get(row.get("tax_id"), []))
_module("pearnly_erp_portal.express.push", linked=lambda company: company in STATE["express_linked"])
_module("pearnly_erp_portal.mrerp.catalog", company_view=lambda company: {"linked": True} if company in STATE["mrerp_linked"] else None)


def _sync(kind):
    def sync_company(company):
        if kind == "express" and "team.manage" not in STATE["caps"]:
            raise PermissionError("Not permitted")
        STATE["synced"].append((kind, company))
        STATE["sync"][company] = "reading" if kind == "express" else "queued"
        return {"state": STATE["sync"][company]}
    return sync_company


_module("pearnly_erp_portal.express.api", sync_company=_sync("express"))
_module("pearnly_erp_portal.mrerp.api", sync_company=_sync("mrerp"))
frappe.db.get_value = lambda doctype, name, fields=None, as_dict=False: (
    types.SimpleNamespace(**{key: STATE["companies"][name].get(key) for key in fields}, get=STATE["companies"][name].get)
    if name in STATE["companies"] else None)

from pearnly_core.assistant.guide import registry, run  # noqa: E402
from pearnly_erp_portal.masters import cc_guide, guide  # noqa: E402

SESSION = "S1"


def _codes(found):
    """拒收照引擎形状 {格: {code, text}}（main 8172605d2）：只比码。"""
    return {key: value["code"] for key, value in found["refused"].items()}


class Doc(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value


class Base(unittest.TestCase):
    def setUp(self):
        STATE.clear()
        STATE.update(caps=set(), allowed={"CO-1", "CO-2"}, acting=[], updated=[], made=[], synced=[], sync={},
                     express_linked=set(), mrerp_linked=set(),
                     companies={"CO-1": {"name": "CO-1", "company_name": "ABC Co", "short_name": "ABC", "tax_id": "9990000000017",
                                         "branch": "00000", "phone": "02-1", "address": "Bangkok", "note": "", "vat_registered": "yes",
                                         "company_type": "general", "pos_enabled": 1, "express_book": ""}},
                     write=True, build=True, notes=[dict(note) for note in NOTES], saved=[], deleted=[], created=[], rollbacks=[],
                     catalog=[{"identity": f"express:999000{n:07d}:00000", "title": f"Client {n}", "tax_id": f"999000{n:07d}",
                               "years": ["2026"], "connection": "", "account_set_key": f"999000{n:07d}:00000"}
                              for n in range(60)])
        HOOKS["pearnly_guides"] = ["pearnly_erp_portal.masters.cc_guide.GUIDES"]
        self.docs, self.clock = {}, [0]
        self.now = {"session_id": SESSION, "mode": "chat", "company": "CO-1", "ledger": "BOOK", "period": "2026-11",
                    "stopped_at": None}
        run._insert, run._locked, run._save, run._open_runs, run._conversation, run._announce = (
            self.insert, self.locked, self.save, self.open_runs, lambda session_id: dict(self.now), lambda doc: None)

    def tick(self):
        self.clock[0] += 1
        return datetime.datetime(2026, 11, 16, 10, 0, self.clock[0])

    def insert(self, values):
        doc = Doc(values, name=f"RUN{len(self.docs) + 1}", modified=self.tick())
        self.docs[doc.name] = doc
        return doc

    def locked(self, name):
        doc = self.docs.get(name)
        return doc if doc and doc.user == frappe.session.user else None

    def save(self, doc):
        doc.modified = self.tick()

    def open_runs(self, session_id):
        return [d.name for d in self.docs.values() if d.session_id == session_id and d.status in run.OPEN]

    @staticmethod
    def questions(found):
        return {q["key"]: q for q in found["card"]["questions"]}

    def walk(self, business, *answers):
        name = run.start(SESSION, business)["run"]
        found = None
        for given in answers:
            found = run.answer(name, given)
        return name, found


class Declaration(Base):
    def test_every_dotted_path_points_at_a_function(self):
        for found in cc_guide.GUIDES:
            for step in found["steps"]:
                for key in ("options", "default", "check", "apply", "facts"):
                    if key in step:
                        self.assertTrue(callable(_get_attr(step[key])), step[key])
            for key in ("allowed", "draft", "review", "confirm"):
                self.assertTrue(callable(_get_attr(found[key])), found[key])

    def test_the_menu_follows_note_writing_and_company_building(self):
        self.assertEqual(registry.offered()["chat"], ["company", "company_add"])
        STATE["build"] = False
        self.assertEqual(registry.offered()["chat"], ["company"])
        STATE["write"] = False
        self.assertEqual(registry.offered()["chat"], [])


class Consent(Base):
    def test_deleting_a_note_draws_the_allow_card(self):
        name = run.start(SESSION, "company")["run"]
        for action, consent in (("note_delete", "allow"), ("note_edit", "confirm")):
            self.assertEqual(run.answer(name, {"action": action})["consent"], consent, action)


class Notes(Base):
    def test_adding_asks_only_the_text_and_saves_it_as_from_cc(self):
        name, found = self.walk("company", {"action": "note_add"})
        self.assertEqual(list(self.questions(found)), ["text"])
        self.assertEqual(_codes(run.answer(name, {"text": "   "})), {"text": "a short text"})
        found = run.answer(name, {"text": "Uses  branch 00001"})
        lines = {line["key"]: line["value"] for line in found["review"]["lines"]}
        self.assertEqual((lines["company"], lines["text"]), ("ABC Co", "Uses branch 00001"))
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["saved"], [("CO-1", "Uses  branch 00001", None, "cc", SESSION)])
        self.assertEqual((done["result"]["status"], done["result"]["docnum"]), ("entered", "Uses branch 00001"))  # 共用 form_result

    def test_editing_picks_a_note_of_this_company_and_suggests_its_text(self):
        name, found = self.walk("company", {"action": "note_edit"})
        self.assertEqual([row["code"] for row in self.questions(found)["note"]["options"]], ["N1", "N2"])
        self.assertEqual(_codes(run.answer(name, {"note": "N7"})), {"note": "not offered"})
        found = run.answer(name, {"note": "N2"})
        text = self.questions(found)["text"]
        self.assertEqual((text["preselected"], text.get("value")), ("Pays by transfer", None))   # 推荐、点了才算
        found = run.answer(name, {"text": "Pays by cheque"})
        run.confirm(name, found["version"])
        self.assertEqual(STATE["saved"][0][1:3], ("Pays by cheque", "N2"))

    def test_deleting_a_note_lists_it_on_the_review_and_deletes_it(self):
        name, found = self.walk("company", {"action": "note_delete"}, {"note": "N1"})
        self.assertIn(("note", "Closes books on the 25th"), [(line["key"], line["value"]) for line in found["review"]["lines"]])
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["deleted"], [("CO-1", "N1")])
        # 结果卡写删掉的那条的正文（删之前取）与删了几条，不出笔记编号
        self.assertEqual((done["result"]["docnum"], done["result"]["reason_text"]), ("Closes books on the 25th", "intake.delete.done"))

    def test_a_note_the_service_refuses_goes_back_with_its_reason(self):
        STATE["refuse"] = "Notes are full"
        name, found = self.walk("company", {"action": "note_add"}, {"text": "One more"})
        back = run.confirm(name, found["version"])
        self.assertEqual(back["card"]["returned"]["text"]["text"], "Notes are full")

    def test_a_conversation_without_a_company_has_no_notes_to_pick(self):
        found = guide.note_options({"company": "", "answers": {}})
        self.assertEqual((found["options"], found["facts"]), ([], ["guide.fact.company.none"]))


class AddCompanies(Base):
    def test_options_page_and_search_the_catalog(self):
        first = guide.pending_options({}, page_length=20)
        self.assertEqual((len(first["options"]), first["more"]), (20, True))
        self.assertEqual([row["name"] for row in guide.pending_options({}, txt="client 59")["options"]], ["Client 59"])

    def test_confirming_adds_the_ticked_companies_once_by_connection_and_account_set(self):
        codes = [STATE["catalog"][1]["identity"], STATE["catalog"][55]["identity"]]
        name, found = self.walk("company_add", {"companies": codes})
        self.assertEqual([row["name"] for row in found["review"]["tables"][0]["rows"]], ["Client 1", "Client 55"])
        done = run.confirm(name, found["version"])
        run.confirm(name, found["version"])
        self.assertEqual(STATE["created"], [[{"connection": "", "account_set_key": "9990000000001:00000"},
                                             {"connection": "", "account_set_key": "9990000000055:00000"}]])
        self.assertEqual(len(done["result"]["companies"]), 2)
        # 结果卡（共用 form_result，C2）：成功、名字是加的几家，主档没在同步就不写「同步中」
        self.assertEqual((done["result"]["status"], done["result"]["docnum"]), ("entered", "x, x"))
        self.assertNotIn("reason_text", done["result"])

    def test_the_result_follows_the_masters_sync_each_time_the_card_is_read(self):
        """主会话 11-28：同步中 → 页面过一会儿再取；同步完「已同步」；没成写公司页同一个词（不把没成显示成没事）。"""
        STATE["sync"] = {"CO-0": "queued"}
        name, found = self.walk("company_add", {"companies": [STATE["catalog"][2]["identity"]]})
        done = run.confirm(name, found["version"])
        self.assertEqual((done["result"]["docnum"], done["result"]["reason_text"], done["result"].get("wait")),
                         ("x", "company.syncExpress.syncing", True))
        for state, word in (("ready", "company.syncExpress.ready"), ("failed", "company.syncExpress.failed"),
                            ("offline", "company.syncExpress.offline"), ("weird", "company.syncExpress.failed")):
            STATE["sync"]["CO-0"] = state
            result = run.view(self.docs[name])["result"]
            with self.subTest(state=state):
                self.assertEqual((result["status"], result["reason_text"]), ("entered", word))
                self.assertNotIn("wait", result)

    def test_a_company_not_in_the_catalog_is_not_accepted(self):
        name = run.start(SESSION, "company_add")["run"]
        self.assertEqual(_codes(run.answer(name, {"companies": ["express:9:00000"]})), {"companies": "not offered"})

    def test_a_company_added_elsewhere_meanwhile_goes_back_to_the_ticks(self):
        code = STATE["catalog"][3]["identity"]
        name, found = self.walk("company_add", {"companies": [code]})
        STATE["catalog"].pop(3)
        back = run.confirm(name, found["version"])
        self.assertEqual((back["outcome"], STATE["created"]), (run.REFUSED, []))


class Profile(Base):
    def setUp(self):
        super().setUp()
        STATE["caps"] = {"company.manage"}

    def test_the_menu_shows_for_company_managers_without_note_writing_and_lists_only_their_items(self):
        STATE["write"] = False
        self.assertIn("company", registry.offered()["chat"])
        self.assertEqual([row["code"] for row in guide.action_options({"company": "CO-1"})["options"]], ["profile"])
        STATE["caps"] = set()
        self.assertNotIn("company", registry.offered()["chat"])

    def test_editing_suggests_current_values_and_sends_only_what_was_answered(self):
        name, found = self.walk("company", {"action": "profile"})
        self.assertEqual(list(self.questions(found)), ["fields"])            # 先选要改的几项，只问选了的
        found = run.answer(name, {"fields": ["company_name", "vat_registered", "pos_enabled", "short_name", "remark"]})
        asked = self.questions(found)
        self.assertNotIn("phone", asked)
        self.assertEqual((asked["company_name"]["preselected"], asked["vat_registered"]["preselected"], asked["pos_enabled"]["preselected"]),
                         ("ABC Co", "yes", "1"))
        self.assertEqual(found["status"], run.ASKING)                         # 选了的项都要答（推荐现值，点一下即可）
        found = run.answer(name, {"company_name": "ABC Co", "vat_registered": "yes", "short_name": "ABC2", "remark": "Head office",
                                  "pos_enabled": "0"})
        lines = {line["key"]: line["value"] for line in found["review"]["lines"]}
        self.assertEqual((lines["short_name"], lines["remark"], lines["pos_enabled"]), ("ABC2", "Head office", "express.option.no"))
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["updated"], [("CO-1", {"company_name": "ABC Co", "short_name": "ABC2", "note": "Head office",
                                                      "vat_registered": "yes", "pos_enabled": 0}, "CO-1")])   # 只交选了的几项
        self.assertEqual((done["result"]["status"], done["result"]["docnum"]), ("entered", "ABC Co"))
        self.assertEqual(STATE["companies"]["CO-1"]["short_name"], "ABC2")       # 公司页读的是同一行

    def test_a_picked_field_must_be_answered(self):
        name, found = self.walk("company", {"action": "profile"}, {"fields": ["phone"]})
        self.assertEqual(found["status"], run.ASKING)
        self.assertEqual(STATE["updated"], [])

    def test_an_express_company_is_not_asked_the_fields_express_keeps(self):
        STATE["companies"]["CO-1"]["express_book"] = "BOOK-T"
        name, found = self.walk("company", {"action": "profile"})
        offered = [row["code"] for row in self.questions(found)["fields"]["options"]]
        self.assertFalse({"company_name", "phone", "address"} & set(offered))
        self.assertTrue({"short_name", "tax_id", "branch"} <= set(offered))  # 认不出同步用的那本（Express 里换了税号）：照问，保存时再核
        self.assertEqual(_codes(run.answer(name, {"fields": ["phone"]})), {"fields": "not offered"})
        # 同步用的账套还登记在这个税号下：税号、分店也不问（D-152，改了会认到另一家的账套）
        row = STATE["companies"]["CO-1"]
        STATE["books"] = {row["tax_id"]: [{"key": "K1", "label": "BOOK-T", "company": row["company_name"]}]}
        self.addCleanup(STATE.pop, "books", None)
        row["express_enabled"] = 1
        name, found = self.walk("company", {"action": "profile"})
        offered = [row["code"] for row in self.questions(found)["fields"]["options"]]
        self.assertFalse({"tax_id", "branch"} & set(offered))
        self.assertIn("short_name", offered)

    def test_the_page_function_refusing_goes_back_with_its_reason(self):
        name, found = self.walk("company", {"action": "profile"}, {"fields": ["phone"]}, {"phone": "02-9"})
        STATE["caps"] = set()
        back = run.confirm(name, found["version"])
        self.assertEqual(back["card"]["returned"]["action"]["text"], "Not permitted")
        self.assertEqual(STATE["updated"], [])

    def test_a_conversation_company_the_user_cannot_use_is_refused(self):
        STATE["companies"]["CO-X"] = dict(STATE["companies"]["CO-1"], name="CO-X")
        self.now["company"] = "CO-X"
        name, found = self.walk("company", {"action": "profile"}, {"fields": ["phone"]}, {"phone": "02-9"})
        back = run.confirm(name, found["version"])
        self.assertEqual(back["card"]["returned"]["action"]["text"], "Not permitted")
        self.assertEqual(STATE["updated"], [])


class Sync(Base):
    def test_sync_items_follow_the_page_buttons_and_the_result_reads_the_state(self):
        STATE["caps"] = {"team.manage"}
        self.assertEqual([row["code"] for row in guide.action_options({"company": "CO-1"})["options"]], ["note_add", "note_edit", "note_delete"])
        STATE["express_linked"] = {"CO-1"}
        self.assertIn("sync_express", [row["code"] for row in guide.action_options({"company": "CO-1"})["options"]])
        name, found = self.walk("company", {"action": "sync_express"})
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["synced"], [("express", "CO-1")])
        self.assertEqual((done["result"]["status"], done["result"]["reason_text"], done["result"].get("wait")),
                         ("entered", "company.syncExpress.syncing", True))
        STATE["sync"]["CO-1"] = "ready"                                     # 后台做完：再取卡写「已同步」，同公司页那一栏
        self.assertEqual(run.view(self.docs[name])["result"]["reason_text"], "company.syncExpress.ready")

    def test_mrerp_sync_only_for_a_linked_company(self):
        STATE["mrerp_linked"] = {"CO-1"}
        name, found = self.walk("company", {"action": "sync_mrerp"})
        run.confirm(name, found["version"])
        self.assertEqual(STATE["synced"], [("mrerp", "CO-1")])


class NewCompany(Base):
    def test_without_company_manage_the_list_is_unchanged(self):
        first = guide.pending_options({}, page_length=20)
        self.assertNotIn("new", [row["code"] for row in first["options"]])

    def test_new_company_heads_the_first_page_and_paging_neither_skips_nor_repeats(self):
        STATE["caps"] = {"company.manage"}
        first = guide.pending_options({}, page_length=20)
        self.assertEqual((first["options"][0]["code"], len(first["options"]), first["more"]), ("new", 20, True))
        second = guide.pending_options({}, start=20, page_length=20)
        third = guide.pending_options({}, start=40, page_length=20)
        fourth = guide.pending_options({}, start=60, page_length=20)          # 多了一项，60 家要第 4 页
        names = [row["name"] for row in first["options"][1:] + second["options"] + third["options"] + fourth["options"]]
        self.assertEqual(names, [f"Client {n}" for n in range(60)])
        self.assertEqual((third["more"], fourth["more"]), (True, False))
        self.assertEqual([row["code"] for row in guide.pending_options({}, txt="client 5")["options"]][:1], [STATE["catalog"][5]["identity"]])

    def test_new_must_be_chosen_alone(self):
        STATE["caps"] = {"company.manage"}
        name = run.start(SESSION, "company_add")["run"]
        found = run.answer(name, {"companies": ["new", STATE["catalog"][0]["identity"]]})
        self.assertEqual(_codes(found), {"companies": "guide.fact.company_add.new_alone"})

    def test_a_new_company_goes_through_the_page_create_with_the_form_defaults(self):
        STATE["caps"] = {"company.manage"}
        name, found = self.walk("company_add", {"companies": ["new"]})
        self.assertIn("company_name", self.questions(found))
        found = run.answer(name, {"company_name": "New Shop", "fields": ["tax_id", "remark"]})
        found = run.answer(name, {"tax_id": "9990000000025", "remark": "Branch"})
        lines = {line["key"]: line["value"] for line in found["review"]["lines"]}
        self.assertEqual((lines["company_name"], lines["remark"]), ("New Shop", "Branch"))
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["made"], [{"company_name": "New Shop", "tax_id": "9990000000025", "note": "Branch", "pos_enabled": 1,
                                          "warehouses": ["company.warehouseDefaultName"],
                                          "terminals": [{"terminal_name": "company.terminalDefaultName", "warehouse": ""}],
                                          "payment_methods": None}])
        self.assertEqual(STATE["created"], [])
        self.assertEqual((done["result"]["status"], done["result"]["docnum"]), ("entered", "New Shop"))

    def test_the_page_create_refusing_goes_back_with_its_reason(self):
        STATE["caps"] = {"company.manage"}
        name, found = self.walk("company_add", {"companies": ["new"]}, {"company_name": "New Shop"})
        STATE["caps"] = set()
        back = run.confirm(name, found["version"])
        self.assertEqual(back["card"]["returned"]["company_name"]["text"], "Not permitted")
        self.assertEqual(STATE["made"], [])


if __name__ == "__main__":
    unittest.main()
