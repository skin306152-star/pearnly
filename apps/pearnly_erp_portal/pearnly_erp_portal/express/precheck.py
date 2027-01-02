"""ERP 这一侧的写账前置判定（开始前确认卡片，共用层 `pearnly_core.write_precheck`，`hooks.pearnly_write_precheck` 声明；评估
`docs/work/2026-11-04-precheck-card.md` 7.2 的 W3）。

一张单写进 Express 前要人定的项，一次收齐：账套（同期几份）、写账规则的选择项（对方档、存货、费用科目、小票税额、服务品口径、
收银的收款 / 退货科目）、存货科目组、收银的增值税登记户与免税商品写法、库存单科目。

- **收齐的做法**（:func:`collect`）：照写入同一条准备（`push._prepare_body`）判一遍；停在要人选的项上时，把这些项的预选值（或人刚答
  的值；都没有的临时按一个可选值试，`_probe`）当作选过（`choices.assuming`，只在这次判定里、不写库），再判一遍，直到准备走完或不再
  多出新项。真正写入（`push.send`）不经这里，顺序、判据、载荷都不变。
- **只问缺了就没法正确写入的**：已经按公司记住的不出题（写账准备本来就照记住的写），Express 与 MR.ERP 都不拦的不收（用户 11-04）。
- **每项**：小列表（≤ :data:`SMALL` 条，同共用层 ``contracts.SMALL_LIST``）直接给选项，预选的选项排第一、带一句依据 ``note``（「推荐」
  由共用层按预选值标）；科目表、存货、整张对方表不给选项，只给预选值、``value_label`` 与搜索类型（:func:`search` 服务端分页）。
  预选只是预选：要人在卡片上答了才记住（主会话 11-04 Q2）。
- **单号**：``P:`` 采购、``S:`` 销售（同代录）、``D:`` 收银日汇总 / 退货单、``T:`` 出入库单、``C:`` 盘点。
- **权限**：这家公司在本人可见公司里、有这类单据的开单权（同单据页「选一次」`api.answer`），岗位勾了只看自己的才只看本人录入的；看不到的单不回、
  不报存在与否。记下的值按单据页同一套核对（只认这一项能选的值）。
- **代录停在定制菜单的子菜单**（原因 menu_choice；这张单当前那件代录写账件转了人工，回执 ``meta.operator`` 带单种与候选，评估
  2026-11-05 修法 D）：判定里多一项 ``operator_form``（归类键 = 单据种类，选项 = 候选菜单文字，:func:`menu_item`），代录预检原来的
  回包也列进 ``needed``；记住（:func:`save_answers`）单开一支：值须是候选之一，记进这家公司的选择（对象 = 那件写账件的账套 | 单种），
  再交代录时载荷带 ``operator.form_choice``（`push.send`）。写账准备与写入路径不经这一项。
"""
import copy
import json
from contextlib import contextmanager
from datetime import timedelta

import frappe
from frappe import _

from pearnly_core import site_time
from pearnly_core.cc_desktop import jobs
from pearnly_core.cc_desktop.wire import unknown_rules
from pearnly_core.desk import equal_rows, text_search
from pearnly_core.express_operator import contracts as operator_contracts, menu_choice
from pearnly_core.express_rules.contracts import codes as code_rules
from pearnly_core.express_rules.contracts import pos as pos_contract
from pearnly_core.express_rules.push import common as receipt_rules
from pearnly_core.express_rules.push import choices as choice_rules
from pearnly_core.express_rules.push import book_questions, new_item_negallow, service_vat as service_vat_rules
from pearnly_core.mrerp import item_units
from pearnly_core.express_rules.targets import account_match
from pearnly_core.transaction import conflicts
from pearnly_core.write_precheck import account_suggest
from pearnly_core.write_precheck import contracts as card
from pearnly_core.write_precheck import preselect

from pearnly_erp_portal.access import guard
from pearnly_erp_portal.express import choices, contracts, conversation, facts, item_codes, pending, pos_day, printed, push, stock_entry, target, walk_in
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.mrerp import choices as mrerp_choices, contracts as mrerp_contracts, items as mrerp_items, push as mrerp_push

PREFIXES = pending.PRECHECK_PREFIXES  # 单号前缀（待处理也按它给要人选的行带单号）
WRITE = {push.PURCHASE: "purchase.write", push.SALES: "sales.write", push.POS_DAY: "cashier.write",
         push.STOCK: "stock.write", push.COUNT: "count.write"}  # 同 `api.CAPABILITIES` 的开单权
ROUNDS = 6        # 收齐最多判几遍：账套 → 收银登记户 → 免税写法 → 选择项 → 存货科目组，留余量
SMALL = 20        # 选项不多于这么多条直接给，多了走搜索（AGENTS「列表、选择与搜索」）
SEARCH_MAX = 50   # 搜索一页最多几条
ITEM_SEARCHES = (choice_rules.ITEMS_STOCK, choice_rules.ITEMS_ALL, choice_rules.ITEMS_SERVICE)  # 存货题的搜索类型 = 能选的范围
CUSTOMERS_ONLY = "customers_only"  # 没读到客户的销售单选客户：没有「新建」、带现金客户（12-23）
SEARCH = {"item": "products", "account": "accounts", "receipt": "accounts", pos_contract.REFUND_KIND: "accounts",
          "party": "parties"}
NOT_PERMITTED = "not_permitted"
ALREADY_QUEUED = "already_queued"
WRITTEN = "already_written"
NO_ACCOUNT_SET = "no_account_set"  # 这家没有能写这张单的账套（`contracts.NO_BOOK`）：如实报，不归「等电脑」（A 线 11-12 A9）
# 单据日期不在本对话账套的会计期间里（`contracts.PERIOD_OUTSIDE`，Express 会拒）：如实报，码同 Cowork 推送
PERIOD_MISMATCH = account_match.PERIOD_MISMATCH

# 依据词条在共用层（`write_precheck.preselect`，两产品同一份；这里留名字给本产品的调用方与测试）
NOTE_SAME_BRANCH, NOTE_ONLY_RECORD, NOTE_NOT_IN_BOOK = (preselect.NOTE_SAME_BRANCH, preselect.NOTE_ONLY_RECORD,
                                                        preselect.NOTE_NOT_IN_BOOK)
NOTE_VAT_EXPENSE, NOTE_VAT_HISTORY, NOTE_WRITABLE = preselect.NOTE_VAT_EXPENSE, preselect.NOTE_VAT_HISTORY, preselect.NOTE_WRITABLE
NOTE_ACCOUNT_NAME, NOTE_MOST_USED, NOTE_BOOK_BASIS = (preselect.NOTE_ACCOUNT_NAME, preselect.NOTE_MOST_USED,
                                                      preselect.NOTE_BOOK_BASIS)
NOTE_VAT_SALES, NOTE_SPLIT = preselect.NOTE_VAT_SALES, preselect.NOTE_SPLIT
HISTORY_DAYS = 365   # 进项费用科目建议的历史：这家供应商近 12 个月写进 Express 的单（同 Cowork `readback.history`）
HISTORY_ROWS = 20    # 最多取这么多个科目（按次数，有界）


# ---------------- 单号与权限 ----------------


doc_id_of = pending.precheck_id


def _company_ok(company, user=None) -> bool:
    return bool(company) and any((row.get("name") if isinstance(row, dict) else row) == company
                                 for row in companies.allowed_companies(user or frappe.session.user))


def allowed(user, company) -> bool:
    """共用层三个接口（check / answer / search）先过的守卫：这家公司在本人可见公司里，且有任一类写账本单据的开单权（采购、销售、
    收银、出入库、盘点）。每张单另在 :func:`resolve_target` 按这类单据核。"""
    if _collection().allowed(user, company):
        return True  # 收款员在 CC 里录的收款也进写入计划（`collection.plan`，收款第 4 步）
    return bool(user) and user not in ("Guest",) and _company_ok(company, user) \
        and any(guard.has(capability, user) for capability in WRITE.values())


def _collection():
    """收款的判定（``R:`` 单号，`collection.plan`）。用到时才导入：收款域依赖本包，反过来不在导入时依赖。"""
    from pearnly_erp_portal.collection import plan

    return plan


# 写账判定里本产品认的编号种类（:func:`target_of`）：单据（采购 ``P:`` / 销售 ``S:`` / 收银日汇总 ``D:`` / 出入库 ``T:`` / 盘点 ``C:``）、
# 还没提交的收单记录（``I:``：CC 代录放进来的与 LINE 收单出卡前提问的，`operator.judged_intake`）、收款（``R:``，`collection.plan`）。新加一种在这里登记，
# check / remember / search / resume 都经 :func:`target_of`，不在各函数里各判一次（11-16 H3：``I:`` 只接进了代录钩子）。
INTAKE_PREFIX = "I"
DOCUMENT, INTAKE, COLLECTION, MISSING, UNKNOWN = "document", "intake", "collection", "missing", "unknown"
# 编号种类本产品不认（契约缺口）：写账判定回这个原因（给模型、写入计划的跳过原因）并记错误日志，与「不是本人的单」（不回、不报存在与否）分开
UNKNOWN_DOCUMENT, UNKNOWN_LOG = contracts.UNKNOWN_DOCUMENT, contracts.UNKNOWN_DOCUMENT_LOG


def target_of(company, doc_id) -> tuple:
    """一张单的编号 → ``(种类, 值)``：``(DOCUMENT, (doctype, 名))``、``(INTAKE, 收单记录行)``、``(COLLECTION, 编号)``；本人不能写的、
    找不到的 ``(MISSING, None)``；编号种类本产品不认 ``(UNKNOWN, None)``。"""
    text = str(doc_id or "")
    prefix, _sep, name = text.partition(":")
    if _collection().mine(text):
        return COLLECTION, text
    if prefix == INTAKE_PREFIX and name:
        from pearnly_erp_portal.express import operator

        row = operator.judged_intake(company, text)  # CC 对话放进来的，与 LINE 收单出卡前提问的（11-19）
        return (INTAKE, row) if row else (MISSING, None)
    if prefix in PREFIXES and name:
        found = resolve_target(company, text)
        return (DOCUMENT, found) if found else (MISSING, None)
    return UNKNOWN, None


def _unknown(company, doc_id) -> None:
    from pearnly_erp_portal.express import operator

    operator.log_unknown(company, doc_id)


def resolve_target(company, doc_id):
    """``P:<名>`` 等 → ``(doctype, 名)``；不是这家公司的、本人没有这类单据开单权的、岗位只看自己的而不是本人录入的回 None。"""
    prefix, _sep, name = str(doc_id or "").partition(":")
    doctype = PREFIXES.get(prefix)
    if not doctype or not name or not guard.has(WRITE[doctype]) or push.company_of(doctype, name) != company:
        return None
    (field, person), = guard.scope_filters(doctype).items() or ((None, None),)
    if field and frappe.db.get_value(doctype, name, field) != person:
        return None
    return doctype, name


# ---------------- 收齐 ----------------


