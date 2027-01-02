"""写账前置判定的 Cowork 这一侧（助手域，与代录来源 `operator_source` 同层；共用层 ``pearnly_core.write_precheck``，``hooks.pearnly_write_precheck`` 声明；评估
`docs/work/2026-11-04-precheck-card.md` 第 3 节、7.2 W2）。

- :func:`document`：一张单写之前要人定的项**一次收齐**：结果不明（先核对）、录不录（转账凭条 / 预扣税凭证）、方向（判不出时按公司
  记住的分组）、待选账套（多份同期）、商品单入账方式、存货科目组（11-19）、写账规则要人选的项（对方档、存货、费用科目、现 / 赊、抵不抵、收款科目……）。
  以前 `prepare` 遇到录不录、方向、入账方式先报错退出，后面的项算不到，人要被问好几轮；这里都变成项收进同一份结果。
  写入路径（`service.prepare`）不变：照原顺序退出，只是人已经一次答完了。
- 每项带现在的值与来源：记住的、公司规则、Express 历史是已定；共用预选规则（`write_precheck.preselect`）、科目建议是预选；没有就未定。
  只收「缺了就没法正确写入」的项（Express、MR.ERP 都不拦的不收，用户 11-04）。定时任务默认处理定下的不进卡片（改了只对本次生效，
  不进账套记忆，10-08 口径）。
- :func:`remember`：卡片答案按各类现有的记法记下：账套记忆（`service.save_choices`）、租户口径（`history.document_policy`）、
  公司入账方式（`goods_posting.choose`）、公司分组（`operator_source.regroup`）、现用账套（`companies.pending`）、代录子菜单
  （``operator_form``，直接记进选择记忆 `push.choices.record`，记在停下那条推送记录的连接与账套；不经 `save_choices`：那条路
  只认写账规则的类）。
- 代录停在定制菜单的子菜单（原因 menu_choice，推送记录存下的回执 ``meta.operator`` 带单种与候选）：判定里收一项 ``operator_form``
  （归类键 = 单据种类，选项 = 候选菜单文字），代录预检原来的回包也列进 ``needed``；记住后再交时载荷带 ``operator.form_choice``。
- :func:`resume`：待处理里停着的单记下答案后按原来的写入路径重推（同待处理页「当场选」）。

只看不写：判定里记付款方式的那一笔整笔回滚（同 `choices_view`）；只有按公司记住的分组照代录预检的做法先落到单据上。
"""
import json

import frappe

from pearnly_core.cc_desktop.wire import unknown_rules
from pearnly_core.transaction import snapshot
from frappe import _

from pearnly_core.assistant import guided as assistant_guided
from pearnly_core.assistant.guide import reasons
from pearnly_core.express_rules.push import choices as choice_rules, stock_acc_group

from pearnly_core.write_precheck import contracts as card
from pearnly_core.write_precheck import preselect
from pearnly_cowork.access import scope

# 写账规则问的类（记在账套记忆，`service.save_choices` 认得的那几类）
# ``negallow``：存货题答「新建」时一起交来的「允许负库存」勾选（12-17，`write_precheck.contracts.expand` 展开）
CHOICE_KINDS = ("party", "item", "account", "receipt", "department", "payment", "vat", "service_vat", "location", "detail", "negallow", "unit",
                "pay_method")
DIRECTION = "direction"
DOCUMENT_POLICY = "document_policy"
GOODS_POSTING = "goods_posting"
CURRENT_BOOK = "current_book"
PAYMENT = "payment"
ACCOUNT_SET = "account_set"  # 写进哪本账套（LINE 里归不上公司主档的票先问它，11-19；选了 = 按这本建 / 认公司主档并改投）
TICKET = "ticket:"  # LINE 里归不上公司主档的票交给共用出题器的「公司」：``ticket:<单号>``，判定与记答时换回认出的公司（:func:`_company`）
STOCK_GROUP = "stock_group"  # 新建库存品挂哪个存货科目组（每份账套选一次，用户 09-28；记在连接上，`connections.choose_stock_acc_group`）
OPERATOR_DIALOG = "operator_dialog"  # 代录停在 Express 中途配方外的业务选择框（CC 桌面版 1.12.23）：这份账套这个框（指纹）点哪个钮
MRERP = "mrerp"
MRERP_KINDS = ("mrerp_menu", "mrerp_default")  # = `guided.push_setup.MENU / DEFAULT`：MR.ERP 账套推之前要选的导入菜单、主档默认值
OPERATOR_FORM = "operator_form"  # 代录停在定制菜单的子菜单（原因 menu_choice）：这家这本账套这种单走哪个命令（评估 2026-11-05 修法 D）
# 写账规则记下的来源（`push.express.decide` 的 ``decided_by``）→ 卡片的来源
DECIDED_BY = {"remembered": card.REMEMBERED, "company_rule": card.COMPANY_RULE,
              "express_history": card.EXPRESS_HISTORY}
SHOWN_DECIDED = ("account", "payment", "vat")  # 已定区列出、可改的类（定时任务默认处理定下的不列）
# 大列表的类 → 搜索类型（共用接口 ``write_precheck.api.search``）：超过 ``contracts.SMALL_LIST`` 条时 item 里只给预选值
ITEM_SEARCHES = (choice_rules.ITEMS_STOCK, choice_rules.ITEMS_ALL, choice_rules.ITEMS_SERVICE)  # 存货题的搜索类型 = 能选的范围
SEARCH_OF = {"account": "accounts", "receipt": "accounts", "item": "products", "party": "parties"}


def _row(doc) -> dict:
    return doc.as_dict() if hasattr(doc, "as_dict") else dict(vars(doc))


def _party(doc, fields) -> str:
    sales = str(fields.get("direction") or "") == "sales"
    return str(getattr(doc, "buyer_name" if sales else "seller_name", "") or "")


def _aimed(doc):
    """CC 对话里判定按「目标 = 本对话账套」算（A 线 11-12，主会话三条）：只在内存里换掉这张单的连接与账套、票不写（改投只在
    真推送那一刻落到票上，`tools._submit_one`）；原来指着同公司另一本的列进 ``retargeted``（``{from, to}``，带名称），原来是别家
    公司的不改投（回写入闸的拒绝，列在不能写）。回 (拒绝或 None, retargeted 或 None, 是否已按本对话账套算)。"""
    local = getattr(frappe, "local", None)
    if not (getattr(local, "pearnly_assistant", None) or {}).get("session_id"):
        return None, None, False  # 不在 CC 对话里（页面上的判定卡）：照票上的目标
    from pearnly_cowork.assistant import write_scope

    aimed = write_scope.aim(None, None, doc.push_connection, doc.push_account_set,
                            day=str(getattr(doc, "invoice_date", "") or "")[:10])
    if not aimed:
        return None, None, False
    if aimed.get("reason"):
        return aimed, None, False
    before = (str(doc.push_connection or ""), str(doc.push_account_set or ""))
    after = (aimed["connection"], aimed["key"])
    moved = None
    if before[1] and not write_scope.is_pin(write_scope.pinned(), *before):  # 同一本在另一条连接上的那处不算改投
        moved = {"from": {"connection": before[0], "account_set": before[1],
                          "label": write_scope.label_of(before[0], before[1])},
                 "to": {"connection": after[0], "account_set": after[1], "label": aimed.get("label") or after[1]}}
    doc.push_connection, doc.push_account_set = after
    return None, moved, True


