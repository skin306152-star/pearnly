"""写账前置判定的 Cowork 一侧（`assistant.precheck_source`，W2；评估 `docs/work/2026-11-04-precheck-card.md` 第 3、4 节）。
不连库、不依赖 Frappe：判定模块按真文件加载，推送服务、单据、记法的存取换成替身。

- 一次收齐：录不录没选、商品单入账方式没选、写账规则要选的项同时出（以前 `prepare` 在第一道就退出，人要被问好几轮）；
  代录预检原来的回包（``legacy``）不变：录不录没选照旧停在那一步。
- 预选：对方档按同税号同分店、存货「新建」、费用科目取第一个建议、现 / 赊按票种、小票税额「不抵」、录不录「不录」、
  入账方式「走库存」；记住的 / 公司规则 / Express 历史是已定、可改；定时任务默认处理定下的不列。
- 记法分派：写账规则的项照原样交 `service.save_choices`（同一份账套同一项只记一次），录不录、入账方式、分组、待选账套各走现有那条路。
- 自动推因要选的项停下（C 类）记 ``choice_needed:<类>``；共用接口作答整批核过才记，回照写与留下的单。
- 代录停在定制菜单的子菜单（原因 ``menu_choice``）：判定里报一项 ``operator_form``（选项是那条推送记录存下的回执
  ``meta.operator.menu_options``），代录预检原来的回包也列进 ``needed``；记过且仍在候选里的是已定；作答直接记进选择记忆（停下那条
  推送记录的连接与账套），不经 ``save_choices``。

    python3 tests/test_cowork_write_precheck.py
"""
import contextlib
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.write_precheck import contracts as card  # noqa: E402



# 按批预选部门（12-15）的替身：这份账套没有部门主档，CC 卡片不出部门题（部门格的判定在 tests/test_cowork_batch_department.py）
BATCH_FIELDS = types.SimpleNamespace(KIND="department", NONE="__none__", SHOWN="shown",
                                     view=lambda *a, **k: {"state": "hidden", "options": [], "preselect": ""},
                                     valid=lambda view, value: "")
BATCH_DEPARTMENT = types.SimpleNamespace(fixed_for=lambda *a: {})