def collect(doctype, company, make_body, given=None, name="") -> dict:
    """照写入同一条准备判这张单，要人定的项一次收齐。``make_body()`` 每遍出一份新的单据内容（收银日汇总的内容随登记户、免税写法
    变，要在临时选过的范围里重出）；``given``：``{kind: {subject: value}}``，人刚答的值（优先于预选）；``name``：已存的单的单据名
    （收银日汇总按它看卖过的商品）。

    回 ``{"result", "items", "data"}``：``result`` 是最后一遍准备的结论（同 `push.prepare_only`：``payload`` / ``hold`` /
    ``failed``）；``items`` 是收齐的项（卡片项的形状，带 ``value`` / ``source`` / 选项或搜索类型）；``data`` 是账套资料。"""
    company_row = push._company(company)
    given = {kind: dict(values) for kind, values in (given or {}).items() if isinstance(values, dict)}
    ticks = given.get(new_item_negallow.KIND)
    # 「允许负库存」勾选不单独成题，先放进去：新物料要不要问出库成本看它（12-22）
    assumed = {new_item_negallow.KIND: ticks} if ticks else {}  # 只在一项冒出来时才按人答的 / 预选 / 试探的值往下算：先放进去的值会让这一项不再被问，也就核不了
    items, data, result = {}, None, {}
    probed = set()  # 只为往下看临时试了一个值的题：依赖那个值的题不出（人还没选是哪一件物料，12-22）
    for _round in range(ROUNDS):
        with choices.assuming(company, assumed):
            body = make_body()
            if doctype == push.POS_DAY and not body.get("hold") and (body.get("net_negative") or body.get("empty")):
                # 同 `push.send`：冲减后为负数停下交人；一天全退（全部为 0）Express 里什么都不用写
                stop = {"hold": pos_day.NET_NEGATIVE} if body.get("net_negative") else {}
                return {"result": stop, "items": list(items.values()), "data": data}
            result, _vat_fields, unmapped = push._prepare_body(doctype, company, copy.deepcopy(body))
        hold = str(result.get("hold") or "")
        if hold == contracts.BOOK_AWAY and not name:
            break  # 选过的那本账套暂时不在（D-213）：还没存的不拦着问，先存下等它回来自动写；存好以后单据上、待处理里照样能改选
        if not hold.startswith(contracts.CHOICE):
            if unmapped and "failed" not in result and "hold" not in result:
                result = {"hold": contracts.WAREHOUSE_UNMAPPED, "book": result.get("book") or {}}
            break
        book = result.get("book") or {}
        data = facts.load(book["key"]) if book.get("key") else data
        progressed = False
        for raw in result.get("needed") or []:
            key = (raw.get("kind"), raw.get("subject"))
            if not key[0] or not key[1] or key in items:
                continue
            when = raw.get("when") or {}
            if (when.get("kind"), when.get("subject")) in probed and when.get("value") != choice_rules.NEW:
                continue
            item = _item(raw, data, company_row, body, doctype, name)
            items[key] = item
            value = str((given.get(key[0]) or {}).get(key[1]) or item["value"])
            if not value:
                value = _probe(item, raw, data)
                probed.add(key)
            if value:
                assumed.setdefault(key[0], {})[key[1]] = value
                progressed = True
        if not progressed or hold == contracts.BOOK_AWAY and not (given.get(choices.ACCOUNT_SET) or {}):
            break  # 后者：写哪本还没定，不照剩下那本的资料往下问
    return {"result": result, "items": list(items.values()), "data": data}


def collect_document(doctype, name, given=None) -> dict:
    """一张已存的单（同 `push.prepare_only` 的准备）。票面合计对不上之类停在单据本身的，不往下判。"""
    stop = printed.hold(doctype, name)
    if stop:
        return {"result": {"hold": stop}, "items": [], "data": None}
    company = push.company_of(doctype, name)
    found = collect(doctype, company, lambda: push.document(doctype, name), given, name)
    if found["items"]:
        return found
    return _with_blocked(doctype, name, company, found)


def _with_blocked(doctype, name, company, found) -> dict:
    """写账规则这遍判不出要选的、但上次电脑写的时候以「要人选一次」拦下了（对方档疑似重复 / 分店认不准、存货科目组、服务品进项
    口径，`api.blocked_needed`）：把那一项照单据页同一份选项列进卡片，选了记住、再交（11-16 真机 H5：代录对话里只剩「重试」）。"""
    from pearnly_erp_portal.express import api

    blocked = api.blocked_needed(doctype, name)
    if not blocked:
        return found
    book = (found.get("result") or {}).get("book") or {}
    data = found.get("data") or (facts.load(book["key"]) if book.get("key") else None)
    body = push.document(doctype, name)
    company_row = push._company(company)
    items = [_unset(_item(raw, data, company_row, body, doctype, name))  # loop-query: 电脑拦下的只有一项（对方档 / 存货组 / 服务口径），有界
             for raw in blocked]
    return {**found, "data": data, "items": items}


def _unset(item) -> dict:
    """被拦的题不带当前值（推荐项照旧排第一、带依据）：带了，对话里的写入计划按「预选项没答也照预选写」放行，可这张单要人点一次
    记下（`api._unanswered` 认停下之后答的）才会再写，直写出口照旧不交、又卡住（11-26 实验室流程 erp.cc.blocked-answered-once）。
    人点了就记下，下一遍不再出这道题。"""
    return {**{key: value for key, value in item.items() if key != "value_label"}, "value": "", "source": ""}


def collect_form(doctype, payload, company, given=None, book="") -> dict:
    """提交前表单此刻的内容（不存，`api.preflight`）：出入库单按库存单准备，其余按发票准备。``book``：改的那张单记着的本对话账套（`push.noted_book`），
    提交出的新单沿用它，题也照它出。"""
    if doctype == push.STOCK:
        body = stock_entry.form_body(payload)
    else:
        body = push.form_document(doctype, payload, company)
    if book:
        body[contracts.CONVERSATION_BOOK] = book
    return collect(doctype, company, lambda: copy.deepcopy(body), given)


# ---------------- 一项：选项与预选 ----------------


def _probe(item, raw, data) -> str:
    """没有预选的项，只为看清后面几道还要问什么，判定时临时按一个可选值往下算（不当预选给人看、不记）。是不是增值税登记户按
    「不是」试：「是」才会多出免税商品写法那一问，不该先问。"""
    if item["kind"] == pos_day.VAT_REGISTERED:
        return companies.VAT_NO
    rows = (None if item.get("search") else item.get("options")) or full_options(raw, data)
    return next((row["code"] for row in rows if row.get("code")), "")


def _direction(doctype, body, raw) -> str:
    if raw.get("kind") == "party" or str(raw.get("subject") or "").startswith(("sales|", "purchase|")):
        return "sales" if str(raw.get("subject") or "").startswith("sales|") else "purchase"
    return "sales" if push.DIRECTIONS.get(doctype) == "sales" else "purchase"


def full_options(raw, data) -> list:
    """一项能选的全部值（同单据页「选一次」的范围，`api._options`）。走搜索的物料题带着的只是固定的「新建」（:func:`_item`），不当全部。"""
    from pearnly_erp_portal.express import api

    hinted = set()
    if raw.get("search") and (raw.get("kind") == "item" or raw.get("missing")):
        # 走搜索的客户题带着的只是按历史推荐的那一个，也不当全部（D-199）
        hinted = {row["code"] for row in raw.get("options") or () if row.get("hint")}
        raw = {key: value for key, value in raw.items() if key != "options"}
    rows = api._options(raw, data)
    return [{**row, "hint": True} for row in rows if row["code"] in hinted] + [row for row in rows if row["code"] not in hinted] if hinted else rows


def _option(row, note="") -> dict:
    out = {"code": str(row.get("code") or ""), "name": str(row.get("name") or "")}
    if row.get("branch"):
        out["branch"] = row["branch"]
    if row.get("entry"):
        out["entry"] = dict(row["entry"])
    if row.get("note"):
        out["note"] = str(row["note"])  # 题里自带的说明（单位成本是每什么单位的），不翻译
    if row.get("hint"):
        out.update(hint=True, **({} if row["hint"] == "name" else {"note": _(preselect.NOTE_HISTORY)}))  # 按 Express 历史推荐：只标「推荐」、不选中（散客记到哪个客户档，D-199）
    if note:
        out["note"] = _(note)
    return out


def _item(raw, data, company_row, body, doctype, name="") -> dict:
    kind, subject = raw["kind"], raw["subject"]
    rows = full_options(raw, data)
    value, source, note = _preselect(raw, rows, data, company_row, body, doctype, name)
    if value and value not in {row["code"] for row in rows}:
        value, source, note = "", "", ""
    item = {"kind": kind, "subject": subject, "label": str(raw.get("label") or ""), "value": value, "source": source,
            "direction": _direction(doctype, body, raw),
            # 同税号几个对方档（12-14 每批必选）：答案记在这张票自己的键上
            **({"record_subject": raw["record_subject"]} if raw.get("record_subject") else {}),
            # 没读到客户、散客记到哪：只能选已有的，记答案与弹窗按它不给「新建」（原来小账套会混进「新建」，选了记不成、反复问）
            **({"existing_only": True} if raw.get("existing_only") else {}),
            **{key: raw[key] for key in ("first", "same", item_codes.ALSO) if raw.get(key)},
            # 存货题能选哪些物料（`choices.item_range`）：记答案（:func:`save`）按题上的标记取，漏带就只认库存品（12-23）
            **{mark: True for mark in ("non_stock", choice_rules.SERVICE_ONLY) if kind == "item" and raw.get(mark)},
            **({"context": raw["context"]} if raw.get("context") else {}),  # 哪张票、哪一行、问什么、管多久（提问重做 12-16）
            # 「新建」建的不是库存品（销售服务行）：卡上不出「允许负库存」（12-19 真机 B6，同 Cowork）
            **({card.NO_NEGALLOW: True} if raw.get(card.NO_NEGALLOW) else {}),
            # 选单据簿那一题叫「单据类型」（同单据页弹窗 `transactions.js` EXPRESS_KINDS）
            **({"title_key": "trade.kind"} if kind == stock_entry.STOCK_BOOK else {}),
            **({"when": dict(raw["when"])} if raw.get("when") else {})}  # 另一题答成这个值才问（费用科目等物料题，12-22）
    chosen = next((row for row in rows if row["code"] == value), None) if value else None
    if chosen:
        item["value_label"] = chosen.get("name") or ""
    if kind in SEARCH and len(rows) > SMALL and not raw.get("record_subject"):
        # 同税号几个对方档的那一题只在这几个候选里选（不走整张对方表搜索，12-14）；存货题按能选的范围搜
        item["search"] = choice_rules.item_range(raw) if kind == "item" else CUSTOMERS_ONLY if raw.get("missing") else SEARCH[kind]
        if raw.get("missing"):
            item["missing"] = True  # 记答时按整份客户表核（`api._options`）：题上只带按历史推荐的那一个
            hinted = [_option(row) for row in rows if row.get("hint")]
            if hinted:
                item["options"] = hinted
        if kind == "item":
            # 「新建」固定列出、已有的走搜索（同 Cowork `precheck_source.choice_items`）：题面写着「或新建」，LINE 打字搜不到它（12-23）
            # 单上原来那件与票面同名的那件也固定列出（D-271，`prepare.settle_doubts`）
            item["options"] = [_option(row) for row in rows if row["code"] == choice_rules.NEW or row["code"] in (raw.get("first") or ())]
        return item
    first = [_option(chosen, note)] if chosen else []
    if kind == "account" and item["direction"] != "sales" and subject != "revenue":
        # 费用科目题：费用类的排前（同 Cowork，`account_suggest.expense_first`；12-18 真机 A 小科目表前几项是现金 / 银行）
        from pearnly_core.write_precheck import account_suggest

        rows = account_suggest.expense_first(rows)
    item["options"] = first + [_option(row) for row in rows if row is not chosen]
    return item