def document(history, posting_kind=None, hint=None, conversation=False, group=None, operator=False) -> dict:
    """一张单的判定：``{"doc_id", "state", "reason"?, "message"?, "record"?, "target"?, "direction"?, "ref", "party",
    "items", "planned"?, "legacy"}``。``hint``：用户在对话里说的费用类别（CC 传，只影响科目建议，`service._suggest`）；``planned``：
    什么都不用定时此刻推出去会怎么写（`push.express.pushed.planned`，与入账后的 written 同一个函数），CC 推前照它说现 / 赊、科目
    （2026-10-20 教程录制：推前说赊购，写进去是现购）。``state`` / ``items`` 是共用卡片（``contracts.merge``）的输入；``legacy`` 是代录开始前预检原来的回包
    （:func:`operator_check`，形状与改造前逐字相同）。``group``：CC 引导卡上方向题的暂答（采购 / 费用 / 销售，:func:`check` 的
    ``assume``）：只在内存里按这一组改单据各页的方向与入账类型（同拖组 `operator_source._write_group` 写的那几栏）再判，不写库。
    ``operator``：代录开录前预检；代录对话里的判定同样算（:func:`_operator_session`）——代录录不了的单如实说原因，不出题。"""
    # 下面几处回滚「只是看」：调用方此前有没提交的写就拒绝，不随之冲掉（11-19 回滚审计，`transaction.snapshot`）
    snapshot.require_clean("precheck_source.document")
    from pearnly_core.express_rules.contracts.history import primary_page_fields
    from pearnly_cowork.companies import pending
    from pearnly_cowork.connections import service as connections
    from pearnly_cowork.contracts import document_policy as policy_rules
    from pearnly_cowork.history import storage
    from pearnly_cowork.push import lifecycle
    from pearnly_cowork.push.application import service
    from pearnly_cowork.push.application.provenance import original_history

    scope.require("intake")
    doc = storage.read(history)
    if group:
        from pearnly_cowork.assistant import operator_source

        pages = json.loads(doc.pages or "[]")
        for page in pages:
            if isinstance(page, dict):
                page.setdefault("fields", {}).update(operator_source.group_fields(group))
        doc.pages = json.dumps(pages, ensure_ascii=False)
    fields = primary_page_fields(json.loads(doc.pages or "[]"))
    base = {"doc_id": doc.name, "ref": str(getattr(doc, "invoice_no", "") or ""), "party": _party(doc, fields), "items": []}
    refused, moved, pinned = _aimed(doc) if conversation else (None, None, False)
    if refused:
        # 账套未定、票上是别家公司的去向：不能写（原因同写入闸），不改投
        return {**base, "state": card.NOT_WRITABLE, "reason": refused["reason"],
                "legacy": {"state": "blocked", "reason": refused["reason"], "message": refused["reason"]}}
    if moved:
        base["retargeted"] = moved
    from pearnly_cowork.push import recheck

    if lifecycle.result_unknown(doc.last_push_status, doc.last_push_reason) \
            and recheck.outlet(doc.last_push_record) in (unknown_rules.RECHECK, unknown_rules.CHECKING):
        # 上次结果不明、原来那台电脑能核：交出去就是由它核那一件（`tools._push_one`），没有要选的，也不问人（用户 12-24）
        return {**base, "state": card.CHECK, "legacy": {"state": "ready"}}
    if lifecycle.result_unknown(doc.last_push_status, doc.last_push_reason):
        # 上次领单途中断了、结果不明：先在 Express 里核对（流程锁，防重复入账），不问别的
        legacy = {"state": "blocked", "reason": service.RESULT_UNKNOWN, "record": doc.last_push_record or "",
                  "message": _("intake.error.ERP_CONFIRMED_PUSH_RESULT_UNKNOWN")}
        return {**base, "state": card.UNKNOWN, "reason": service.RESULT_UNKNOWN, "record": legacy["record"],
                "legacy": legacy}
    if operator or (conversation and _operator_session()):
        from pearnly_core.express_operator import limits
        from pearnly_cowork.assistant import operator_source

        limit = operator_source.limit_of(doc.pages)
        if limit:
            held = limits.blocked(doc.name, limit)
            held.pop("doc_id")
            return {**base, "state": card.NOT_WRITABLE, "reason": limit, "legacy": held}
    items, target, found, loaded, legacy = [], None, None, None, None
    menu = _menu_item(doc)
    dialog = _dialog_item(doc)
    try:
        if not doc.push_connection:
            frappe.throw(_("cowork.company.pending.no_target"))
        blocked = service._document_block(doc)
        if blocked and blocked.startswith(policy_rules.SKIPPED_PREFIX):
            frappe.throw(_(blocked))  # 这类单据这个租户选了不录：不是要人定的事，列在「不能写」
        if blocked:
            # 录不录还没选：代录预检照旧在这一步停下（原来的回包），卡片里收成一项、接着把后面的项算完
            legacy = {"state": "blocked", "message": str(_(blocked))[:300]}
            items.append(_policy_item(policy_rules.document_class(fields)))
        original_history(doc)
        loaded = connections.read_for_push(doc.push_connection, doc.workspace, doc.client, lock=True)
        if loaded.endpoint.get("adapter") != "express":
            # 代录预检照旧停下（代录只录 Express）。MR.ERP 账套：推之前这个方向还要人选的导入菜单与主档默认值进卡片
            # （`guided.push_setup`，与推送同一判据 `pearnly_core.mrerp.needs.needed`：卡上不问的推送也不会停在要选，11-24；
            # 原来这里不出题，账套有几个已关联菜单时每张都停在「先选导入菜单」，CC 里没处选）
            frappe.db.rollback()
            legacy = legacy or {"state": "blocked", "message": str(_("push.adapter_not_connected"))[:300]}
            stopped = _kind_stop(doc, loaded.endpoint.get("adapter"))
            if stopped:
                return {**base, **stopped, "state": card.NOT_WRITABLE, "legacy": legacy}
            if loaded.endpoint.get("adapter") == MRERP and not _operator_session():
                # 代录对话不问：代录是 CC 桌面版在 MR.ERP 网页里录，不走导入菜单
                from pearnly_cowork.assistant.guided import push_setup

                setup = push_setup.items(doc.push_connection, doc.push_account_set, fields.get("direction") or None)
                if setup.get("reading"):
                    # 这份账套的导入菜单与主档还没读到过：读完再问（D-301），不当没有要选的
                    return {**base, "state": card.WAITING, "reason": str(_("intake.mrerpMenu.reading")), "wait": card.WAIT_READING,
                            "legacy": legacy}
                items.extend(setup["items"])
                # 抵不抵、没读到客户、定不出的付款（12-23），与随单新建的物料用哪个单位（12-23）：与推送同一判据
                view = service.mrerp_choices_view(doc, loaded, doc.push_account_set)
                if view.get("direction") == "" or (group and "direction" in view):
                    # 判不出进项还是销项（买卖双方都不是本公司、本公司没填税号）：先定方向，同 Express（按对方记住）。原来一题不出，
                    # 抵不抵、付款都没问，写入停在「请选择此发票为进项或销项」（12-25 D-113）。MR.ERP 不分走库存 / 记费用，只问采购 / 销售；
                    # 卡上暂答了（``group``）也留着这题（:func:`check` 见到就不再按 Express 的三项补）
                    from pearnly_cowork.assistant.operator_source import party_key

                    subject, name = party_key(fields, "purchase")
                    if subject:
                        items.append({"kind": DIRECTION, "subject": subject, "label": name, "drives": True,
                                      "options": [{"code": code} for code in ("purchase", "sales")]})
                items.extend(choice_items(view, fields, fields.get("direction") or ""))
            return {**base, "state": card.CHECK, "items": items, "legacy": legacy}
        found = service._express_context(doc, loaded, doc.push_account_set or None)
        target = service._operator_target(doc, loaded, found)
        service._require_matching_account(loaded, found["target"], found["fields"], found["invoice_date"])
    except (frappe.ValidationError, frappe.PermissionError) as error:
        frappe.db.rollback()
        message = reasons.said(error)
        legacy = legacy or {"state": "blocked", "message": message, **({"target": target} if target else {})}
        return {**base, "state": card.NOT_WRITABLE, "reason": message, "legacy": legacy,
                **({"target": target} if target else {})}
    frappe.db.rollback()  # 只是看
    stopped = _kind_stop(doc, "express")
    if stopped:
        return {**base, **stopped, "state": card.NOT_WRITABLE, "target": target,
                "legacy": legacy or {"state": "blocked", "message": stopped["reason"][:300], "target": target}}
    # 同原来的预检：回滚后重新锁上连接再取要选的项（读主档的请求同一时刻只排一个）
    loaded = connections.read_for_push(doc.push_connection, doc.workspace, doc.client, lock=True)
    row = _row(doc)
    if not pinned and pending.account_set_stop(row):  # 按本对话账套算的不再问哪份
        items.append(_book_item(pending.account_set_options(row)))
    fixed = service._fixed(doc.name, loaded.doc.name, found["target"].account_set, None)  # 定时任务默认处理
    view, decision, (kind, posting_from, today) = service._choices(doc, loaded, found, posting_kind or None, fixed=fixed,
                                                                   hint=hint or None)
    if legacy is None:
        legacy = _legacy(view, target, found["direction"] or fields.get("direction") or "")
    # 对方按推送判出的方向说（票上没声明方向的销项票，对方是买方，11-09）
    out = {**base, "party": _party(doc, {"direction": found["direction"] or fields.get("direction")}), "target": target,
           "direction": found["direction"] or "", "legacy": legacy}
    if view.get("wait"):
        # 要选的科目还没有可选值（科目表还没读到）：读到后重判，不问人。``wait`` 是在等什么（`service.masters_wait` 的状态：在读会
        # 自己好，电脑离线 / 要更新 / 读失败 / 读不到要人处理，12-03 B 下半截）
        return {**out, "state": card.WAITING, "reason": str(view["wait"].get("message") or ""),
                "wait": str(view["wait"].get("state") or card.WAIT_READING)}
    if not found["direction"]:
        # 判不出进项还是销项：先定方向（按对方记住，同代录资料区的分组），后面的项按方向才算得出
        from pearnly_cowork.assistant.operator_source import party_key

        subject, name = party_key(found["fields"], "purchase")
        if subject:
            items.append({"kind": DIRECTION, "subject": subject, "label": name, "drives": True,
                          "options": [{"code": code} for code in ("purchase", "expense", "sales")]})
        return _with_menu(_with_menu({**out, "state": card.CHECK, "items": items}, menu), dialog)
    goods = _goods_item(doc, loaded, found, decision, kind, posting_from, today)
    asked_before = None
    if goods:
        items.append(goods)
        # 预选「走库存」时还要定的项（存货对照等）一并列出：按预选的入账类型重新取数再判一次（只看不记）
        asked_before = {(item.get("kind"), item.get("subject")) for item in view.get("needed") or ()}
        found = service._express_context(doc, loaded, doc.push_account_set or None)
        view, decision, _posting = service._choices(doc, loaded, found, goods["value"], fixed=fixed, hint=hint or None)
        frappe.db.rollback()
    asked = choice_items(view, found["fields"], found["direction"])
    if asked_before is not None:
        # 按预选重判才多出来的项（存货对照、出库仓）只在入账方式答成预选值时才问、才算数（测试机 11-09：选了按服务录入还问出库仓）
        when = {"kind": GOODS_POSTING, "subject": goods["subject"], "value": goods["value"]}
        # 自己已挂着条件的（费用科目等物料题）留着：它等的那题不成立时它也不成立
        asked = [{**item, "when": dict(when)} if (item["kind"], item["subject"]) not in asked_before and not item.get("when") else item
                 for item in asked]
    items.extend(asked)
    if conversation or assistant_guided.active():  # CC 对话（直写、代录都有会话号）
        department = _department_item(doc, loaded, found)
        if department:
            items.append(department)
    items.extend(decided_items(decision, found["fields"], found["direction"]))
    if (view.get("stock_group") or {}).get("reason") == stock_acc_group.REASON_ACC_GROUP_MISSING:
        # 一个合格的存货科目组都没有：没得选，要在 Express 里配（写不了，列事实；LINE 卡底写这句、卡上不放保存）
        return _with_menu({**out, "state": card.NOT_WRITABLE, "reason": str(_("intake.error.STOCK_ACC_GROUP_UNFIT")),
                           "reason_code": stock_acc_group.REASON_ACC_GROUP_MISSING}, menu)
    group = _stock_group_item(view, doc)
    if group:
        items.append(group)
    own = document_payment_item(doc, found["fields"], found["direction"])
    if own:
        items.append(own)
    if view.get("planned") and all(card.state_of(item) == card.DECIDED for item in items) \
            and getattr(doc, "last_push_status", None) not in ("pending", "success"):
        # 什么都不用定（全部已定）才给：还有预选 / 未定的项时写法要等人答完、重判后再看
        out["planned"] = view["planned"]
        if view.get("effect"):
            out["effect"] = view["effect"]
    return _with_menu(_with_menu({**out, "state": card.CHECK, "items": items}, menu), dialog)