def _real_goods_posting():
    """入账方式的纯规则（`push.express.goods_posting`）用真的：判定源按它认「画像未知、带明细」（G-A4）。"""
    contracts_spec = importlib.util.spec_from_file_location(
        "document_policy_for_precheck", ROOT / "apps/pearnly_cowork/pearnly_cowork/contracts/document_policy.py")
    contracts = importlib.util.module_from_spec(contracts_spec)
    contracts_spec.loader.exec_module(contracts)
    with mock.patch.dict(sys.modules, {"pearnly_cowork": types.ModuleType("pearnly_cowork"),
                                       "pearnly_cowork.contracts": types.SimpleNamespace(document_policy=contracts),
                                       "pearnly_cowork.contracts.document_policy": contracts}):
        spec = importlib.util.spec_from_file_location(
            "goods_posting_for_precheck", ROOT / "apps/pearnly_cowork/pearnly_cowork/push/express/goods_posting.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


GOODS_POSTING = _real_goods_posting()

ns = types.SimpleNamespace
PATH = ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/precheck_source.py"
BOOK = "P:\\69EXP\\TEST"


class Stop(Exception):
    pass


def frappe_stub(calls):
    def throw(message, exc=None):
        raise Stop(message)

    module = types.ModuleType("frappe")
    module.__dict__.update(
        _=lambda text, *a, **k: text, throw=throw, ValidationError=Stop, PermissionError=PermissionError,
        DoesNotExistError=LookupError, clear_messages=lambda: None, local=ns(site="s"), session=ns(user="acc@firm.example"),  # 不在 CC 对话里
        db=ns(rollback=lambda save_point=None: calls.append(("rollback",) + ((save_point,) if save_point else ())),
              commit=lambda: calls.append(("commit",)), savepoint=lambda name: calls.append(("savepoint", name)),
              get_value=lambda *a, **k: "ABC Co"),
        # 交单按公司排队的锁（`express_operator.in_turn`）
        cache=ns(lock=lambda *a, **k: ns(acquire=lambda blocking=True: True, release=lambda: None)))
    return module


class Doc(ns):
    def as_dict(self):
        return dict(vars(self))


def document(**extra):
    fields = {"direction": "purchase", "seller_name": "ร้าน A", "seller_tax": "0105555000011", "seller_branch": "00000",
              "document_type": "receipt"}
    values = {"name": "h1", "push_connection": "C1", "push_account_set": BOOK, "invoice_no": "INV-1",
              "seller_name": "ร้าน A", "buyer_name": "", "last_push_status": "", "last_push_reason": "",
              "last_push_record": "", "pages": json.dumps([{"fields": fields}]), "workspace": "W1", "client": ""}
    values.update(extra)
    return Doc(**values)


def _real(relative):
    """真载 Cowork 的一个纯模块（替身已装好时）。"""
    spec = importlib.util.spec_from_file_location("cowork_real_" + relative.replace("/", "_")[:-3],
                                                  ROOT / "apps/pearnly_cowork/pearnly_cowork" / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load(doc=None, *, block=None, needed=(), decided=None, goods=False, stop_book=None, direction="purchase",
         mismatch=None, config=None, accounts=None, planned=None, hinted=None,
         menu_memory=None, record_book=("C9", "K9"), menu=None, stock_needed=None, stock_group=None, company="CO1", catalog=None,
         posting=None, face="", adapter="express", expensed=False):
    """真加载判定模块；``needed``：写账规则要选的项；``block``：录不录的原因码；``goods``：商品单要选入账方式；``planned``：
    没有要选的项时推送服务给的「会怎么写」；``hinted``：带了用户说的费用类别时科目建议换成的顺序（同 `service._suggest`）；
    ``stock_group``：推送试算判出新建库存品的存货科目组还没定时选择项视图里的 ``stock_group``（`service._choices`）；``company``：这张票归的公司（`pending.company_for`，
    可传函数按单据算）；``catalog``：推送去向连接 C1 的账套目录（行带 ``co`` = 公司身份，``ok`` 为假 = 不能建主档）；
    ``posting``：推送服务判出的入账类型与来源（`service._choices` 第三项，如这家选过的 ``("service", "company_choice")``）；``face``：票面推之前一定停在哪的原因码（`service.face_stop`）。"""
    calls = []
    doc = doc or document()
    fields = json.loads(doc.pages)[0]["fields"]
    target = {"account_set": BOOK, "account_set_title": "TEST 2026", "connection": "C1"}
    found = {"target": ns(account_set=BOOK), "fields": fields, "direction": direction, "invoice_date": None,
             "selected": {"config": dict(config or {})}, "flat": {}, "preparation": {}}

    def choices(_doc, _loaded, _found, posting_kind, **kw):
        calls.append(("choices", posting_kind) + ((kw["hint"],) if kw.get("hint") else ()))
        wanted = stock_needed if stock_needed is not None and posting_kind == "stock" else needed
        view = {"needed": [dict(item) for item in wanted], "account_set": BOOK,
                "options": {"accounts": accounts or [{"code": "5100", "name": "ค่าใช้จ่าย"}]}}
        if stock_group and not view["needed"]:
            view["stock_group"] = dict(stock_group)  # 推送试算判出新建库存品的存货科目组还没定（`service._choices`）
            planned_now = None
        else:
            planned_now = planned
        if kw.get("hint") and hinted:
            for item in view["needed"]:
                if item["kind"] == "account":
                    item["suggested"] = [dict(row) for row in hinted]
        if planned_now and not view["needed"]:
            view["planned"] = dict(planned_now)
            if "_effect" in planned_now:
                view["effect"] = view["planned"].pop("_effect")
        return view, {"needed": view["needed"], "applied": dict((decided or {}).get("applied") or {}),
                      "decided_by": dict((decided or {}).get("decided_by") or {})}, (*(posting or (None, "")), None)

    def matching(*a):
        if mismatch:
            raise Stop(mismatch)

    service = ns(
        RESULT_UNKNOWN="push.result_unknown", _document_block=lambda d: block, _express_context=lambda *a: dict(found),
        _operator_target=lambda *a: dict(target), _require_matching_account=matching, _choices=choices,
        _fixed=lambda *a: None, face_stop=lambda doc, adapter="": face, expensed_vat_reader=lambda: lambda doc, fields, direction: expensed,
        _document_payment=lambda d, fields, direction, items: calls.append(("doc_payment", d.name, items)) or items[-1]["value"],
        _account_row=lambda *a: {"attributes": {"tax_id": "0105555000099"}}, operator_owned=lambda d: False,
        save_choices=lambda *args, **kw: calls.append(("save",) + args + ((kw,) if kw else ())) or {
            "saved": len(json.loads(args[3]))})
    policy = ns(SKIPPED_PREFIX="document_policy_skip_", VALUES=("enter", "skip"),
                document_class=lambda fields: "payment_evidence" if block else "")
    goods_posting = ns(blocked=lambda *a, **k: goods, company_key=lambda *a: "tax:0105555000099",
                       unreported=GOODS_POSTING.unreported)
    pending = ns(account_set_stop=lambda row: bool(stop_book),
                 account_set_options=lambda row: stop_book or {"account_sets": [], "current": ""},
                 account_set_pick=lambda row, key: {"key": key} if key in ("K1", "K2") else None,
                 current_book_choice=lambda row, key: {"workspace": "W1", "key": "cb", "value": key},
                 company_for=lambda row: company(row) if callable(company) else company)
    storage = ns(read=lambda name: doc)
    identity = ns(usable=lambda adapter, row: row.get("ok", True),
                  company_identity=lambda adapter, connection, row: {"key": row["co"]} if row.get("co") else None,
                  book=lambda adapter, connection, row: {"key": row["source_id"], "label": row["label"]})
    companies = ns(usable_connections=lambda: [{"name": "C1", "adapter": "express"}],
                   facts=lambda connection: {"account_sets": list(catalog or [])},
                   create=lambda connection, key: calls.append(("create", connection, key)) or {"name": "CO9"},
                   forget_cache=lambda: calls.append(("forget",)))
    connections = ns(read_for_push=lambda *a, **k: ns(endpoint={"adapter": adapter}, doc=ns(name="C1")),
                     choose_stock_acc_group=lambda *a: calls.append(("stock_group",) + a))
    memory = dict(menu_memory or {})  # {(连接, 账套, 单种): 菜单文字}

    def record(connection, account_set, kind, subject, value, label=""):
        calls.append(("record", connection, account_set, kind, subject, value, label))
        changed = memory.get((connection, account_set, subject)) != value
        memory[(connection, account_set, subject)] = value
        return changed

    choice_store = ns(operator_form=lambda connection, account_set, doc_type: memory.get((connection, account_set, doc_type),
                                                                                         ""),
                      operator_dialogs=lambda connection, account_set: {
                          subject: value for (c, a, subject), value in memory.items() if (c, a) == (connection, account_set)},
                      record=record)
    modules = {
        "frappe": frappe_stub(calls),
        "pearnly_cowork": ns(), "pearnly_cowork.access": ns(scope=ns(require=lambda *a: None)),
        "pearnly_cowork.access.scope": ns(require=lambda *a: None),
        "pearnly_cowork.push": ns(recheck=ns(outlet=lambda record: "ask"), lifecycle=ns(result_unknown=lambda status, reason: reason == "UNKNOWN"),
                                  choices=choice_store, export_facts=ns(reason_text=lambda code: "T:" + code)),
        "pearnly_cowork.push.choices": choice_store,
        "pearnly_cowork.push.recheck": ns(outlet=lambda record: "ask"),
        "pearnly_cowork.push.lifecycle": ns(result_unknown=lambda status, reason: reason == "UNKNOWN"),
        "pearnly_cowork.push.application": ns(service=service, goods_posting=ns(
            choose=lambda name, value, *place: calls.append(("goods", name, value, *place))), batch_department=BATCH_DEPARTMENT),
        "pearnly_cowork.push.application.batch_department": BATCH_DEPARTMENT,
        "pearnly_cowork.connections.batch_fields": BATCH_FIELDS,
        "pearnly_cowork.push.application.service": service,
        "pearnly_cowork.push.application.goods_posting": ns(choose=lambda name, value, *place: calls.append(("goods", name, value, *place))),
        "pearnly_cowork.push.application.provenance": ns(original_history=lambda d: None),
        "pearnly_cowork.push.express": ns(goods_posting=goods_posting),
        "pearnly_cowork.push.express.goods_posting": goods_posting,
        "pearnly_cowork.push.express.decide": None,  # 真模块（预选的薄适配 `decide.proposal`），装好替身后再载
        "pearnly_cowork.history": ns(storage=storage, document_policy=ns(
            choose=lambda name, value: calls.append(("policy", name, value))),
            push_state=ns(retarget=lambda *a: calls.append(("retarget",) + a))),
        "pearnly_cowork.history.storage": storage,
        "pearnly_cowork.history.document_policy": ns(choose=lambda name, value: calls.append(("policy", name, value))),
        "pearnly_cowork.history.push_state": ns(retarget=lambda *a: calls.append(("retarget",) + a)),
        "pearnly_cowork.connections": ns(service=connections, batch_fields=BATCH_FIELDS),
        "pearnly_cowork.connections.service": connections,
        "pearnly_cowork.contracts": ns(document_policy=policy), "pearnly_cowork.contracts.document_policy": policy,
        "pearnly_cowork.companies": ns(pending=pending, rules=ns(groups=lambda company: {}), identity=identity,
                                       service=companies),
        "pearnly_cowork.companies.identity": identity, "pearnly_cowork.companies.service": companies,
        "pearnly_cowork.companies.pending": pending, "pearnly_cowork.companies.rules": ns(groups=lambda company: {}),
        "pearnly_cowork.assistant": ns(
            operator_source=ns(limit_of=lambda pages: "operator_pos_day" if '"pos"' in str(pages or "") else "", regroup=lambda company, name, value: calls.append(("regroup", company, name, value)),
                               unavailable=lambda company, user: "", _settle=lambda name, memory, write=True: None, ENTRY_GROUPS=("purchase", "expense", "sales"),
                               group_fields=lambda group: {"purchase": {"direction": "purchase", "posting_kind": "stock"},
                                                           "expense": {"direction": "purchase", "posting_kind": "service"},
                                                           "sales": {"direction": "sales"}}[group],
                               party_key=lambda fields, direction: ("party|0105555000011|0", "ร้าน A")),
            write_scope=ns(pinned=lambda company=None, task="": None, aim=lambda *args, **kwargs: None, key_of=lambda value: str(value or "").casefold()),
            pending_api=ns(_remember=lambda found: calls.append(("current_book", found["value"])))),
        "pearnly_cowork.assistant.operator_source": None, "pearnly_cowork.assistant.pending_api": None,
    }
    modules["pearnly_cowork.assistant.operator_source"] = modules["pearnly_cowork.assistant"].operator_source
    modules["pearnly_cowork.assistant.pending_api"] = modules["pearnly_cowork.assistant"].pending_api
    patcher = mock.patch.dict(sys.modules, modules)
    patcher.start()
    express = modules["pearnly_cowork.push.express"]
    express.company_choices = sys.modules["pearnly_cowork.push.express.company_choices"] = _real("push/express/company_choices.py")
    express.decide = sys.modules["pearnly_cowork.push.express.decide"] = _real("push/express/decide.py")
    meta = {"stage": "needs_review", **({"operator": menu} if menu else {})}
    book = {"connection": record_book[0], "account_key": record_book[1],
            "response_json": json.dumps({"ok": False, "meta": meta}, ensure_ascii=False)} if record_book else None
    modules["frappe"].db.get_value = lambda doctype, *a, **k: book if doctype == "Cowork Push Record" else "ABC Co"
    spec = importlib.util.spec_from_file_location("cowork_write_precheck_under_test", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, calls, patcher


def load_operator(checking):
    """真加载代录来源（`assistant.operator_source`，交单那一步）：记答案走 ``checking``（上面真加载的判定模块），其余替身。"""
    sys.modules["pearnly_cowork.assistant"].precheck_source = checking
    sys.modules["pearnly_cowork.companies"].rules = ns(groups=lambda company: {})
    spec = importlib.util.spec_from_file_location(
        "cowork_operator_source_under_test", ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/operator_source.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PARTY = {"kind": "party", "subject": "purchase|0105555000011|00000|ร้าน a", "label": "ร้าน A",
         "options": [{"code": "S1", "name": "ร้าน A", "branch": "00000"}, {"code": "S2", "name": "ร้าน A สาขา 2",
                                                                         "branch": "00002"}], "current": ""}
ITEM = {"kind": "item", "subject": "0105555000011|led 9w", "label": "LED 9W", "current": ""}
ACCOUNT = {"kind": "account", "subject": "purchase|0105555000011", "label": "ร้าน A", "current": "",
           "suggested": [{"code": "5100", "name": "ค่าใช้จ่าย"}]}
PAYMENT = {"kind": "payment", "subject": "purchase|0105555000011", "label": "ร้าน A",
           "options": [{"code": "cash"}, {"code": "credit"}], "current": ""}
VAT = {"kind": "vat", "subject": "purchase|0105555000011", "label": "ร้าน A",
       "options": [{"code": "claim"}, {"code": "expense"}], "current": ""}


class Collect(unittest.TestCase):
    def run_document(self, *args, **kwargs):
        module, calls, patcher = load(*args, **kwargs)
        self.addCleanup(patcher.stop)
        return module.document("h1"), calls, module

    def by_kind(self, found):
        return {item["kind"]: item for item in found["items"]}

    def test_new_is_offered_once_when_the_rule_already_ends_with_it(self):
        # 12-05 真机：疑似重复的对方档题规则已带「新建」（已有档在前、末尾新建），Cowork 又在最前面插一个，LINE 出了两个「新建」
        _found, _calls, module = self.run_document(needed=(PARTY,))
        from pearnly_core.express_rules.push.choices import EXPENSE, NEW

        rows = module._with_new({"kind": "party"}, [{"code": "S1", "name": "A"}, {"code": NEW}])
        self.assertEqual([row["code"] for row in rows], ["S1", NEW])
        # 「新建」「记费用」在已有档之后（12-16 各入口同一位置）
        rows = module._with_new({"kind": "party"}, [{"code": "S1", "name": "A"}])
        self.assertEqual([row["code"] for row in rows], ["S1", NEW])
        rows = module._with_new({"kind": "item", "expense": True}, [{"code": "P1"}])
        self.assertEqual([row["code"] for row in rows], ["P1", NEW, EXPENSE])
        self.assertEqual(module._with_new({"kind": "account"}, [{"code": "5"}]), [{"code": "5"}])
        # 网页提交弹窗的对方档选择框同一条：规则带的「新建」先滤掉、末尾只留一个，由服务端排好（`service.with_options`，12-22；行为由
        # test_cowork_account_suggest 守），页面不再另加
        root = Path(__file__).resolve().parents[1] / "apps/pearnly_cowork/pearnly_cowork"
        self.assertIn('if row.get("code") != choice_rules.NEW)', (root / "push/application/service.py").read_text())
        self.assertNotIn("options.push({value: NEW_CHOICE", (root / "public/desk/targets.js").read_text())

    def test_everything_to_decide_comes_at_once(self):
        found, calls, _m = self.run_document(block="document_policy_needed_payment_evidence", goods=True,
                                             needed=(PARTY, ITEM, ACCOUNT, PAYMENT, VAT))
        self.assertEqual(found["state"], card.CHECK)
        self.assertEqual(set(self.by_kind(found)), {"document_policy", "goods_posting", "party", "item", "account",
                                                    "payment", "vat"})
        # 代录预检原来的回包照旧停在录不录那一步（U1 / U2 调用方不用改）
        self.assertEqual(found["legacy"], {"state": "blocked", "message": "document_policy_needed_payment_evidence"})
        # 入账方式预选走库存后按它再判一次，存货对照这些一并列出
        self.assertEqual([c[1] for c in calls if c[0] == "choices"], [None, "stock"])

    def test_preselects_follow_the_shared_rules(self):
        found, _calls, _m = self.run_document(block="document_policy_needed_payment_evidence", goods=True,
                                              needed=(PARTY, ITEM, ACCOUNT, PAYMENT, VAT))
        items = self.by_kind(found)
        expected = {"document_policy": ("skip", card.RULE), "goods_posting": ("stock", card.RULE),
                    # 同税号几个对方档不预选（12-14 每批必选）
                    "party": ("", ""), "item": ("", ""), "account": ("5100", card.SUGGESTED),
                    "payment": ("cash", card.RULE), "vat": ("expense", card.RULE)}  # 这张是收据：推荐已付
        self.assertEqual({kind: (items[kind]["value"], items[kind]["source"]) for kind in expected}, expected)
        merged = card.merge([found])
        # 对方档没有预选（同税号几个档每批必选，12-14）、存货题不预选（12-16 必须点一次）：留在「要选」，其余照预选
        self.assertTrue(all(item["state"] == (card.OPEN if item["kind"] in ("party", "item") else card.PROPOSED)
                            for item in card.items_of(merged)))
        self.assertEqual([group["group"] for group in merged["groups"]], ["book", "purchase", "stock", "service", "payment"])

    def test_the_vat_preselect_follows_the_suppliers_express_history(self):
        # 12-03：这家在 Express 里有税额的单一贯抵 → 推荐「抵」、来源按历史；两种都有 → 记费用、按规则
        for history, expected in (("Y", ("claim", card.HISTORY)), ("NY", ("expense", card.RULE))):
            found, _calls, _m = self.run_document(needed=({**VAT, "history": history},))
            item = self.by_kind(found)["vat"]
            self.assertEqual((item["value"], item["source"]), expected)

    def test_remembered_values_are_decided_and_task_defaults_are_not_listed(self):
        decided = {"applied": {"account": "5100", "payment": "credit", "vat": "claim"},
                   "decided_by": {"account": "remembered", "payment": "company_rule", "vat": "task_default"}}
        found, _calls, _m = self.run_document(decided=decided)
        items = self.by_kind(found)
        self.assertEqual({kind: (items[kind]["value"], items[kind]["source"]) for kind in items},
                         {"account": ("5100", card.REMEMBERED), "payment": ("credit", card.COMPANY_RULE)})
        self.assertEqual(card.merge([found])["ready"], ["h1"])
        self.assertFalse(card.needs_card(card.merge([found])))  # 直写全部已定就不出卡片（Q1）

    def test_ready_document_keeps_the_old_answer(self):
        found, _calls, _m = self.run_document()
        self.assertEqual(found["legacy"], {"state": "ready", "target": found["target"]})
        self.assertEqual(found["items"], [])

    def test_old_choose_answer_is_unchanged(self):
        found, _calls, _m = self.run_document(needed=(ITEM,))
        self.assertEqual(found["legacy"]["state"], "choose")
        self.assertEqual(found["legacy"]["needed"][0]["options"][:2],
                         [{"code": "__new__", "name": ""}])  # 存货新建排第一；没有主档时只有它

    def test_unknown_direction_asks_the_group_first(self):
        found, _calls, _m = self.run_document(direction="", needed=(ACCOUNT,))
        self.assertEqual([item["kind"] for item in found["items"]], ["direction"])
        self.assertEqual(found["items"][0]["subject"], "party|0105555000011|0")
        self.assertEqual(card.merge([found])["counts"]["open"], 1)

    def test_an_unknown_direction_answered_on_the_card_judges_the_rest_in_the_same_card(self):
        # 车 2（12-18）：方向判不出，卡上点了「费用」还没交：只在内存里按这一组改单据页判（不写库），方向题照旧留在卡上，
        # 按它判出的科目题一并回；没有暂答的照旧只问方向
        module, calls, patcher = load(direction="", needed=(ACCOUNT,))
        self.addCleanup(patcher.stop)
        service = sys.modules["pearnly_cowork.push.application.service"]
        base = service._express_context
        seen = []

        doc = sys.modules["pearnly_cowork.history.storage"].read("h1")
        pages = doc.pages     # 真代码每次 `frappe.get_doc` 拿新对象；替身复用同一个，判完还原

        def context(doc, *args):
            if doc.pages == pages:
                return base(doc, *args)
            fields = json.loads(doc.pages)[0]["fields"]   # 方向按（内存里改过的）单据页取，同真代码 `storage.project`
            seen.append(fields.get("posting_kind"))
            return {**base(doc, *args), "direction": fields.get("direction") or ""}

        service._express_context = context
        found = module.check("CO1", ["h1"], assume={"h1": [{"kind": "direction", "subject": "party|0105555000011|0",
                                                             "value": "expense"}]})["documents"][0]
        self.assertEqual([item["kind"] for item in found["items"]][:2], ["direction", "account"])
        self.assertEqual(seen, ["service"])
        self.assertFalse([c for c in calls if c[0] in ("regroup", "save")])   # 暂答不记
        doc.pages = pages
        plain = module.check("CO1", ["h1"])["documents"][0]
        self.assertEqual([item["kind"] for item in plain["items"]], ["direction"])

    # ── 物料题的暂答（12-22）：点了就按写账规则（真的）再判，仓库、科目当场补出，不等交了再来一轮 ──
    BOOK_CONFIG = {"reported_products": [{"code": "P1", "name": "HDMI", "kind": "stock"}, {"code": "SV", "name": "ค่าขนส่ง", "kind": "service"}],
                   "reported_accounts": [{"code": "5100", "name": "ค่าใช้จ่าย"}],
                   "reported_warehouses": [{"code": "01", "name": "คลังหลัก", "main": "1", "used": "1"},
                                           {"code": "02", "name": "คลังสอง", "used": "1"}]}
    LINE = "purchase|0105555000011|led9w"

    def judged_by_the_rules(self, config=None, undeclared=True, posting=None):
        from pearnly_core.express_rules.push import choices as rules

        doc = document(pages=json.dumps([{"fields": {
            "direction": "purchase", "seller_name": "ร้าน A", "seller_tax": "0105555000011", "document_type": "tax_invoice",
            "items": [{"name": "LED 9W", "qty": "2", "price": "50", "subtotal": "100"}]}}]))
        module, calls, patcher = load(doc)
        self.addCleanup(patcher.stop)
        service = sys.modules["pearnly_cowork.push.application.service"]
        store = sys.modules["pearnly_cowork.push.choices"]
        memory, assumed = {"party": {}, "payment": {"purchase|0105555000011": "cash"}}, []

        @contextlib.contextmanager
        def assuming(values):
            assumed.append(values)
            try:
                yield
            finally:
                assumed.append(None)

        store.assuming = assuming

        def choices(_doc, _loaded, found, kind, **_kw):
            seen = {**memory, **((assumed[-1] if assumed else None) or {})}
            settled = rules.resolve(found["fields"], direction="purchase", posting_kind=kind or posting,
                                    config=config or self.BOOK_CONFIG, remembered=seen, undeclared_lines=undeclared)
            needed = [item for item in settled["needed"] if item["kind"] in ("item", "location", "account")]
            return {"needed": needed, "options": {"accounts": self.BOOK_CONFIG["reported_accounts"], "products_all": [
                {"code": row["code"], "name": row["name"]} for row in self.BOOK_CONFIG["reported_products"]]}}, \
                {"needed": needed, "applied": {}, "decided_by": {}}, (None, "", None)

        service._choices = choices
        return module, calls, assumed

    def asked(self, module, value=None, *extra):
        rows = [{"kind": "item", "subject": self.subject, "value": value}] if value else []
        return module.check("CO1", ["h1"], assume={"h1": [*rows, *extra]})["documents"][0]

    def test_picking_the_product_brings_up_its_warehouse_on_the_same_card(self):
        module, calls, assumed = self.judged_by_the_rules()
        first = self.asked_first(module)
        self.assertTrue(first["drives"])
        for value, others in (("P1", ["location"]), ("__new__", ["location"]), ("__expense__", ["account"])):
            with self.subTest(value=value):
                found = self.asked(module, value)
                kinds = [item["kind"] for item in found["items"]]
                self.assertEqual(kinds[0], "item")  # 点过的物料题还在卡上，不当已定
                self.assertEqual(found["items"][0], first)
                self.assertEqual(kinds[1:], others)
                location = next((item for item in found["items"] if item["kind"] == "location"), None)
                if location:
                    self.assertEqual((location["value"], [row["code"] for row in location["options"]]), ("", ["01", "02"]))  # 不预选、不推荐
        self.assertIsNone(assumed[-1])  # 出了判定就撤掉
        self.assertFalse([call for call in calls if call[0] in ("save", "record")])  # 不记
        self.assertNotIn("location", [item["kind"] for item in self.asked(module)["items"]])  # 没点就不出

    def asked_first(self, module):
        found = module.check("CO1", ["h1"])["documents"][0]
        item = next(item for item in found["items"] if item["kind"] == "item")
        self.subject = item["subject"]
        return item

    def test_the_warehouse_comes_right_after_its_own_product(self):
        docs = [{"doc_id": "h1", "state": card.CHECK, "direction": "purchase", "items": [
            {"kind": kind, "subject": f"purchase|x|{label}", "label": label, "options": [{"code": "1"}]}
            for label in ("ก", "b", "a", "z", "k") for kind in ("location", "item")]}]
        shown = [(item["label"], item["kind"]) for item in card.items_of(card.merge(docs))]
        self.assertEqual(shown, [(label, kind) for label in ("a", "b", "k", "z", "ก") for kind in ("item", "location")])

    def test_one_warehouse_is_used_without_asking(self):
        module, _calls, _assumed = self.judged_by_the_rules({**self.BOOK_CONFIG, "reported_warehouses": self.BOOK_CONFIG["reported_warehouses"][:1]})
        self.asked_first(module)
        self.assertNotIn("location", [item["kind"] for item in self.asked(module, "P1")["items"]])

    def test_an_answer_for_another_line_or_one_that_cannot_be_written_leaves_the_card_as_it_was(self):
        module, _calls, assumed = self.judged_by_the_rules()
        first = self.asked_first(module)
        plain = module.check("CO1", ["h1"])["documents"][0]
        other = module.check("CO1", ["h1"], assume={"h1": [{"kind": "item", "subject": "purchase|x|y", "value": "P1"}]})["documents"][0]
        self.assertEqual((other, assumed), (plain, []))
        real = module.document
        module.document = lambda *a, **k: {**real(*a, **k), "state": card.NOT_WRITABLE, "items": []} if assumed and assumed[-1] else real(*a, **k)
        self.assertEqual(self.asked(module, "__new__")["items"][0], first)  # 题还在，人能改选

    def test_facts_are_not_choices(self):
        found, _calls, _m = self.run_document(document(last_push_reason="UNKNOWN", last_push_record="PR-1"))
        self.assertEqual((found["state"], found["record"]), (card.UNKNOWN, "PR-1"))
        self.assertEqual(found["legacy"]["state"], "blocked")
        found, _calls, _m = self.run_document(mismatch="push.date_outside_period")
        self.assertEqual((found["state"], found["reason"]), (card.NOT_WRITABLE, "push.date_outside_period"))
        self.assertEqual(found["legacy"]["message"], "push.date_outside_period")
        found, _calls, _m = self.run_document(block="document_policy_skip_payment_evidence")
        self.assertEqual(found["state"], card.NOT_WRITABLE)  # 这类单据选了不录：列在「不能写」，不问

    def test_a_document_held_for_its_account_set(self):
        books = {"account_sets": [{"key": "K1", "label": "2025"}, {"key": "K2", "label": "2026"}], "current": "K2"}
        found, _calls, _m = self.run_document(stop_book=books)
        item = self.by_kind(found)["current_book"]
        self.assertEqual((item["value"], item["source"], item["subject"]), ("K2", card.REMEMBERED, "K1|K2"))


# 2026-10-20 教程录制：NL-0907-2569-04 票面是赊购，这家记住的是现购，写进去是现购（HP690907-001），CC 推前却照票种说赊购
PLANNED = {"payment": "cash", "payment_from": "remembered", "account": "5100",
           "document_payment": {"payment": "credit", "from": "document_type"}}


class MrerpSetup(unittest.TestCase):
    """推送目标是 MR.ERP 账套：推之前要选的导入菜单 / 主档默认值进判定卡（`guided.push_setup`，11-24；原来不出题、每张停在要选），
    答了按这份账套记一次（同一账套的几张单只记一次），交给 push_setup.remember（只收此刻问的、值在选项里）。"""

    MENU = {"kind": "mrerp_menu", "subject": "purchase", "label": "Purchase", "value": "", "source": "",
            "options": [{"code": "68", "name": "68 · ซื้อ"}, {"code": "454", "name": "454 · ซื้อ-ค่าใช้จ่าย"}]}

    def setUp(self):
        self.module, self.calls, patcher = load()
        self.addCleanup(patcher.stop)
        connections = sys.modules["pearnly_cowork.connections.service"]
        connections.read_for_push = lambda *a, **k: ns(endpoint={"adapter": "mrerp"}, doc=ns(name="C1"))
        self.asked = []
        sys.modules["pearnly_cowork.push.application.service"].mrerp_choices_view = lambda *a, **k: {"needed": self.asked, "options": {}}
        sys.modules["pearnly_cowork.push.application"].service.choices_view = lambda *a, **k: {"needed": self.asked, "options": {}}
        self.remembered = []
        setup = ns(items=lambda connection, account_set, direction: {"known": True, "items": [dict(self.MENU)]},
                   remember=lambda connection, account_set, direction, rows: self.remembered.append(
                       (connection, account_set, direction, rows)) or len(rows))
        guided = ns(push_setup=setup)
        patch = mock.patch.dict(sys.modules, {"pearnly_cowork.assistant.guided": guided,
                                              "pearnly_cowork.assistant.guided.push_setup": setup})
        patch.start()
        self.addCleanup(patch.stop)
        sys.modules["pearnly_cowork.assistant"].guided = guided
        frappe_mod = sys.modules["frappe"]
        frappe_mod.local = ns(pearnly_assistant={"session_id": "S1"})
        self.operator_task = ""
        frappe_mod.db.get_value = lambda doctype, *a, **k: self.operator_task if doctype == "Pearnly Assistant Session" else None

    def test_the_menu_still_to_choose_is_on_the_card(self):
        found = self.module.document("h1")
        self.assertEqual(found["state"], "check")
        self.assertEqual([(item["kind"], item["subject"]) for item in found["items"]], [("mrerp_menu", "purchase")])
        # 12-23：抵不抵、没读到客户也在这里问（推 MR.ERP 的原来一道都不问）
        self.asked = [{"kind": "vat", "subject": "purchase|T|doc:H1|", "label": "S", "options": [{"code": "claim"}, {"code": "expense"}],
                       "current": "", "undecided": "tax_invoice_without_buyer"}]
        vat = self.module.document("h1")["items"][-1]
        self.assertEqual((vat["kind"], vat["value"], [row["code"] for row in vat["options"]]), ("vat", "", ["claim", "expense"]))

    def test_a_ticket_whose_direction_cannot_be_judged_is_asked_purchase_or_sales_first(self):
        # 12-25 D-113：买卖双方都不是本公司，推 MR.ERP 判不出方向，一题不出，写入停在「请选择此发票为进项或销项」；同 Express 先问方向
        sys.modules["pearnly_cowork.push.application.service"].mrerp_choices_view = lambda *a, **k: {"needed": [], "options": {}, "direction": ""}
        found = self.module.document("h1")
        direction = {item["kind"]: item for item in found["items"]}["direction"]
        self.assertEqual(([row["code"] for row in direction["options"]], direction["drives"]), (["purchase", "sales"], True))
        self.assertTrue(direction["subject"].startswith("party|"))
        # 判出方向的不问；没判到方向那一步的（没带账套）也不问
        for view in ({"needed": [], "options": {}, "direction": "purchase"}, {"needed": [], "options": {}}):
            sys.modules["pearnly_cowork.push.application.service"].mrerp_choices_view = lambda *a, view=view, **k: view
            self.assertNotIn("direction", [item["kind"] for item in self.module.document("h1")["items"]])

    def test_the_unit_of_a_new_item_is_on_the_same_card(self):
        unit = {"kind": "unit", "subject": "purchase|x|mug", "label": "Mug", "current": "", "options": [{"code": "BOX", "name": "กล่อง"}]}
        sys.modules["pearnly_cowork.push.application.service"].mrerp_choices_view = lambda *a: {"needed": [unit], "options": {}}
        found = self.module.document("h1")["items"]
        self.assertEqual([(item["kind"], item["value"]) for item in found], [("mrerp_menu", ""), ("unit", "")])
        self.assertEqual([option["code"] for option in found[1]["options"]], ["BOX"])

    def test_an_operator_conversation_is_not_asked_import_menus(self):
        # 代录是 CC 桌面版在 MR.ERP 网页里录，不走导入菜单（主会话 11-24）
        self.operator_task = "TASK1"
        self.assertEqual(self.module.document("h1")["items"], [])

    def test_answers_are_remembered_once_per_account_set(self):
        answer = [{"kind": "mrerp_menu", "subject": "purchase", "value": "68", "label": "ซื้อ"}]
        self.assertEqual(self.module.remember("CO1", {"h1": answer, "h2": answer}), {"saved": 1})
        self.assertEqual(self.remembered, [("C1", BOOK, "purchase", [{"kind": "mrerp_menu", "subject": "purchase", "value": "68"}])])


class DepartmentOptions(unittest.TestCase):
    """部门题的选项名称服务端给全（12-17 真机：首张引导卡正常，待处理卡首项露出 `__none__`、其余码重复「01 01 · …」）：
    「不记部门」带说法，部门是「代码 · 名称」；两张卡都照名称显示。"""

    def test_no_department_has_a_name_and_departments_keep_code_and_name(self):
        view = {"state": "shown", "options": [{"code": "__none__"}, {"code": "01", "name": "ขายหน้าลาน"}, {"code": "02", "name": ""}],
                "preselect": "", "required": True}
        with mock.patch.object(BATCH_FIELDS, "view", lambda *a, **k: view), \
                mock.patch.object(BATCH_FIELDS, "valid", lambda found, value: value if value else ""):
            module, _calls, patcher = load()
            self.addCleanup(patcher.stop)
            module.assistant_guided.active = lambda: True  # CC 对话里才出部门题
            found = module.document("h1")
        item = {i["kind"]: i for i in found["items"]}["department"]
        self.assertEqual(item["options"], [{"code": "__none__", "name": "cowork.department.none"},
                                           {"code": "01", "name": "01 · ขายหน้าลาน"}, {"code": "02", "name": "02"}])


    def test_a_book_without_departments_has_no_department_question(self):
        # 用户 12-18：账套一个部门都没有，CC 引导卡 / 待处理卡 / 代录开始卡都不出部门题（同 LINE，写入自动不记部门）
        hidden = {"state": "hidden", "options": [], "preselect": "", "required": False}
        with mock.patch.object(BATCH_FIELDS, "view", lambda *a, **k: hidden):
            module, _calls, patcher = load()
            self.addCleanup(patcher.stop)
            module.assistant_guided.active = lambda: True
            found = module.document("h1", conversation=True)
        self.assertNotIn("department", {i["kind"] for i in found["items"]})


class StockGroupAndLine(unittest.TestCase):
    """新建库存品挂哪个存货科目组（11-19 真机：账套已有库存品时电脑照抄挂得最多的组，不合格写账才停）：推送试算判出没定的
    （共用层 `stock_acc_group.new_item_group` / 零主档那一档）——几个合格的出一题（只列合格的、推荐挂得最多的），一个都没有列成写不了。"""
    VIEW = {"reason": "stock_acc_group_required", "recommended": "2",
            "groups": [{"acccod": "1", "label": "1 · 1141 · สินค้า", "used_by": 3},
                       {"acccod": "2", "label": "2 · 1142 · วัตถุดิบ", "used_by": 17}]}

    def test_several_fit_groups_make_one_item_recommending_the_most_used(self):
        module, _calls, patcher = load(stock_group=self.VIEW, planned={"payment": "cash"})
        self.addCleanup(patcher.stop)
        found = module.document("h1")
        item = {i["kind"]: i for i in found["items"]}["stock_group"]
        self.assertEqual((item["subject"], item["value"], item["source"], item["label"]),
                         (BOOK, "2", card.HISTORY, "Inventory account group"))  # 按使用次数（同 ERP，12-04）
        self.assertEqual(item["options"], [{"code": "1", "name": "1 · 1141 · สินค้า"}, {"code": "2", "name": "2 · 1142 · วัตถุดิบ"}])
        self.assertNotIn("planned", found)
        self.assertEqual(card.state_of(card.normalize_item(item)), card.PROPOSED)  # 推荐，点了才算

    def test_no_fit_group_is_not_writable_and_line_holds_the_card(self):
        module, _calls, patcher = load(stock_group={"reason": "stock_acc_group_missing", "recommended": "", "groups": []})
        self.addCleanup(patcher.stop)
        found = module.document("h1")
        self.assertEqual((found["state"], found["reason"], found["reason_code"]),
                         (card.NOT_WRITABLE, "intake.error.STOCK_ACC_GROUP_UNFIT", "stock_acc_group_missing"))
        self.assertEqual(module.line_ticket("h1", finished=True)["hold"], "intake.error.STOCK_ACC_GROUP_UNFIT")

    def test_how_it_will_be_written_reaches_the_cards_only_when_nothing_is_left_to_ask(self):
        """会怎么写进 Express（12-24）：没有要选的才给，引导卡与 LINE 卡同一份。"""
        effect = {"direction": "purchase", "payment": "cash", "lines": []}
        module, _calls, patcher = load(planned={"payment": "cash", "_effect": effect})
        self.addCleanup(patcher.stop)
        self.assertEqual((module.document("h1")["effect"], module.line_ticket("h1", finished=True)["effect"]), (effect, effect))

    def test_no_stock_group_item_when_the_rule_says_no(self):
        module, _calls, patcher = load(planned={"payment": "cash"})
        self.addCleanup(patcher.stop)
        found = module.document("h1")
        self.assertNotIn("stock_group", {i["kind"] for i in found["items"]})
        self.assertEqual(found["planned"], {"payment": "cash"})
        self.assertNotIn("effect", found)
        self.assertNotIn("hold", module.line_ticket("h1", finished=True))

    def test_a_document_its_face_will_stop_holds_the_line_card_before_any_question(self):
        """12-22：推之前一定会停的票面原因（借项 / 贷项单、外币、缺总额……）LINE 一开始就说，不先问一圈。"""
        for face in ("debit_note", "amounts_not_consistent", "mrerp_credit_note"):
            module, calls, patcher = load(needed=(PAYMENT,), face=face)
            for finished in (False, True):
                self.assertEqual(module.line_ticket("h1", finished=finished),
                                 {"company": "", "heading": "ร้าน A · INV-1", "hold": "T:" + face})
            self.assertEqual([call for call in calls if call[0] == "choices"], [])
            patcher.stop()

    def test_the_guide_card_says_a_debit_note_before_asking_and_leaves_what_the_review_can_fix(self):
        """CC 引导卡、代录、待处理同一份判定：借项 / 贷项 / 外币列「写不了」、不出题；缺总额这类复核卡上能补，照旧先出题。"""
        for adapter, face in (("express", "debit_note"), ("express", "currency_not_thb:usd"), ("mrerp", "mrerp_credit_note")):
            module, _calls, patcher = load(needed=(PAYMENT,), face=face, adapter=adapter)
            found = module.document("h1", conversation=True)
            self.assertEqual((found["state"], found["reason"], found["items"]), (card.NOT_WRITABLE, "T:" + face, []))
            self.assertEqual(found["legacy"]["state"], "blocked")
            patcher.stop()
        module, _calls, patcher = load(needed=(PAYMENT,), face="amounts_not_consistent")
        self.addCleanup(patcher.stop)
        self.assertEqual(module.document("h1", conversation=True)["state"], card.CHECK)

    def test_the_final_line_check_gives_the_payment_the_document_will_be_entered_with(self):
        """12-22：LINE 卡片的付款方式照答过的 / 记住的写。没定的不给（卡上照票面）。"""
        module, _calls, patcher = load(decided={"applied": {"payment": "credit"}, "decided_by": {"payment": "remembered"}})
        self.addCleanup(patcher.stop)
        self.assertEqual(module.line_ticket("h1", finished=True)["payment"], "credit")
        patcher.stop()
        module, _calls, patcher = load(needed=(PAYMENT,))
        self.addCleanup(patcher.stop)
        self.assertNotIn("payment", module.line_ticket("h1", finished=True))

    def test_line_ticket_gives_the_company_and_the_heading(self):
        """LINE 出卡前提问（`line.ask`）只经这一个函数用助手域：票归哪家公司（同待处理）、每题开头那行（对方 · 单据号）。"""
        module, _calls, patcher = load()
        self.addCleanup(patcher.stop)
        self.assertEqual(module.line_ticket("h1"), {"company": "CO1", "heading": "ร้าน A · INV-1"})
        patcher.stop()
        module, _calls, patcher = load(company=None)
        self.addCleanup(patcher.stop)
        self.assertEqual(module.line_ticket("h1")["company"], "")


class LineLedger(unittest.TestCase):
    """LINE 里归不上公司主档的票（主会话 11-19：不能有 LINE 问不了）：先问写进哪本账套（同一份判定、同一套记答），选了按那本建 /
    认主档、换回认出的公司再判剩下的；一本可写的都没有回一句事实（现有词条）。"""
    CATALOG = [{"source_id": "P:\\69EXP\\TEST", "label": "69EXP · TEST", "co": "acme"},
               {"source_id": "P:\\68EXP\\TEST", "label": "68EXP · TEST", "co": "acme"},
               {"source_id": "P:\\69EXP\\OTHER", "label": "69EXP · OTHER", "co": "other"},
               {"source_id": "P:\\69EXP\\OLD", "label": "69EXP · OLD", "co": "acme", "ok": False}]

    def load(self, **kwargs):
        module, calls, patcher = load(**kwargs)
        self.addCleanup(patcher.stop)
        return module, calls

    def test_the_account_set_chosen_before_upload_is_fixed_and_not_asked_again(self):
        # 主会话 12-18（真机：LINE 上传前选了 69MANACC，识别后把同一家的几本重列再问）：票上的推送去向就是上传前选的那本，在可写的
        # 账套里 → 按它建 / 认主档（不改投）、提交，换回认出的公司接着判，不出「写进哪本账套」
        seen = {}
        module, calls = self.load(company=lambda row: "CO9" if any(c[:1] == ("create",) for c in seen["calls"]) else "",
                                  catalog=self.CATALOG)
        seen["calls"] = calls
        ticket = module.line_ticket("h1")
        self.assertEqual(ticket["company"], "CO9")
        self.assertIn(("create", "C1", BOOK), calls)
        self.assertNotIn("retarget", [c[0] for c in calls])
        kinds = [c[0] for c in calls]
        self.assertLess(kinds.index("create"), kinds.index("commit"))  # 建了再提交，之后的判定才不撞没提交的写

    def test_when_the_master_cannot_be_made_the_account_set_is_asked_as_before(self):
        # 代码审查 12-18：本人没有公司写权限 / 主档到上限时建不成——撤回这一步、退回原来那一问，不让 LINE 这一轮整段判不了
        module, calls = self.load(company="", catalog=self.CATALOG)

        def refuse(connection, key):
            raise PermissionError(key)
        sys.modules["pearnly_cowork.companies.service"].create = refuse
        self.assertEqual(module.line_ticket("h1")["company"], "ticket:h1")
        self.assertIn(("rollback", module.LINE_LEDGER_SAVEPOINT), calls)
        self.assertNotIn("commit", [c[0] for c in calls])

    def test_an_unattributed_ticket_without_a_chosen_writable_book_is_asked_its_account_set(self):
        # 票上的推送去向不能建主档（目录里那本不可用）：照旧先问写进哪本
        module, calls = self.load(doc=document(push_account_set="P:\\69EXP\\OLD"), company="", catalog=self.CATALOG)
        self.assertEqual(module.line_ticket("h1")["company"], "ticket:h1")
        self.assertNotIn("create", [c[0] for c in calls])

    def test_an_unattributed_ticket_is_asked_its_account_set_first_from_the_same_companys_books(self):
        # 建了主档仍认不出公司（替身 company_for 恒空）：退回原来那一问，上传前那本排第一、只列同一家
        module, calls = self.load(company="", catalog=self.CATALOG)
        ticket = module.line_ticket("h1")
        self.assertEqual(ticket["company"], "ticket:h1")
        found = module.check(ticket["company"], ["h1"])
        items = found["documents"][0]["items"]
        self.assertEqual([item["kind"] for item in items], ["account_set"])  # 先只问账套
        self.assertEqual(items[0]["options"], [{"code": "P:\\69EXP\\TEST", "name": "69EXP · TEST"},
                                               {"code": "P:\\68EXP\\TEST", "name": "68EXP · TEST"}])  # 这本排第一、只列同一家
        self.assertEqual(card.state_of(card.normalize_item(items[0])), card.OPEN)

    def test_choosing_the_account_set_builds_the_master_retargets_and_the_rest_is_judged(self):
        state = {"company": ""}
        module, calls = self.load(company=lambda row: state["company"], catalog=self.CATALOG, needed=(PAYMENT,))
        row = {"kind": "account_set", "subject": "h1", "value": "P:\\68EXP\\TEST", "label": "", "remember": True}
        with self.assertRaises(Stop):  # 不在可选范围里的不收
            module.remember("ticket:h1", {"h1": [{**row, "value": "P:\\69EXP\\OTHER"}]})
        module.remember("ticket:h1", {"h1": [row]})
        self.assertIn(("create", "C1", "P:\\68EXP\\TEST"), calls)
        self.assertIn(("retarget", "h1", "C1", "P:\\68EXP\\TEST"), calls)
        state["company"] = "CO9"  # 建了主档：认得出了
        found = module.check("ticket:h1", ["h1"])
        self.assertEqual({item["kind"] for item in found["documents"][0]["items"]}, {"payment"})
        module.remember("ticket:h1", {"h1": [{"kind": "direction", "subject": "party|1|0", "value": "expense", "label": "A",
                                             "remember": True}]})
        self.assertEqual([c for c in calls if c[0] == "regroup"], [("regroup", "CO9", "h1", "expense")])  # 换回认出的公司记

    def test_choosing_the_account_set_it_was_aimed_at_does_not_retarget(self):
        module, calls = self.load(company="", catalog=self.CATALOG)
        module.remember("ticket:h1", {"h1": [{"kind": "account_set", "subject": "h1", "value": BOOK, "label": "", "remember": True}]})
        self.assertIn(("create", "C1", BOOK), calls)
        self.assertNotIn("retarget", [c[0] for c in calls])

    def test_no_writable_account_set_answers_one_fact_and_an_attributed_ticket_keeps_its_company(self):
        module, _calls = self.load(company="", catalog=[{**self.CATALOG[0], "ok": False}])
        self.assertEqual(module.line_ticket("h1"), {"company": "", "heading": "ร้าน A · INV-1",
                                                    "refused": "cowork.company.not_in_catalog"})
        module, _calls = self.load(company="CO1", catalog=self.CATALOG)
        self.assertEqual(module.line_ticket("h1")["company"], "CO1")


class PlannedAndHint(unittest.TestCase):
    """旧工具 ``cowork_push_choices`` 删掉后，推前「会怎么写」（planned）与用户说的费用类别（hint）改由判定带（主会话 11-05）。"""

    def run_document(self, *args, hint=None, **kwargs):
        module, calls, patcher = load(*args, **kwargs)
        self.addCleanup(patcher.stop)
        return module.document("h1", None, hint), calls

    def test_nothing_to_decide_says_how_it_will_be_entered(self):
        decided = {"applied": {"payment": "cash"}, "decided_by": {"payment": "remembered"}}
        found, _calls = self.run_document(decided=decided, planned=PLANNED)
        # 与推送服务试算的同一份（入账后的 written 同一个函数），一字不改交给 CC：推前说现购、说清票面指向赊购
        self.assertEqual(found["planned"], PLANNED)
        merged = card.merge([found])
        self.assertFalse(card.needs_card(merged))

    def test_planned_waits_until_everything_is_decided(self):
        # 还有预选 / 未定的项：写法要等人答完、重判后再看，不先说
        found, _calls = self.run_document(needed=(PAYMENT,), planned=PLANNED)
        self.assertNotIn("planned", found)
        decided = {"applied": {"payment": "cash"}, "decided_by": {"payment": "remembered"}}
        found, _calls = self.run_document(block="document_policy_needed_payment_evidence", decided=decided,
                                          planned=PLANNED)
        self.assertNotIn("planned", found)

    def test_an_entered_or_queued_document_gives_no_plan(self):
        decided = {"applied": {"payment": "cash"}, "decided_by": {"payment": "remembered"}}
        for status in ("success", "pending"):
            found, _calls = self.run_document(document(last_push_status=status), decided=decided, planned=PLANNED)
            self.assertNotIn("planned", found, status)

    def test_the_users_expense_words_reorder_the_account_suggestions(self):
        stationery = [{"code": "5210", "name": "ค่าเครื่องเขียน"}, {"code": "5100", "name": "ค่าใช้จ่าย"}]
        found, calls = self.run_document(needed=(ACCOUNT,), hinted=stationery)
        self.assertEqual(Collect.by_kind(None, found)["account"]["value"], "5100")
        found, calls = self.run_document(needed=(ACCOUNT,), hinted=stationery, hint="ค่าเครื่องเขียน")
        account = Collect.by_kind(None, found)["account"]
        self.assertEqual((account["value"], account["source"]), ("5210", card.SUGGESTED))
        self.assertIn(("choices", None, "ค่าเครื่องเขียน"), calls)


class DocumentPayment(unittest.TestCase):
    """单张的现 / 赊例外（主会话 11-05）：按供应商记住照旧是默认；CC 在对话里能只改一张（答案带 doc_id），只写那张单自己的付款方式、
    不记进账套记忆；重判时那张单的付款项单独一项、已定（来源「这张单上人定的」）、能再改，不会从卡片上消失。"""

    def test_the_documents_own_payment_shows_as_its_own_decided_item(self):
        module, _calls, patcher = load(document(pages=json.dumps([{"fields": {
            "direction": "purchase", "seller_name": "ร้าน A", "seller_tax": "0105555000011", "seller_branch": "00000",
            "posting_payment_manual": "cash"}}])))
        self.addCleanup(patcher.stop)
        found = module.document("h1")
        own, = [item for item in found["items"] if item["kind"] == "payment"]
        self.assertEqual((own["subject"], own["value"], own["source"]), ("document:h1", "cash", card.DOCUMENT))
        merged = card.merge([found])
        item, = [i for i in card.items_of(merged) if i["kind"] == "payment"]
        self.assertEqual((item["state"], item["docs"], item["remember"]), (card.DECIDED, ["h1"], False))
        # 已推出去的不列（看 written）
        module2, _c, patcher2 = load(document(last_push_status="success", pages=json.dumps([{"fields": {
            "direction": "purchase", "seller_name": "ร้าน A", "posting_payment_manual": "cash"}}])))
        self.addCleanup(patcher2.stop)
        self.assertFalse([i for i in module2.document("h1")["items"] if i["kind"] == "payment"])

    def test_an_answer_for_one_document_writes_only_that_document(self):
        module, calls, patcher = load()
        self.addCleanup(patcher.stop)
        row = {"kind": "payment", "subject": "purchase|0105555000011", "value": "cash", "label": "ร้าน A",
               "remember": False, "document": True}
        self.assertEqual(module.remember("CO1", {"h1": [row]}), {"saved": 1})
        written, = [c for c in calls if c[0] == "doc_payment"]
        self.assertEqual(written[1], "h1")
        self.assertEqual(written[2][0]["value"], "cash")
        self.assertEqual([c for c in calls if c[0] == "save"], [])  # 不记进账套记忆
        with self.assertRaises(Stop):  # 只答给一张的只认现 / 赊
            module.remember("CO1", {"h1": [dict(row, kind="account", value="5100")]})

    def test_a_decided_answer_kept_for_one_document_can_be_changed_on_the_card(self):
        """没读到供应商的科目、定不了抵不抵的税额：归类键就只管这一张，「已定」里改了照原键记；原来整批作答被拒。"""
        from pearnly_core.express_rules.push import choices as rules

        subject = rules.answer_subject({"ticket_key": "h1"}, "purchase")
        for kind, old, new in (("account", "5100", "5210"), ("vat", "claim", "expense")):
            found = {"doc_id": "h1", "state": "check", "direction": "purchase", "items": [
                {"kind": kind, "subject": subject, "label": "", "value": old, "source": card.DOCUMENT, "direction": "purchase"}]}
            merged = card.merge([found])
            key = card.items_of(merged)[0]["key"]
            answers, errors = card.expand(merged, [{"key": key, "value": new}])
            self.assertEqual(errors, [])
            module, calls, patcher = load()
            self.addCleanup(patcher.stop)
            self.assertEqual(module.remember("CO1", answers), {"saved": 1})
            saved, = [c for c in calls if c[0] == "save"]
            self.assertIn(subject, str(saved))
            self.assertIn(new, str(saved))

    def test_two_documents_of_one_supplier_one_remembered_on_credit_one_paid_in_cash(self):
        """同一家两张：一张照账套记住的赊购，一张单独改成现购。写入按共用付款判定：单据自己的压过账套记忆（第一级人工裁决），
        planned 与入账后的 written 是同一个函数，所以推前说的与写进去的一致。"""
        from pearnly_core.express_rules.push import choices as rules

        fields = {"direction": "purchase", "seller_name": "ร้าน A", "seller_tax": "0105555000011", "seller_branch": "00000",
                  "buyer_tax": "0105500000123", "document_type": "tax_invoice", "vat": "7", "total": "107"}
        subject = rules.supplier_subject("purchase", "0105555000011", "ร้าน A")
        remembered = {"payment": {subject: "credit"}}
        # 对方资料读回了（空表）：从未读回时对方档整批等主档（12-14），不是这条要看的
        first = rules.resolve(fields, direction="purchase", posting_kind="service", config={"reported_suppliers": []},
                              remembered=remembered, account_resolved=True)
        second = rules.resolve({**fields, "posting_payment_manual": "cash"}, direction="purchase", posting_kind="service",
                               config={"reported_suppliers": []}, remembered=remembered, account_resolved=True)
        self.assertEqual((first["applied"].get("payment"), first["applied"].get("payment_from")), ("credit", "remembered"))
        self.assertEqual(second["applied"].get("remember_payment"), "cash")
        self.assertNotIn("payment", second["applied"])  # 账套记忆不再管这一张
        self.assertEqual((first["needed"], second["needed"]), ([], []))


class BigLists(unittest.TestCase):
    CHART = [{"code": "5100", "name": "ค่าใช้จ่าย"}] + [{"code": f"6{n:03d}", "name": f"บัญชี {n}"} for n in range(30)]

    def test_the_operator_card_lists_expense_accounts_first_like_the_guide_card(self):
        # 12-19 真机车 2 #8：代录补问卡走代录原回包（legacy），候选头四项仍是 11-01 现金 / 银行；同一道题在引导卡上已是费用类在前。
        # 两处同一个排序（`_ordered` → `account_suggest.expense_first`）
        chart = [{"code": "1101-01", "name": "เงินสด", "type": "1"}, {"code": "1102-01", "name": "ธนาคาร", "type": "1"},
                 {"code": "5300-01", "name": "ค่าซ่อม", "type": "5"}, {"code": "5340-01", "name": "ค่าขนส่ง", "type": "5"}]
        plain = dict(ACCOUNT, suggested=[])
        module, _calls, patcher = load(needed=(plain,), accounts=chart)
        self.addCleanup(patcher.stop)
        found = module.document("h1")
        legacy = [row["code"] for row in found["legacy"]["needed"][0]["options"]]
        card_side = [row["code"] for row in {i["kind"]: i for i in found["items"]}["account"]["options"]]
        self.assertEqual(legacy[:2], ["5300-01", "5340-01"])
        self.assertEqual(legacy, card_side)

    def test_a_big_list_gives_only_the_preselect_and_the_search_kind(self):
        module, _calls, patcher = load(needed=(ACCOUNT,), accounts=self.CHART)
        self.addCleanup(patcher.stop)
        item = {i["kind"]: i for i in module.document("h1")["items"]}["account"]
        self.assertEqual((item["value"], item["value_label"], item["search"]), ("5100", "ค่าใช้จ่าย", "accounts"))
        self.assertNotIn("options", item)

    def test_a_big_item_list_names_the_new_preselect(self):
        """大存货表：存货题不预选（12-16 必须点一次），「新建存货」固定可点，「选已有」走搜索。"""
        products = [{"code": f"P{n:03d}", "name": f"สินค้า {n}"} for n in range(30)]
        module, _calls, patcher = load(needed=(ITEM,), config={})
        self.addCleanup(patcher.stop)
        with mock.patch.object(module, "_options", return_value=products):
            item = {i["kind"]: i for i in module.document("h1")["items"]}["item"]
        self.assertEqual((item["value"], item["value_label"], item["search"]), ("", "", "products"))
        self.assertEqual([row["code"] for row in item["options"]], ["__new__"])  # 「新建存货」固定可点（12-04），「选已有」走搜索

    def test_an_option_that_also_takes_a_number_keeps_saying_so_on_the_card(self):
        """D-80：MR.ERP 已有物料的「填换算」。原来只留代码与名称，引导卡、LINE 上选了没地方填数，交回去被拒。"""
        from pearnly_core.mrerp import item_units

        units = {"std": "BOX", "buy": "BOX", "buy_factor": "1", "sell": "BOX", "sell_factor": "1", "names": {"BOX": "กล่อง"}}
        asked = item_units.question({"unit": "ชิ้น", "qty": "24"}, "A1", "Mug", units, "purchase")
        module, _calls, patcher = load()
        self.addCleanup(patcher.stop)
        item, = module.choice_items({"needed": [asked]}, {}, "purchase")
        self.assertEqual([(o["code"], o["name"], "entry" in o) for o in item["options"]],
                         [("BOX", "กล่อง", False), ("per", "1 กล่อง = ? ชิ้น", True), ("factor", "1 ชิ้น = ? กล่อง", True)])
        self.assertEqual(card.entry_answer(item["options"], "per:12"), "per:12")
        self.assertIsNone(card.entry_answer(item["options"], "per"))

    def test_a_big_list_line_without_a_posting_kind_offers_new_and_expense_as_options_and_recommends_by_name(self):
        """12-04（同 ERP 收单的「ERP 物料」题）：大存货表的按行题也直接列「新建存货」「记费用」；12-16 起存货题不预选（必须点一次），
        品名配得上费用科目也不推荐。"""
        products = [{"code": f"P{n:03d}", "name": f"สินค้า {n}"} for n in range(30)]
        line = {"kind": "item", "subject": "purchase|0105555000011|freight", "label": "ค่าขนส่งสินค้า", "current": "",
                "expense": True, "non_stock": True}
        module, _calls, patcher = load(needed=(line,), config={},
                                       accounts=[{"code": "5340-01", "name": "ค่าขนส่ง", "type": "5"}])
        self.addCleanup(patcher.stop)
        with mock.patch.object(module, "_options", return_value=products):
            item = {i["kind"]: i for i in module.document("h1")["items"]}["item"]
        self.assertEqual([row["code"] for row in item["options"]], ["__new__", "__expense__"])
        self.assertEqual((item["value"], item["source"]), ("", ""))

    def test_a_small_list_puts_the_recommended_option_first_with_its_note(self):
        # 依据是共用层四语词条（按建议的来源，12-04），不再是建议的英文原句
        suggested = dict(ACCOUNT, suggested=[{"code": "6002", "name": "บัญชี 2", "source": "history",
                                              "reason": "Used on 4 of this supplier's documents in the last 12 months"}])
        module, _calls, patcher = load(needed=(suggested,), accounts=self.CHART[:5])
        self.addCleanup(patcher.stop)
        merged = card.merge([module.document("h1")])
        options = card.items_of(merged)[0]["options"]
        self.assertEqual(options[0], {"code": "6002", "name": "บัญชี 2", "note": "guide.why.history", "recommended": True})
        self.assertEqual(len(options), 5)

    def test_search_opens_with_the_common_class_of_this_side_first(self):
        # 12-19 真机：「其他」打开（不打字）头五项是现金 / 银行 / 应收；同 ERP，进项费用 5 字头在前，其余照原顺序在后
        chart = [{"code": "11-01-01-00", "name": "เงินสด"}, {"code": "11-02-01-00", "name": "ลูกหนี้"},
                 {"code": "53-05-02-00", "name": "ค่าซ่อม"}, {"code": "41-01", "name": "รายได้"}]
        module, _calls, patcher = load(config={"reported_accounts": chart})
        self.addCleanup(patcher.stop)
        codes = [r["code"] for r in module.search("CO1", "h1", "accounts", "", 0, 20)["options"]]
        self.assertEqual(codes, ["53-05-02-00", "11-01-01-00", "11-02-01-00", "41-01"])

    def test_search_for_a_walk_in_customer_adds_the_cash_customer_only_when_there_is_none(self):
        # 代码审查 12-23：同题上的选项（`choices.customer_options`）与 ERP 搜索；已有现金客户时另列一个，选了会多建一个
        page = document()
        rows = json.loads(page.pages)
        rows[0]["fields"].update(document_type="tax_invoice", buyer_name="", buyer_tax="")
        page.pages = json.dumps(rows)
        for names, codes in ((["VIP"], ["K0", "เงินสด"]), (["ลูกค้าเงินสด", "ขายเงินสด"], ["K0", "K1"])):
            config = {"reported_customers": [{"code": f"K{index}", "name": name} for index, name in enumerate(names)]}
            module, _calls, patcher = load(doc=page, config=config, direction="sales")
            self.assertEqual([r["code"] for r in module.search("CO1", "h1", "parties", "", 0, 20)["options"]], codes)
            if len(names) > 1:
                self.assertNotIn("เงินสด", [r["code"] for r in module.search("CO1", "h1", "parties", "เงินสด", 0, 20)["options"]])
            patcher.stop()

    def test_search_pages_the_chart_of_the_document_account_set(self):
        config = {"reported_accounts": self.CHART, "reported_products": [{"code": "P1", "name": "LED", "kind": "stock"},
                                                                        {"code": "S1", "name": "Fee", "kind": "service"}],
                  "reported_suppliers": [{"code": "S9", "name": "ร้าน A"}]}
        module, _calls, patcher = load(config=config)
        self.addCleanup(patcher.stop)
        first = module.search("CO1", "h1", "accounts", "", 0, 20)
        self.assertEqual((len(first["options"]), first["more"]), (20, True))
        last = module.search("CO1", "h1", "accounts", "", 20, 20)
        self.assertEqual((len(last["options"]), last["more"]), (11, False))
        self.assertEqual(module.search("CO1", "h1", "accounts", "บัญชี 2", 0, 20)["options"][0]["code"], "6002")
        self.assertEqual([r["code"] for r in module.search("CO1", "h1", "products", "", 0, 20)["options"]],
                         ["P1", "__new__"])  # 只列库存品，新建在已有档之后（12-16）
        self.assertEqual([r["code"] for r in module.search("CO1", "h1", "parties", "ร้าน", 0, 20)["options"]], ["S9"])
        # 没声明过账类型的行（11-06 按行选）：库存品、非库存品都列，末尾是新建存货与记费用（12-16）
        self.assertEqual([r["code"] for r in module.search("CO1", "h1", "products_all", "", 0, 20)["options"]],
                         ["P1", "S1", "__new__", "__expense__"])
        self.assertEqual([r["code"] for r in module.search("CO1", "h1", "products_all", "fee", 0, 20)["options"]], ["S1"])

    def test_guided_unknown_book_asks_stock_or_expense_instead_of_silent_expense(self):
        """覆盖表 G-A4（引导式录入第 1 期）：CC 对话里，这本账套还没报记账画像时，有商品行的单问一次「走库存 / 记费用」，预选记费用（原来的默认，
        点了才算）；不在 CC 对话里（网页、定时）照旧不问。"""
        lines = document(pages=json.dumps([{"fields": {"direction": "purchase", "seller_name": "ร้าน A", "seller_tax": "0105555000011",
                                                        "seller_branch": "00000", "document_type": "tax_invoice",
                                                        "items": [{"name": "Box", "qty": "1", "subtotal": "100"}]}}]))
        module, _calls, patcher = load(lines, goods=False)
        self.addCleanup(patcher.stop)
        self.assertNotIn("goods_posting", [i["kind"] for i in module.document("h1")["items"]])
        module.assistant_guided.active = lambda: True
        found = next(i for i in module.document("h1")["items"] if i["kind"] == "goods_posting")
        self.assertEqual((found["value"], found["source"]), ("service", card.RULE))

    def test_guided_unknown_book_answered_is_not_asked_again(self):
        """11-30 缺陷（单据往来 P3）：G-A4 那一题答了「记费用」，再判仍是规则预选、没点，票进「已跳过」写不了。推送服务在 CC 对话里
        读出这家答的入账方式（``company_choice``，`service._goods_posting` 与 `goods_posting.unreported` 同一判据）后，判定不再出这一题
        （服务端读答案那一步的复现在 `test_cowork_goods_posting.py` `UnreportedBookInTheConversation`）。"""
        lines = document(pages=json.dumps([{"fields": {"direction": "purchase", "seller_name": "ร้าน A", "seller_tax": "0105555000011",
                                                        "seller_branch": "00000", "document_type": "tax_invoice",
                                                        "items": [{"name": "Box", "qty": "1", "subtotal": "100"}]}}]))
        for answer in ("service", "stock"):
            module, _calls, patcher = load(lines, goods=False, posting=(answer, "company_choice"))
            self.addCleanup(patcher.stop)
            module.assistant_guided.active = lambda: True
            found = module.document("h1")
            self.assertNotIn("goods_posting", [i["kind"] for i in found["items"]], answer)

    def test_per_line_questions_replace_the_whole_document_stock_or_expense_question(self):
        """按行问了存货对照（没声明过账类型的行，11-06）就不再整张问「走库存 / 记费用」；没有按行问的照旧问。"""
        item = {"kind": "item", "subject": "purchase|0105555000011|box", "label": "Box", "current": "", "expense": True,
                "non_stock": True}
        module, _calls, patcher = load(needed=(item,), goods=True)
        self.addCleanup(patcher.stop)
        self.assertNotIn("goods_posting", [i["kind"] for i in module.document("h1")["items"]])
        module, _calls, patcher = load(needed=(dict(item, expense=False, non_stock=False),), goods=True)
        self.addCleanup(patcher.stop)
        self.assertIn("goods_posting", [i["kind"] for i in module.document("h1")["items"]])

    def test_lines_already_settled_by_express_same_names_do_not_ask_stock_or_expense(self):
        """测试机 11-09（shots/12）：明细与 Express 的非库存品同名，写账规则已按行定成「不动库存」，卡片仍整张问「走库存 / 记费用」、
        预选走库存，再按走库存问出库仓与新建物料。每一行都已定下时不问这一项。"""
        from pearnly_core.express_rules.push import choices as choice_rules

        items = [{"name": "ค่าบริการหน้าร้าน 7-11", "qty": "1", "price": "5000"}]
        decided = {"applied": {"kinds": {choice_rules.item_norm("ค่าบริการหน้าร้าน 7-11"): "service"}}}
        fields = {"direction": "sales", "buyer_name": "ร้าน B", "buyer_tax": "0105555000022", "items": items}
        module, _calls, patcher = load(document(pages=json.dumps([{"fields": fields}])), decided=decided, goods=True,
                                       direction="sales")
        self.addCleanup(patcher.stop)
        self.assertNotIn("goods_posting", [i["kind"] for i in module.document("h1")["items"]])

    def test_items_found_only_under_the_preselected_stock_answer_depend_on_it(self):
        """测试机 11-09（shots/12）：选了「按服务录入」，后面还问从哪个仓库出库。按预选「走库存」重判才多出来的项（存货对照、
        出库仓）带上条件：只在入账方式答成走库存时才问、才算数。两次都有的项不带条件。"""
        location = {"kind": "location", "subject": "*", "label": "", "current": "01",
                    "options": [{"code": "01", "name": "Main"}, {"code": "30", "name": "Branch"}]}
        module, _calls, patcher = load(needed=(PARTY,), stock_needed=(PARTY, ITEM, location), goods=True)
        self.addCleanup(patcher.stop)
        found = {item["kind"]: item for item in module.document("h1")["items"]}
        goods = found["goods_posting"]
        expected = {"kind": "goods_posting", "subject": goods["subject"], "value": "stock"}
        self.assertEqual((found["item"].get("when"), found["location"].get("when")), (expected, expected))
        self.assertNotIn("when", found["party"])

    def test_a_multi_warehouse_book_asks_its_default_warehouse_without_a_recommendation(self):
        """多仓账套还没记过默认仓（11-08）：卡片在物料组里列「仓库」，点了即记住（同其他写账规则的类）。不预选、不推荐主仓（用户
        12-04「都不推荐默认仓」，同 ERP；原来预选主仓）。"""
        location = {"kind": "location", "subject": "*", "label": "", "current": "01",
                    "options": [{"code": "01", "name": "Main"}, {"code": "30", "name": "Branch"}]}
        module, _calls, patcher = load(needed=(ITEM, location))
        self.addCleanup(patcher.stop)
        entry = {i["kind"]: i for i in module.document("h1")["items"]}["location"]
        self.assertEqual((entry["value"], entry["source"]), ("", ""))
        self.assertEqual([row["code"] for row in entry["options"]], ["01", "30"])
        self.assertEqual(card.KIND_GROUPS["location"], card.STOCK)
        self.assertIn("location", module.CHOICE_KINDS)

    def test_a_line_without_a_posting_kind_offers_the_expense_option(self):
        item = {"kind": "item", "subject": "purchase|0105555000011|box", "label": "Box", "current": "", "expense": True}
        module, _calls, patcher = load(needed=(item,))
        self.addCleanup(patcher.stop)
        entry = {i["kind"]: i for i in module.document("h1")["items"]}["item"]
        codes = [row["code"] for row in entry.get("options") or []]
        self.assertEqual(codes[-2:], ["__new__", "__expense__"])  # 在已有档之后（12-16 各入口同一位置）
        self.assertEqual(entry["value"], "")  # 存货题不预选（12-16 必须点一次）
        stock = dict(item, expense=False)
        module, _calls, patcher = load(needed=(stock,))
        self.addCleanup(patcher.stop)
        entry = {i["kind"]: i for i in module.document("h1")["items"]}["item"]
        self.assertNotIn("__expense__", [row["code"] for row in entry.get("options") or []])

    def test_search_on_a_document_the_user_cannot_read_is_refused(self):
        module, _calls, patcher = load()
        self.addCleanup(patcher.stop)

        def denied(name):
            raise PermissionError(name)

        sys.modules["pearnly_cowork.history.storage"].read = denied
        with self.assertRaises(PermissionError):
            module.search("CO1", "h-other", "accounts", "", 0, 20)


class Remember(unittest.TestCase):
    def test_answers_go_to_the_existing_stores_once_per_item(self):
        module, calls, patcher = load()
        self.addCleanup(patcher.stop)
        rows = [{"kind": "item", "subject": "s|bulb", "value": "__new__", "label": "LED 9W", "remember": True},
                {"kind": "payment", "subject": "purchase|1", "value": "cash", "label": "A", "remember": True},
                {"kind": "document_policy", "subject": "payment_evidence", "value": "skip", "label": "",
                 "remember": True},
                {"kind": "goods_posting", "subject": "tax:1", "value": "stock", "label": "", "remember": True},
                {"kind": "direction", "subject": "party|1|0", "value": "expense", "label": "A", "remember": True},
                {"kind": "current_book", "subject": "K1|K2", "value": "K2", "label": "", "remember": True},
                {"kind": "posting_kind", "subject": "h1", "value": "stock", "label": "", "remember": False}]
        out = module.remember("CO1", {"h1": rows, "h2": rows[:4]})
        saves = [c for c in calls if c[0] == "save"]
        # 写账规则的项照原样交复核页同一条路（连接、账套、四个字段），同一份账套同一项只记一次
        self.assertEqual(len(saves), 1)
        self.assertEqual(saves[0][1:4], ("h1", "C1", BOOK))
        self.assertEqual(json.loads(saves[0][4]), [{key: row[key] for key in ("kind", "subject", "value", "label")}
                                                   for row in rows[:2]])
        self.assertEqual([c for c in calls if c[0] in ("policy", "goods")],
                         [("policy", "h1", "skip"), ("goods", "h1", "stock", "C1", BOOK)])
        self.assertEqual([c for c in calls if c[0] == "regroup"], [("regroup", "CO1", "h1", "expense")])
        self.assertEqual([c for c in calls if c[0] in ("current_book", "retarget")],
                         [("current_book", "K2"), ("retarget", "h1", "C1", "K2")])
        self.assertEqual(out["saved"], 6)

    def test_the_stock_group_is_remembered_on_the_connection_once_per_account_set(self):
        """存货科目组（11-19 起出卡前在 LINE 问、CC 卡片也问）：按账套记在连接上（`connections.choose_stock_acc_group`，同录入页弹窗），
        同一份账套一批里只记一次；不是合格的组由它照抛。"""
        module, calls, patcher = load()
        self.addCleanup(patcher.stop)
        row = {"kind": "stock_group", "subject": "acc", "value": "2", "label": "", "remember": True}
        self.assertEqual(module.remember("CO1", {"h1": [row], "h2": [row]})["saved"], 1)
        self.assertEqual([c for c in calls if c[0] == "stock_group"], [("stock_group", "C1", BOOK, "2")])

    def test_an_unknown_kind_is_refused(self):
        module, _calls, patcher = load()
        self.addCleanup(patcher.stop)
        with self.assertRaises(Stop):
            module.remember("CO1", {"h1": [{"kind": "warehouse", "subject": "x", "value": "1", "remember": True}]})


MENU_OPTIONS = ["ซื้อเงินสด-ทั่วไป", "ซื้อโดยโอนผ่าน TMB 2-01792-3"]


MENU = {"doc_type": "HP", "menu_options": MENU_OPTIONS}  # 净化后存进推送记录回执的 meta.operator


def menu_stop(**extra):
    """CC 桌面版停在子菜单那一张：推送记录转人工（候选在那条记录存下的回执里，见 ``load(menu=…)``）。"""
    return document(last_push_status="manual", last_push_record="PR-7",
                    last_push_reason="[OPERATOR_MENU_CHOICE] HP: …", **extra)


class MenuChoice(unittest.TestCase):
    def run_document(self, doc, **kwargs):
        module, calls, patcher = load(doc, **kwargs)
        self.addCleanup(patcher.stop)
        return module.document("h1"), calls, module

    def test_a_document_stopped_at_a_submenu_reports_one_item_and_the_old_answer_lists_it(self):
        found, _calls, _m = self.run_document(menu_stop(), menu=MENU)
        menu = {item["kind"]: item for item in found["items"]}["operator_form"]
        self.assertEqual((menu["subject"], menu["value"], menu["source"]), ("HP", "", ""))
        self.assertEqual(menu["options"], [{"code": text, "name": ""} for text in MENU_OPTIONS])
        # 代录中途选那张卡片照原来的回包出下拉：ready 变成 choose，只多这一项
        self.assertEqual(found["legacy"], {"state": "choose", "target": found["target"],
                                           "needed": [{"kind": "operator_form", "subject": "HP", "label": "HP",
                                                       "options": menu["options"]}]})
        merged = card.merge([found])
        [item] = card.items_of(merged)
        self.assertEqual((item["group"], item["state"]), (card.BOOK, card.OPEN))
        expanded, errors = card.expand(merged, [{"key": item["key"], "value": MENU_OPTIONS[1]}])
        self.assertEqual((errors, expanded["h1"][0]["value"]), ([], MENU_OPTIONS[1]))

    def test_other_choices_stay_and_the_submenu_is_added(self):
        found, _calls, _m = self.run_document(menu_stop(), needed=(ITEM,), menu=MENU)
        self.assertEqual([need["kind"] for need in found["legacy"]["needed"]], ["item", "operator_form"])

    def test_an_open_submenu_drops_what_the_push_would_write(self):
        """「会怎么写」（planned）只在什么都不用定时给：别的都已定、子菜单还没定时不给；子菜单已记住时照给。"""
        planned = {"payment": "cash"}
        found, _calls, _m = self.run_document(menu_stop(), menu=MENU, planned=planned)
        self.assertNotIn("planned", found)
        found, _calls, _m = self.run_document(menu_stop(), menu=MENU, planned=planned,
                                              menu_memory={("C9", "K9", "HP"): MENU_OPTIONS[0]})
        self.assertEqual(found["planned"], planned)

    def test_a_remembered_option_still_offered_is_decided(self):
        found, _calls, _m = self.run_document(menu_stop(), menu=MENU, menu_memory={("C9", "K9", "HP"): MENU_OPTIONS[0]})
        menu = {item["kind"]: item for item in found["items"]}["operator_form"]
        self.assertEqual((menu["value"], menu["source"]), (MENU_OPTIONS[0], card.REMEMBERED))
        self.assertEqual(found["legacy"]["state"], "ready")  # 已定：重试时载荷带 form_choice，不再问
        gone, _calls, _m = self.run_document(menu_stop(), menu=MENU, menu_memory={("C9", "K9", "HP"): "ซื้อเงินเชื่อ"})
        self.assertEqual({i["kind"]: i for i in gone["items"]}["operator_form"]["value"], "")  # 记过的不在候选里：当没记

    def test_without_a_submenu_stop_nothing_is_added(self):
        cases = ((document(), MENU), (document(last_push_status="manual", last_push_record="PR-7"), None),
                 (document(last_push_status="pending", last_push_record="PR-7"), MENU),
                 (document(last_push_status="manual", last_push_record=""), MENU),
                 (document(last_push_status="manual", last_push_record="PR-7"), {"doc_type": "HP"}))
        for doc, menu in cases:
            with self.subTest(status=doc.last_push_status, menu=menu):
                found, _calls, _m = self.run_document(doc, menu=menu)
                self.assertNotIn("operator_form", {item["kind"] for item in found["items"]})

    def test_check_reports_the_item(self):
        module, _calls, patcher = load(menu_stop(), menu=MENU)
        self.addCleanup(patcher.stop)
        found = module.check("CO1", ["h1"])
        self.assertEqual([item["kind"] for item in found["documents"][0]["items"]], ["operator_form"])
        self.assertNotIn("legacy", found["documents"][0])

    def test_remember_goes_to_the_store_of_the_stopped_record_not_save_choices(self):
        module, calls, patcher = load(menu_stop(), menu=MENU)
        self.addCleanup(patcher.stop)
        row = {"kind": "operator_form", "subject": "HP", "value": MENU_OPTIONS[1], "label": "HP", "remember": True}
        out = module.remember("CO1", {"h1": [row], "h2": [row]})
        self.assertEqual([c for c in calls if c[0] == "record"],
                         [("record", "C9", "K9", "operator_form", "HP", MENU_OPTIONS[1], "HP")])  # 同一份账套只记一次
        self.assertEqual([c for c in calls if c[0] == "save"], [])
        self.assertEqual(out["saved"], 1)

    def test_without_the_stopped_record_the_answer_is_skipped(self):
        """读不到停下的那条推送记录（没停在子菜单）：这张带的子菜单答案跳过、不拒、不记（同 ERP，主会话 11-05）。"""
        module, calls, patcher = load(menu_stop(), record_book=None, menu=MENU)
        self.addCleanup(patcher.stop)
        out = module.remember("CO1", {"h1": [{"kind": "operator_form", "subject": "HP", "value": MENU_OPTIONS[0],
                                              "label": "", "remember": True}]})
        self.assertEqual(out["saved"], 0)
        self.assertEqual([c for c in calls if c[0] == "record"], [])

    def test_one_stopped_and_one_not_with_the_same_answer_are_both_sent_and_remembered_once(self):
        """一批一张停在子菜单、一张没停，旧前端把同一份答案带给每一张：经代录交单逐张记，两张都交出、只记一次。"""
        stopped = menu_stop(name="h1")
        plain = document(name="h2")
        module, calls, patcher = load(stopped, menu=MENU)
        self.addCleanup(patcher.stop)
        docs = {"h1": stopped, "h2": plain}
        sys.modules["pearnly_cowork.history.storage"].read = lambda name: docs[name]
        operator_source = load_operator(module)
        row = {"kind": "operator_form", "subject": "HP", "value": MENU_OPTIONS[1], "label": "HP", "remember": True}
        sent = []
        sys.modules["pearnly_cowork.assistant"].tools = ns(_push_one=lambda name, **k: sent.append(name) or {"status": "sent"})
        with mock.patch.object(operator_source, "_settle", lambda name, memory, write=True: None):
            out = operator_source.submit("CO1", ["h1", "h2"], {"id": "b1", "total": 2}, "PC-1", {"h1": [row], "h2": [row]})
        self.assertEqual([item["status"] for item in out], ["sent", "sent"])
        self.assertEqual(sent, ["h1", "h2"])
        self.assertEqual([c for c in calls if c[0] == "record"],
                         [("record", "C9", "K9", "operator_form", "HP", MENU_OPTIONS[1], "HP")])

    def test_an_empty_document_left_in_express_is_read_from_the_record_that_stopped(self):
        """D-19：最近一次转了人工的推送记录里带「空单」记号的才报；没停的、旧版 CC 没带记号的、没有电脑的都不报。"""
        partial = {"docnum": "RR0000045", "missing": ["total"], "empty": True}
        meta = {"operator": {"batch": "t1", "doc": "h1", "reason": "partial_saved", "partial": partial}}
        old = {"operator": {**meta["operator"], "partial": {k: v for k, v in partial.items() if k != "empty"}}}
        docs = {name: {"last_push_status": status, "last_push_record": record}
                for name, status, record in (("h1", "manual", "R1"), ("h2", "pending", "R2"), ("h3", "manual", "R3"), ("h4", "manual", "R4"))}
        rows = [ns(name="R1", response_json=json.dumps({"meta": meta}), written_by_device=None, route_device="PC-1"),
                ns(name="R3", response_json=json.dumps({"meta": old}), written_by_device="PC-1", route_device=""),
                ns(name="R4", response_json=json.dumps({"meta": meta}), written_by_device=None, route_device=None)]
        module, _calls, patcher = load(document(name="h1"), menu=MENU)
        self.addCleanup(patcher.stop)
        sys.modules["pearnly_cowork.history.storage"].read = lambda name: docs[name]
        operator_source, asked = load_operator(module), []
        with mock.patch.object(sys.modules["frappe"], "get_all", lambda doctype, **k: asked.append(k["filters"]["name"][1]) or rows, create=True):
            self.assertEqual(operator_source.left_empty("CO1", list(docs)), {"h1": {"docnum": "RR0000045", "batch": "t1", "computer": "PC-1"}})
        self.assertEqual(asked, [["R1", "R3", "R4"]])

    def test_a_document_with_broken_data_fails_alone_and_the_others_are_still_handed_in(self):
        """12-04 真机（同 ERP）：一张旧坏单在交单时算数抛错，整次开始失败、同批好单也交不出去。逐张隔离：坏的那张回滚、记错误
        日志、原因 read_failed，前后的好单照交。"""
        import decimal

        docs = {"h1": document(name="h1"), "h2": document(name="h2"), "h3": document(name="h3")}
        module, calls, patcher = load(docs["h1"], menu=MENU)
        self.addCleanup(patcher.stop)
        sys.modules["pearnly_cowork.history.storage"].read = lambda name: docs[name]
        operator_source = load_operator(module)

        def push_one(name, **kwargs):
            if name == "h2":
                decimal.Decimal("abc")
            return {"status": "sent"}

        sys.modules["pearnly_cowork.assistant"].tools = ns(_push_one=push_one)
        frappe = sys.modules["frappe"]
        logged = []
        with mock.patch.object(operator_source, "_settle", lambda name, memory, write=True: None), \
                mock.patch.object(frappe, "log_error", lambda **kw: logged.append(kw.get("title")), create=True), \
                mock.patch.object(frappe, "get_traceback", lambda *a, **k: "tb", create=True), \
                mock.patch.object(frappe, "clear_messages", lambda: None, create=True), \
                mock.patch.object(frappe.db, "rollback", lambda *a, **k: None, create=True):
            out = operator_source.submit("CO1", ["h1", "h2", "h3"], {"id": "b1", "total": 3}, "PC-1", {})
        self.assertEqual([(item["doc_id"], item["status"], item["reason"]) for item in out],
                         [("h1", "sent", ""), ("h2", "failed", "read_failed"), ("h3", "sent", "")])
        self.assertEqual(len(logged), 1)

    def test_two_documents_stopped_at_different_doc_types_each_keep_their_own(self):
        """W3 审看：一批两张分别停在 RR、HS，旧前端把同一份答案（RR、HS 两项）带给每一张：单种不是这张的跳过、不拒，两张各记一次；
        单种对上、值不在候选里照旧拒。"""
        rr = document(name="h1", last_push_status="manual", last_push_record="PR-RR")
        hs = document(name="h2", last_push_status="manual", last_push_record="PR-HS")
        module, calls, patcher = load(rr, menu=MENU)
        self.addCleanup(patcher.stop)
        docs = {"h1": rr, "h2": hs}
        sys.modules["pearnly_cowork.history.storage"].read = lambda name: docs[name]

        def record(doc_type):
            meta = {"stage": "needs_review", "operator": {"doc_type": doc_type, "menu_options": MENU_OPTIONS}}
            return {"connection": "C9", "account_key": "K9", "response_json": json.dumps({"ok": False, "meta": meta})}

        records = {"PR-RR": record("RR"), "PR-HS": record("HS")}
        db = sys.modules["frappe"].db
        db.get_value = lambda doctype, name=None, *a, **k: records.get(name) if doctype == "Cowork Push Record" else "ABC Co"
        answers = [{"kind": "operator_form", "subject": "RR", "value": MENU_OPTIONS[0], "label": "RR", "remember": True},
                   {"kind": "operator_form", "subject": "HS", "value": MENU_OPTIONS[1], "label": "HS", "remember": True}]
        out = module.remember("CO1", {"h1": answers, "h2": answers})
        self.assertEqual([c for c in calls if c[0] == "record"],
                         [("record", "C9", "K9", "operator_form", "RR", MENU_OPTIONS[0], "RR"),
                          ("record", "C9", "K9", "operator_form", "HS", MENU_OPTIONS[1], "HS")])
        self.assertEqual(out["saved"], 2)
        del calls[:]
        with self.assertRaises(Stop):  # 单种对上、值不在候选里
            module.remember("CO1", {"h1": [{**answers[0], "value": "ซื้อเงินเชื่อ"}, answers[1]]})
        self.assertEqual([c for c in calls if c[0] == "record"], [])

    def test_a_value_that_was_not_offered_is_refused_and_a_document_that_did_not_stop_skips_it(self):
        module, calls, patcher = load(menu_stop(), menu=MENU)
        self.addCleanup(patcher.stop)
        with self.assertRaises(Stop):  # 停下且单种对上、值不在候选里
            module.remember("CO1", {"h1": [{"kind": "operator_form", "subject": "HP", "value": "ซื้อเงินเชื่อ",
                                            "remember": True}]})
        self.assertEqual([c for c in calls if c[0] == "record"], [])
        module, calls, patcher = load(document(), menu=MENU)  # 没停在子菜单：跳过、不拒、不记
        self.addCleanup(patcher.stop)
        out = module.remember("CO1", {"h1": [{"kind": "operator_form", "subject": "HP", "value": MENU_OPTIONS[0],
                                              "remember": True}]})
        self.assertEqual((out["saved"], [c for c in calls if c[0] == "record"]), (0, []))


class SweepAndShared(unittest.TestCase):
    def test_sweep_records_what_to_choose_when_it_stops(self):
        source = (ROOT / "apps/pearnly_cowork/pearnly_cowork/push/automation/sweep.py").read_text(encoding="utf-8")
        body = source.split("def one(row)", 1)[1].split("\ndef ", 1)[0]
        self.assertIn('if action == rules.STOP and found.get("needed"):', body)
        self.assertIn('push_state.record_failure(row.name, "choice_needed:" + ",".join(', body)
        # 只记原因、不改档位判断：判档在前；扫描不推（用户 12-15「网页和LINE永远要人点」）
        self.assertLess(body.index("_mark(row, codes"), body.index("choice_needed"))
        self.assertNotIn("application.submit", source)
        self.assertNotIn("application.confirm", source)

    def test_hooks_declare_the_product(self):
        hooks = (ROOT / "apps/pearnly_cowork/pearnly_cowork/hooks.py").read_text(encoding="utf-8")
        self.assertIn('"allowed": "pearnly_cowork.assistant.operator_source.allowed"', hooks)
        for key in ("check", "remember", "search", "resume"):
            self.assertIn(f'"{key}": "pearnly_cowork.assistant.precheck_source.{key}"', hooks)

    def test_shared_card_carries_planned_and_passes_hint_only_to_products_that_take_it(self):
        seen = []
        documents = [{"doc_id": "h1", "items": [], "planned": dict(PLANNED)},
                     {"doc_id": "h2", "items": [dict(ACCOUNT, value="", source="", search="accounts")]}]

        def with_hint(company, ids, hint=""):
            seen.append(("with_hint", hint))
            return {"documents": documents}

        def without_hint(company, ids):
            seen.append(("without_hint",))
            return {"documents": documents}

        product = ns(allowed=lambda user, company: True, check=with_hint, remember=lambda *a: None)
        frappe = frappe_stub([])
        frappe.parse_json = json.loads
        frappe.whitelist = lambda **k: (lambda fn: fn)
        frappe.get_hooks = lambda name: {"check": "p.check", "remember": "p.remember", "allowed": "p.allowed"}
        frappe.session = ns(user="acc@firm.example")
        frappe.PermissionError = PermissionError
        frappe.throw = lambda message, exc=None: (_ for _ in ()).throw((exc or Stop)(message))
        frappe.get_attr = lambda path: getattr(product, path.split(".")[1])
        with mock.patch.dict(sys.modules, {"frappe": frappe}):
            import pearnly_core.write_precheck as package
            for name in ("products", "api"):
                sys.modules.pop(f"pearnly_core.write_precheck.{name}", None)
                package.__dict__.pop(name, None)  # 包上留着前一条测试载入的旧模块（绑着旧的 frappe 替身）
            from pearnly_core.write_precheck import api
            out = json.loads(api.tool_check({"company": "CO1", "doc_ids": ["h1", "h2"], "hint": " ค่าเครื่องเขียน "}))
            # 只有什么都不用定的单带 planned，按单号交给 CC，原样不改
            self.assertEqual(out["planned"], {"h1": PLANNED})
            self.assertEqual(seen[-1], ("with_hint", "ค่าเครื่องเขียน"))
            api.tool_check({"company": "CO1", "doc_ids": ["h1"]})
            self.assertEqual(seen[-1], ("with_hint", ""))
            # 没声明 hint 的产品（ERP）照旧两个参数，不因 CC 带了 hint 出错
            product.check = without_hint
            api.tool_check({"company": "CO1", "doc_ids": ["h1"], "hint": "stationery"})
            self.assertEqual(seen[-1], ("without_hint",))
            documents[0].pop("planned")
            self.assertNotIn("planned", json.loads(api.tool_check({"company": "CO1", "doc_ids": ["h1"]})))

    def test_shared_answer_checks_everything_before_remembering(self):
        calls = []
        documents = [{"doc_id": "h1", "items": [dict(PAYMENT, value="cash", source=card.RULE, direction="purchase")]},
                     {"doc_id": "h2", "items": [dict(ACCOUNT, value="", source="", search="accounts")]}]
        def search(company, doc_id, kind, txt, start, length):
            if doc_id == "h-other":
                raise PermissionError(doc_id)  # 产品核权限：读不到的单照抛
            return {"options": [{"code": f"A{n}", "name": ""} for n in range(start, start + length)] + [{"name": "x"}],
                    "more": True}

        product = ns(allowed=lambda user, company: company == "CO1", search=search, check=lambda company, ids: {"company_title": "ABC", "documents": documents},
                     remember=lambda company, answers: calls.append(("remember", answers)),
                     resume=lambda company, ids: calls.append(("resume", ids)) or [{"doc_id": i} for i in ids])
        frappe = frappe_stub(calls)
        frappe.parse_json = json.loads
        frappe.whitelist = lambda **k: (lambda fn: fn)
        frappe.get_hooks = lambda name: {"check": "p.check", "remember": "p.remember", "resume": "p.resume",
                                         "search": "p.search", "allowed": "p.allowed"}
        frappe.session = ns(user="acc@firm.example")
        frappe.PermissionError = PermissionError
        frappe.throw = lambda message, exc=None: (_ for _ in ()).throw((exc or Stop)(message))
        frappe.get_attr = lambda path: getattr(product, path.split(".")[1])
        frappe.local = ns()  # 不在 CC 对话里（待处理的卡片）
        with mock.patch.dict(sys.modules, {"frappe": frappe}):
            sys.modules.pop("pearnly_core.write_precheck.products", None)
            sys.modules.pop("pearnly_core.write_precheck.api", None)
            from pearnly_core.write_precheck import api
            first = api.check("CO1", json.dumps(["h1", "h2"]), mode="operator")
            self.assertTrue(first["needs_card"])
            self.assertEqual(first["mode"], "operator")
            # 11-08 生产：判定时撞上快照冲突（1020，产品锁着连接读、别的请求刚改了它）回 500。回滚、重读一次
            class Deadlock(Exception):
                pass
            frappe.QueryDeadlockError = Deadlock
            frappe.db.rollback = lambda: calls.append(("rollback",))
            real, tries = product.check, []

            def flaky(company, ids):
                tries.append(1)
                if len(tries) == 1:
                    raise Deadlock("1020")
                return real(company, ids)

            product.check = flaky
            self.assertTrue(api.check("CO1", ["h1"])["needs_card"])
            self.assertEqual((len(tries), calls[-1]), (2, ("rollback",)))
            product.check = lambda company, ids: (_ for _ in ()).throw(Deadlock("1020"))
            with self.assertRaises(Stop):
                api.check("CO1", ["h1"])  # 重来几次仍冲突：回一句请稍后重试，不是 500
            product.check = real
            calls.clear()
            # 11-08 生产：入账方式带着预选每次都出现、答了也没记住——交答案时没单独回答的这一项按预选值一起记住；别的预选项不记
            posting = {"key": "gp", "kind": "goods_posting", "state": "proposed", "value": "stock"}
            item = {"key": "it", "kind": "item", "state": "proposed", "value": "__new__"}
            shown = {"groups": [{"items": [posting, item]}]}
            self.assertEqual(api._kept_proposals(shown, [{"key": "pa", "value": "BIG C -002"}]), [{"key": "gp", "value": "stock"}])
            self.assertEqual(api._kept_proposals(shown, [{"key": "gp", "value": "service"}]), [])  # 人答了的照人答的
            with self.assertRaises(Stop):
                api.check("CO1", ["h1"], mode="later")  # 认不出的模式拒收
            with self.assertRaises(Stop):
                api.check("CO1", [])
            self.assertEqual(first["company_title"], "ABC")
            key = {item["kind"]: item["key"] for item in card.items_of(first)}
            bad = api.answer("CO1", ["h1", "h2"], [{"key": key["payment"], "value": "later"}])
            self.assertEqual(bad["errors"], [{"key": key["payment"], "code": card.ERR_NOT_OFFERED}])
            self.assertEqual(calls, [])  # 答错整批不记
            out = api.answer("CO1", ["h1", "h2"], [{"key": key["payment"], "value": "credit"}], resume=1)
            self.assertEqual([c[0] for c in calls[:3]], ["commit", "remember", "commit"])  # 调用方写过的先落库；记下后先提交，再重判
            self.assertEqual(calls[1][1], {"h1": [{"kind": "payment", "subject": PAYMENT["subject"], "value": "credit",
                                                   "label": "ร้าน A", "remember": True}]})
            self.assertEqual((out["writable"], out["held"]), (["h1"], ["h2"]))  # 未定的科目没答：那张留下
            self.assertEqual(calls[3], ("resume", ["h1"]))
            # D-184（12-28）：几个人同时答，记答案撞上死锁：整笔重来，照样记下，人看不到数据库的话
            calls.clear()
            kept, product.remember = product.remember, lambda company, answers: (calls.append(("remember", answers)),
                                                                                 [c[0] for c in calls].count("remember") == 1 and (_ for _ in ()).throw(Deadlock("1213")))
            api.answer("CO1", ["h1", "h2"], [{"key": key["payment"], "value": "credit"}])
            self.assertEqual([c[0] for c in calls[:5]], ["commit", "remember", "rollback", "remember", "commit"])
            # 重来时预选那题已被别人定下：系统替他补的预选不算他答的，他自己的答案照样记下
            shown_items, tries, kept_rows = documents[0]["items"], [], []
            posting = {"kind": "goods_posting", "subject": "posting", "value": "stock", "source": card.RULE, "state": "proposed",
                       "options": [{"code": "stock", "name": "Stock"}, {"code": "service", "name": "Service"}]}

            def beaten(company, answers):
                tries.append(1)
                if len(tries) == 1:
                    documents[0]["items"] = shown_items   # 别人选定了入账方式：这题不再上卡
                    raise Deadlock("1213")
                kept_rows.append(answers)
            documents[0]["items"] = [*shown_items, posting]
            self.assertIn("goods_posting", [item["kind"] for item in card.items_of(api.check("CO1", ["h1"]))])
            product.remember = beaten
            self.assertNotIn("errors", api.answer("CO1", ["h1", "h2"], [{"key": key["payment"], "value": "credit"}]))
            self.assertEqual([[row["kind"] for row in rows] for rows in kept_rows[0].values()], [["payment"]])
            product.remember = kept
            # LINE 出题器：产品不收的答案照旧回原话、重问（记答会提交，保存点那时早没了）
            from pearnly_core.write_precheck import line_backend
            frappe.ValidationError, frappe.clear_messages = Stop, lambda: None
            frappe.db.rollback = lambda **how: self.assertFalse(how, "the savepoint is gone once the answer is committed") or calls.append(("rollback",))
            product.remember = lambda company, answers: (_ for _ in ()).throw(Stop("Not saved: X"))
            refused = line_backend.FrappeBackend().record("CO1", ["h1", "h2"], [{"key": key["payment"], "value": "credit"}])
            self.assertEqual((refused, calls[-1]), ({"refused": "Not saved: X"}, ("rollback",)))
            product.remember = kept
            # B1（A 线 11-12）：CC 对话里 resume 只记答案、不推（推送一律走写入计划），回包告诉模型去建计划
            calls.clear()
            frappe.local = ns(pearnly_assistant={"session_id": "sesn_1"})
            out = json.loads(api.tool_answer({"company": "CO1", "doc_ids": ["h1", "h2"], "resume": True,
                                              "answers": [{"key": key["payment"], "value": "credit"}]}))
            self.assertEqual([c[0] for c in calls if c[0] in ("remember", "resume")], ["remember"])
            self.assertNotIn("results", out)
            self.assertIn("pearnly_write_plan", out["note"])
            frappe.local = ns()
            page = api.search("CO1", "h1", "accounts", "", start=20, page_length=5)
            self.assertEqual(([o["code"] for o in page["options"]], page["more"]), (["A20", "A21", "A22", "A23", "A24"], True))
            for bad in ({"search": "warehouses"}, {"page_length": 500}, {"start": "x"}, {"doc_id": ""}):
                with self.subTest(bad=bad), self.assertRaises(Stop):
                    api.search(**{"company": "CO1", "doc_id": "h1", "search": "accounts", **bad})
            with self.assertRaises(PermissionError):
                api.search("CO1", "h-other", "accounts")
            # 共用层先守一道：这家公司不能写账的，三个接口都不交给产品
            before = len(calls)
            for call in (lambda: api.check("CO2", ["h1"]), lambda: api.search("CO2", "h1", "accounts"),
                         lambda: api.answer("CO2", ["h1"], [])):
                with self.assertRaises(PermissionError):
                    call()
            self.assertEqual(len(calls), before)
            # CC 工具：同一套取数与作答（JSON 文本交回模型），权限同白名单接口
            frappe.session = ns(user="acc@firm.example")
            told = json.loads(api.tool_check({"company": "CO1", "doc_ids": ["h1", "h2"], "mode": "pending"}))
            self.assertEqual((told["mode"], told["needs_card"]), ("pending", True))
            with self.assertRaises(Stop):
                api.tool_check({"company": "CO1", "doc_ids": ["h1"], "mode": "later"})
            saved = json.loads(api.tool_answer({"company": "CO1", "doc_ids": ["h1", "h2"],
                                                "answers": [{"key": key["payment"], "value": "cash"}]}))
            self.assertEqual((saved["writable"], saved["held"]), (["h1"], ["h2"]))
            refused = json.loads(api.tool_answer({"company": "CO1", "doc_ids": ["h1"],
                                                  "answers": [{"key": key["payment"], "value": "later"}]}))
            self.assertEqual([e["code"] for e in refused["errors"]], [card.ERR_NOT_OFFERED])
            # 11-05 测试机：旧工具要模型自己拼 subject，付款项漏了就报「请检查 ERP 连接配置」。新路只认 key：subject 取自卡片，
            # 认不出的 key / 空值回写账前置判定自己的原因码，不说成连接问题
            unknown = json.loads(api.tool_answer({"company": "CO1", "doc_ids": ["h1"],
                                                  "answers": [{"key": "not-a-key", "value": "cash"},
                                                              {"key": key["payment"], "value": ""}]}))
            self.assertEqual([e["code"] for e in unknown["errors"]], [card.ERR_UNKNOWN_KEY, card.ERR_EMPTY_VALUE])
            self.assertNotIn("connection", json.dumps(unknown["errors"]))
            self.assertEqual([c for c in calls if c[0] == "remember"][-1][1]["h1"][0]["subject"], PAYMENT["subject"])  # 记下的那次：subject 来自卡片项
            for call in (lambda: api.tool_check({"company": "CO2", "doc_ids": ["h1"]}),
                         lambda: api.tool_answer({"company": "CO2", "doc_ids": ["h1"], "answers": []})):
                with self.assertRaises(PermissionError):
                    call()
            frappe.session = ns(user="Guest")
            with self.assertRaises(PermissionError):
                api.check("CO1", ["h1"])
            sys.modules.pop("pearnly_core.write_precheck.products", None)
            sys.modules.pop("pearnly_core.write_precheck.api", None)


class TakenBackMeanwhile(unittest.TestCase):
    """D-172：答题途中这张被人撤回了（票上清回「没推」）：答完不替他重推；没推过的、停在要人选的照旧推。"""

    def test_what_someone_took_back_is_not_pushed_again(self):
        # 撤回以后又推、推之前就停在要人选的（只记原因，不改状态、不建推送记录）照推；隔多久才答完都一样，不按时间分
        for status, last, pushed, why in ((None, "PR-1", False, ""), ("failed", "", True, "x"), (None, "", True, ""), ("manual", "PR-1", True, "x"),
                                          (None, "PR-1", True, "choice_needed:party")):
            doc, sent = document(), []
            module, _calls, patcher = load(doc)
            doc.last_push_status, doc.last_push_reason, doc.name = status, why, "h1"
            object.__setattr__(doc, "get", lambda key, default=None, doc=doc: getattr(doc, key, default))
            modules = {"pearnly_cowork.push.native": ns(service=ns(taken_back=lambda name: last)),
                       "pearnly_cowork.push.native.service": ns(taken_back=lambda name: last),
                       "pearnly_cowork.assistant.pending_api": ns(_reader=lambda *a: ""),
                       "pearnly_cowork.assistant.tools": ns(_push_one=lambda name, route_device="": sent.append(name) or {"status": "sent"}),
                       "pearnly_cowork.history.storage": ns(read=lambda name: doc),
                       "pearnly_cowork.push.application.service": ns(operator_owned=lambda _doc: False)}
            packages = {"pearnly_cowork.assistant": ("pending_api", "tools"), "pearnly_cowork.history": ("storage",), "pearnly_cowork.push.application": ("service",),
                        "pearnly_cowork.push": ("native",)}
            with mock.patch.dict(sys.modules, modules), contextlib.ExitStack() as stack:
                for package, names in packages.items():
                    for name in names:
                        stack.enter_context(mock.patch.object(sys.modules[package], name, modules[f"{package}.{name}"], create=True))
                frappe = sys.modules["frappe"]
                stack.enter_context(mock.patch.object(frappe, "local", ns(), create=True))
                stack.enter_context(mock.patch.object(module.scope, "require", lambda *a: None, create=True))
                module.resume("CO1", ["h1"])
            patcher.stop()
            self.assertEqual(sent, ["h1"] if pushed else [], (status, last, why))


class ConversationBook(unittest.TestCase):
    """CC 对话里判定按「目标 = 本对话账套」算（A 线 11-12，主会话三条）：票上的目标不动、不写库，原来指着同公司另一本的列进
    ``retargeted``（带名称）；别家公司的去向不改投、列在不能写（原因同写入闸）；按本对话账套算的不再问「哪份账套」。"""

    def setUp(self):
        self.aims = []

        def aim(connection, account_set_key, doc_connection="", doc_account_set="", company=None, task="", day=""):
            self.aims.append((doc_connection, doc_account_set, day))
            if doc_account_set == "OTHER":
                return {"reason": "not_this_company_book", "note": "n", "allowed_account_sets": []}
            return {"connection": "C1", "key": "T8", "label": "T.8"}

        self.scope = ns(aim=aim, key_of=lambda value: str(value or "").casefold(),
                        label_of=lambda connection, key: {"T9": "T.9"}.get(key, key),
                        # 本对话账套这一本在两条连接上各有一处
                        pinned=lambda: {"places": [("C1", "T8"), ("C2", "T8B")]},
                        is_pin=lambda pin, connection, key: (connection, str(key or "").casefold()) in {(c, k.casefold()) for c, k in pin["places"]})

    def _check(self, original, stop_book=None, unavailable="", operator=True, cloud=""):
        module, calls, patcher = load(original, stop_book=stop_book)
        self.addCleanup(patcher.stop)
        sys.modules["pearnly_cowork.assistant"].operator_source.unavailable = lambda company, user: unavailable
        module._operator_session = lambda: operator
        self.module = module
        patch = mock.patch.dict(sys.modules, {"pearnly_core.assistant.ledger": ns(operator_refusal_of=lambda session_id="", task="": cloud)})
        patch.start()
        self.addCleanup(patch.stop)
        sys.modules["pearnly_core.assistant"].ledger = sys.modules["pearnly_core.assistant.ledger"]
        sys.modules["frappe"].local = ns(pearnly_assistant={"session_id": "sesn_1"})
        sys.modules["pearnly_cowork.assistant"].write_scope = self.scope
        sys.modules["pearnly_cowork.assistant.write_scope"] = self.scope
        # 同真的存取：每次读都是库里的那一份（判定在内存里换掉的不会留下）
        sys.modules["pearnly_cowork.history"].storage.read = lambda name: Doc(**vars(original))
        return module.check("CO1", ["h1"])["documents"][0], calls

    def test_a_pos_daily_total_says_why_only_in_an_operator_conversation(self):
        """12-22 代录对照直写 G-13：代录对话里收银日汇总写不了、带原因码、不出题；直写对话照旧判。判据只在 `operator_source.limit_of`。"""
        original = document(pages=json.dumps([{"fields": {"direction": "sales"}, "_extraction_audit": {"pos": {"version": 1}}}]))
        for task, expected in (("TASK-1", True), (None, False)):
            module, _calls, patcher = load(original)
            self.addCleanup(patcher.stop)
            with mock.patch.object(module, "_operator_session", lambda task=task: bool(task)):
                found = module.check("CO1", ["h1"])["documents"][0]
            self.assertEqual((found["state"], found.get("reason")) == ("not_writable", "operator_pos_day"), expected)
        module, _calls, patcher = load(original)
        self.addCleanup(patcher.stop)
        legacy = module.operator_check("h1")  # 代录开录前预检：不管有没有对话
        self.assertEqual((legacy["state"], legacy["reason"]), ("blocked", "operator_pos_day"))

    def test_a_document_aimed_at_another_book_is_judged_on_the_conversation_book_and_listed(self):
        original = document(push_account_set="T9", invoice_date="2026-06-15")
        found, calls = self._check(original, stop_book={"account_sets": [{"key": "T8"}, {"key": "T9"}], "current": ""})
        self.assertEqual(found["retargeted"], {"from": {"connection": "C1", "account_set": "T9", "label": "T.9"},
                                               "to": {"connection": "C1", "account_set": "T8", "label": "T.8"}})
        self.assertNotIn("current_book", [item["kind"] for item in found["items"]])  # 不再问哪份
        self.assertEqual(self.aims, [("C1", "T9", "2026-06-15")])
        # 建计划不写票：库里那一份的目标没变，也没有任何记下 / 改投 / 提交
        self.assertEqual((original.push_connection, original.push_account_set), ("C1", "T9"))
        self.assertFalse([call for call in calls if call[0] in ("retarget", "save", "commit", "record")])

    def test_the_check_before_operator_entry_uses_the_conversation_book_as_entry_does(self):
        """D-201（12-28 真机）：代录开始前的预检照票上原来的去向判，卡上写了两个账套名；交单一律写进本对话账套（`tools._aim`）。"""
        for own, connection in (("T9", "C1"), ("T8B", "C2"), ("t8", "C1"), ("", "C1")):
            original = document(push_account_set=own, push_connection=connection)
            self._check(original)
            seen, module = [], self.module
            service = sys.modules["pearnly_cowork.push.application"].service
            real = service._operator_target
            with mock.patch.object(service, "_operator_target", lambda doc, loaded, found: seen.append((doc.push_connection, doc.push_account_set)) or real(doc, loaded, found)):
                legacy = module.operator_check("h1")
            self.assertEqual(seen, [("C1", "T8")], own)
            self.assertNotIn(legacy.get("reason"), ("not_this_company_book",))
            self.assertEqual((original.push_connection, original.push_account_set), (connection, own))
        self._check(document(push_account_set="OTHER"))
        legacy = self.module.operator_check("h1")
        self.assertEqual((legacy["state"], legacy["reason"]), ("blocked", "not_this_company_book"))

    def test_answers_in_a_conversation_are_kept_for_the_conversation_book_and_search_lists_it(self):
        """独立审查 12-28：题按本对话账套出，答案却记到票上原来那本名下——这本下次照样问，编码碰巧都有时还把答案写进那本。"""
        original = document(push_account_set="T9")
        _found, calls = self._check(original)
        rows = [{"kind": "account", "subject": "purchase|1", "value": "5100", "label": ""}, {"kind": "goods_posting", "subject": "CO1", "value": "stock"}]
        del calls[:]
        self.module.remember("CO1", {"h1": rows})
        kept = [call for call in calls if call[0] in ("save", "goods")]
        self.assertTrue(kept)
        for call in kept:
            self.assertIn("T8", call, call)
            self.assertNotIn("T9", call, call)
        self.assertEqual(original.push_account_set, "T9")
        # D-210：部门写在票上，连同是按哪本选的（本对话账套在几条连接上的几处）；票的去向仍不改
        departments = []
        storage = sys.modules["pearnly_cowork.history.storage"]
        with mock.patch.object(storage, "set_push_department", lambda names, value, places=(): departments.append((names, value, [tuple(place) for place in places])) or 1, create=True):
            self.module.remember("CO1", {"h1": [{"kind": "department", "subject": "purchase", "value": "SUTI"}]})
        [(names, value, places)] = departments
        self.assertEqual((names, value), (["h1"], "SUTI"))
        self.assertIn(("C1", "T8"), places)
        self.assertNotIn("T9", {key for _connection, key in places})
        self.assertEqual(original.push_account_set, "T9")
        seen = []
        service = sys.modules["pearnly_cowork.push.application"].service
        real = service._express_context
        with mock.patch.object(service, "_express_context", lambda doc, loaded, key: seen.append(key) or real(doc, loaded, key)):
            self.module.search("CO1", "h1", "accounts", "", 0, 20)
        self.assertEqual(seen, ["T8"])
        _found, calls = self._check(document(push_account_set="OTHER"))  # 别家公司的票：不记
        del calls[:]
        self.assertEqual((self.module.remember("CO1", {"h1": rows}), calls), ({"saved": 0}, []))
        # 写在票上的照记：只管这一张的付款、方向
        self.module.remember("CO1", {"h1": [*rows, {"kind": "payment", "subject": "document:h1", "value": "cash", "document": True},
                                            {"kind": "direction", "subject": "party|1|0", "value": "expense"}]})
        self.assertEqual([call[0] for call in calls if call[0] != "commit"], ["doc_payment", "regroup"])

    def test_a_document_already_on_the_conversation_book_or_without_one_is_not_listed(self):
        for book in ("t8", ""):
            found, _calls = self._check(document(push_account_set=book))
            self.assertNotIn("retargeted", found)
        # 12-23：票原来指着同一本账在同事那条连接上的那处，写到本人这处不算改投（名称一样，说了像换了一本）
        found, _calls = self._check(document(push_connection="C2", push_account_set="T8B"))
        self.assertNotIn("retargeted", found)

    def test_an_operator_conversation_on_a_ledger_no_computer_can_enter_says_so_and_asks_nothing(self):
        # 12-22：账本是 MR.ERP、没有电脑会代录：同 ERP 一句原因，要人选的项不问；直写对话照常判
        found, _calls = self._check(document(push_account_set="T8"), unavailable="operator_mrerp")
        self.assertEqual((found["state"], found["reason"]), (card.NOT_WRITABLE, "operator_mrerp"))
        self.assertFalse(found.get("items"))
        found, _calls = self._check(document(push_account_set="T8"), unavailable="operator_mrerp", operator=False)
        self.assertNotEqual(found.get("reason"), "operator_mrerp")
        found, _calls = self._check(document(push_account_set="T8"), cloud="operator_cloud")  # 早先选着云端账套的
        self.assertEqual((found["state"], found["reason"]), (card.NOT_WRITABLE, "operator_cloud"))

    def test_another_companys_book_is_not_retargeted(self):
        found, _calls = self._check(document(push_account_set="OTHER"))
        self.assertEqual((found["state"], found["reason"]), (card.NOT_WRITABLE, "not_this_company_book"))
        self.assertNotIn("retargeted", found)

    def test_outside_a_conversation_the_document_keeps_its_own_target(self):
        module, _calls, patcher = load(document(push_account_set="T9"))
        self.addCleanup(patcher.stop)
        sys.modules["frappe"].local = ns(pearnly_assistant=None)
        found = module.check("CO1", ["h1"])["documents"][0]
        self.assertNotIn("retargeted", found)
        self.assertEqual(self.aims, [])


DIGEST = "0123456789abcdef"
BOX = {"batch": "b1", "doc": "h1", "dialog": {"digest": DIGEST, "title": "ExpressI", "text": "เลือกวิธีบันทึกรายการนี้",
                                              "buttons": ["แบบ ก", "แบบ ข"], "doc_type": "RR", "stage": "saving"}}


class DialogChoice(unittest.TestCase):
    """代录停在 Express 中途配方外的业务选择框（CC 桌面版 1.12.23）：同子菜单一套——判定报一项 ``operator_dialog``（问框的原文、
    选项是框上的按钮），这份账套答过的已定；记住按这份账套 + 指纹，值须是框上的按钮，批里别的单的答案跳过不拒。"""

    def stopped(self, **kwargs):
        module, calls, patcher = load(menu_stop(), menu=BOX, **kwargs)
        self.addCleanup(patcher.stop)
        return module, calls

    def test_the_box_is_one_item_and_the_old_answer_lists_it(self):
        module, _calls = self.stopped()
        found = module.document("h1")
        box = {item["kind"]: item for item in found["items"]}["operator_dialog"]
        self.assertEqual((box["subject"], box["value"]), (DIGEST, ""))
        self.assertIn("เลือกวิธีบันทึกรายการนี้", box["label"])
        self.assertEqual(box["options"], [{"code": "แบบ ก", "name": "แบบ ก"}, {"code": "แบบ ข", "name": "แบบ ข"}])
        self.assertEqual(found["legacy"]["state"], "choose")
        self.assertEqual([need["kind"] for need in found["legacy"]["needed"]], ["operator_dialog"])
        module, _calls = self.stopped(menu_memory={("C9", "K9", DIGEST): "แบบ ข"})
        box = {item["kind"]: item for item in module.document("h1")["items"]}["operator_dialog"]
        self.assertEqual((box["value"], box["source"]), ("แบบ ข", card.REMEMBERED))

    def test_remember_keeps_the_button_for_the_book_and_skips_other_boxes(self):
        module, calls = self.stopped()
        from pearnly_core.cc_desktop import operator_controls  # 在替身装好之后导入（它导入 frappe）

        sent = []
        row = {"kind": "operator_dialog", "subject": DIGEST, "value": "แบบ ข", "label": "x", "remember": True}
        with mock.patch.object(operator_controls, "send", lambda *a: sent.append(a) or True):
            out = module.remember("CO1", {"h1": [row, {**row, "subject": "f" * 16}]})
        self.assertEqual([c for c in calls if c[0] == "record"], [("record", "C9", "K9", "operator_dialog", DIGEST, "แบบ ข", "x")])
        self.assertEqual(out["saved"], 1)
        self.assertEqual(sent, [])  # 测试替身的推送记录没有执行电脑：不发指令
        module, calls = self.stopped()
        with self.assertRaises(Exception):
            module.remember("CO1", {"h1": [{**row, "value": "แบบ ค"}]})


class LineAccountKeys(unittest.TestCase):
    """按行定下的费用科目在卡上的键（12-20 真机 Cowork 代录 DP-6912-2001：一行新费用品名，科目题「其他」搜出 53-01-01-00 选了，提交时
    这家的 Express 历史刚读到、按行那一题被历史定成 53-05-02-00，「已定」里只列一项按对方的科目、键不同，答案对不上卡整卡被丢，
    写进去的是历史值）。走真判定 `push.express.decide.decide` 与卡片合并 `write_precheck.contracts`：

    - 按行那一题被历史 / 记过的 / Express 同名非库存品定下：「已定」逐行列、键同按行问的那一题，人答的照记在这一行、写进去的就是它；
    - 每一行都按行定了：不再列按对方的整单科目（改它写不进任何一行）；没有明细的票照旧是按对方的那一项、键与题相同。"""

    LINE = "ค่าล้างแอร์"
    ACCOUNTS = [{"code": "53-01-01-00", "name": "ค่าซ่อมแซม"}, {"code": "53-05-02-00", "name": "ค่าบริการ"}]

    def setUp(self):
        self.module, _calls, patcher = load()
        self.addCleanup(patcher.stop)
        self.decide = sys.modules["pearnly_cowork.push.express.decide"]
        from pearnly_core.express_rules.push import choices as rules
        self.rules = rules

    def fields(self, lines=True):
        # 可抵进项的服务票（费用车道是一行通用明细、不按行定科目，同 tests/test_express_rules_line_account.py）
        return {"direction": "purchase", "seller_name": "บุญถาวรเซรามิค", "seller_tax": "0105555000011", "seller_branch": "00000",
                "subtotal": "260.00", "vat": "18.20", "invoice_number": "DP-6912-2001", "posting_item_type_manual": "goods",
                **({"items": [{"name": self.LINE, "qty": "1", "subtotal": "260"}]} if lines else {})}

    def judge(self, remembered, history="", lines=True, catalog=None):
        config = {"reported_accounts": self.ACCOUNTS, **({"reported_products": catalog} if catalog else {})}
        # 同 `service._settled_account`：还有要人选的进项费用科目才看历史
        settle = (lambda needed: {"code": history, "docs": 4} if any(item["kind"] == "account" for item in needed) else None
                  ) if history else None
        return self.decide.decide(self.fields(lines), direction="purchase", posting_kind="service", config=config,
                                  remembered=remembered, settle=settle, guided=True)[0]

    def accounts(self, decision, lines=True):
        """这张票卡上的科目项（要选的 + 已定的），合并后 {键: (状态, 值, 来源)}。"""
        fields = self.fields(lines)
        items = [*self.module.choice_items({"needed": decision["needed"], "options": {"accounts": self.ACCOUNTS}},
                                           fields, "purchase"),
                 *self.module.decided_items(decision, fields, "purchase")]
        merged = card.merge([{"doc_id": "h1", "direction": "purchase", "items": items}])
        return {item["key"]: (item["state"], item["value"], item["source"]) for item in card.items_of(merged)
                if item["kind"] == "account"}

    def line_key(self, lines=True):
        fields = self.fields(lines)
        subject = (self.rules.item_subject("purchase", fields["seller_tax"], fields["seller_name"], self.LINE) if lines
                   else self.rules.supplier_subject("purchase", fields["seller_tax"], fields["seller_name"]))
        return card.item_key("account", subject), subject

    def test_a_line_question_settled_by_history_before_submitting_keeps_its_key_and_the_answer_is_written(self):
        key, subject = self.line_key()
        self.assertEqual(self.accounts(self.judge({})), {key: (card.OPEN, "", "")})  # 出题时历史还没读到：按行问
        after = self.judge({}, history="53-05-02-00")  # 提交时历史读到了
        self.assertEqual(self.accounts(after), {key: (card.DECIDED, "53-05-02-00", card.EXPRESS_HISTORY)})
        merged = card.merge([{"doc_id": "h1", "direction": "purchase",
                              "items": self.module.decided_items(after, self.fields(), "purchase")}])
        expanded, errors = card.expand(merged, [{"key": key, "value": "53-01-01-00"}])
        self.assertEqual(errors, [])
        self.assertEqual([(row["kind"], row["subject"], row["value"]) for row in expanded["h1"]],
                         [("account", subject, "53-01-01-00")])
        # 记下之后（按行记）：历史照旧一贯，写的是人选的
        written = self.judge({"account": {subject: "53-01-01-00"}}, history="53-05-02-00")
        self.assertEqual(written["applied"]["line_accounts"], {self.rules.item_norm(self.LINE): "53-01-01-00"})
        self.assertNotIn("history", written)
        self.assertEqual(self.accounts(written), {key: (card.DECIDED, "53-01-01-00", card.REMEMBERED)})

    def test_every_line_settled_does_not_list_the_party_account_that_writes_no_line(self):
        key, subject = self.line_key()
        party = self.rules.supplier_subject("purchase", "0105555000011", "บุญถาวรเซรามิค")
        decision = self.judge({"account": {subject: "53-01-01-00", party: "53-05-02-00"}})
        self.assertEqual(self.accounts(decision), {key: (card.DECIDED, "53-01-01-00", card.REMEMBERED)})

    def test_a_line_settled_by_a_same_name_express_item_is_listed_as_the_account_set_setting(self):
        key, _subject = self.line_key()
        catalog = [{"code": "SV-01", "name": self.LINE, "kind": "non_stock", "account": "53-05-02-00"}]
        decision = self.judge({}, catalog=catalog)
        self.assertEqual(decision["applied"]["line_accounts"], {self.rules.item_norm(self.LINE): "53-05-02-00"})
        self.assertEqual(self.accounts(decision), {key: (card.DECIDED, "53-05-02-00", card.BOOK_SETTING)})

    def test_a_remembered_sales_income_account_is_listed_under_the_key_of_its_question(self):
        # 销项收入科目按账套记一个（``REVENUE_SUBJECT``）：「已定」的键同引导模式问的那一题，改了记在同一处、写的就是改的
        fields = {"direction": "sales", "buyer_name": "ลูกค้า A", "buyer_tax": "0105555000022", "buyer_branch": "00000",
                  "subtotal": "100.00", "vat": "7.00", "invoice_number": "IV-1"}
        decision = self.decide.decide(fields, direction="sales", posting_kind="service",
                                      config={"reported_accounts": [{"code": "41-01"}, {"code": "41-02"}]},
                                      remembered={"account": {self.rules.REVENUE_SUBJECT: "41-02"}}, guided=True)[0]
        shown = [item for item in self.module.decided_items(decision, fields, "sales") if item["kind"] == "account"]
        self.assertEqual([(card.item_key(item["kind"], item["subject"]), item["value"], item["source"]) for item in shown],
                         [(card.item_key("account", self.rules.REVENUE_SUBJECT), "41-02", card.REMEMBERED)])

    def test_a_ticket_without_lines_keeps_the_party_question_key_when_history_settles_it(self):
        key, _subject = self.line_key(lines=False)
        self.assertEqual(self.accounts(self.judge({}, lines=False), lines=False), {key: (card.OPEN, "", "")})
        after = self.judge({}, history="53-05-02-00", lines=False)
        self.assertEqual(self.accounts(after, lines=False), {key: (card.DECIDED, "53-05-02-00", card.EXPRESS_HISTORY)})


class PartyPerDocument(unittest.TestCase):
    """同税号几个对方档（12-14 每批必选、不记忆）：CC 卡片上一题的答案（并题键 ``|grp:``）逐张落在每张票自己的键（``|doc:``）上，
    不进账套记忆；批里不属于这一题的票（别的分店 / 别的对方）跳过。两个方向（客户 / 供应商）同一套。"""
    TAX = "0105555000011"

    def _docs(self, direction):
        side = "buyer" if direction == "sales" else "seller"
        def one(name, number, branch_text, tax=self.TAX):
            fields = {"direction": direction, f"{side}_name": "ร้าน A", f"{side}_tax": tax, f"{side}_branch": "",
                      f"{side}_branch_text": branch_text, "invoice_number": number, "document_type": "tax_invoice"}
            return document(name=name, invoice_no=number, pages=json.dumps([{"fields": fields}]))
        return {"h1": one("h1", "INV-1", "สาขา บางนา"), "h2": one("h2", "INV-2", "สาขา บางนา"),
                "h3": one("h3", "INV-3", "สาขา รังสิต"), "h4": one("h4", "INV-4", "สาขา บางนา", tax="0105555000099")}

    def _run(self, direction, rows_for):
        from pearnly_core.express_rules.push import choices as choice_rules

        module, calls, patcher = load(direction=direction)
        self.addCleanup(patcher.stop)
        docs = self._docs(direction)
        storage = sys.modules["pearnly_cowork.history.storage"]
        storage.read = lambda name: docs[name]
        # 每张票自己的键认这张单的记录名，不认票面号（12-22 同税号按单记）
        fields = {name: choice_rules.ticket_fields(json.loads(doc.pages)[0]["fields"], name) for name, doc in docs.items()}
        group = choice_rules.party_group_subject(fields["h1"], direction)
        own = {name: choice_rules.party_document_subject(fields[name], direction) for name in docs}
        out = module.remember("CO1", rows_for(group, own))
        saves = {c[1]: json.loads(c[4]) for c in calls if c[0] == "save"}
        return out, saves, own

    def _group_answer_lands_on_each_document(self, direction):
        row = lambda group: {"kind": "party", "subject": group, "value": "C-002", "label": "ร้าน A สาขา บางนา",
                             "remember": True}
        out, saves, own = self._run(direction, lambda group, own: {name: [row(group)] for name in ("h1", "h2", "h3", "h4")})
        # h1、h2 同一题：各记一条、键是自己的；h3（别的分店那一题）、h4（别的税号）不属于这一题，不记
        self.assertEqual(sorted(saves), ["h1", "h2"])
        for name in ("h1", "h2"):
            self.assertEqual(saves[name], [{"kind": "party", "subject": own[name], "value": "C-002",
                                            "label": "ร้าน A สาขา บางนา"}])
        self.assertNotEqual(own["h1"], own["h2"])  # 逐张、不并成一条账套记忆
        self.assertTrue(own["h1"].startswith(direction + "|"))
        self.assertEqual(out["saved"], 2)

    def test_sales_group_answer_lands_on_each_customer_ticket(self):
        self._group_answer_lands_on_each_document("sales")

    def test_purchase_group_answer_lands_on_each_supplier_ticket(self):
        self._group_answer_lands_on_each_document("purchase")

    def _own_key_answer_lands_on_that_document_only(self, direction):
        out, saves, own = self._run(direction, lambda group, own: {
            "h1": [{"kind": "party", "subject": own["h1"], "value": "C-001", "label": "", "remember": True}],
            # 别的票的键带到 h2 上（旧前端把一张的答案带给批里每一张）：不是 h2 的，跳过
            "h2": [{"kind": "party", "subject": own["h1"], "value": "C-001", "label": "", "remember": True}]})
        self.assertEqual(saves, {"h1": [{"kind": "party", "subject": own["h1"], "value": "C-001", "label": ""}]})
        self.assertEqual(out["saved"], 1)

    def test_sales_own_key_answer_lands_on_that_ticket_only(self):
        self._own_key_answer_lands_on_that_document_only("sales")

    def test_purchase_own_key_answer_lands_on_that_ticket_only(self):
        self._own_key_answer_lands_on_that_document_only("purchase")


if __name__ == "__main__":
    unittest.main()