def _accounts(data) -> list:
    return facts.reported(data).get("reported_accounts") or []


def _preselect(raw, rows, data, company_row, body, doctype="", name=""):
    """没有记忆时的预选 → ``(值, 来源, 依据词条)``；没把握回空。薄适配：按 ERP 的取法把数据交给共用层唯一的分派
    `write_precheck.preselect.propose`（Cowork 同一个函数，`tests/test_preselect_parity.py` 守住两边同输入同结果）。"""
    kind, subject = raw["kind"], str(raw["subject"] or "")
    item, data_in = dict(raw), {"accounts": _accounts(data)}
    if kind == choices.ACCOUNT_SET:
        found = target.current(company_row, body.get("date") or "",
                               conversation.wanted_for(company_row, body.get(contracts.CONVERSATION_BOOK))) \
            if body.get("date") else None
        codes = {row["code"] for row in rows}
        data_in["writable"] = found["key"] if found and found.get("key") in codes and found.get("writable") else ""
    elif kind == "party":
        data_in["branch"] = (subject.split("|") + ["", "", ""])[2]
    elif kind == "account" and subject != choice_rules.REVENUE_SUBJECT and not subject.startswith(card.STOCK_ACCOUNT_PREFIX):
        # 进项费用科目：同 Cowork（`account_suggest`：会计员在对话里说的类别、这家供应商近 12 个月写进 Express 的单记的科目、票面
        # 品名 / 卖方名与科目名对得上），第一个作推荐
        party = body.get("party") or {}
        data_in["suggested"] = account_suggest.suggest(
            {"items": body.get("items") or [], "seller_name": party.get("name")}, accounts=data_in["accounts"],
            history=_account_history(company_row.get("name"), party), hint=_hint())
    elif kind == service_vat_rules.KIND and not item.get("history"):
        # 电脑拦下后补问的那一题（`prepare.service_vat_needed`）没带历史：按归类键的方向取同一份口径串
        item["history"] = preselect.service_vat_history(subject, facts.reported(data))
    elif kind == choices.STOCK_GROUP:
        groups = facts.reported(data).get("reported_stock_acc_groups") or []
        data_in["counts"] = {str(row.get("acccod") or "").strip(): row.get("used_by") or 0 for row in groups
                             if isinstance(row, dict)}
        data_in["allowed"] = [row["code"] for row in rows]
    elif kind == pos_day.VAT_REGISTERED:
        data_in.update(tax_id=company_row.get("tax_id"), taxed_sales=doctype == push.POS_DAY and _taxed_sales(name))
    return preselect.propose(item, **data_in)


def _account_history(company, party) -> list:
    """这家供应商近 12 个月 ERP 已写进 Express 的采购单记的费用科目 ``[{code, docs, last}]``（次数多的在前，形状同 Cowork
    `readback.history` 交给 `account_suggest` 的）：读 ERP 自己存的写账件载荷（``items_account``，写账规则定的单据费用科目），
    不另请电脑读账本。只认写成的（单据 ``written``、写账件 ``success``）；科目是账套默认兜底的（``config_default``）、按行自带的
    （``item``）不算这家的习惯。对方按税号（13 位）认，没有税号按名称。读不到回空。
    数据库里按科目聚合（取载荷里的两个键，不把整份载荷取回逐条解析）；一次判定（:func:`check`）里同一家供应商只查一次（:func:`_memo`）。"""
    tax = choice_rules.digits(party.get("tax_id"))
    name = str(party.get("name") or "").strip()
    if not company or not (len(tax) == 13 or name):
        return []
    match, value = ("p.supplier_tax_id = %s", (tax,)) if len(tax) == 13 else (equal_rows.sql("p.supplier_name"), (name, name))
    return _memo(("history", company, match, value), lambda: _read_history(company, match, value))


def _read_history(company, match, value) -> list:
    since = (site_time.now() - timedelta(days=HISTORY_DAYS)).strftime("%Y-%m-%d")
    rows = frappe.db.sql(f"""SELECT TRIM(JSON_VALUE(j.payload, '$.items_account')) AS code, COUNT(*) AS docs,
            MAX(j.written_at) AS at
        FROM `tabPurchase Document` p JOIN `tab{jobs.JOB}` j ON j.name = p.ledger_job
        WHERE p.company = %s AND {match} AND p.ledger_state = %s AND j.status = 'success' AND j.written_at >= %s
            AND COALESCE(JSON_VALUE(j.payload, '$.account_source'), '') NOT IN (%s, %s)
        GROUP BY code HAVING code IS NOT NULL AND code != ''
        ORDER BY docs DESC, code LIMIT {HISTORY_ROWS}""",
        (company, *value, contracts.WRITTEN, since, receipt_rules.SRC_DEFAULT, "item"), as_dict=True)
    return [{"code": str(row.code).strip(), "docs": int(row.docs or 0), "last": str(row.at or "")}
            for row in rows if str(row.code or "").strip()]


HINT_KEY = "pearnly_erp_precheck_hint"
MEMO_KEY = "pearnly_erp_precheck_memo"
ASSUME_KEY = "pearnly_erp_precheck_assume"


def _hint() -> str:
    """CC 对话里会计员说的费用类别（共用层 ``api.card(hint)`` 交给 :func:`check`，只影响科目建议）；别的入口没有。"""
    return str(getattr(frappe.local, HINT_KEY, "") or "")


def _memo(key, read):
    """一次判定（:func:`check`，一批单）里同一份只读数据只取一次（一批几张同一家供应商的科目历史）；不在判定里照常每次取。"""
    found = getattr(frappe.local, MEMO_KEY, None)
    if found is None:
        return read()
    if key not in found:
        found[key] = read()
    return found[key]


@contextmanager
def _hinted(hint, assume=None):
    """:func:`check` 这一次判定：带上会计说的类别与卡上的暂答，并开一份只在这次判定里有效的缓存（:func:`_memo`）。"""
    previous = (getattr(frappe.local, HINT_KEY, ""), getattr(frappe.local, MEMO_KEY, None),
                getattr(frappe.local, ASSUME_KEY, None))
    setattr(frappe.local, HINT_KEY, str(hint or "").strip())
    setattr(frappe.local, MEMO_KEY, {})
    setattr(frappe.local, ASSUME_KEY, dict(assume or {}))
    try:
        yield
    finally:
        setattr(frappe.local, HINT_KEY, previous[0])
        setattr(frappe.local, MEMO_KEY, previous[1])
        setattr(frappe.local, ASSUME_KEY, previous[2])


def decided_items(company, result, data, direction="", label="", stored=None) -> list:
    """按这家公司记住的值定下的费用科目、小票税额（写账准备回的 ``decided``，`prepare._decided`）→ 卡片「已定」项，可改（同 Cowork
    `precheck_source.decided_items`，12-04 对齐）。只认库里真记着、与这次用的值相同的（判定时临时当作选过的预选、人刚答的不算）。"""
    out = []
    decided = (result or {}).get("decided") or {}
    book = (result or {}).get("book") or {}
    if decided and data is None and book.get("key"):
        data = facts.load(book["key"])  # 准备走完（没有要选的）时收齐那一遍没载账套资料
    for kind, found in decided.items():
        subject, value = str(found.get("subject") or ""), str(found.get("value") or "")
        # 库里真记着的值：一批单时调用方每本账套一次取回（``stored(账套键)`` = `choices.remembered`），否则逐项读（最多两项：科目、税额）
        kept = (stored(str(book.get("key") or "")).get(kind) or {}).get(subject, "") if stored is not None \
            else choices.answered(company, kind, subject, str(book.get("key") or ""))[0]  # loop-query: 最多两项（科目、税额）
        if not subject or not value or kept != value:
            continue
        rows = full_options({"kind": kind, "subject": subject}, data)
        item = {"kind": kind, "subject": subject, "label": label, "value": value, "source": card.REMEMBERED,
                "direction": direction}
        chosen = next((row for row in rows if row["code"] == value), None)
        if chosen and chosen.get("name"):
            item["value_label"] = chosen["name"]
        if kind in SEARCH and len(rows) > SMALL:
            item["search"] = SEARCH[kind]
        else:
            item["options"] = [_option(row) for row in rows]
        out.append(item)
    review = (result or {}).get("party_review")
    side = direction or (str((review or {}).get("subject") or "").split("|")[0] if isinstance(review, dict) else "")
    party = choice_rules.party_review_item(review, side, card.REMEMBERED)
    if party:
        out.append(party)  # 同税号几个对方档时配到的那一个：看得见、可逐张改（12-14，同 Cowork）
    return out


def recommended(doctype, name, company, needed, data) -> list:
    """单据页（转人工后）「选一次」各题的预选（同判定卡 :func:`_preselect`，12-04 统一网页入口）：``current`` 换成预选值（没有预选
    照旧用写账规则给的），推荐的选项排第一。``needed`` 每项已带 ``options``（`api._options`）。单据此刻读不出（停在单据本身）的照原样回。"""
    if not needed:
        return needed
    try:
        body = push.document(doctype, name)
    except frappe.ValidationError:
        frappe.clear_messages()
        return needed
    company_row = push._company(company)
    out = []
    with _hinted(""):
        for item in needed:
            # 一张单停下要人选的那几项（转人工后列在单据页，一般一两项）；科目历史同一家只查一次（:func:`_memo`）
            out.append(_recommend(item, data, company_row, body, doctype, name))  # loop-query: 一张单停下的几项，有界
    return out


def _recommend(item, data, company_row, body, doctype, name) -> dict:
    """:func:`recommended` 的一项：``current`` 换成预选值、推荐的选项排第一；没有预选照原样。"""
    rows = item.get("options") or []
    value, _source, _note = _preselect(item, rows, data, company_row, body, doctype, name)
    chosen = next((row for row in rows if row.get("code") == value), None) if value else None
    if not chosen:
        return item
    return {**item, "current": value, "options": [chosen, *[row for row in rows if row is not chosen]]}