def _kind_stop(doc, adapter) -> dict:
    """借项 / 贷项通知单、外币票：推之前一定停、复核卡上改票面数字也没用，出题前就列「写不了」（12-22；同一判据 `service.face_stop`）。
    缺金额、缺单号、日期不在此列：复核卡上能当场补，照旧先复核。回 ``{reason, fix?}``：那句现有原因；借项 / 贷项的
    带 ``fix``，CC 复核卡上改「单据类型」就能写（用户 12-22）；外币不是类型的事，不带。没有回空。"""
    from pearnly_core.express_rules.push import face_stop
    from pearnly_cowork.push.application import service

    reason = service.face_stop(doc, adapter)
    if not face_stop.by_kind(reason):
        return {}
    from pearnly_cowork.push import export_facts

    return {"reason": str(export_facts.reason_text(reason)),
            **({} if "currency" in reason else {"fix": card.FIX_DOC_TYPE})}


def _menu_stop(doc) -> dict:
    """这张单停在定制菜单的子菜单（最近一次推送转人工，那条推送记录存下的回执 ``meta.operator`` 带单种与候选，
    `menu_choice.stopped_at`）：``{doc_type, codes, connection, account_set}``（连接与账套是那条推送记录写的，交单时载荷按同一份
    读记住的值）；不是回空 dict。"""
    from pearnly_core.express_operator import menu_choice

    record = str(getattr(doc, "last_push_record", "") or "")
    if str(getattr(doc, "last_push_status", "") or "") != "manual" or not record:
        return {}
    found = frappe.db.get_value("Cowork Push Record", record, ["connection", "account_key", "response_json"], as_dict=True)
    if not isinstance(found, dict):
        return {}
    try:
        response = json.loads(found.get("response_json") or "{}")
    except ValueError:
        return {}
    doc_type, codes = menu_choice.stopped_at(response)
    if not doc_type or not found.get("connection") or not found.get("account_key"):
        return {}
    return {"doc_type": doc_type, "codes": codes, "connection": str(found["connection"]),
            "account_set": str(found["account_key"])}


def _menu_item(doc):
    """停在子菜单的单要人定的那一项（没有回 None）：选项是 CC 读到的候选菜单文字；这份账套这种单记过、且仍在候选里的是已定。"""
    stop = _menu_stop(doc)
    if not stop:
        return None
    from pearnly_cowork.push import choices as choice_store

    remembered = choice_store.operator_form(stop["connection"], stop["account_set"], stop["doc_type"])
    value = remembered if remembered in stop["codes"] else ""
    return {"kind": OPERATOR_FORM, "subject": stop["doc_type"], "label": stop["doc_type"], "value": value,
            "source": card.REMEMBERED if value else "", "options": [{"code": code, "name": ""} for code in stop["codes"]]}


def _dialog_stop(doc) -> dict:
    """这张单停在 Express 中途一个配方外的业务选择框（最近一次推送转人工，那条推送记录存下的回执 ``meta.operator.dialog``，读时过
    共用净化）：``{digest, title, text, buttons, stage, connection, account_set, device, batch, doc}``；不是回空 dict。"""
    from pearnly_core.express_rules.push.common import clean_operator_meta

    record = str(getattr(doc, "last_push_record", "") or "")
    if str(getattr(doc, "last_push_status", "") or "") != "manual" or not record:
        return {}
    found = frappe.db.get_value("Cowork Push Record", record, ["connection", "account_key", "response_json",
                                                              "written_by_device", "route_device"], as_dict=True)
    if not isinstance(found, dict) or not found.get("connection") or not found.get("account_key"):
        return {}
    try:
        response = json.loads(found.get("response_json") or "{}")
    except ValueError:
        return {}
    meta = response.get("meta") if isinstance(response, dict) and isinstance(response.get("meta"), dict) else {}
    raw = meta.get("operator") if isinstance(meta.get("operator"), dict) else {}
    dialog = clean_operator_meta(raw).get("dialog")
    if not dialog:
        return {}
    return {**dialog, "connection": str(found["connection"]), "account_set": str(found["account_key"]),
            "device": str(found.get("written_by_device") or found.get("route_device") or ""),
            "batch": str(raw.get("batch") or ""), "doc": str(raw.get("doc") or "")}


def _dialog_item(doc):
    """停在业务选择框的单要人定的那一项（没有回 None）：问框的原文，选项是框上的按钮；这份账套答过同一个框、那个钮仍在的是已定。"""
    stop = _dialog_stop(doc)
    if not stop:
        return None
    from pearnly_cowork.push import choices as choice_store

    remembered = choice_store.operator_dialogs(stop["connection"], stop["account_set"]).get(stop["digest"], "")
    value = remembered if remembered in stop["buttons"] else ""
    label = " · ".join(part for part in (stop.get("title"), stop.get("text")) if part)[:200]
    return {"kind": OPERATOR_DIALOG, "subject": stop["digest"], "label": label, "value": value,
            "source": card.REMEMBERED if value else "", "options": [{"code": button, "name": button} for button in stop["buttons"]]}


def _remember_dialog(stop, value, label) -> int:
    """记下这份账套这个框点哪个钮（值须是框上的按钮），再给留着框的那台电脑发一条「点这个钮」（下一次领单带下去，核框没变才点）。"""
    from pearnly_core.cc_desktop import operator_controls
    from pearnly_cowork.push import choices as choice_store

    if value not in stop["buttons"]:
        frappe.throw(_("cowork.choice.invalid"))
    choice_store.record(stop["connection"], stop["account_set"], OPERATOR_DIALOG, stop["digest"], value,
                        label or stop.get("text") or "")
    if stop["device"] and stop["batch"] and stop["doc"]:
        operator_controls.send(f"cw:{stop['connection']}:{stop['device']}", stop["batch"], stop["doc"], "answer",
                               stop["digest"], value)
    return 1


def _with_menu(found, menu) -> dict:
    """判定结果里加上子菜单那一项；还没定的同时列进代录预检原来的回包（``needed``，中途选那张卡片照它出下拉）。"""
    if not menu or found.get("state") != card.CHECK:
        return found
    found["items"] = [*(found.get("items") or []), {**menu, "direction": found.get("direction") or ""}]
    legacy = dict(found.get("legacy") or {})
    if not menu["value"]:
        found.pop("effect", None)
        found.pop("planned", None)  # 「会怎么写」只在什么都不用定时给（同 :func:`document`），子菜单还没定就不给
        need = {key: menu[key] for key in ("kind", "subject", "label", "options")}
        if legacy.get("state") == "ready":
            legacy = {"state": "choose", "needed": [need], **({"target": legacy["target"]} if "target" in legacy else {})}
        elif legacy.get("state") == "choose":
            legacy["needed"] = [*(legacy.get("needed") or []), need]
        found["legacy"] = legacy
    return found


def _remember_menu(stop, subject, value, label) -> int:
    """记下这家这本账套这种单走哪个子菜单命令：值须是这张单停下时 CC 读到的候选之一（没停下、单种不是这张的由 :func:`remember`
    先跳过）。直接记进选择记忆（不经 `service.save_choices`：那条路的可选值只认写账规则的类）。``stop``：`_menu_stop` 的结果。"""
    from pearnly_cowork.push import choices as choice_store

    if not stop or str(subject or "").strip().upper() != stop["doc_type"] or value not in stop["codes"]:
        frappe.throw(_("cowork.choice.invalid"))
    return int(bool(choice_store.record(stop["connection"], stop["account_set"], OPERATOR_FORM, stop["doc_type"], value,
                                        label or stop["doc_type"])))


def operator_check(history, posting_kind=None) -> dict:
    """代录开录前预检一张（主会话 10-27：预检走产品的准备，要人选的一次问完，显示此刻的结果、不读单上旧原因）：与推送准备
    同一套挡单判断（单据口径、原件引用、单据日期在不在账套期间里）加同一套「要人选的项」，不建推送记录、不改单据。
    回 ``{"state": ready / choose / waiting / blocked, "reason"?, "message"?, "needed"?, "target"?}``；``needed`` 每项带可选值，
    商品、对方可选「在 Express 新建」（``NEW``，按直写现有建档、带查重）。``posting_kind``：交单时明传的入账类型（代录资料区的分组）。
    原在推送服务里（`push.application.service.operator_check`），11-05 随写账前置判定挪到这里：同一次判定（:func:`document`）里
    原来那份回包，形状不变。在代录任务的对话里按本对话账套判（同交单 `tools._aim`；D-201：原来照票上的去向判，卡上写的账套、列出的
    物料与部门可能是另一本的）；不在对话里照票上的。"""
    return document(history, posting_kind, conversation=True, operator=True)["legacy"]


def _ordered(item, rows, direction) -> list:
    """一题的候选顺序（引导卡 :func:`choice_items` 与代录原回包 :func:`_legacy` 同一处）：费用科目题建议的、费用类的排前（卡上只列前几个；
    12-18 真机 A 小科目表前几项是现金 / 银行；12-19 真机：代录补问卡走原回包，没排，头四项仍是现金 / 银行）。"""
    if item.get("kind") != "account" or direction == "sales" or item.get("subject") == "revenue":
        return rows
    from pearnly_core.write_precheck import account_suggest

    return account_suggest.expense_first(rows, [row.get("code") for row in item.get("suggested") or () if isinstance(row, dict)])


def _legacy(view, target, direction="") -> dict:
    """代录开始前预检原来的回包（:func:`operator_check` 改造前的形状，U1 / U2 的调用方不用改）。"""
    from pearnly_core.express_rules.push.choices import EXPENSE, NEW

    if view.get("wait"):
        return {"state": "waiting", "reason": view["wait"].get("state") or "",
                "message": view["wait"].get("message") or "", "target": target}
    if not view.get("needed"):
        return {"state": "ready", "target": target}
    needed = []
    for item in view["needed"]:
        rows = _with_new(item, _options(item, view.get("options") or {}))  # 在 Express 新建（主会话 10-27）、记费用（11-06）
        # 共用唯一出口（同 ERP `operator.needed_of`）：整份透传，只换选项（与引导卡同一套排序，`_ordered`）、补预选
        needed.append(card.asked(item, _ordered(item, rows, direction)))
    return {"state": "choose", "needed": needed, "target": target}