def _taxed_sales(name) -> bool:
    """这张收银日汇总里卖过勾了「คิด VAT」的商品（判是不是增值税登记户的依据之一）。"""
    if not name:
        return False
    return bool(frappe.db.sql("""SELECT 1 FROM `tabERP Sale Line` l JOIN `tabERP Sale` s ON s.name = l.parent
        AND l.parenttype = 'ERP Sale' JOIN `tabERP Product` p ON p.name = l.product
        WHERE s.express_summary = %s AND p.vat_applicable = 1 LIMIT 1""", (name,)))


# ---------------- 一张单 → 卡片的输入 ----------------


def _state(result):
    """准备的结论 → 卡片里这张单的状态与原因。"""
    hold = str(result.get("hold") or "")
    if "failed" in result:
        return card.NOT_WRITABLE, str(result["failed"])
    if hold == contracts.NO_BOOK:
        # 本对话选定的那本没连接（`target.pick` 的 ``missing``）：照实说那本没连接（已翻好的一句），不笼统说「没有账套」（12-04 O2）
        return card.NOT_WRITABLE, (target.recorded_missing_text() if result.get("missing") else NO_ACCOUNT_SET)
    if hold == contracts.PERIOD_OUTSIDE:
        return card.NOT_WRITABLE, PERIOD_MISMATCH
    if hold and not hold.startswith(contracts.CHOICE):
        from pearnly_erp_portal.express import book_match

        # MR.ERP 主档整读还没做完（`line_items.refresh`）同样是在读（原来落成写不了，12-03 一并改）
        waiting = hold in contracts.RETRY_REASONS or hold == book_match.MRERP_READING
        return (card.WAITING if waiting else card.NOT_WRITABLE), hold
    return card.CHECK, ""


def waited(state, reason) -> dict:
    """等待单在等什么（共用判定等待事实的 ``wait``，12-03 B 下半截）：会自己好的（在读、退货原单）与要人处理的（电脑没开、要更新、
    读失败、没有能写的电脑）分开；不是等待的回空。"""
    if state != card.WAITING:
        return {}
    from pearnly_erp_portal.express import book_match

    code = contracts.WAIT_CODES.get(str(reason or "")) or ("reading" if reason == book_match.MRERP_READING else "")
    return {"wait": code} if code else {}


def _head(doctype, name) -> dict:
    kind = {push.PURCHASE: ("system_no", "supplier_name"), push.SALES: ("system_no", "buyer_name"),
            push.POS_DAY: ("name", ""), push.STOCK: ("doc_no", ""), push.COUNT: ("title", "")}[doctype]
    fields = ["name", "ledger_state", "ledger_job", "ledger_reason", kind[0]] + ([kind[1]] if kind[1] else [])
    row = frappe.db.get_value(doctype, name, fields, as_dict=True) or {}
    return {"ref": str(row.get(kind[0]) or name), "party": str(row.get(kind[1]) or "") if kind[1] else "",
            "ledger_state": row.get("ledger_state") or "", "ledger_job": row.get("ledger_job") or "",
            "ledger_reason": row.get("ledger_reason") or ""}


def effect_of(found) -> dict:
    """这张会怎么写进 Express（`express_rules.push.effect`，同 Cowork）：写账准备已经出了写账件的才有 ``{"effect"}``，还有题没答的不给。"""
    from pearnly_core.express_rules.push import effect

    result = found.get("result") or {}
    if not result.get("payload") or found.get("items"):
        return {}
    key = (result.get("book") or {}).get("key")
    data = found.get("data") or (facts.load(key) if key else None)
    names = {**facts.reported(data), **{f"reported_{kind}": (data or {}).get(kind) for kind in ("payment_types", "receipt_types")}}
    shown = effect.effect(result["payload"], names)
    return {"effect": shown} if shown else {}


def left_unknown(head) -> bool:
    """单据的结果停在 MR.ERP「结果不明」（不论公司此刻接哪种账本、还接没接，D-182）。"""
    return head["ledger_state"] == contracts.HELD and str(head.get("ledger_reason") or "").startswith(mrerp_contracts.UNKNOWN)


def document_view(doc_id, doctype, name, found=None, stored=None, limit="") -> dict:
    """卡片的一张单（`write_precheck.contracts.merge` 的输入）。已写进去的、已在别的写账件里的不再判；上次结果不明的要人核对。
    ``limit``：代录对话里这张代录录不了的原因码（:func:`_operator_limits`）——如实说，不出题。"""
    head = _head(doctype, name)
    view = {"doc_id": doc_id, "ref": head["ref"], "direction": "sales" if push.DIRECTIONS[doctype] == "sales" else "purchase"}
    if head["party"]:
        view["party"] = head["party"]
    if head["ledger_state"] in (contracts.WRITTEN, contracts.HANDLED):
        return {**view, "state": card.NOT_WRITABLE, "reason": WRITTEN}
    if left_unknown(head):
        return {**view, "state": card.UNKNOWN, "reason": mrerp_contracts.UNKNOWN}  # 可能已在 MR.ERP 里：公司后来改接 Express 也不当成能写（D-182）
    job = jobs.find_by_name(head["ledger_job"]) if head["ledger_job"] else None
    if head["ledger_state"] == contracts.HELD and head.get("ledger_reason") == contracts.MOVED_DURING_WRITE:
        # 迟到写成转人工：已写进 Express（单号在单据上），交人在 Express 里处理；不进「核对已入账 / 没入账」那一档（那个出口对它走不通）
        return {**view, "state": card.NOT_WRITABLE, "reason": WRITTEN}
    if job and jobs.unknown(job):
        if job.get("outlet") == unknown_rules.ASK:
            return {**view, "state": card.UNKNOWN, "reason": push.UNKNOWN_ASK}  # 原来那台核不了：问人（`guide_start.unknown_questions`）
        if job.get("status") == "manual":
            return {**view, "state": card.CHECK, "items": []}  # 交出去就是由原来那台去核那一件，载荷不变：没有要选的
    if job and job.get("status") not in ("manual", "cancelled"):
        return {**view, "state": card.NOT_WRITABLE, "reason": ALREADY_QUEUED}
    if limit:
        return {**view, "state": card.NOT_WRITABLE, "reason": limit}
    found = found if found is not None else collect_document(doctype, name, given_of(assumed(doc_id)) or None)
    state, reason = _state(found["result"])
    book = found["result"].get("book") or {}
    from pearnly_erp_portal.express import operator

    shown = operator.book_target(book)
    if shown:
        view["target"] = shown
    if state != card.CHECK:
        return {**view, "state": state, "reason": reason, **waited(state, reason)}
    # 停在子菜单的只有代录交过、转了人工的采购 / 销售单（代录只录这两类）
    menu = menu_item(push.company_of(doctype, name), doctype, name) \
        if doctype in (push.PURCHASE, push.SALES) and job else None
    dialog = dialog_item(push.company_of(doctype, name), doctype, name) \
        if doctype in (push.PURCHASE, push.SALES) and job else None
    shown = decided_items(push.company_of(doctype, name), found["result"], found.get("data"), view["direction"],
                          head["party"], stored)
    items = [*found["items"], *shown, *[{**extra, "direction": view["direction"]} for extra in (menu, dialog) if extra]]
    return {**view, "state": card.CHECK, "items": items, **effect_of(found)}


# ---------------- 代录停在定制菜单的子菜单 ----------------


OPERATOR_FORM = choices.OPERATOR_FORM


def menu_stop(doctype, name) -> dict:
    """这张单停在定制菜单的子菜单：单据当前那件写账件是代录交的、转了人工，电脑存下的回执 ``meta.operator`` 带单种与候选（共用写账
    通道原样存回执，读时过同一个净化 `express_rules.push.common.clean_operator_meta`，再按 `menu_choice.stopped_at` 取）。
    回 ``{doc_type, codes, book}``（账套是那件写账件的）；不是回空 dict。"""
    current = frappe.db.get_value(doctype, name, "ledger_job") if name else None
    row = frappe.db.get_value(jobs.JOB, current, ["status", "request_key", "book_key", "meta_json"], as_dict=True) \
        if current else None
    if not row or row.get("status") != "manual" or not str(row.get("request_key") or "").startswith(push.OPERATOR_KEY) \
            or not row.get("book_key"):
        return {}
    try:
        meta = json.loads(row.get("meta_json") or "{}")
    except ValueError:
        return {}
    operator = receipt_rules.clean_operator_meta(meta.get("operator")) if isinstance(meta, dict) else {}
    doc_type, codes = menu_choice.stopped_at({"meta": {"operator": operator}})
    return {"doc_type": doc_type, "codes": codes, "book": str(row["book_key"])} if doc_type else {}


def menu_item(company, doctype, name, stop=None):
    """停在子菜单的单要人定的那一项（不是回 None）：选项是 CC 读到的候选菜单文字；这家公司这份账套这种单记过、且仍在候选里的是已定。"""
    stop = stop if stop is not None else menu_stop(doctype, name)
    if not stop:
        return None
    remembered = choices.operator_form(company, stop["book"], stop["doc_type"])
    value = remembered if remembered in stop["codes"] else ""
    return {"kind": OPERATOR_FORM, "subject": stop["doc_type"], "label": stop["doc_type"], "value": value,
            "source": card.REMEMBERED if value else "", "options": [{"code": code, "name": ""} for code in stop["codes"]]}


# ---------------- 代录中途配方外的业务选择框（CC 桌面版 1.12.23）----------------

OPERATOR_DIALOG = choices.OPERATOR_DIALOG


def operator_job(doctype, name):
    """这张单当前那件写账件：代录交的、转了人工的才回 ``(行, 回执 meta)``，否则 ``(None, {})``。"""
    current = frappe.db.get_value(doctype, name, "ledger_job") if name else None
    row = frappe.db.get_value(jobs.JOB, current, ["status", "request_key", "book_key", "meta_json", "written_by_device",
                                                   "lease_device", "route_device", "last_device"], as_dict=True) if current else None
    if not row or row.get("status") != "manual" or not str(row.get("request_key") or "").startswith(push.OPERATOR_KEY):
        return None, {}
    try:
        meta = json.loads(row.get("meta_json") or "{}")
    except ValueError:
        return None, {}
    return row, (meta if isinstance(meta, dict) else {})


def dialog_stop(doctype, name) -> dict:
    """这张单停在 Express 中途一个配方外的业务选择框：回执 ``meta.operator.dialog``（过 `clean_operator_meta`）加上留着框的那台电脑与
    批次 ``{digest, title, text, buttons, stage, device, batch, doc}``；不是回空 dict。"""
    row, meta = operator_job(doctype, name)
    raw = meta.get("operator") if isinstance(meta.get("operator"), dict) else {}
    dialog = receipt_rules.clean_operator_meta(raw).get("dialog") if row else None
    if not dialog:
        return {}
    # 留着框的那台：最后领这件的电脑（`last_device`，领单时记、转人工不清）；转人工时租约与派给谁都已清空，只认它会找不到电脑、
    # 对话里的选择就发不下去（11-22 测试机1 实测：答了框 4 分钟没人点）
    device = row.get("last_device") or row.get("written_by_device") or row.get("lease_device") or row.get("route_device") or ""
    return {**dialog, "book": str(row.get("book_key") or ""), "device": str(device), "batch": str(raw.get("batch") or ""), "doc": str(raw.get("doc") or "")}


def dialog_item(company, doctype, name, stop=None):
    """停在业务选择框的单要人定的那一项（不是回 None）：问的是框的原文，选项是框上的按钮；这家公司答过同一个框（指纹）、那个钮
    仍在框上的是已定。"""
    stop = stop if stop is not None else dialog_stop(doctype, name)
    if not stop:
        return None
    remembered = choices.chosen(company, OPERATOR_DIALOG, stop["digest"], stop["book"])
    value = remembered if remembered in stop["buttons"] else ""
    label = " · ".join(part for part in (stop.get("title"), stop.get("text")) if part)[:200]
    return {"kind": OPERATOR_DIALOG, "subject": stop["digest"], "label": label, "value": value,
            "source": card.REMEMBERED if value else "", "options": [{"code": button, "name": button} for button in stop["buttons"]]}


def _dialog_answers(company, doctype, name, answers, seen) -> int:
    """人答的业务选择框：值须是这张单停下时框上的按钮、指纹对得上（属于批里别的单的跳过、不拒）；记下（按公司 + 账套 + 指纹），再给留着框的
    那台电脑发一条「点这个钮」（`cc_desktop.operator_controls`，下一次领单带下去，电脑核框没变才点）。回记了几项。"""
    rows = [answer for answer in answers if answer.get("remember") is not False]
    stop = dialog_stop(doctype, name) if rows else {}
    if not stop:
        return 0
    from pearnly_core.cc_desktop import operator_controls

    saved = 0
    for answer in rows:
        value = str(answer.get("value") or "").strip()
        if str(answer.get("subject") or "").strip().lower() != stop["digest"]:
            continue
        if value not in stop["buttons"]:
            frappe.throw(_("Invalid request"))
        key = (OPERATOR_DIALOG, stop["digest"], stop["book"])
        if key in seen:
            continue
        seen.add(key)
        choices.remember(company, OPERATOR_DIALOG, stop["digest"], value, stop.get("text") or stop.get("title") or "", book=stop["book"])
        if stop["device"] and stop["batch"] and stop["doc"]:
            operator_controls.send(stop["device"], stop["batch"], stop["doc"], "answer", stop["digest"], value)
        saved += 1
    return saved


def _menu_answers(doctype, name, answers, seen) -> list:
    """人答的子菜单项核一遍（单种对上的，值须是这张单停下时 CC 读到的候选，不是整批拒）→ ``[(对象, 值, 单种, 账套键)]``，同一项只记一次。
    这张单没停在子菜单、或答案的单种不是这张单停下的那种（属于批里别的单），跳过、不拒：代录交单逐张记，旧前端把同一份答案带给
    批里每一张（10-30 实机），一张停、别的没停或停在别的单种时不能整批「请求无效」。"""
    rows = [answer for answer in answers if answer.get("remember") is not False]
    stop = menu_stop(doctype, name) if rows else {}
    if not stop:
        return []
    checked = []
    for answer in rows:
        value = str(answer.get("value") or "").strip()
        if str(answer.get("subject") or "").strip().upper() != stop["doc_type"]:
            continue
        if value not in stop["codes"]:
            frappe.throw(_("Invalid request"))
        key = (OPERATOR_FORM, choices.operator_subject(stop["book"], stop["doc_type"]))
        if key in seen:
            continue
        seen.add(key)
        checked.append((key[1], value, stop["doc_type"], stop["book"]))
    return checked


def save_answers(company, doctype, name, answers, seen=None) -> int:
    """一张单人答的值全部记下（卡片 :func:`remember`、代录交单前 `operator._remember` 同一条）：子菜单那项单独核（:func:`_menu_answers`），
    其余照写账准备收齐后核（:func:`save`）；都核过才记。回记了几项。"""
    seen = seen if seen is not None else set()
    if not isinstance(answers, list) or any(not isinstance(answer, dict) for answer in answers):
        frappe.throw(_("Invalid request"))
    menu = [answer for answer in answers if answer.get("kind") == OPERATOR_FORM]
    boxes = [answer for answer in answers if answer.get("kind") == OPERATOR_DIALOG]
    rest = [answer for answer in answers if answer.get("kind") not in (OPERATOR_FORM, OPERATOR_DIALOG)]
    checked = _menu_answers(doctype, name, menu, seen)
    saved = save(company, collect_document(doctype, name, given_of(rest)), rest, seen) if rest else 0
    for subject, value, label, where in checked:
        choices.remember(company, OPERATOR_FORM, subject, value, label, book=where)
    return saved + len(checked) + _dialog_answers(company, doctype, name, boxes, seen)


# ---------------- MR.ERP 账本（公司选了 MR.ERP 账套、总开关开着，`mrerp.push.handles`） ----------------

MRERP_KINDS = (mrerp_choices.MENU, mrerp_choices.DEFAULT)


def mrerp_picked(doctype, name):
    """这张 MR.ERP 单写进哪本（`mrerp.push.picked`：对话账套 → 单据上记过的 → 按单据日期）；MR.ERP 不导的单据类型回 None。"""
    return mrerp_push.picked(doctype, name) if mrerp_push.INVOICES.get(doctype) else None


def mrerp_needed(company, doctype, picked=None, body=None, doc_kind=None, held=None, stored=False):
    """``stored``：已存成单据的；还没存的遇到选过的那本账套暂时不在，不拦着问（同 :func:`collect`，D-213）。
    这家公司这类单导入 MR.ERP 前此刻要人选的导入菜单（``mrerp_menu`` / 单据类型）与主档默认值（``mrerp_default`` / 主档字段），
    卡片项的形状；选一次记在公司上那本账套名下，大家共用（同单据上「选一次」`mrerp.push.answer`）。``picked``：这张单选账套的结论
    （:func:`mrerp_picked`）——同期两本没选过只问选哪本（同 Express 那项、同一个记忆），选中了按那本的菜单与默认值问；没给时是公司上
    记的那本。``body``（写账单据，`push.document` / `push.form_document`）给了连物料的单位（``unit``：随单新建的、已有但换不过去的）一起问（`mrerp.push.units_of`）。
    ``held``：已停在对方档这一题上的单，存着的那一题（`mrerp.push.held_party`），不另判。MR.ERP 不导的单据类型回 None。"""
    direction = mrerp_push.INVOICES.get(doctype)  # 库存单在单据上停下问（`mrerp.stock.needed`），不进 CC 预选卡
    row = mrerp_choices.company_row(company) if direction else None
    if not row:
        return None
    if picked and picked["reason"] == contracts.SEVERAL_BOOKS:
        if not stored and picked.get("asks") == contracts.BOOK_GONE:
            return []
        return [{"kind": choices.ACCOUNT_SET, "subject": picked["subject"], "label": row.company_name or row.name,
                 "value": "", "source": "", "options": [_option(option) for option in picked["options"]]}]
    from pearnly_erp_portal.express import api

    menu_view, master_view = mrerp_choices.views(row, (picked or {}).get("book"))
    if body:
        body, unsure = mrerp_push.items_of(row, (picked or {}).get("book"), body, doc_kind)
        unsure = mrerp_items.with_options(company, unsure)
    # 题目用单据弹窗同一套项目名（`api.mrerp_label`，原来直接放了单据类型 / 字段键，卡上显示 purchase）；选项「代码 · 名称」
    # （同 Cowork `guided.push_setup`、记住的选择的显示）
    return [{"kind": raw["kind"], "subject": raw["subject"], "label": api.mrerp_label(raw),
             "value": "", "source": "",
             "options": [_option({**option, "name": _coded(option)}) for option in raw.get("options") or ()]}
            for raw in mrerp_contracts.needed(menu_view, master_view, direction)] + \
        ([{**raw, "value": "", "source": "", "direction": direction}
          for raw in [*(mrerp_push.party_asked(row, (picked or {}).get("book"), body) if held is None else held),
                      *unsure, *mrerp_push.units_of(row, (picked or {}).get("book"), body, doc_kind, unsure)["needed"]]] if body else [])


def mrerp_reading(company, doctype, picked) -> dict:
    """这张单写进的那本 MR.ERP 账套还没读到过导入菜单与主档：排一次读取（`mrerp.choices.unread`），回「在读」的状态与原因（读到后重判再问，
    同 Express 等主档）；读到过、刚读失败、还没选出账套的回空，照旧判。"""
    book = (picked or {}).get("book")
    row = mrerp_choices.company_row(company) if book else None
    if not row or not mrerp_choices.unread(row, book, mrerp_push.INVOICES.get(doctype)):
        return {}
    from pearnly_erp_portal.express import book_match

    return {"state": card.WAITING, "reason": book_match.MRERP_READING, **waited(card.WAITING, book_match.MRERP_READING)}


def mrerp_body(doctype, name) -> tuple:
    """（写账单据, 单据种类）：:func:`mrerp_needed` 判随单新建物料的单位用；MR.ERP 不导的单据类型回 (None, None)。"""
    if not mrerp_push.INVOICES.get(doctype):
        return None, None
    return push.document(doctype, name), frappe.db.get_value(doctype, name, "doc_kind")


def _coded(option) -> str:
    """选项显示「代码 · 名称」（两者相同或缺一只显示一个）。"""
    return " · ".join(str(part) for part in dict.fromkeys((option.get("code"), option.get("name"))) if part)


def mrerp_target(book) -> dict | None:
    """写进哪本：按单据日期选出的那本年度账套（同 Express 单的 `operator.book_target` 形状）；不给时写入计划说「没有指定账套」
    （11-16 testerp T11）。没选出回 None。"""
    if not (book or {}).get("key"):
        return None
    return {"account_set": str(book["key"]), "account_set_title": str(book.get("label") or book["key"]), "account_set_path": "",
            "connection": str(book.get("connection") or ""), "connection_title": "", "writers": []}