def _with_new(item, rows) -> list:
    """对方 / 物料题的选项加上「新建」（物料题带记费用的再加「记费用」，紧跟在「新建」后），都在已有档之后。规则那边已经带了
    「新建」的（疑似重复的对方档题，`choices.resolve`）不再加第二个（12-05 真机：LINE 出了两个「新建」）。"""
    from pearnly_core.express_rules.push.choices import EXPENSE, NEW

    rows = list(rows)
    if item.get("kind") not in ("item", "party") or item.get("missing"):  # 没读到客户的没有名字，建不了档
        return rows
    # 「新建」「记费用」排在已有档之后（提问重做 12-16：各入口同一位置，同网页弹窗与 Frappe 原生链接框末尾的新建；
    # 候选主体是已有档，新建是兜底，放第一容易一点就建出重复档）
    rows = [row for row in rows if str(row.get("code") or "") not in (NEW, EXPENSE)]
    rows.append({"code": NEW, "name": ""})
    if item.get("kind") == "item" and item.get("expense"):
        rows.append({"code": EXPENSE, "name": ""})
    return rows


def _options(item, shared) -> list:
    kind = item.get("kind")
    products = shared.get(choice_rules.item_range(item)) if kind == "item" else None
    options = item.get("options") or (products if kind == "item" else
                                      shared.get("accounts") if kind in ("account", "receipt") else []) or []
    # ``entry``：选它还要填一个数（单位题「填换算」，12-24 D-80）：引导卡出一格数字，LINE 请人打数字
    return [{"code": str(row.get("code") or ""), "name": str(row.get("name") or ""),
             **({"entry": dict(row["entry"])} if isinstance(row.get("entry"), dict) else {}),
             # 按 Express 历史推荐：只标「推荐」、不选中（散客记到哪个客户档，D-199）
             **({"hint": True, "note": str(_(preselect.NOTE_HISTORY))} if row.get("hint") else {})} for row in options if isinstance(row, dict)]


def _policy_item(kind) -> dict:
    from pearnly_cowork.contracts import document_policy as policy_rules

    value, source, _note = preselect.propose({"kind": DOCUMENT_POLICY, "subject": kind})
    return {"kind": DOCUMENT_POLICY, "subject": kind, "label": kind, "value": value,
            "source": source, "options": [{"code": code} for code in policy_rules.VALUES]}


def _department_item(doc, loaded, found):
    """CC 开始前卡片上的「部门」（12-15 按批预选，唯一声明 `connections.batch_fields`）：这份账套有部门主档才问；进项、销项各一题
    （归类键 = 方向，``contracts.merge`` 把一张卡里同方向的单合成一题）。票上已有这一批选的（网页 / LINE 上传前选的，或这张卡上答过的）
    是已定；没有按历史预填（要点了才算）。答案只写这一批的票（:func:`remember`），不进账套记忆。"""
    from pearnly_cowork.connections import batch_fields

    direction = "sales" if found.get("direction") == "sales" else "purchase"
    account_set = found["target"].account_set
    view = batch_fields.view(loaded.doc.name, account_set, direction)
    if view["state"] != batch_fields.SHOWN:
        return None
    from pearnly_cowork.push.application import batch_department

    current = batch_department.fixed_for(doc.name, loaded.doc.name, account_set).get(batch_fields.KIND, "")
    current = batch_fields.valid(view, current)
    if not current and not view["required"] and not view["preselect"]:
        return None  # 这份账套的部门用法还没读到（旧版 CC 桌面版）：同网页那一格可不选，不出题、照旧口径
    value = current or view["preselect"]
    source = card.DOCUMENT if current else (card.HISTORY if value else "")
    # 选项的名称服务端给全：「不记部门」带翻好的说法（同文件夹任务的部门选项 `folder_intake.rules`），部门是「代码 · 名称」。
    # 首张引导卡照名称显示，待处理 / 代录开始卡也照名称显示，不各自翻码（12-17 真机：待处理卡露出 `__none__`）
    return {"kind": batch_fields.KIND, "subject": direction, "label": str(_("intake.dir." + direction)),
            "value": value, "source": source,
            "options": [{"code": option["code"], "name": str(_("cowork.department.none")) if option["code"] == batch_fields.NONE
                         else " · ".join(part for part in (option["code"], option["name"]) if part)}
                        for option in view["options"]]}


def _book_item(found) -> dict:
    """停在「待选账套」：可换的几份账套里选一份；这家公司已记住且仍算数的现用账套是已定。同一组候选的单问一次。"""
    books = found.get("account_sets") or []
    current = str(found.get("current") or "")
    return {"kind": CURRENT_BOOK, "subject": "|".join(sorted(item["key"] for item in books))[:card.SUBJECT_MAX],
            "value": current, "source": card.REMEMBERED if current else "",
            "options": [{"code": item["key"], "name": item.get("label") or item["key"]} for item in books]}


def _goods_item(doc, loaded, found, decision, kind, posting_from, today):
    """永续 / 混合库存账套里没声明入账类型的商品单，这家公司还没选「走库存 / 记费用」：预选走库存（评估 I3）。"""
    from pearnly_cowork.push.application import service
    from pearnly_cowork.push.express import goods_posting

    config = found["selected"]["config"]
    # A4（引导式录入第 1 期，覆盖表 G-A4）：CC 对话里（引导模式）这本账套还没报记账画像时，有商品行的单不再静默按非库存——同样问一次，
    # 预选「记费用」（就是原来的默认，点了才算）。其余入口照旧。答过的推送服务按同一判据读出来（``kind`` 有值，这里不再问，11-30）
    unknown = (assistant_guided.active() and not kind
               and goods_posting.unreported(found["fields"], direction=found["direction"], config=config, posting_kind=None))
    if not unknown and (kind or not goods_posting.blocked(found["fields"], direction=found["direction"], config=config,
                                                          posting_kind=None, today=today,
                                                          vat_choice=(decision.get("applied") or {}).get("vat"))):
        return None
    if any(item.get("kind") == "item" and item.get("non_stock") for item in decision.get("needed") or ()):
        return None  # 已按行问存货对照（存货 / 新建存货 / 记费用，11-06）：不再整张问「走库存 / 记费用」
    if _lines_settled(found["fields"], (decision.get("applied") or {}).get("kinds")):
        return None  # 每一行都已按行定下（记过的、Express 同名的库存品 / 非库存品）：整张问「走库存 / 记费用」没有意义（测试机 11-09）
    company = goods_posting.company_key(loaded.doc.name, service._account_row(loaded, found["target"]))
    if not company:
        return None
    value, source, _note = preselect.propose({"kind": GOODS_POSTING, "subject": company}, unreported=unknown)
    return {"kind": GOODS_POSTING, "subject": company, "value": value, "source": source,
            "options": [{"code": "stock"}, {"code": "service"}]}


def _stock_group_item(view, doc):
    """新建库存品挂哪个存货科目组还没定、合格的组有几个（推送试算判出的 ``stock_group``，同 LINE 卡片保存停下的那一份：零主档那一档或
    `stock_acc_group.new_item_group`——账套已有库存品、证明不了挂得最多的组合格，11-19）：一项，只列合格的组，推荐挂得最多的（点了
    才算），按账套记。没有回 None。"""
    found = view.get("stock_group") or {}
    if found.get("reason") != stock_acc_group.REASON_ACC_GROUP_REQUIRED or not found.get("groups"):
        return None
    value = str(found.get("recommended") or "")
    note = str(found.get("note") or "") if value else ""
    return {"kind": STOCK_GROUP, "subject": str(view.get("account_set") or doc.push_account_set or "")[:card.SUBJECT_MAX],
            "label": str(_("Inventory account group")), "value": value,
            "source": str(found.get("source") or card.HISTORY) if value else "",
            "options": [{"code": row["acccod"], "name": row.get("label") or row["acccod"],
                         **({"note": str(_(note))} if note and row["acccod"] == value else {})} for row in found["groups"]]}


def _lines_settled(fields, kinds) -> bool:
    """这张单每一行的过账类型都已按行定下（写账规则的 ``applied["kinds"]``）。"""
    from pearnly_core.express_rules.push import choices as choice_rules

    rows = [item for item in (fields or {}).get("items") or () if isinstance(item, dict)]
    return bool(rows and kinds) and all(choice_rules.line_kinds(rows, None, kinds))


def _preselect(item, rows, fields, direction, shared):
    """没有记忆时的预选 → (值, 来源, 依据词条)；没把握回 ("", "", "")。薄适配：同复核页（`service._choices` 给每题的 ``preselect``）
    经推送域的 `decide.proposal` 交给共用层唯一的分派 `write_precheck.preselect.propose`（ERP 同一个函数）。"""
    from pearnly_cowork.push.express import decide

    return decide.proposal(item, fields=fields, direction=direction, accounts=shared.get("accounts") or rows)