def mrerp_view(doc_id, doctype, name) -> dict:
    """MR.ERP 账本的一张单（卡片输入）：已导入的、在导的不再判，上次结果不明的要人核对；MR.ERP 不导的单据类型写不了。"""
    head = _head(doctype, name)
    view = {"doc_id": doc_id, "ref": head["ref"], "direction": "sales" if push.DIRECTIONS[doctype] == "sales" else "purchase"}
    if head["party"]:
        view["party"] = head["party"]
    reason = str(frappe.db.get_value(doctype, name, "ledger_reason") or "")
    if head["ledger_state"] in (contracts.WRITTEN, contracts.HANDLED, contracts.MISMATCH):
        return {**view, "state": card.NOT_WRITABLE, "reason": WRITTEN}
    if reason.startswith(mrerp_contracts.UNKNOWN):
        return {**view, "state": card.UNKNOWN, "reason": mrerp_contracts.UNKNOWN}
    if head["ledger_state"] == contracts.QUEUED:
        return {**view, "state": card.NOT_WRITABLE, "reason": ALREADY_QUEUED}
    picked = mrerp_picked(doctype, name)
    shown = mrerp_target((picked or {}).get("book"))
    if shown:
        view["target"] = shown
    if picked and picked["reason"] == contracts.NO_BOOK:
        return {**view, "state": card.NOT_WRITABLE, "reason": NO_ACCOUNT_SET}  # 没有覆盖单据日期的年度账套（同 Express）
    company = push.company_of(doctype, name)
    reading = mrerp_reading(company, doctype, picked)
    if reading:
        return {**view, **reading}
    items = mrerp_needed(company, doctype, picked, *mrerp_body(doctype, name), held=mrerp_push.held_party(doctype, name, company), stored=True)
    if items is None:
        return {**view, "state": card.NOT_WRITABLE, "reason": contracts.DISCONNECTED}
    return {**view, "state": card.CHECK, "items": items}


def save_mrerp(company, doctype, answers, seen, name=None, picked=None, body=(None, None)) -> int:
    """记 MR.ERP 的导入菜单 / 主档默认值：只认最近一次读到的可用值（不是就整批拒），记在公司上这张单那本账套名下
    （`mrerp.choices.choose`）；出题之后已经不用问了的菜单、默认值照收人点的（D-136），别的只认此刻要选的那几项；同期两本选哪本记进与 Express 同一个记忆（`express.choices`）。同一项（``seen``）只记一次。
    ``picked``：还没存成单据的（LINE 收单记录，`operator.remember_intake_mrerp`）按票面日期选好的那本（``body`` 是它将成为的
    写账单据，同 :func:`mrerp_body`）；给了 ``name`` 按单据选。新物料的单位记在公司的选择里（同 Express）。"""
    if name:
        picked, body = mrerp_picked(doctype, name), mrerp_body(doctype, name)
    book = (picked or {}).get("book")
    where = str((book or {}).get("key") or "")
    held = mrerp_push.held_party(doctype, name, company) if name else None
    asked = {(item["kind"], item["subject"]): item for item in mrerp_needed(company, doctype, picked, *body, held=held, stored=bool(name)) or ()}
    checked = []
    for answer in answers or ():
        if not isinstance(answer, dict):
            frappe.throw(_("Invalid request"))
        key = (answer.get("kind"), answer.get("subject"))
        item = asked.get(key)
        if item is not None and item.get("record_subject"):
            key = (key[0], item["record_subject"])  # 同税号几个档：一批里并成一题，答案逐张记在各自的键上
        # 同一题、两张单分属两本的各记各的（同 :func:`save`，12-30）；选哪本账套不分：前一张记下后，这一张已选得出账套、不再问它
        own = (key, "" if key[0] in card.ONE_FOR_ALL_BOOKS else where)
        if own in seen or answer.get("remember") is False:
            continue
        offered = {option["code"]: option.get("name") or option["code"] for option in item["options"]} if item is not None else {}
        value = code_rules.choose(answer.get("value"), list(offered))
        told = item_units.accepted(item, value) if item is not None and key[0] == choice_rules.UNIT else \
            (value, offered[value]) if value in offered else \
            (str(answer.get("value") or ""), "") if item is None and key[0] in MRERP_KINDS else None  # 可用值由下面 `choose` 核
        if told is None:
            frappe.throw(_("Invalid request"))
        seen.add(own)
        checked.append((key, *told))
    for (kind, subject), value, label in checked:
        if kind in (choices.ACCOUNT_SET, choice_rules.UNIT, "party", "item"):
            # overwrite-ok: 前面读记过的单位只用来判哪几题要问；写的是人刚选的值，不是读出再算的，后选的为准
            choices.remember(company, kind, subject, value, label, book=where)  # loop-query: 一张卡片答的几项，同一项只记一次
            continue
        if mrerp_choices.choose(company, kind, subject, value, book) is None:
            frappe.throw(_("Invalid request"))
    return len(checked)


# ---------------- 钩子 ----------------



# 代录对话 × 账本是 MR.ERP 的公司：代录不写 MR.ERP（文字 ``guide.reason.operator_mrerp``）。12-22 起代录里选不到这类公司，
# 只有早先挂着它的代录对话、公司后来改接 MR.ERP 时会走到
OPERATOR_MRERP = operator_contracts.OPERATOR_MRERP


def _operator_conversation(record=None) -> bool:
    """这张收单记录在代录对话里（会话挂着代录任务，同共用引擎认模式的判据 `assistant.guide.run._conversation`）。先看记录自己
    放进来的那段对话（``session_id``，不随调用方的环境变：代录交单的清单、后台任务里也一样），没有再看此刻的对话；都没有
    （LINE 卡片、网页）算不是。"""
    session = str(getattr(record, "session_id", "") or "") or conversation.session()
    return bool(session) and bool(frappe.db.get_value("Pearnly Assistant Session", {"session_id": session}, "operator_task"))


def _operator_refused(company) -> str:
    """代录对话里，这家公司的账套全在云端 Express、或这段对话选定的那本是云端的：每张都写不了的原因码（12-22 代录不含云端，早先的
    对话才会走到）；直写对话、网页、LINE 回空串。"""
    if not _operator_conversation():
        return ""
    from pearnly_core.assistant import ledger
    from pearnly_erp_portal.masters import cc_service

    return cc_service.operator_refusal(company) or ledger.operator_refusal_of(conversation.session())


def _operator_limits(company, doc_ids) -> dict:
    """代录对话里，这几张里代录录不了、直写能写的 ``{编号: 原因码}``（按台号码，`express_operator.limits`）；直写对话、网页、LINE 回空。"""
    if not _operator_conversation():
        return {}
    from pearnly_core.express_operator import limits
    from pearnly_erp_portal.express import operator

    names = {}
    for doc_id in doc_ids:
        prefix, _sep, name = str(doc_id).partition(":")
        if prefix in operator.KINDS and name:
            names.setdefault(prefix, {})[name] = doc_id
    out = {}
    for prefix, found in names.items():
        for name in operator.with_units(operator.KINDS[prefix][0], list(found)):  # loop-query: 采购、销售各一次
            out[found[name]] = limits.SERIAL_UNITS
    return out


def check(company, doc_ids, hint=None, assume=None) -> dict:
    """共用层 ``write_precheck.api.check`` 调的钩子：这家公司这批单的判定。本人不能写的单不回、也不报存在与否；这家公司断开了
    Express 的，每张都写不了。``hint``：用户在 CC 对话里说的费用类别（同 Cowork，只影响进项费用科目的建议，:func:`_hint`）。
    ``assume``：CC 引导卡上还没交的暂答 ``{doc_id: [{kind, subject, value}]}``（:func:`assumed`）：收单记录自己的题（付款、各行物料、
    仓库、小票税额）按它在内存里定，Express 那侧的按它当「人刚答的」（``given``），定了才判得出的项一并回；不记、不写。"""
    with _hinted(hint, assume):
        return _check(company, doc_ids)


def assumed(doc_id) -> list:
    """这一次判定里这张单的暂答（:func:`check` 的 ``assume``）；没有回空表。"""
    return list((getattr(frappe.local, ASSUME_KEY, None) or {}).get(str(doc_id)) or ())


def _check(company, doc_ids) -> dict:
    if not _company_ok(company):
        return {"company_title": "", "documents": []}
    title = frappe.db.get_value(push.COMPANY, company, "company_name") or company
    linked, ledger_mrerp = push.enabled(company), mrerp_push.handles(company)  # MR.ERP 总开关关着时 handles 回假
    collections = _collection()
    documents = collections.check(company, [doc_id for doc_id in doc_ids if collections.mine(doc_id)])["documents"]
    # 「已定」项核对库里记着的值（:func:`decided_items`）：每本账套一次取回，不逐张查
    kept = {}
    stored = (lambda key: kept[key] if key in kept else kept.setdefault(key, choices.remembered(company, key))) if linked and not ledger_mrerp else None
    held = _operator_limits(company, doc_ids) if linked and not ledger_mrerp else {}
    refused = _operator_refused(company) if linked and not ledger_mrerp else ""
    for doc_id in doc_ids:
        kind, found = target_of(company, doc_id)
        if kind in (COLLECTION, MISSING):
            continue  # 收款（``R:``）上面已判；本人不能写的不回、也不报存在与否
        if kind == UNKNOWN:
            _unknown(company, doc_id)
            documents.append({"doc_id": doc_id, "state": card.NOT_WRITABLE, "reason": UNKNOWN_DOCUMENT})
            continue
        if refused:
            documents.append({"doc_id": doc_id, "state": card.NOT_WRITABLE, "reason": refused})
            continue
        if kind == INTAKE:
            # 还没提交的收单记录：与代录预检同一份判定（CC 代录开录时才提交成单据，`operator.submit`；LINE 卡片「保存」时提交）
            from pearnly_erp_portal.express import operator

            if not linked:
                # 没接 Express：按「这家公司接的账本 + 对话方式」判，不按记录的来源（11-24 主会话：CC 对话放进来的与 LINE 收单的同一判据；
                # 原来只有 LINE 来源走下面这条，ERP 直写 · MR.ERP 的 CC 收单一律报 express.disconnected）。
                # 代录对话：代录写的是 Express（CC 桌面版录），这家没接 Express——账本是 MR.ERP 的报「不支持」（如实），没有账本的报未连接；
                # 直写（和 LINE 卡片）：问记录自己要人定的（物料、仓库），账本是 MR.ERP 的再加 MR.ERP 导入前要人定的（导入菜单、主档默认值、
                # 同期两本选哪本；同已存单据 :func:`mrerp_view`，用户 11-19 出卡前问完）
                if _operator_conversation(found):  # loop-query: 收单记录逐张判，一批有上限（同下一行）
                    documents.append({"doc_id": doc_id, "state": card.NOT_WRITABLE,
                                      "reason": OPERATOR_MRERP if ledger_mrerp else contracts.DISCONNECTED})
                    continue
                view = operator.intake_mrerp_view if ledger_mrerp else operator.intake_own_view
                documents.append(_fillable(view(company, doc_id, found), found, company))  # loop-query: 收单记录逐张判，一批有上限
                continue
            view = operator.intake_view(company, doc_id)  # loop-query: 收单记录逐张判（同单据 document_view），一批有上限
            if view:
                documents.append(_fillable(view, found, company))  # loop-query: 只在写不了、没有账套时读一次票面
            continue
        if ledger_mrerp:
            if _operator_conversation():  # loop-query: 单据逐张判，一批有上限（同上收单记录）
                # 已经是 ERP 单据的同一判据（12-22）：代录不写 MR.ERP，不按直写判成能写
                documents.append({"doc_id": doc_id, "state": card.NOT_WRITABLE, "reason": OPERATOR_MRERP})
                continue
            documents.append(mrerp_view(doc_id, *found))
            continue
        if not linked and not left_unknown(_head(*found)):  # loop-query: 公司断开了才看，一批有上限（同上收单记录）
            documents.append({"doc_id": doc_id, "state": card.NOT_WRITABLE, "reason": contracts.DISCONNECTED})
            continue
        documents.append(document_view(doc_id, *found, stored=stored, **({"limit": held[doc_id]} if doc_id in held else {})))
    return {"company_title": title, "documents": [_said(doc) for doc in documents]}