def choice_items(view, fields, direction) -> list:
    """写账规则要人选的项（`choices_view` 的 ``needed``）→ 卡片项，带可选值与预选。没声明过账类型的行（``expense``）
    多一个「记费用」，大列表按 ``products_all`` 搜（库存品与非库存品都列）。"""
    from pearnly_core.express_rules.push.choices import EXPENSE, NEW

    shared = view.get("options") or {}
    out = []
    for item in view.get("needed") or ():
        rows = _ordered(item, _with_new(item, _options(item, shared)), direction)
        value, source, note = _preselect(item, rows, fields, direction, shared)
        # 选项下面那行依据：科目建议按建议的来源、其余预选按分派给的依据，都是共用层四语词条（同 ERP；原来放的是建议的英文原句）
        notes = {str(row.get("code") or ""): str(_(preselect.SUGGEST_NOTES.get(str(row.get("source") or ""),
                                                                               preselect.NOTE_ACCOUNT_NAME)))
                 for row in item.get("suggested") or () if isinstance(row, dict) and row.get("code")}
        if value and note and value not in notes:
            notes[value] = str(_(note))
        entry = {"kind": item["kind"], "subject": item["subject"], "label": str(item.get("label") or ""),
                 "value": value, "source": source, "direction": direction}
        if item.get("when"):
            entry["when"] = item["when"]  # 物料题答「新建」才成立的单位题（12-22）
        if item.get("record_subject"):
            entry["record_subject"] = item["record_subject"]  # 逐张记答案的题：几张票可选的档不同就分开问（同 ERP，D-150）
        if item.get("context"):
            entry["context"] = item["context"]  # 哪张票、哪一行、问什么、管多久（`service._choices` 挂的，提问重做 12-16）
        if item["kind"] == "item":
            entry["drives"] = True  # 物料定了才知道是不是库存行、问不问仓与科目：引导卡上点了就按暂答再判（:func:`check`）
        if item.get(card.NO_NEGALLOW):
            entry[card.NO_NEGALLOW] = True  # 「新建」建的不是库存品（销售服务行）：卡上不出「允许负库存」（12-19 真机 B6）
        if item.get("when"):
            entry["when"] = dict(item["when"])  # 另一题答成这个值才问（费用科目等物料题，12-22，同 ERP）
        if item.get("typed"):
            # 推 MR.ERP 的客户题：没有客户表可搜，候选直接列，打字先筛候选、没有的按打的名称（:func:`_mrerp_search`）
            entry.update(search=SEARCH_OF[item["kind"]], options=rows[:card.SMALL_LIST])
        elif len(rows) > card.SMALL_LIST and item["kind"] in SEARCH_OF and not item.get("record_subject"):
            # 同税号几个对方档那一题（``record_subject``，12-14）只在这几个候选里选，不走整张对方表搜索
            # 大列表（科目表、存货）：只给预选值与名称，其余经 `search` 服务端分页取
            entry["search"] = choice_rules.item_range(item) if item["kind"] == "item" else SEARCH_OF[item["kind"]]
            entry["value_label"] = next((row["name"] for row in rows if row["code"] == value), "") or _special_label(value)
            if item["kind"] == "party" and any(row.get("hint") for row in rows):
                entry["options"] = [row for row in rows if row.get("hint")]  # 走搜索的也直接列出推荐的那一个
            if item["kind"] == "item":
                # 「新建存货」「记费用」是固定可点的选项（同 LINE 按行追问的按钮，12-04）：大存货表也直接列出，「选已有」走搜索
                fixed = list({row["code"]: row for row in rows if row["code"] in (NEW, EXPENSE)}.values())
                entry["options"] = [{**row, "note": notes[row["code"]]} if notes.get(row["code"]) else row for row in fixed]
        else:
            entry["options"] = [{**row, "note": notes[row["code"]]} if notes.get(row["code"]) else row for row in rows]
        out.append(entry)
    return out


def _special_label(value) -> str:
    """「在 Express 新建」「记费用」这两个特殊值的名称（大列表只给预选值时，LINE 按钮与 CC 显示预选用；共用层四语词条）。"""
    from pearnly_core.express_rules.push.choices import EXPENSE, NEW

    return str(_("guide.option.new")) if value == NEW else str(_("guide.option.item.__expense__")) if value == EXPENSE else ""


def search(company, doc_id, kind, txt, start, page_length) -> dict:
    """大列表的可选值（共用接口 ``write_precheck.api.search``）：这张单写进的那份账套的科目表 / 存货 / 对方主档，按编码或名称
    包含 ``txt`` 筛，服务端分页；存货、对方第一页最前面是「在 Express 新建」；``products_all``（没声明过账类型的行）库存品与
    非库存品都列、第二项是「记费用」。读不到这张单（不是本人能看的）照抛。只看不写。"""
    from pearnly_core.express_rules.push.choices import EXPENSE, NEW
    from pearnly_cowork.connections import service as connections
    from pearnly_cowork.history import storage
    from pearnly_cowork.push.application import service

    scope.require("intake")
    doc = storage.read(doc_id)
    refused, doc.push_connection, doc.push_account_set = _landing(doc)  # 同出题：对话里搜的是本对话账套的主档（只在内存里换，D-201）
    if refused or not doc.push_connection:
        frappe.throw(_("cowork.company.pending.no_target"))
    # 读推送目标要先锁连接（同推送准备）；只是看，取完回滚放锁
    loaded = connections.read_for_push(doc.push_connection, doc.workspace, doc.client, lock=True)
    if loaded.endpoint.get("adapter") == MRERP:
        return _mrerp_search(doc, kind, txt, start, page_length)
    found = service._express_context(doc, loaded, doc.push_account_set or None)
    frappe.db.rollback()
    config = found["selected"]["config"]
    if kind == "accounts":
        from pearnly_core.write_precheck import account_suggest

        # 这一边常用的大类在前（进项费用 5、销项收入 4），同 ERP（共用 `side_first`；12-19 真机：「其他」打开头五项是现金 / 银行 / 应收）
        rows = account_suggest.side_first([row for row in config.get("reported_accounts") or [] if isinstance(row, dict)],
                                          f"{found['direction'] or 'purchase'}|")
    elif kind in ITEM_SEARCHES:
        rows = choice_rules.items_in(config.get("reported_products"), kind)
    else:
        rows = config.get("reported_customers" if found["direction"] == "sales" else "reported_suppliers") or []
    needle = str(txt or "").strip().casefold()
    # 打字过滤共用一处（`contracts.searched`，网页提交弹窗的长选项同一份）
    found_rows, similar = card.searched_similar([row for row in rows if isinstance(row, dict) and row.get("code")], needle, kind == "parties")
    matched = [{"code": str(row.get("code") or ""), "name": str(row.get("name") or "")} for row in found_rows]
    from pearnly_core.write_precheck import contracts as card_rules

    matched = card_rules.search_order(matched, needle)  # 编码开头的在前（同 ERP，共用一处）
    # 「新建」「记费用」在已有档之后（提问重做 12-16，各入口同一位置）；记费用只给进项（销项服务行选非库存品，用户 12-15）
    missing = kind == "parties" and found["direction"] == "sales" and (
        choice_rules.customer_missing(found["fields"]) or bool(found["fields"].get("walk_in")))
    cash = {"code": choice_rules.WALK_IN_CODE, "name": choice_rules.WALK_IN_CODE}
    if missing and card.searched([cash], needle, True) and choice_rules.cash_customer_missing([row for row in rows if isinstance(row, dict)]):
        matched.append(cash)  # 没读到客户、散客：现金客户由人点；账套里已有的不另补（同题上的选项 `choices.customer_options`，12-23）
    if missing and not needle:  # 没打字时：要人定的那几个现金客户在最前（同题上的选项，12-28）
        first = {row["code"] for row in choice_rules.walk_in_choices({"reported_customers": [row for row in rows if isinstance(row, dict) and row.get("code")]})}
        matched.sort(key=lambda row: row["code"] not in first)
    if kind in (*ITEM_SEARCHES, "parties") and not needle and not missing:
        matched.append({"code": NEW, "name": ""})
    if kind == "products_all" and not needle and found["direction"] != "sales":
        matched.append({"code": EXPENSE, "name": ""})  # 这一行记费用（11-06 按行选）
    return {"options": matched[start:start + page_length], "more": len(matched) > start + page_length, "similar": similar}


def _mrerp_search(doc, kind, txt, start, page_length) -> dict:
    """推往 MR.ERP 的票搜客户：题上给的那几个（`push.mrerp.questions.customers`）里按编码、名称筛；没有同名的，把打的名称列在
    最后（选了按名称建客户，12-23）。"""
    from pearnly_cowork.push.application import service
    from pearnly_cowork.push.mrerp import questions

    asked = service.choices_view(doc.name, doc.push_connection, doc.push_account_set)["needed"] if kind == "parties" else []
    frappe.db.rollback()
    needle = str(txt or "").strip().casefold()
    rows, similar = card.searched_similar([row for item in asked if item["kind"] == "party" for row in item["options"]], needle, True)
    typed = questions.typed_customer(txt) if needle and any(item.get("typed") for item in asked) else None
    if typed and not any(typed["code"] == row["code"] or str(row["name"]).casefold() == typed["name"].casefold() for row in rows):
        rows.append(typed)
    return {"options": rows[start:start + page_length], "more": len(rows) > start + page_length, "similar": similar}


DOCUMENT_SUBJECT = "document:"  # 这张单自己定的那一项的归类键前缀（只管这一张，不和同一家别的单合并）


def document_payment_item(doc, fields, direction):
    """这张单自己的现 / 赊（单据上人定的 ``posting_payment_manual``，同复核页改付款方式；付款判定的第一级，压过账套记忆）：
    单独一项、已定（来源「这张单上人定的」）、能再改；没有回 None。已推出去的不列（同 planned）。"""
    from pearnly_core.express_rules.push import choices as choice_rules

    value = str(fields.get("posting_payment_manual") or "").strip()
    if direction not in ("purchase", "sales") or value not in choice_rules.PAYMENT_VALUES \
            or getattr(doc, "last_push_status", None) in ("pending", "success"):
        return None
    return {"kind": PAYMENT, "subject": DOCUMENT_SUBJECT + doc.name, "label": str(fields.get("buyer_name" if direction == "sales" else "seller_name") or ""),
            "value": value, "source": card.DOCUMENT, "direction": direction,
            "options": [{"code": code} for code in choice_rules.PAYMENT_VALUES]}


def _set_document_payment(doc, value) -> int:
    """只写这一张单自己的现 / 赊（不记进账套记忆、不改同一家别的单）：同复核页改付款方式（`service._document_payment`）。"""
    from pearnly_core.express_rules.contracts.history import primary_page_fields
    from pearnly_core.express_rules.push import choices as choice_rules
    from pearnly_cowork.push.application import service

    fields = primary_page_fields(json.loads(doc.pages or "[]"))
    direction = str(fields.get("direction") or "")
    if direction not in ("purchase", "sales") or value not in choice_rules.PAYMENT_VALUES:
        frappe.throw(_("cowork.choice.invalid"))
    subject = choice_rules.answer_subject(fields, direction)
    return int(bool(service._document_payment(doc, fields, direction,
                                              [{"kind": PAYMENT, "subject": subject, "value": value}])))