def _said(doc):
    """写不了的单带上单据页同一句（`pending.known_label`：写入前通用检查的码 ``low_confidence:invoice_no_missing`` 等）：共用原因表里
    没有这些码，引导卡原来只剩「无法写入」（12-14 拼车补验 P2）。只补表里没有的码；码照留（出口、连接入口按码判），已是一句话的不动。"""
    if not isinstance(doc, dict) or doc.get("state") != card.NOT_WRITABLE or doc.get("reason_text"):
        return doc
    from pearnly_core.assistant.guide import reasons
    from pearnly_erp_portal.express import pending

    reason = str(doc.get("reason") or "")
    tail = reason.rsplit(".", 1)[-1]
    if any(reasons.text(code) for code in (reason, tail, tail.partition(":")[0])):
        return doc   # 共用原因表里有这个码（没有账套、期间不符……）：卡上照表那一句，不换说法
    text = pending.known_label(reason)
    return {**doc, "reason_text": text} if text else doc


def _fillable(view, record, company):
    """还没提交的收单记录，写不了只是因为票面缺了几项（供应商、单号、日期……）：标上补哪几格，CC 复核卡上补了就接着判（12-28 A10）。
    没读到日期的挑不出账套，说的是「没有账套」：缺的其实是日期。已提交成单据的在卡上改不了，不标。"""
    if not isinstance(view, dict) or view.get("state") != card.NOT_WRITABLE or record.get("purchase") or record.get("sales_document"):
        return view
    from pearnly_core.express_rules.push import ledger
    from pearnly_core.tax_documents import ledger_guard
    from pearnly_core.write_precheck import review

    if view.get("reason") == NO_ACCOUNT_SET:
        result = json.loads(frappe.db.get_value("ERP LINE Intake", record["name"], "result") or "{}")
        if not str(result.get("doc_date") or "").strip() and _has_books(company):
            view = {**view, "reason": ledger.EXPRESS_REASON[ledger_guard.DATE_MISSING]}
    cells = review.lacking_cells(view.get("reason"))
    return {**view, "fix": card.FIX_FACE, "cells": cells} if cells else view


def _has_books(company) -> bool:
    """这家公司有没有账套（不看日期）：一本都没有的，补了日期也写不了。"""
    from pearnly_erp_portal.mrerp import catalog

    if mrerp_push.handles(company):
        return bool(catalog.books_of(company))
    return bool(target.books_of(frappe.db.get_value("ERP Company", company, ["tax_id", "branch"], as_dict=True)))


def given_of(answers) -> dict:
    given = {}
    for answer in answers or ():
        if not isinstance(answer, dict):
            frappe.throw(_("Invalid request"))
        kind, subject = str(answer.get("kind") or ""), str(answer.get("subject") or "")
        value = str(answer.get("value") or "").strip()
        if kind and subject and value:
            given.setdefault(kind, {})[subject] = value
    return given


def _shown(item, value) -> str:
    """填了数的答案记下时的显示字：填换算把数填回题面（「1 กล่อง = 12 ชิ้น」），其余照值。"""
    return book_questions.answer_name(item.get("options"), value) if book_questions.told_factor(value) else str(value)


def _entered(item, value, options) -> str:
    """答案合不合这一项：能选的编码照原样；选它还要填数的回规整后的「码:数」（出库成本直接填了数的当「填单位成本」）；不合回空串。
    ``options``：这一项能选的全部值 ``{编码: 名称}``。"""
    entry = [str(row.get("code") or "") for row in item.get("options") or [] if row.get("entry")]
    if value in options:
        return "" if value in entry else value  # 要填数的只答编码不收
    if len(entry) == 1 and ":" not in str(value) and item["kind"] in card.FREE_KINDS:
        value = f"{entry[0]}:{value}"
    return card.entry_answer(item.get("options"), value) or ""


def save(company, found, answers, seen=None) -> int:
    """按一张单收齐的项记下人答的值（``answers`` = ``[{kind, subject, value, label?, remember?}]``）：只认这一项能选的值（不是就整批
    拒），``remember`` 为假的不记。增值税登记户记在公司上（收银小票按它拆税额），其余记进这家公司的选择。同一项（``seen``）只记一次
    （前一张已记下的跳过）。这张单此刻不再问的项（出题与记答案不同口径，或卡片过期：换了账套后不再问）整批拒、回「没记下」哪几题，
    不静默跳过（11-17 回归 erp.cc.operator.intake.sales）。回记了几项。"""
    seen = seen if seen is not None else set()
    # 存货题选「新建」时一起交来的「允许负库存」勾选（12-17）：配上同一批的「新建」才认，其余照下面核
    try:
        answers, ticks = new_item_negallow.split_answers(answers)
    except new_item_negallow.Unpaired:
        frappe.throw(_("Invalid request"))
    data = found.get("data")
    book = (found.get("result") or {}).get("book") or {}
    where = str(book.get("key") or "")   # 答案记在这张单写进的那一本名下（12-29）
    if data is None and book.get("key"):
        data = facts.load(book["key"])  # 一遍就准备完（全都记住了）时收齐没载账套资料：「已定」项改值要按科目表核（code-review 12-04）
    shown = decided_items(company, found.get("result"), data)  # 卡上「已定」项改了值也照记（12-04）
    asked = {(item["kind"], item["subject"]): item for item in [*shown, *found["items"]]}
    checked, missed = [], []
    for answer in answers or ():  # 先全部核完再记：有一项不对，一项都不记
        if not isinstance(answer, dict):
            frappe.throw(_("Invalid request"))
        key = (answer.get("kind"), answer.get("subject"))
        item = asked.get(key)
        # 同税号几个对方档：一题答完逐张记在每张票自己的键上（12-14 每批必选），一批里每张都要记，不按题去重
        # 同一题、两张单分属两本的各记各的（12-30）；不分账套的几类（选哪本、增值税登记户）只记一次
        own = ((key[0], item["record_subject"]) if item and item.get("record_subject") else key, "" if key[0] in card.ONE_FOR_ALL_BOOKS else where)
        if own in seen or answer.get("remember") is False:
            continue
        if item is None:
            # 这一题此刻不再问：已经记成同一个值的（同一批前一张记下了，10-30）照算记下；否则是卡上出了这一题、这里重判却没有
            # （出题与记答案不同口径，11-17 回归）——不能当记下了，回明确的「没记下」，调用方报给人
            remembered = choices.chosen(company, str(key[0] or ""), str(key[1] or ""), where)  # loop-query: 一张卡上此刻不再问的那几题（有界），只读一行
            if str(remembered or "") != str(answer.get("value") or ""):
                missed.append(str(answer.get("label") or answer.get("subject") or answer.get("kind") or ""))
            continue
        options = {row["code"]: row.get("name") or "" for row in full_options(item, data)}
        value = code_rules.choose(answer.get("value"), options)  # 复述时空白变了的编码换回主档原样
        plain, value = value, _entered(item, value, options)
        if not value:
            frappe.throw(_("Invalid request"))
        seen.add(own)
        checked.append((item, value, options.get(plain) or _shown(item, value) or item.get("label") or ""))  # 名称空的固定选项照旧记编码
    if missed:
        frappe.throw(_("Not saved: {0}").format(", ".join(dict.fromkeys(missed))))
    for item, value, label in checked:
        if item["kind"] == pos_day.VAT_REGISTERED:
            companies.set_vat_registered(company, value)
        else:
            choices.remember(company, item["kind"], item.get("record_subject") or item["subject"], value, label, book=where)
            item_codes.keep(company, item, value, label, where)
    for subject, value, label in ticks:
        choices.remember(company, new_item_negallow.KIND, subject, value, label, book=where)  # loop-query: 一张单几件新建物料
    return len(checked) + len(ticks)


def remember(company, answers) -> dict:
    """共用层 ``write_precheck.api.answer`` 调的钩子：``answers`` = ``{doc_id: [{kind, subject, value, label, remember}]}``
    （``contracts.expand`` 的结果）。逐张核权限，按这张单（带着人答的值）重新收齐后核值、记下（:func:`save`）。"""
    if not _company_ok(company) or not isinstance(answers, dict):
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    with walk_in.answering(answers):
        return {"saved": _remember_each(company, answers)}


def _remember_each(company, answers) -> int:
    seen, saved, ledger_mrerp = set(), 0, mrerp_push.handles(company)
    for doc_id, given in answers.items():
        kind, found = target_of(company, doc_id)
        if kind == UNKNOWN:
            _unknown(company, doc_id)
            frappe.throw(_("Invalid request"))
        if kind == COLLECTION:
            frappe.throw(_("Invalid request"))  # 收款的判定没有要人答的项（`collection.plan`）
        if kind == MISSING:
            frappe.throw(_("Not Permitted"), frappe.PermissionError)
        if kind == INTAKE:
            from pearnly_erp_portal.express import operator

            # 同 :func:`check`：按账本 + 对话方式，不按来源（代录对话里 MR.ERP 公司的收单不出题，不会走到这里记 MR.ERP 那几项）
            on_mrerp = ledger_mrerp and not _operator_conversation(found)  # loop-query: 一张卡片答到的几条记录，逐条判
            remember_row = operator.remember_intake_mrerp if on_mrerp else operator.remember_intake
            saved += remember_row(company, found, given, seen)  # loop-query: 一张卡片答到的几条记录，逐条写回
            continue
        doctype, name = found
        if ledger_mrerp:
            saved += save_mrerp(company, doctype, given, seen, name)
            continue
        saved += save_answers(company, doctype, name, given, seen)  # loop-query: 一张开始卡上答到的几张单，逐张记（同一项 seen 去重）
    return saved


DATES = {push.PURCHASE: "doc_date", push.SALES: "doc_date", push.POS_DAY: "day", push.STOCK: "posting_date",
         push.COUNT: "posted_at"}  # 单据日期（同 `pending.KINDS`）：没记写进哪份账套时按它选账套


def _book_of(doctype, name, company):
    """这张单写进的账套：CC 对话 / 代录里是本对话账套（`conversation.wanted`，记过的 ``ledger_book`` 也以它为准）；否则单上记的本对话
    账套（建单时记的，`conversation.recorded`）；否则记过的（``ledger_book``）就是它，没记按单据日期选（同写入，`target.pick`；
    同期几份时按选过的或今天该写的）。"""
    company_row = push._company(company)
    row = frappe.db.get_value(doctype, name, ["ledger_book", "ledger_book_from", DATES[doctype], *push.TASK_FIELD.get(doctype, ())],
                              as_dict=True) or {}
    # 本对话账套 → 单上记的本对话账套 / 代录任务那段对话的账套（同写账准备 `conversation.wanted_for` + `recorded_for`）
    wanted = conversation.wanted_for(company_row, conversation.recorded_for(row, company_row)) if company_row else None
    if wanted is not None:
        return "" if wanted == conversation.NO_LEDGER else wanted
    if row.get("ledger_book"):  # 准备停下时记的那本（按日期选出、要问的项按它出）
        return row["ledger_book"]
    day = str(row.get(DATES[doctype]) or "")[:10] or site_time.today().isoformat()
    found = target.current(company_row, day)
    return (found or {}).get("key") or ""


def search(company, doc_id, search, txt="", start=0, page_length=20) -> dict:
    """大列表的项服务端分页搜索（共用层 ``write_precheck.api.search`` 调的钩子）：``search`` 是项上给的搜索类型（``accounts`` /
    ``products`` / ``parties``），``doc_id`` 定账套（这张单写进的那份）；按编码或名称包含 ``txt``，回 ``{options: [{code, name}], more}``，
    存货、对方第一条是「新建」。这张单本人要能写（同 :func:`check`）。"""
    kind, found = target_of(company, doc_id) if _company_ok(company) else (MISSING, None)
    if kind == UNKNOWN:
        _unknown(company, doc_id)
        frappe.throw(_("Invalid request"))
    if kind == INTAKE:
        # 代录放文件识别出、还没提交的收单记录（A 批 1b）：物料按 ERP 物料搜，Express 那些按它会写进的账套搜
        from pearnly_erp_portal.express import operator

        if search not in {*SEARCH.values(), *ITEM_SEARCHES, CUSTOMERS_ONLY, "own_products", operator.OWN_CUSTOMERS}:
            frappe.throw(_("Invalid request"))
        return operator.intake_search(company, doc_id, search, txt, start, page_length)
    if kind != DOCUMENT:
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    try:
        start, page_length = max(0, int(start or 0)), max(1, min(int(page_length or 20), SEARCH_MAX))
    except (TypeError, ValueError):
        frappe.throw(_("Invalid request"))
    if search not in {*SEARCH.values(), *ITEM_SEARCHES, CUSTOMERS_ONLY}:
        frappe.throw(_("Invalid request"))
    doctype, name = found
    key = _book_of(doctype, name, company)
    return search_rows(key, "sales" if push.DIRECTIONS[doctype] == "sales" else "purchase", search, txt, start, page_length)


def search_rows(key, direction, search, txt="", start=0, page_length=20) -> dict:
    """账套 ``key`` 里能选的值按 ``txt`` 过滤、分页（单据与代录的收单记录同一条）。"""
    data = facts.load(key) if key else None
    rows = _search_rows(search, direction, data)
    needle, similar = " ".join(str(txt or "").split()).casefold(), False
    if needle and search in ("parties", CUSTOMERS_ONLY):
        # 对方：同收款选账套客户（`search_rules.ledger_party_matches`：编码、名称、税号、分店号，几个词都要有；S3 12-14 原来只认编码、名称）
        from pearnly_erp_portal.masters import search_rules

        hits = search_rules.ledger_party_hits([row for row in rows if row["code"] != choice_rules.NEW], needle)
        rows, similar = [hit.row for hit in hits], text_search.similar(hits)
    elif needle:
        rows, similar = text_search.picked([row for row in rows if row["code"] != choice_rules.NEW], needle, lambda row: (row["code"], row["name"]))
    from pearnly_core.write_precheck import contracts as card_rules

    rows = card_rules.search_order(rows, needle)  # 编码开头的在前（同 Cowork，共用一处；12-19 LINE 打「5」先出 11-05-xx）
    options = [{"code": row["code"], "name": row["name"]} for row in rows[start:start + page_length]]
    return {"options": options, "more": len(rows) > start + page_length, "similar": similar}


def _search_rows(search, direction, data) -> list:
    """搜索类型 → 这份账套里能选的全部值（同单据页「选一次」的范围）：对方是这一边的整张档案表、存货按能选的范围、科目是整张科目表
    （这一边常用的大类在前）。"""
    reported = facts.reported(data)
    new = [{"code": choice_rules.NEW, "name": ""}]
    if search == CUSTOMERS_ONLY:
        # 同题上的选项（`choices.customer_options`）：账套里没有现金客户这一档时补上它；税号只给搜索用
        rows = [row for row in reported.get("reported_customers") or [] if row.get("code")]
        taxes = {str(row["code"]): str(row.get("tax_id") or "") for row in rows}
        return [{**row, "code": str(row["code"]), "tax_id": taxes.get(str(row["code"]), "")} for row in choice_rules.customer_options(rows)]
    if search == "parties":
        side = "reported_customers" if direction == "sales" else "reported_suppliers"
        # 税号、分店号只给搜索用（`search_rows`），回给卡片的仍只有编码、名称
        return [{"code": str(row.get("code") or ""), "name": str(row.get("name") or ""),
                 "tax_id": str(row.get("tax_id") or ""), "branch": str(row.get("branch") or "")}
                for row in reported.get(side) or [] if row.get("code")] + new
    if search in ITEM_SEARCHES:
        # 「新建」在已有档之后（提问重做 12-16，各入口同一位置）
        return [{"code": str(row.get("code") or ""), "name": str(row.get("name") or "")}
                for row in choice_rules.items_in(reported.get("reported_products"), search) if row.get("code")] + new
    accounts = facts.accounts_first(reported.get("reported_accounts") or [], f"{direction}|")
    return [{"code": str(row.get("code") or ""), "name": str(row.get("name") or "")} for row in accounts if row.get("code")]


def resume(company, doc_ids) -> list:
    """共用层 ``write_precheck.api.answer(resume=1)`` 调的钩子（待处理尾部的卡片）：记下答案后，停在要人选、还没交写账件的单按原来的
    写入路径重新准备（同单据页「选一次」后 `api.answer` 的做法：清掉停下的原因，`push.send`）。归代录的、在途的、转了人工的不动；
    这家公司断开了 Express 的不重排。回 ``[{doc_id, status, reason}]``。在 CC 对话里不推（B1：写入只走计划，共用层同样不调这里）。"""
    if not _company_ok(company) or conversation.session():
        return []
    if mrerp_push.handles(company):
        return _resume_mrerp(company, doc_ids)
    if not push.enabled(company):
        return []
    results, stuck = [], False
    for doc_id in doc_ids:
        found = _resumable(company, doc_id)
        if found is None:
            continue
        doctype, name = found
        row = frappe.db.get_value(doctype, name, ["ledger_state", "ledger_reason", "ledger_job"], as_dict=True) or {}
        if row.get("ledger_state") != contracts.HELD or row.get("ledger_job") \
                or not str(row.get("ledger_reason") or "").startswith(contracts.CHOICE) or push.operator_owned(doctype, name):
            continue
        # 状态一起改回排队中：接着写时撞锁、出错，巡检会接走；只清原因会停在没有原因的「停下」上，谁都不再管（12-27）
        if not conflicts.attempt(_requeue, doctype, name, busy=True):  # 撞上死锁、等锁只重来这一张的这一步（D-184）
            continue
        # 前面有一张等锁等到重来用尽：其余的只放回排队中，不再一张张等满（一张最多约 25 秒，几张就把请求拖断），巡检接着写
        result = {"status": contracts.QUEUED} if stuck else push.send_answered(doctype, name)
        stuck = result.get("status") == contracts.QUEUED
        results.append({"doc_id": doc_id, "status": str(result.get("status") or ""),
                        "reason": str(result.get("reason") or "")[:300]})
    return results


def _requeue(doctype, name, ledger=push) -> bool:
    requeued = ledger.requeue_answered(doctype, name)
    frappe.db.commit()
    return requeued


def held_for_choice(doctype, name) -> bool:
    """这张已存的单停在「要人选」、答完能按原来的写入路径重排（:func:`resume` 的范围）：没交给电脑、不归代录、公司还接着单据的那种账本。"""
    row = frappe.db.get_value(doctype, name, ["ledger_state", "ledger_reason", "ledger_job", "ledger_target", "ledger_needed", *(("ledger_awaits_set",) if doctype in mrerp_push.INVOICES else ())], as_dict=True) or {}
    if row.get("ledger_reason") == contracts.BOOK_AWAY or mrerp_push.awaits_chosen(row):
        return False  # 等选过的那本账套回来的（D-213）：LINE 上不占着会话问，后面的票才出得了卡；要改选在单据上、待处理里
    if row.get("ledger_target") == mrerp_contracts.LEDGER_MRERP and not mrerp_push.handles(push.company_of(doctype, name)):
        return False  # 答了也写不了（D-171）；巡检会标「已断开」
    return row.get("ledger_state") == contracts.HELD and not row.get("ledger_job") \
        and str(row.get("ledger_reason") or "").startswith(contracts.CHOICE) and not push.operator_owned(doctype, name)


def _resumable(company, doc_id):
    """待处理里能按原来写入路径重排的单 ``(doctype, 名)``：只有已存的单据；收单记录（代录交单时才提交）、收款不在这里重推，
    认不出的种类记日志。"""
    kind, found = target_of(company, doc_id)
    if kind == UNKNOWN:
        _unknown(company, doc_id)
    return found if kind == DOCUMENT else None


def _resume_mrerp(company, doc_ids) -> list:
    """MR.ERP 账本：停在要人选导入菜单 / 默认值（``choice_needed:mrerp``）的单，记下后排一次导入（同单据上「选一次」后
    `mrerp.push.answer` 的 `send`）；归代录的不动。"""
    results = []
    for doc_id in doc_ids:
        found = _resumable(company, doc_id)
        if found is None:
            continue
        doctype, name = found
        row = frappe.db.get_value(doctype, name, ["ledger_state", "ledger_reason"], as_dict=True) or {}
        if row.get("ledger_state") != contracts.HELD or row.get("ledger_reason") != mrerp_contracts.CHOICE \
                or push.operator_owned(doctype, name):
            continue
        if not conflicts.attempt(_requeue, doctype, name, mrerp_push, busy=True):
            continue
        result = mrerp_push.send_answered(doctype, name)
        results.append({"doc_id": doc_id, "status": str(result.get("status") or ""),
                        "reason": str(result.get("reason") or "")[:300]})
    return results


__all__ = ["COLLECTION", "DOCUMENT", "INTAKE", "INTAKE_PREFIX", "MISSING", "OPERATOR_FORM", "PREFIXES", "UNKNOWN",
           "UNKNOWN_DOCUMENT", "UNKNOWN_LOG", "check", "collect", "collect_document", "collect_form", "doc_id_of", "document_view",
           "allowed", "dialog_item", "dialog_stop", "full_options", "given_of", "menu_item", "menu_stop", "operator_job", "mrerp_needed", "mrerp_view", "remember",
           "resolve_target", "resume", "save", "save_answers", "search", "target_of"]