def decided_items(decision, fields, direction) -> list:
    """已定、可改的项（费用科目、现 / 赊、抵不抵）：记住的、公司规则、Express 历史定的列进「已定」，定时任务默认处理定下的不列。"""
    from pearnly_core.express_rules.push import choices as choice_rules

    applied, decided_by = decision.get("applied") or {}, decision.get("decided_by") or {}
    side = "buyer" if direction == "sales" else "seller"
    name, tax = fields.get(f"{side}_name"), fields.get(f"{side}_tax")
    subject = choice_rules.answer_subject(fields, direction)
    sources = decision.get("account_sources")
    lines, every = _line_account_items(applied, sources, fields, direction, name, tax)
    out = []
    for kind in SHOWN_DECIDED:
        value, source = str(applied.get(kind) or ""), DECIDED_BY.get(str(decided_by.get(kind) or ""))
        own = subject
        if kind == "account":
            out.extend(lines)
            if sources is not None:
                # 键同问的那一题：销项收入科目按账套记一个（``REVENUE_SUBJECT``，原来列成按买方的键，改了记在买方上、写的照旧是
                # 记过的收入科目）。整单科目只在这家对方那一题真管着写法时列（没有明细、公司规则管整张、有行没按行定下）：每一行都按行
                # 定了，改它写不进任何一行（行上照记过的写），不列；来源按这一题自己的，不按「科目」整类合起来的（行与整单来源不同是 mixed）
                own = choice_rules.REVENUE_SUBJECT if direction == "sales" else subject
                source = "" if every or own not in sources else DECIDED_BY.get(str(sources[own]))
        if kind == "vat" and applied.get("vat_subject"):
            own, source = applied["vat_subject"], card.DOCUMENT  # 这张票自己答的（没读到买方、票种认不出）：改也只改这一张
        if not value or not source or not subject:
            continue
        if source == card.REMEMBERED and choice_rules.is_document_subject(own):
            source = card.DOCUMENT  # 没读到对方的票：答案只管这一张，不说成「这家记住的」
        item = {"kind": kind, "subject": own, "label": str(name or ""), "value": value, "source": source,
                "direction": direction}
        if kind == "payment":
            item["options"] = [{"code": code} for code in choice_rules.PAYMENT_VALUES]
        elif kind == "vat":
            item["options"] = [{"code": code} for code in choice_rules.VAT_VALUES]
        else:
            item["search"] = "accounts"
        out.append(item)
    # 同税号几个对方档时配到的那一个（照记过的票面记号定的）：列进「已定」看得见、可逐张改（12-14）
    party = choice_rules.party_review_item(decision.get("party_review"), direction,
                                           DECIDED_BY.get(str(decided_by.get("party") or "")) or card.REMEMBERED)
    if party:
        out.append(party)
    return out


def _line_account_items(applied, sources, fields, direction, name, tax) -> tuple:
    """按行定下的费用科目（``applied["line_accounts"]``：这一行记过的、Express 历史一贯的、Express 同名非库存品挂的）→ 已定项，
    回 (项, 每一行都按行定了)。键同按行问的那一题（对方 × 品名，`choices.item_subject`，取行同 `choices._line_accounts`）：
    卡上答了按行科目、提交前这一行被别的来源定了（12-20 真机：Express 历史刚读到），答案照样落在同一个键上、按人选的记，不因
    对不上卡被丢；改它也按行记，写进去的就是改的值（原来只列整单一项，按对方记，行上照旧写记过的）。``sources`` 是
    `push.express.decide` 的 ``account_sources``（各归类键按什么定的）；没有（旧判定）不列行。"""
    from pearnly_core.express_rules.push import choices as choice_rules
    from pearnly_core.tax_documents.printed_parties import without_blank_lines

    by_line = applied.get("line_accounts") or {}
    if sources is None or direction == "sales" or not by_line:
        return [], False
    out, seen, every = [], set(), True
    for line in without_blank_lines((fields or {}).get("items")) or ():
        if not isinstance(line, dict):
            continue
        label = str(line.get("name") or "").strip()[:50]
        norm = choice_rules.item_norm(label)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        value = str(by_line.get(norm) or "").strip()
        if not value:
            every = False  # 库存行、行上自带科目 / 存货码的行、没按行定下的行
            continue
        subject = choice_rules.item_subject(direction, tax, name, label)
        # 没进归类键记录的是 Express 同名非库存品挂的科目（`choices._line_accounts` 的 ``by_catalog``）：账套设置定的
        source = DECIDED_BY.get(str(sources[subject])) if subject in sources else card.BOOK_SETTING
        if not source:
            every = False
            continue
        out.append({"kind": "account", "subject": subject, "label": label, "value": value,
                    "source": source, "direction": direction, "search": "accounts"})
    return out, every and bool(out)


# ── 产品钩子（``hooks.pearnly_write_precheck``）──


def check(company, doc_ids, hint=None, assume=None) -> dict:
    """这家公司这批单的判定（共用层 ``write_precheck.api.check``）：按公司记住的分组先落到单据上（同代录预检），再逐张判；本人读不到的
    单不回、也不报存在与否。``hint``：用户说的费用类别（只影响科目建议）。``assume``：CC 引导卡上还没交的暂答
    ``{doc_id: [{kind, subject, value}]}``：方向题按暂答的组判（只在内存里，:func:`document` 的 ``group``），物料题按暂答的那件判
    （:func:`_with_items`，仓库、记费用的科目、新建存货的科目组当场补出，12-22），
    定了才判得出的项一并回；不记、不写。CC 引导卡「只看」那一次（`write_precheck.peek`）连记住的分组也不落到单据上。"""
    from pearnly_core.write_precheck import peek
    from pearnly_cowork.assistant import operator_source
    from pearnly_cowork.companies import rules

    scope.require("intake")
    if str(company or "").startswith(TICKET):
        found, company = _ticket(company, doc_ids)
        if found is not None:
            return found  # 还归不上公司：先问写进哪本账套
    memory = rules.groups(company)
    documents = []
    for name in doc_ids:
        # 入账方式（走库存 / 记费用）带出的项已按预选值先判、挂条件（:func:`document` 的 ``when``），不靠暂答；方向判不出时才靠暂答
        asked = next((row for row in (assume or {}).get(name) or () if isinstance(row, dict) and row.get("kind") == DIRECTION
                      and row.get("value") in operator_source.ENTRY_GROUPS), None)
        try:
            posting = operator_source._settle(name, memory, write=not peek.active()) or None
            judge = lambda: document(name, posting, hint, conversation=True, group=asked["value"] if asked else None)  # noqa: B023, E731
            found = _with_items(judge(), judge, (assume or {}).get(name))
        except (frappe.DoesNotExistError, frappe.PermissionError):
            frappe.db.rollback()
            frappe.clear_messages()
            continue
        found.pop("legacy", None)
        if asked and not any(item.get("kind") == DIRECTION for item in found.get("items") or ()):
            # 方向是这次的暂答：题照旧留在卡上（还没交，不当已定），按它判出来的项排在后面
            found["items"] = [{"kind": DIRECTION, "subject": str(asked["subject"]), "label": str(found.get("party") or ""),
                               "drives": True, "options": [{"code": code} for code in ("purchase", "expense", "sales")]},
                              *(found.get("items") or [])]
        documents.append(found)
    refused = ""
    if _operator_session():
        from pearnly_core.assistant import ledger

        refused = operator_source.unavailable(company, frappe.session.user) \
            or ledger.operator_refusal_of(_session_id())
    if refused:
        # 早先挂着 MR.ERP 公司、选着云端账套的代录对话（12-22 起代录里选不到）：每张都写不了，原因同 ERP 一句；要人选的项不问（答了也录不了）
        documents = [{"doc_id": doc["doc_id"], "ref": doc.get("ref") or "", "party": doc.get("party") or "",
                      "direction": doc.get("direction") or "", "state": card.NOT_WRITABLE, "reason": refused} for doc in documents]
    title = frappe.db.get_value("Cowork Company", company, "title") if company else ""
    return {"company_title": title or "", "documents": documents}


def _with_items(found, judge, answers) -> dict:
    """卡上点了、还没交的物料：把暂答当作这份账套记过的再判一次（`push.choices.assuming`，只在内存里），写账规则自己就会问出库存行的
    仓、记费用那行的科目这些；点过的物料题照原样留在卡上（还是题，不当已定）。没点物料、或按暂答判成写不了 / 在等电脑，照原判定
    （题还在，人能改选；交了以后照现有的说）。"""
    from pearnly_core.express_rules.push import new_item_negallow
    from pearnly_cowork.push import choices as choice_store

    asked = {item["subject"] for item in found.get("items") or () if item.get("kind") == "item"}
    picked = {}
    for row in answers or ():
        if isinstance(row, dict) and row.get("kind") in ("item", new_item_negallow.KIND) and row.get("subject") in asked:
            picked.setdefault(row["kind"], {})[str(row["subject"])] = str(row.get("value") or "")
    if not picked.get("item") or found.get("state") != card.CHECK:
        return found
    with choice_store.assuming(picked):
        after = judge()
    if after.get("state") != card.CHECK:
        return found
    after.pop("effect", None)
    after.pop("planned", None)  # 还有没交的题：写法等交了再说
    rest = {(item.get("kind"), item.get("subject")): item for item in after.get("items") or ()}
    items = []
    for item in found["items"]:
        key = (item.get("kind"), item.get("subject"))
        now = rest.pop(key, None)
        if item.get("kind") == "item" and item.get("subject") in picked["item"]:
            items.append(item)
        elif now is not None:
            items.append(now)
    return {**after, "items": [*items, *rest.values()]}


def _kept_by_book(row) -> bool:
    """这条答案按账套记（写账规则的各类、MR.ERP 菜单与默认值、存货科目组、入账方式）；只管这一张的付款写在票上，不算。"""
    kind = str(row.get("kind") or "")
    return kind in (*CHOICE_KINDS, *MRERP_KINDS, STOCK_GROUP, GOODS_POSTING) and not (kind == PAYMENT and row.get("document"))


def _landing(doc) -> tuple:
    """这张单的答案记在哪 → ``(改投不了的原因或空, 连接, 账套)``：对话里是本对话账套那一处（:func:`_aimed`），不在对话里照票上的。票不改。"""
    before = doc.push_connection, doc.push_account_set
    refused, _moved, _pinned = _aimed(doc)
    after = doc.push_connection, doc.push_account_set
    doc.push_connection, doc.push_account_set = before
    return (refused or {}).get("reason") or "", *after


def _book_places(connection, book) -> list:
    """部门是按哪本选的：对话里是本对话账套在各条连接上的几处（推送时可能换一台电脑那条连接写），不在对话里就是票上那一处。"""
    from pearnly_cowork.assistant import write_scope

    pin = write_scope.pinned() if (getattr(frappe.local, "pearnly_assistant", None) or {}).get("session_id") else None
    if pin and write_scope.is_pin(pin, connection, book):
        return list(pin.get("places") or [(connection, book)])
    return [(connection, book)] if book else []


def remember(company, answers) -> dict:
    """卡片答案（``{doc_id: [{kind, subject, value, label, remember}]}``）按各类现有的记法记下；同一项影响几张单只记一次。
    ``remember`` 为假的不记。对话里记在本对话账套名下（同出题的 :func:`document`，D-201：原来记在票上原来那本名下，下次照样问，编码
    碰巧都有时还把这本的答案写进那本）；票改投不了的（别家公司的、没选账套）按账套记的都不记。只记、不推（待处理里重推见 :func:`resume`，代录由交单那一步录）。"""
    from pearnly_cowork.connections import batch_fields

    from pearnly_cowork.assistant import operator_source
    from pearnly_cowork.history import document_policy, storage
    from pearnly_cowork.push.application import goods_posting
    from pearnly_cowork.push.application import service

    scope.require("intake")
    done, saved, setup = set(), 0, {}
    if str(company or "").startswith(TICKET):
        for name, rows in (answers or {}).items():
            for row in rows or ():
                if isinstance(row, dict) and row.get("kind") == ACCOUNT_SET:
                    _choose_ledger(storage.read(name), str(row.get("value") or "").strip())  # loop-query: LINE 一次只交一张票，账套这一项最多一条
                    saved += 1
        company = _company(company)
        answers = {name: [row for row in rows or () if isinstance(row, dict) and row.get("kind") != ACCOUNT_SET]
                   for name, rows in (answers or {}).items()}
    for name, rows in (answers or {}).items():
        # ``document``：只答给这一张的（现 / 赊例外，主会话 11-05），不记住、只写这张单自己的
        rows = [row for row in rows or () if isinstance(row, dict) and (row.get("remember", True) or row.get("document"))]
        if not rows:
            continue
        doc = storage.read(name)
        refused, connection, book = _landing(doc)
        if refused:  # 按账套记的不记；写在票上的（方向、只管这一张的付款）与停在 Express 中途的框照记
            rows = [row for row in rows if not _kept_by_book(row)]
        choices = []
        for row in rows:
            kind, value = str(row.get("kind") or ""), str(row.get("value") or "").strip()
            once = (kind, str(row.get("subject") or ""))
            if kind == batch_fields.KIND and refused:
                continue  # 此刻说不出是按哪本选的（账套读不出、没选、别家公司的）：不记，之后再问——记了会当成票上那本的（D-210）
            if kind == batch_fields.KIND:
                # 部门（12-15 按批）：写到这一批的票上（已定的改了也一样，只写这一张），不进账套记忆；码在不在主档推送时再核（`express_rules.push.choices.resolve`）
                if value != batch_fields.NONE and (not value or len(value) > 20):
                    frappe.throw(_("cowork.choice.invalid"))
                saved += storage.set_push_department([doc.name], value, _book_places(connection, book))  # loop-query: 一张卡里的票，几张到几十张
                continue
            if row.get("document") and not (kind in CHOICE_KINDS and kind != PAYMENT and _per_document_party(row.get("subject"))):
                # 归类键本来就只管这一张的（没读到供应商的科目、定不了抵不抵的税额）走下面照原键记；现 / 赊写在票上
                if kind != PAYMENT:
                    frappe.throw(_("cowork.choice.invalid"))
                saved += _set_document_payment(doc, value)
                continue
            if kind == OPERATOR_DIALOG:
                stop = _dialog_stop(doc)  # loop-query: 只有答了中途框的那张才读它的推送记录，一张单一次
                if not stop or str(row.get("subject") or "").strip().lower() != stop["digest"]:
                    continue  # 这张没停在这个框上（批里别的单的答案）：跳过、不拒
                key = (*once, stop["connection"], stop["account_set"])
                if key not in done:
                    done.add(key)
                    saved += _remember_dialog(stop, value, str(row.get("label") or ""))  # loop-query: 同一份账套同一个框只记一次
                continue
            if kind == OPERATOR_FORM:
                stop = _menu_stop(doc)
                if not stop or str(row.get("subject") or "").strip().upper() != stop["doc_type"]:
                    # 这张没停在子菜单、或停的不是这种单（旧前端把同一份答案带给批里每一张）：不是这张的，跳过、不拒、不占「记过」
                    continue
                key = (*once, stop.get("connection"), stop.get("account_set"))
                if key not in done:
                    done.add(key)
                    saved += _remember_menu(stop, row.get("subject"), value, str(row.get("label") or ""))
                continue
            if kind == "party" and _per_document_party(row.get("subject")):
                # 同税号几个对方档（12-14 每批必选、不记忆）：一题答完逐张记在每张票自己的键上，不进账套记忆、不跨批；
                # 这张不属于这一题（别的编号 / 别的对方）就跳过
                own = _document_party(doc, row.get("subject"))
                if own:
                    choices.append({"kind": kind, "subject": own, "value": row.get("value"), "label": row.get("label")})
                continue
            if kind in CHOICE_KINDS:
                key = (*once, connection, book)
                if key not in done:
                    done.add(key)
                    choices.append({key_: row.get(key_) for key_ in ("kind", "subject", "value", "label")})
                continue
            if kind in MRERP_KINDS:
                key = (*once, connection, book)
                if key not in done:
                    done.add(key)
                    setup.setdefault((connection, book, str(_fields(doc).get("direction") or "")),
                                     []).append({key_: row.get(key_) for key_ in ("kind", "subject", "value")})
                continue
            if kind == STOCK_GROUP:
                key = (kind, connection, book)
                if key not in done:
                    done.add(key)
                    from pearnly_cowork.connections import service as connections

                    connections.choose_stock_acc_group(connection, book, value)  # 不是合格的组照抛
                    saved += 1
                continue
            if kind == DIRECTION:
                operator_source.regroup(company, name, value)  # 每张单都改方向；按公司记住同一对方
                saved += 1
                continue
            if once in done:
                continue
            done.add(once)
            if kind == DOCUMENT_POLICY:
                document_policy.choose(name, value)
            elif kind == GOODS_POSTING:
                goods_posting.choose(name, value, connection or None, book or None)
            elif kind == CURRENT_BOOK:
                _choose_book(doc, value)
            else:
                frappe.throw(_("connection.config_invalid"))
            saved += 1
        if choices:
            saved += int(service.save_choices(name, connection, book or None,
                                              json.dumps(choices, ensure_ascii=False)).get("saved") or 0)
    if setup:
        # MR.ERP 的导入菜单 / 主档默认值：按这份账套记一次、大家共用（同待处理页当场选、网页推送前的弹窗）；只收此刻问的、值在选项里
        from pearnly_cowork.assistant.guided import push_setup

        for (place, account_set, direction), rows in setup.items():
            saved += push_setup.remember(place, account_set, direction or None, rows)  # loop-query: 一张卡涉及的账套，通常一份
    return {"saved": saved}


def _session_id() -> str:
    """此刻的对话号；不在对话里回空串。"""
    return str((getattr(getattr(frappe, "local", None), "pearnly_assistant", None) or {}).get("session_id") or "")


def _operator_session() -> bool:
    """此刻在代录对话里（会话挂着代录任务，同共用引擎 `assistant.guide.run._conversation` 认模式的判据）。"""
    session = _session_id()
    return bool(session) and bool(frappe.db.get_value("Pearnly Assistant Session", {"session_id": session}, "operator_task"))


def _per_document_party(subject) -> bool:
    """对方档答案的键是一批里并题的键（``|grp:``）或这张票自己的键（``|doc:``）：要逐张落。"""
    from pearnly_core.express_rules.push import choices as choice_rules

    text = str(subject or "")
    return f"|{choice_rules.MARK_GROUP}" in text or choice_rules.is_document_subject(text)


def _document_party(doc, subject) -> str:
    """这张票该记的对方档键（`choices.party_document_subject`）：答案的键是这张票所在那一题、或就是这张票自己的键时回它，否则回空。"""
    from pearnly_core.express_rules.push import choices as choice_rules

    direction = "sales" if str(subject or "").startswith("sales|") else "purchase"
    fields = _fields(doc)
    own = choice_rules.party_document_subject(fields, direction)
    return own if subject in (own, choice_rules.party_group_subject(fields, direction)) else ""


def _fields(doc) -> dict:
    from pearnly_core.express_rules.contracts.history import primary_page_fields
    from pearnly_core.express_rules.push.choices import ticket_fields

    return ticket_fields(primary_page_fields(json.loads(doc.pages or "[]")), doc.name)


def _company_of(doc) -> str:
    """这张票归哪家公司主档（同待处理：推送去向的账套 → 买方 → 卖方税号，`companies.pending.company_for`）；归不上回空串。"""
    from pearnly_cowork.companies import pending

    return str(pending.company_for(_row(doc)) or "")


def line_ticket(history, finished=False) -> dict:
    """LINE 识别完、出卡前问这张票的题（`line.ask`，用户 11-19）：交给共用出题器的「公司」与每题开头那行（对方 · 单据号）。
    归得上公司主档（:func:`_company_of`）回那家；归不上、但推送去向的连接上有能写这张票的账套：回 ``ticket:<单号>``，判定先问「写进
    哪本账套」（:func:`_ticket`），选了按那本建 / 认公司主档再问剩下的（主会话 11-19：不能有 LINE 问不了）；一本可选的都没有回
    ``refused``（一句事实，不出卡）。票面推之前一定会停的（借项 / 贷项单、外币、日期不合理、缺总额 / 单号 / 日期、金额不闭合：
    `service.face_stop`，与推送同一判据，12-22）一开始就回 ``hold``（那句现有原因）：不出题，直接出不带「保存」的卡。``finished``：题都问完、要出卡时再判一次，写不进又没得选（账套里一个合格的存货科目组都没有，
    11-19）回 ``hold``（那句现有原因：写在卡底、卡上不放「保存」）；这张的现 / 赊已定（答过的、这家记住的、这张单上人定的）回
    ``payment``（卡上的付款方式照它写，票面写明的不在此列）；票面税额并进成本的回 ``vat_expensed``；判定出了写账件的回 ``effect``（会怎么写进 Express，`express_rules.push.effect`）。LINE 域只经这一个函数用到助手域（`architecture.md` 的
    line → assistant）。"""
    from pearnly_core.express_rules.contracts.history import primary_page_fields
    from pearnly_cowork.history import storage
    from pearnly_cowork.push import export_facts
    from pearnly_cowork.push.application import service

    scope.require("intake")
    doc = storage.read(history)
    fields = primary_page_fields(json.loads(doc.pages or "[]")) or {}
    number = str(fields.get("invoice_number") or getattr(doc, "invoice_no", "") or "")
    heading = " · ".join(part for part in (_party(doc, fields), number) if part)
    stopped = service.face_stop(doc)
    if stopped:
        return {"company": "", "heading": heading, "hold": str(export_facts.reason_text(stopped))}
    company = _company_of(doc)
    if finished:
        found = document(history)
        held = found.get("state") == card.NOT_WRITABLE and found.get("reason_code") == stock_acc_group.REASON_ACC_GROUP_MISSING
        payment = next((str(item["value"]) for item in reversed(found.get("items") or ())
                        if item.get("kind") == PAYMENT and card.state_of(item) == card.DECIDED), "")
        from pearnly_cowork.push.application import service

        # 票面税额并进成本的：卡上写要记的税额（12-23，原来照票面写 7.00、写进去 0）
        expensed = service.expensed_vat_reader()(doc, fields, found.get("direction") or str(fields.get("direction") or ""))
        return {"company": company, "heading": heading, **({"vat_expensed": True} if expensed else {}), **({"hold": str(found.get("reason") or "")} if held else {}),
                **({"payment": payment} if payment else {}), **({"effect": found["effect"]} if found.get("effect") else {})}
    if company:
        return {"company": company, "heading": heading}
    options = _ledger_options(doc)
    if not options:
        return {"company": "", "heading": heading, "refused": str(_("cowork.company.not_in_catalog"))}
    chosen = _chosen_ledger(doc, options)
    if chosen:
        # 上传前在 LINE 里选定的那本（票上的推送去向）就在可写的账套里：它就是定值（12-01「写账带明确账套」、LINE 账套必选），
        # 不再问「写进哪本」——按它建 / 认公司主档（同选了这本的记答 :func:`_choose_ledger`，不改投），换回认出的公司接着判剩下的
        # （主会话 12-18：真机识别后把同一家的几本重列再问一次）。票上买方是不是这家不核（12-17「Express 不拦我们不拦」）
        # 建不成（本人没有公司写权限、主档数到上限等）：撤回这一步、退回原来那一问，不让 LINE 这一轮整段判不了（代码审查 12-18）
        frappe.db.savepoint(LINE_LEDGER_SAVEPOINT)
        try:
            _choose_ledger(doc, chosen)
        except (frappe.PermissionError, frappe.ValidationError):
            frappe.db.rollback(save_point=LINE_LEDGER_SAVEPOINT)
            frappe.clear_messages()
        else:
            frappe.db.commit()  # 之后的判定 `document()` 先查没提交的写（`snapshot.require_clean`）；同 ERP 出题前先提交
            company = _company_of(doc)
            if company:
                return {"company": company, "heading": heading}
    return {"company": TICKET + doc.name, "heading": heading}


LINE_LEDGER_SAVEPOINT = "line_chosen_ledger"


def _chosen_ledger(doc, options) -> str:
    """票上的推送去向（上传前选定的那本）在 :func:`_ledger_options` 里时回它的编码，不在（没选、那本不可写 / 认不出公司身份）回空串。
    `_ledger_options` 把认出的那本排第一，只看第一项。"""
    from pearnly_core.express_rules.targets.identity import normalize_express_account_key

    wanted = str(getattr(doc, "push_account_set", "") or "")
    if not wanted or not options:
        return ""
    first = str(options[0]["code"] or "")
    keys = {wanted.casefold(), normalize_express_account_key(wanted).casefold()}
    return first if {first.casefold(), normalize_express_account_key(first).casefold()} & keys else ""


def _ledger_options(doc) -> list:
    """归不上公司的票可写进的账套 ``[{code, name}]``：推送去向那条连接（本人能用的）目录里能建主档的账套（同 CC 选公司弹窗
    `companies.service.create` 的判据）；推送去向那本认得出公司身份时只列同一家的各本（各年度），这本排第一。最多 ``SMALL_LIST`` 本。"""
    from pearnly_core.express_rules.targets.identity import normalize_express_account_key
    from pearnly_cowork.companies import identity, service as companies

    connection = str(getattr(doc, "push_connection", "") or "")
    usable = {row["name"]: row["adapter"] for row in companies.usable_connections()}
    if connection not in usable:
        return []
    adapter = usable[connection]

    def key_of(value):
        return (normalize_express_account_key(value) if adapter == "express" else str(value or "")).casefold()

    rows = [row for row in companies.facts(connection).get("account_sets") or ()
            if isinstance(row, dict) and identity.usable(adapter, row) and identity.company_identity(adapter, connection, row)]
    wanted = key_of(getattr(doc, "push_account_set", ""))
    current = next((row for row in rows if key_of(row.get("source_id")) == wanted), None)
    if current:
        mine = identity.company_identity(adapter, connection, current)["key"]
        rows = [row for row in rows if identity.company_identity(adapter, connection, row)["key"] == mine]
    rows.sort(key=lambda row: key_of(row.get("source_id")) != wanted)
    books = [identity.book(adapter, connection, row) for row in rows[:card.SMALL_LIST]]
    return [{"code": book["key"], "name": book.get("label") or book["key"]} for book in books]


def _company(company) -> str:
    """``ticket:<单号>`` → 这张票此刻认出的公司（选了账套、建了主档之后）；不是这种写法原样回。"""
    from pearnly_cowork.history import storage

    text = str(company or "")
    if not text.startswith(TICKET):
        return text
    return _company_of(storage.read(text[len(TICKET):])) or text


def _ticket(company, doc_ids):
    """``check`` 收到 ``ticket:<单号>``：认得出公司了回 (None, 那家)，照常判；还归不上回 (只问「写进哪本账套」的结果, 原样)。
    只认这一张（别的单号不回，同本人读不到的单）。"""
    from pearnly_cowork.history import storage

    name = company[len(TICKET):]
    found = _company(company)
    if found != company:
        return None, found
    if name not in [str(doc_id) for doc_id in doc_ids or ()]:
        return {"company_title": "", "documents": []}, company
    doc = storage.read(name)
    base = {"doc_id": doc.name, "ref": str(getattr(doc, "invoice_no", "") or ""), "party": _party(doc, {}),
            "state": card.CHECK, "items": []}
    options = _ledger_options(doc)
    if options:
        base["items"].append({"kind": ACCOUNT_SET, "subject": doc.name[:card.SUBJECT_MAX], "value": "",
                              "source": "", "options": options})
    return {"company_title": "", "documents": [base]}, company


def _choose_ledger(doc, value) -> None:
    """归不上公司的票选了写进哪本账套：按这本建公司主档（已有就认现有的，同 CC 选公司弹窗「选即建」`companies.service.create`），
    选的不是推送去向那本就改投（同待选账套 :func:`_choose_book`），不推。值须是 :func:`_ledger_options` 里的。"""
    from pearnly_cowork.companies import service as companies
    from pearnly_cowork.history import push_state

    if value not in {option["code"] for option in _ledger_options(doc)}:
        frappe.throw(_("cowork.choice.invalid"))
    companies.create(doc.push_connection, value)
    companies.forget_cache()  # 刚建的主档：同一请求里重判要认得出
    if value.casefold() != str(doc.push_account_set or "").casefold():
        push_state.retarget(doc.name, doc.push_connection, value)


def _choose_book(doc, value) -> None:
    """待选账套选了一份：多份同期时这家公司记住现用的那份（同待处理页「选账套」`pending_api.push_to_account_set` 记的那条）；
    这张单的去向换成选的这份，不推。"""
    from pearnly_cowork.assistant import pending_api
    from pearnly_cowork.companies import pending
    from pearnly_cowork.history import push_state

    row = _row(doc)
    picked = pending.account_set_pick(row, value)
    if not picked:
        frappe.throw(_("cowork.choice.invalid"))
    found = pending.current_book_choice(row, picked["key"])
    if found:
        pending_api._remember(found)
    push_state.retarget(doc.name, doc.push_connection, picked["key"])


def _withdrawn(doc) -> bool:
    """这张票最近一次推送被人撤回了、之后没再推过：答完题不替他重推，要推由人再点（同 ERP，D-172）。撤回时票上的原因一起清空，已不是「待选」：
    这时还答得到题的是撤回以前打开的页面，隔多久都一样。撤回以后又推过、停在别的原因上的（票上有原因）照推。"""
    from pearnly_cowork.push.native import service as ledger

    if doc.get("last_push_status") or doc.get("last_push_reason"):
        return False
    return bool(ledger.taken_back(doc.name))


def resume(company, doc_ids) -> list:
    """待处理里停着等人定的单，记下答案后按原来的写入路径重推（同待处理页「当场选」`pending_api.answer`）；归代录的、已推出去 /
    在途的不动，答题途中被人撤回了的也不动（:func:`_withdrawn`）。在 CC 对话里不推（B1：写入只走计划，共用层同样不调这里）。"""
    from pearnly_cowork.assistant import pending_api, tools
    from pearnly_cowork.history import storage
    from pearnly_cowork.push.application import service

    scope.require("intake")
    if (getattr(frappe.local, "pearnly_assistant", None) or {}).get("session_id"):
        return []
    results = []
    for name in doc_ids:
        doc = storage.read(name)
        if str(doc.get("last_push_status") or "") in ("success", "pending") or service.operator_owned(doc) or _withdrawn(doc):
            continue
        result = tools._push_one(name, route_device=pending_api._reader(name, doc.push_connection))
        frappe.db.commit()
        results.append({"doc_id": name, "status": str(result.get("status") or ""),
                        "reason": str(result.get("reason") or "")[:300]})
    return results
