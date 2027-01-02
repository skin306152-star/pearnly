"""ERP 页面的 Express 入口：单据上看写进 Express 的情况、要人拿主意的项在这里选一次（ADR-025）、管理员手动发起主档与库存同步
（后台落库）。

权限都在服务端：看单据要有这类单据的查看权与这家公司；选、再写一次要有开单权；同步只给管理员。选的值只认这份账套里有的
（主档、科目表、部门、存货科目组），选过记在这家公司名下（`choices`），之后同类自动套用。
"""
import json

import frappe
from frappe import _

from pearnly_core.cc_desktop import jobs
from pearnly_core.cc_desktop.wire import ack_rules, unknown_rules
from pearnly_core.express_rules.push import book_questions, choices as choice_rules, new_item_negallow, reuse, written_notes
from pearnly_core.write_precheck import choice_pages, contracts as card, remembered

from pearnly_erp_portal.access import guard
from pearnly_erp_portal.express import book_choice, choices, contracts, conversation, facts, item_codes, masters, pending, pos_day, prepare, push, stock_keep, target, waiting, withdraw as withdrawing
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.mrerp import choices as mrerp_choices, contracts as mrerp_contracts, items as mrerp_items, push as mrerp_push

CAPABILITIES = {push.SALES: ("sales.read", "sales.write"), push.PURCHASE: ("purchase.read", "purchase.write"),
                push.STOCK: ("stock.read", "stock.write"), push.POS_DAY: ("cashier.read", "cashier.write"),
                push.COUNT: ("count.read", "count.write")}
FIXED = {"payment": choice_rules.PAYMENT_VALUES, "vat": choice_rules.VAT_VALUES}


@frappe.whitelist(methods=["POST"])
def sync_company(company):
    """公司页「同步 Express」：只发起读取并排后台任务，立刻回（落库在后台，做完推给本人，见 `masters.start`）。"""
    guard.require("team.manage")  # 只给管理员（ADMIN_CAPABILITIES）
    if not isinstance(company, str) or not frappe.db.exists(masters.COMPANY, company):
        frappe.throw(_("Company not found"), frappe.DoesNotExistError)
    return masters.start(company)


@frappe.whitelist(methods=["POST"])
def choose_masters_book(company, key):
    """公司页：同期几份账套时选主档同步读哪一份（`masters.choose_book`，与写单同一份记忆）。"""
    guard.require("team.manage")
    if not isinstance(company, str) or not frappe.db.exists(masters.COMPANY, company):
        frappe.throw(_("Company not found"), frappe.DoesNotExistError)
    return masters.choose_book(company, str(key or ""))


def _document(doctype, name, write=False):
    if doctype not in CAPABILITIES or not isinstance(name, str):
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    guard.require(CAPABILITIES[doctype][1 if write else 0])
    fields = ["name", "status", "ledger_state", "ledger_docnum", "ledger_reason", "ledger_needed", "ledger_job",
              "ledger_book", "ledger_book_from", "ledger_target"]
    if doctype == push.STOCK:
        fields += ["ledger_void_state", "ledger_void_reason", "ledger_void_job"]  # 作废原单（B 段 ①，先只开出入库单）
    if doctype == push.POS_DAY:
        fields += ["vat_whole_document"]  # 按账套设置整张计税（主会话 10-26）：Express 弹窗标明
    from pearnly_erp_portal.express import pending

    day = pending.KINDS[doctype].date if doctype in pending.KINDS else ""
    mine = guard.scope_filters(doctype)  # 只看自己的（用户 12-15）：别人的单按没有权限拒绝，看、选、再写、标处理同一道
    row = frappe.db.get_value(doctype, name, list(dict.fromkeys(fields + ([day] if day else []) + list(mine))), as_dict=True)
    if row and any(row.get(field) != person for field, person in mine.items()):
        row = None
    if row:
        row.company = push.company_of(doctype, name)   # 出入库单没有公司栏，按仓库的公司
        row.day = str(row.get(day) or "")[:10] if day else ""   # 单据日期（「没有账套」那句要说出这天）
    if not row or row.company not in companies.allowed_companies():
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    return row


def _require_enabled(row):
    """选、再写一次、标手工处理都要这家公司还勾着「接 Express」：断开优先，断开后不再写（`push.detach`）。"""
    if not push.enabled(row.company):
        frappe.throw(_("Not Permitted"), frappe.PermissionError)


LEDGER_EXPRESS, LEDGER_MRERP = "express", mrerp_contracts.LEDGER_MRERP


def doc_ledger(row) -> str:
    """单据账本弹窗按哪本账：这家公司账本是 MR.ERP（`mrerp.push.handles`：开关开着、公司选了 MR.ERP 账套）回 ``mrerp``，其余
    ``express``。公司接入第 3 批加「账本来源」字段后只改这一处。"""
    if _mrerp_unknown(row):
        return LEDGER_MRERP  # 结果停在 MR.ERP 那边：公司后来改接 Express、断开了，也按 MR.ERP 问人核对、记结果（D-182）
    target = row.get("ledger_target") or ""
    if target == LEDGER_MRERP and row.get("ledger_state") in (contracts.WRITTEN, contracts.MISMATCH):
        return LEDGER_MRERP  # 已写进 MR.ERP 的（含写进去了、核对不一致的）：单号是 MR.ERP 的，不随公司改接改名
    if target == LEDGER_MRERP or (not target and mrerp_push.handles(row.company)):
        return LEDGER_MRERP if mrerp_push.handles(row.company) else LEDGER_EXPRESS
    return LEDGER_EXPRESS


def mrerp_label(item) -> str:
    """MR.ERP 要人选的一项（导入菜单按单据类型、默认值按主档字段）的名字，单据弹窗、题目、CC「记住的选择」同一份（`remembered.mrerp_terms`）。"""
    return " · ".join(_(term) for term in remembered.mrerp_terms(item["kind"], item["subject"])) or _("mrerp.default.title" if item["kind"] == mrerp_choices.DEFAULT else "mrerp.menu.title")


def _mrerp_view(doctype, row):
    """账本是 MR.ERP 的单：同一个弹窗的出口——停在要人选导入菜单 / 默认值的选一次（`mrerp.push.answer`），失败 / 停下的再推
    （`mrerp.push.send`，人点的、清被踢标记）；结果不明的不再推（可能已写进 MR.ERP）；已写入、排队中、正在导入的只看。"""
    reason = str(row.ledger_reason or "")
    # 导入菜单 / 默认值写 MR.ERP 的项目名；同期两本选哪本（`mrerp.catalog.pick`）同 Express 那项，标签是公司名
    # 新物料的单位那一题自带品名与上下文（`mrerp.push.new_units_of`）
    needed = [dict(item, label=mrerp_label(item))
              if item["kind"] in (mrerp_choices.MENU, mrerp_choices.DEFAULT) else item
              for item in mrerp_items.with_options(row.company, _needed(row))] if row.ledger_state == contracts.HELD and reason == mrerp_contracts.CHOICE else []
    writer = guard.has(CAPABILITIES[doctype][1])
    # 是不是在等选过的那本账套回来（`mrerp.push.awaits_chosen`）
    waits = {"ledger_awaits_set": frappe.db.get_value(doctype, row.name, "ledger_awaits_set")} if reason == mrerp_contracts.CHOICE else {}
    from pearnly_erp_portal.mrerp import catalog  # 公司接入一侧：用到时导入（同 `mrerp.push`）

    return {"ledger": LEDGER_MRERP, "state": row.ledger_state or "", "docnum": row.ledger_docnum or "", "reason": reason,
            # 页面的最后一档说法（同单据页 `reason_label`）：MR.ERP 回报的「码; 原文」没有词条时照旧给原文
            "reason_label": pending.reason_label(row.ledger_state, reason) if reason else "",
            # 「没有账套」说出日期与这家各年度账套的期间（同 Express 那句的写法）
            "reason_text": catalog.no_book_text(row.company, row.day)
            if reason == contracts.NO_BOOK and row.get("day") else "",
            "void": "", "needed": needed, "can_answer": bool(needed) and writer,
            "can_retry": _mrerp_retryable(row) and not needed and writer, "can_mark_handled": False,
            # 结果不明（可能已写进 MR.ERP）：不再推，人去 MR.ERP 核对后在这里记下（:func:`resolve_unknown`）
            "can_check": _mrerp_unknown(row) and writer, "can_skip_vat": _vat_missing(doctype, row),
            # 停在「没有账套」、等选过的那本回来的能撤回：人已在 MR.ERP 手工录过的，账套补上后不再写（D-174）
            "can_withdraw": mrerp_push.can_take_back({**row, **waits}) and writer, "withdrawing": False,
            "vat_whole": False, "waiting": ""}


def _mrerp_unknown(row) -> bool:
    return row.get("ledger_state") == contracts.HELD and str(row.get("ledger_reason") or "").startswith(mrerp_contracts.UNKNOWN)


def _mrerp_retryable(row) -> bool:
    reason = str(row.ledger_reason or "")
    # 停在要人选、却已经没有要选的（别处刚选过、主档刚读回）：能再推，不留成死路
    return row.ledger_state in (contracts.FAILED, contracts.HELD) and (reason != mrerp_contracts.CHOICE or not _needed(row)) \
        and not reason.startswith(mrerp_contracts.UNKNOWN)


def _needed(row):
    try:
        needed = json.loads(row.ledger_needed or "[]")
    except ValueError:
        needed = []
    return [_books_now(row, item) for item in needed if isinstance(item, dict) and item.get("kind") and item.get("subject")]  # loop-query: 一张单至多一道账套题


def _books_now(row, item) -> dict:
    return book_choice.as_of_now(row.company, row.day, item) if item["kind"] == choices.ACCOUNT_SET and row.get("day") else item


# 选它还要填一个数的选项 → 名称词条（共用层术语表，同引导卡）
ENTRY_NAMES = {"factor": "guide.option.unit.factor", "given": "guide.option.cost_basis.given"}


SAME_NAME = "name"   # 选项的 ``hint``：因为同名而推荐，不是按历史（`precheck._option` 不写「按历史」那句）


def _options(item, data):
    """一项能选的值：写账规则给了就用给的，没给的（存货、费用科目、部门）从这份账套的主档里取。"""
    if item.get("options"):
        options = item["options"]
        if item["kind"] == "party":
            # 票面读出的分店（归类键第 3 段）：同税号的档里有这个分店的就只列这个分店的
            wanted = (str(item.get("subject") or "").split("|") + ["", "", ""])[2]
            options = [row for row in options if row.get("branch") == wanted] or options
        # 写账规则只给编码的固定选项（现购 / 赊购、权责发生制…）名称留空：各入口按类翻成人话（网页 `EXPRESS_OPTIONS`、CC
        # `operator-words` / 引导 `guide.option.<类>.<码>`）；拿编码填名称会让 CC 显示成「accrual accrual」（12-15）
        # 选它还要填一个数的（填换算、填单位成本）带上名称：代录开始卡没有这几个词（12-22）
        rows = [{"code": str(row.get("code") or ""),
                 "name": str(row.get("name") or (_(ENTRY_NAMES[row["code"]]) if row.get("entry") else "")),
                 **({"branch": row["branch"]} if row.get("branch") else {}),
                 **({"entry": row["entry"]} if row.get("entry") else {}),
                 **({"note": row["note"]} if row.get("note") else {}),
                 **({"hint": True} if row.get("hint") else {})} for row in options]
        if item["kind"] == "party" and not item.get("existing_only"):
            rows.append({"code": choice_rules.NEW, "name": ""})
        return rows
    kind = item["kind"]
    if kind == "party" and item.get("missing"):
        # 没读到客户、散客的题：客户多时题上只带搜索，能选的是整份客户表加现金客户（12-23）
        return [{"code": row["code"], "name": row["name"]} for row in choice_rules.customer_options(
            [row for row in facts.reported(data).get("reported_customers") or [] if row.get("code")])]
    # 一批单一起判定时同一份账套同一类的选项只整理一次（整份科目表、物料目录各几千条）
    rows = list(reuse.once(("erp_options", id(data), kind, choice_rules.item_range(item) if kind == "item" else "",
                            item["subject"] if kind in ("account", "receipt", "refund") else ""),
                           lambda: (data, _reported_options(item, data)))[1])
    first = item.get("first") or ()
    if not first:
        return rows
    # 单上挂的物料早被改写成另一件的题（D-271）：同名的那件标推荐，和单上原来那件一起排最前
    ahead = [{**row, **({"hint": SAME_NAME} if code == item.get("same") else {})} for code in first for row in rows if row["code"] == code]
    return [*ahead, *(row for row in rows if row["code"] not in first)]


def _reported_options(item, data):
    reported = facts.reported(data)
    accounts = reported.get("reported_accounts") or []
    # 收银日汇总非现金付款方式的收款科目（kind receipt）、收银退货单的退货科目（kind refund）也是从这份账套的科目表里选
    source = {"item": choice_rules.items_in(reported.get("reported_products"), choice_rules.item_range(item)),
              "account": accounts, "receipt": accounts, "refund": accounts,
              "department": reported.get("reported_departments") or []}.get(item["kind"])
    if source is None:
        return [{"code": code, "name": ""} for code in FIXED.get(item["kind"], ())]
    if item["kind"] in ("account", "receipt", "refund"):
        source = facts.accounts_first(source, item["subject"])
    rows = [{"code": str(row.get("code") or ""), "name": str(row.get("name") or "")} for row in source]
    if item["kind"] == "item":
        rows.append({"code": choice_rules.NEW, "name": ""})
    return rows


def _party_blocked(doctype, row, job):
    """电脑拦下、要在 ERP 里选一次才能再写的（转人工）：对方档（疑似重复 / 同税号分店认不准）、新建库存品的存货科目组、
    赊购单服务品的进项税口径、散客记哪个客户。
    回要人选的那一项；其余情形回 []（只能「重试」）。"""
    code = ack_rules.error_code(job["reason"]) if job and job["status"] == "manual" else ""
    if code in prepare.PARTY_CODES:
        needed = prepare.party_needed(push.document(doctype, row.name), push._company(row.company))
    elif code in prepare.GROUP_CODES:
        if doctype in (push.STOCK, push.COUNT):
            # 库存单里新建的存货判不出存货科目（多仓闭环 P3x）：按这张单的日期用的那份账套问存货科目组
            body = push.document(doctype, row.name)
            needed = prepare.book_group_needed(push._company(row.company), body["date"], body.get(contracts.CONVERSATION_BOOK))
        else:
            needed = prepare.group_needed(push.document(doctype, row.name), push._company(row.company))
    elif code in prepare.UNIT_CODES:
        needed = prepare.units_asked(push.prepare_only(doctype, row.name))
    elif code in prepare.WALK_IN_CODES:
        needed = prepare.walk_in_asked(push.prepare_only(doctype, row.name))
    elif code in prepare.SERVICE_VAT_CODES:
        needed = prepare.service_vat_needed(push.document(doctype, row.name), push._company(row.company))
    else:
        return []
    return _unanswered(row, job, needed)


def _unanswered(row, job, needed) -> list:
    """被拦那几项里还要人答的（问一次记住，11-26）：这张单停下**之后**已经答过、答的仍是这一项能选的值的不再出题——单据照
    「再写一次」（:func:`retry`，CC 直写 `cc_tools._route` 同一个出口）按记住的值重新准备一件，由新的写账结果说话；原来那件的
    停下原因照旧留着，被新的一件替换（``replaced``）时才不算数，不靠清原因放行。答在停下之前的（带着它写过、仍被拦）照旧问，
    当前值不预填：预填了写入计划会照它放行，这里却仍判要答，直写就停在原地（11-26 真机 PE2569-000021 选了存货科目组反复追问）。"""
    stopped = frappe.db.get_value(jobs.JOB, job["job"], "modified") if needed and job else None
    if not stopped:
        return needed
    data = facts.load(row.get("ledger_book")) if row.get("ledger_book") else None
    still = []
    for item in needed:
        value, at = choices.answered(row.company, item["kind"], item["subject"], row.get("ledger_book") or "")  # loop-query: 被拦的只有一两项（对方档 / 存货组 / 服务口径），有界
        if value and at and at > stopped and value in {option["code"] for option in _options(item, data)}:
            continue
        still.append(item)
    return still


def blocked_needed(doctype, name) -> list:
    """这张单上次被电脑拦下、要在 ERP 里选一次才能再写的那一项（:func:`_party_blocked`：对方档、新建库存品的存货科目组、服务品进项
    税口径）；不是这种停法回 []。单据页、开始前确认卡片（`precheck.collect_document`）、代录中途那张卡同一个出口（11-16 真机 H5：
    代录对话里只给「重试」）。只读。"""
    row = frappe.db.get_value(doctype, name, ["name", "ledger_job", "ledger_book"], as_dict=True)
    job = jobs.find_by_name(row.ledger_job) if row and row.get("ledger_job") else None
    if not job:
        return []
    row.company = push.company_of(doctype, name)   # 出入库、盘点单没有公司栏，按仓库的公司（同 :func:`_document`）
    return _party_blocked(doctype, row, job)


def _state_only(row) -> dict:
    """只看状态、单号与原因，不给选、再写一次、标处理。"""
    from pearnly_erp_portal.express import pending

    return {"state": row.ledger_state or "", "docnum": row.ledger_docnum or "", "reason": row.ledger_reason or "",
            "reason_label": pending.known_label(row.ledger_reason),
            "void": row.get("ledger_void_state") or "", "needed": [], "can_answer": False, "can_retry": False,
            "can_mark_handled": False, "vat_whole": bool(row.get("vat_whole_document")), "waiting": ""}


def _own_receipt_day(name) -> dict:
    """只看自己小票的收银员在自己小票上点「Express」：那张日汇总只给状态（同小票列表「Express」一栏），不能处理；里面没有本人的
    小票、公司不在本人可见公司里的按没有权限拒绝。"""
    guard.require(CAPABILITIES[push.POS_DAY][0])
    row = frappe.db.get_value(push.POS_DAY, name, ["name", "company", "ledger_state", "ledger_docnum", "ledger_reason", "ledger_target",
                                                   "vat_whole_document"], as_dict=True) if isinstance(name, str) and name else None
    doctype = pos_day.SALE
    if not row or row.company not in companies.allowed_companies() or not frappe.db.exists(
            doctype, {"express_summary": name, **guard.scope_filters(doctype)}):
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    return {**_state_only(row), "ledger": doc_ledger(row)}


def _view(doctype, row):
    from pearnly_erp_portal.express import pending

    if doc_ledger(row) == LEDGER_MRERP:
        return _mrerp_view(doctype, row)
    if not push.enabled(row.company):
        # 断开了：已断开的照实写；断开前就结果不明的不再交给电脑，仍要人核对后记下（12-24；原来说先去核对却没有地方记）
        last = row.ledger_void_job if row.get("ledger_void_state") else row.ledger_job  # 作废了的看「照 Express 原生作废」那一件
        job = jobs.find_by_name(last) if last else None
        return {**_state_only(row), "can_check": bool(job and jobs.unknown(job)) and guard.has(CAPABILITIES[doctype][1])}
    data = facts.load(row.ledger_book) if row.ledger_book else None
    job = jobs.find_by_name(row.ledger_job) if row.ledger_job else None
    blocked = _party_blocked(doctype, row, job)
    needed = [{**item, "options": _options(item, data)} for item in (blocked or _needed(row))] \
        if row.ledger_state == contracts.HELD and row.get("ledger_target") != LEDGER_MRERP else []  # 到这里公司接的是 Express：MR.ERP 的旧题不再给选
    if needed:
        # 「选一次」的默认值与推荐排序同判定卡的预选（`precheck.recommended`，12-04；原来只有写账规则原样的 ``current``）
        from pearnly_erp_portal.express import precheck as write_precheck

        needed = write_precheck.recommended(doctype, row.name, row.company, needed, data)
    if row.get("ledger_void_state"):
        # 已写进 Express、又在 ERP 作废的：看作废那一件（转人工的能重试，电脑重核原单再作废）
        void_job = jobs.find_by_name(row.ledger_void_job) if row.ledger_void_job else None
        asks = _asks(void_job)
        return {"state": row.ledger_state or "", "docnum": row.ledger_docnum or "", "reason": row.ledger_void_reason or "",
                "reason_label": pending.known_label(row.ledger_void_reason),
                "void": row.ledger_void_state, "needed": [], "can_answer": False,
                "can_retry": bool(void_job and void_job["status"] == "manual" and not asks) and guard.has(CAPABILITIES[doctype][1]),
                "can_check": asks and guard.has(CAPABILITIES[doctype][1]),
                # 作废那一件排队中、此刻在等 Express 关闭（同下）
                "waiting": waiting.of_job(row.ledger_void_state, row.ledger_void_job)}
    stuck, asks = _pos_stuck(doctype, row, job), _asks(job)
    writer = guard.has(CAPABILITIES[doctype][1])
    pulled = withdrawing.shown(doctype, row, job)
    return {"state": row.ledger_state or "", "docnum": row.ledger_docnum or "", "reason": row.ledger_reason or "",
            # 原因的四语说法（认不出的空，页面不露原文，`pending.known_label`，12-03 NLT）
            "reason_label": pending.known_label(row.ledger_reason),
            # 「没有账套」说出日期与已连接各本的期间（用户 11-14）；单上记的本对话账套没连接时照实说那本（每分钟再看，连上接着写）
            "reason_text": (target.recorded_missing_text() if conversation.recorded(row)
                            else target.company_no_book_text(row.company, row.day) if row.get("day") else "")
            if row.ledger_reason == contracts.NO_BOOK
            # 库存不足逐件带物料与仓、换算后放不下的说是哪一行哪个数（服务端解析、品名带空格也完整，同 LINE / CC `pending.reason_label`）
            else pending.reason_label(row.ledger_state, row.ledger_reason)
            if pending.stock_shortages(row.ledger_reason) or pending.unfit_lines(row.ledger_reason)
            # 写成了、票号缩过或新建的对方档地址没写全：说明写成了什么（12-22、12-24）
            else written_notes.text(job, _) if job and row.ledger_state == contracts.WRITTEN else "",
            "needed": needed, "can_answer": bool(needed) and guard.has(CAPABILITIES[doctype][1]),
            # 代录交的那件不给「再写一次」（`retry` 拒：代录的单由代录再录；被拦那一项答过后不再列，按钮出来也只会报错）
            # 迟到写成转人工（已写进 Express、单号在单据上）不给「再写一次」：再写就是第二张（主会话 11-28；`retry` 也拒）
            # 结果不明、原来那台电脑核不了的不给「重试」，问人（``can_check``）；能核的代录单也给：只是交回原来那台去核，不改成直写
            "can_retry": bool((job and job["status"] == "manual" and not blocked and not asks
                               and (jobs.unknown(job) or not str(job.get("request_key") or "").startswith(push.OPERATOR_KEY)))
                              or withdrawing.can_retry(doctype, row, job)  # 撤回了的、核对过没有入账的：从头再写一次
                              or (stuck and not needed and (not job or job["status"] in ("manual", "cancelled"))))
            and row.ledger_reason != contracts.MOVED_DURING_WRITE and guard.has(CAPABILITIES[doctype][1]),
            # 收银日汇总 / 退货单停住（定不了、跨年、原单是手工处理的…）的出口：人标记「已在 Express 手工处理」（主会话 10-26）
            "can_mark_handled": bool(stuck) and guard.has(CAPABILITIES[doctype][1]),
            # 结果不明、原来那台电脑核不了：人在 Express 核对后记下没有入账 / 已入账（:func:`resolve_unknown`，用户 12-24 两产品一套）
            "can_check": asks and writer,
            # 还在等电脑的直写能撤回；写着时点了撤回、还没了结的显示「撤回中」（12-22，同 Cowork 录入页）
            "can_skip_vat": _vat_missing(doctype, row),
            "can_withdraw": pulled["can_withdraw"] and writer, "withdrawing": pulled["withdrawing"],
            "vat_whole": bool(row.get("vat_whole_document")),
            # 排队中、此刻在等 Express 关闭（有人开着这本账套；读的时候算、不写单据的原因栏）：弹窗显示现成那句
            "waiting": waiting.of_job(row.ledger_state, row.ledger_job)}


def _asks(job) -> bool:
    """结果不明的这件要不要问人（`jobs.outlet`）：原来那台核不了的，单据作废了、公司断开了 Express 不再交给电脑的。"""
    return (job or {}).get("outlet") == unknown_rules.ASK


def _late(doctype, name) -> dict:
    """点晚了一步：弹窗开着时，这张单已被别人答掉、再写、撤回或写成了，这一下什么都没做。回单据此刻的样子（``late``），页面照它显示，不说
    「没有权限」（D-186）。真没有权限的在 :func:`_document` 就拒了。"""
    return {**_view(doctype, _document(doctype, name)), "late": True}


def _pos_stuck(doctype, row, job) -> bool:
    """收银日汇总 / 退货单是不是停住了（停下、失败，或电脑转了人工）：给「再写一次」「已在 Express 手工处理」两个出口。"""
    if doctype != push.POS_DAY:
        return False
    return row.ledger_state in (contracts.HELD, contracts.FAILED) or bool(job and job["status"] == "manual")


@frappe.whitelist(methods=["POST"])
def set_printed_total(doctype, name, value):
    """单据页改「票面合计」（已提交的单也能改，只这一栏）：开单权同「再写一次」；停在票面合计上的单当场重新写账。"""
    from pearnly_erp_portal.express import printed

    _document(doctype, name, write=True)
    printed.set_total(doctype, name, value)
    return _view(doctype, _document(doctype, name))


@frappe.whitelist(methods=["POST"])
def write_without_vat(doctype, name):
    """停在「税务发票没有税额」上的单，人确认票上没有税：按没有税写（D-51）。"""
    from pearnly_erp_portal.express import printed

    row = _document(doctype, name, write=True)
    if not _vat_missing(doctype, row):
        return _late(doctype, name)
    printed.set_total(doctype, name, frappe.db.get_value(doctype, name, "printed_total"), without_vat=True)
    return _view(doctype, _document(doctype, name))


def _vat_missing(doctype, row) -> bool:
    return row.ledger_state == contracts.HELD and row.ledger_reason == contracts.PRINTED_VAT_MISSING \
        and guard.has(CAPABILITIES[doctype][1])


@frappe.whitelist(methods=["POST"])
def mark_handled(doctype, name, reason=None):
    """人在 Express 里手工处理好了这张收银日汇总 / 退货单：标「已在 Express 手工处理」，不再写；撤掉还挂着的写账件。库存对齐把它
    当作已写进 Express（`masters.WRITTEN_STATES`）。"""
    from pearnly_core.transaction import conflicts

    _require_enabled(_document(doctype, name, write=True))
    reason = " ".join(str(reason or "").split())[:500]
    if not reason:
        frappe.throw(_("Reason"), frappe.MandatoryError)
    frappe.db.commit()  # 只读过：结束读视图，撞上收银、同步的锁整笔重来（同 :func:`withdraw`）
    return conflicts.attempt(_mark_handled, doctype, name, reason, busy=True)


def _mark_handled(doctype, name, reason):
    row = _document(doctype, name, write=True)
    job = jobs.find_by_name(row.ledger_job) if row.ledger_job else None
    if not _pos_stuck(doctype, row, job):
        return _late(doctype, name)
    # 还挂着的撤掉；写成的（迟到写成转人工的，`push.job_changed`）、已撤的没有要撤的（共用通道撤不了、会拒）；电脑正在写的照旧拒
    if job and job["status"] not in ("success", "cancelled"):
        jobs.cancel(job["job"], "replaced")
    now = frappe.db.get_value(doctype, name, ["ledger_state", "ledger_job"], as_dict=True, for_update=True) or {}
    if (now.get("ledger_job") or "") not in ("", row.ledger_job or "") or now.get("ledger_state") not in (row.ledger_state, contracts.HELD, contracts.FAILED):
        frappe.db.rollback()  # 看过之后别处又排上一件、写成了：不盖成「已手工处理」（那一件会没人认领，照写不误）
        return _late(doctype, name)
    with stock_keep.kept(doctype, name):   # 人已在账本里录好：结存不再另算这张
        frappe.db.set_value(doctype, name, {"ledger_state": contracts.HANDLED, "ledger_reason": "", "ledger_needed": None,  # overwrite-ok: 上一行加锁按现值核过，看过之后变了的不盖
                                            "ledger_job": None}, update_modified=False)
    # 审计：谁、什么时候标的、原因（单据时间线里原生的一条评论，带标记人和时间；标错了在 Express 里核对后照实处理，不另做撤销）
    frappe.get_doc(doctype, name).add_comment("Comment", f"{_('express.state.handled')}: {reason}")
    frappe.db.commit()
    return _view(doctype, _document(doctype, name))


def require_member() -> None:
    """取弹窗长选项前核的权限（`write_precheck.choice_pages`）：要有任一类单据的查看权（令牌只在看得到那张单时给本人；选了能不能存
    由 :func:`answer` / :func:`preflight` 按开单权判）。"""
    if not any(guard.has(capability) for pair in CAPABILITIES.values() for capability in pair):
        frappe.throw(_("Not Permitted"), frappe.PermissionError)


def _paged(needed, scope, wanted) -> list:
    """网页弹窗（``paged=1``）：选项多的题只带令牌，打字时按页取；服务端自己调的（LINE、库存引导、CC）照旧整张。"""
    return choice_pages.paged(needed, scope, f"{__name__}.require_member") if frappe.utils.cint(wanted) else needed


@frappe.whitelist(methods=["POST"])
def ledger_hold(doctype, name, confirmed=None):
    """采购 / 销售单作废、修订前问一次：账本里可能还有这张就回要确认的那句（`express.written.ask`），没有、或刚确认过
    （``confirmed``）样子没变的回空。只读；放不放行由作废 / 修订那个接口在锁里再核。"""
    written = _voidable(doctype, name)
    return written.ask(doctype, name, confirmed)


@frappe.whitelist(methods=["POST"])
def ledger_voided(doctype, name):
    """人确认账本里那张已经作废：去 Express 只读核一次（最多等十几秒），还在的拒，其余回确认码（`express.written.check`）。"""
    return {"confirm": _voidable(doctype, name).check(doctype, name)}


def _voidable(doctype, name):
    """采购 / 销售、本人能作废的才往下；回 `express.written`。"""
    if doctype not in (push.PURCHASE, push.SALES) or not isinstance(name, str):
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    # 权限同作废 / 修订那两个接口（没记公司的旧单也能作废，不走上面按公司核的 `_document`）
    if doctype == push.PURCHASE:
        from pearnly_erp_portal.purchasing import access
    else:
        from pearnly_erp_portal.sales import access
    access.get_document(name, write=True)
    from pearnly_erp_portal.express import written

    return written


@frappe.whitelist(methods=["POST"])
def document_express(doctype, name, paged=0, picked=None):
    """单据上的 Express 写账状态（单据页 `p.express`）。POST：转人工要人选对方档 / 存货科目组时，要先按单据此刻的内容准备一遍
    （`push.document`，日汇总会重算小票税额、存回合计），Frappe 不提交 GET 请求，这些写在 GET 里白做、被回滚。``picked``：弹窗里已选、还没保存的物料
    ``[{kind, subject, value}]``，按它再判、接着要问的一并回（:func:`_after_picks`，不记）。"""
    if doctype == push.POS_DAY and guard.own_only(doctype):
        return _own_receipt_day(name)
    found = _view(doctype, _document(doctype, name))
    if picked and found["can_answer"]:
        found = {**found, "needed": _after_picks(doctype, name, found["needed"], picked)}
    return {**found, "needed": _paged(found["needed"], f"{doctype}|{name}", paged)}


def _picked(picked) -> dict:
    """弹窗里已选、还没保存的物料 → ``{"item": {subject: value}}``（别的题的暂答不影响后面问什么，不收）。"""
    from pearnly_erp_portal.express import precheck as write_precheck

    picked = frappe.parse_json(picked) if isinstance(picked, str) else picked
    if not isinstance(picked, list):
        frappe.throw(_("Invalid request"))
    found = write_precheck.given_of(picked).get("item")
    return {"item": found} if found else {}


def _after_picks(doctype, name, needed, picked) -> list:
    """单据页弹窗选了物料、还没点「保存」：按写账前置判定（`express.precheck.collect_document`）把它当刚答的再收一遍，接着要问的
    （选「新建」要定的存货科目组等）在同一个弹窗里问（用户 12-22 W8，同 CC 引导卡与提交前弹窗）。这张单没在问物料的、这遍判不出题的，照原来的题。"""
    from pearnly_erp_portal.express import operator, precheck as write_precheck

    asked = {item["subject"] for item in needed if item["kind"] == "item"}
    given = {"item": {subject: value for subject, value in (_picked(picked).get("item") or {}).items() if subject in asked}}
    if not given["item"]:
        return needed
    found = operator.legacy_needed(write_precheck.collect_document(doctype, name, given))
    return found if any(item["kind"] == "item" and item["subject"] in given["item"] for item in found) else needed


@frappe.whitelist(methods=["POST"])
def preflight(doctype, payload, answers=None, name=None, paged=0, picked=None):
    """提交前（用户 10-23：「点提交后，缺字段应该马上弹窗要求选择」）：表单此刻的内容（不存）按写账规则准备一遍，回要人定的
    项 ``{"needed": [...]}``，页面当场弹窗问；``answers`` 给了先照选的记住（同 :func:`answer` 的核对）再判一遍，直到没有要问的。
    要问的一次收齐（写账前置判定 `express.precheck.collect_form`：账套、选择项、存货科目组、库存单科目），``current`` 是预选。
    这家公司没接 Express、主档还没读到、没有账套这类不用人选的：回空，照常提交（提交后自动接着走）。``name``：改的是已有的草稿
    （采购「修改」给原单）—— 开始早于接上时刻的单不写进 Express，也不问（`push.started_linked`）。``picked``：弹窗里已选、还没保存的
    物料，按它收齐、不记（同 :func:`document_express`）。"""
    if doctype not in CAPABILITIES:
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    guard.require(CAPABILITIES[doctype][1])
    payload = frappe.parse_json(payload) if isinstance(payload, str) else payload
    if not isinstance(payload, dict) or not payload.get("lines"):
        return {"needed": []}
    company = companies.document_company(payload.get("company"))
    at = push.started(doctype, name) if isinstance(name, str) and name and frappe.db.exists(doctype, name) else None
    if not push.counts_from(company, at or frappe.utils.now_datetime()):
        return {"needed": []}
    from pearnly_erp_portal.express import operator, precheck as write_precheck

    noted = push.noted_book(doctype, name) if at and doctype == push.PURCHASE else ""
    answers = frappe.parse_json(answers) if isinstance(answers, str) else answers
    if answers:
        if not isinstance(answers, list):
            frappe.throw(_("Invalid request"))
        # 同一份判定（写账前置判定，一次收齐）：带着人选的值判，只认这一项能选的值，记在这家公司名下
        found = write_precheck.collect_form(doctype, payload, company, write_precheck.given_of(answers), noted)
        write_precheck.save(company, found, answers)
        frappe.db.commit()
    items = operator.legacy_needed(write_precheck.collect_form(doctype, payload, company, _picked(picked) if picked else None, noted))
    return {"needed": _paged(items, f"{doctype}|{name if isinstance(name, str) else ''}", paged)}


@frappe.whitelist(methods=["POST"])
def answer(doctype, name, answers):
    """在单据上选要人拿主意的项：``answers`` = ``[{kind, subject, value}]``。只认这一项能选的值；记在这家公司名下后再准备一次。"""
    row = _document(doctype, name, write=True)
    if doc_ledger(row) == LEDGER_MRERP:
        answers = frappe.parse_json(answers) if isinstance(answers, str) else answers
        kept = mrerp_push.answer(doctype, name, answers, push.document) if isinstance(answers, list) and answers else False
        if kept is False:
            frappe.throw(_("Invalid request"))  # 只认停在单据上的那几项、这一项能选的值（记在公司上后再推一次）
        if kept is None:
            return _late(doctype, name)
        return _view(doctype, _document(doctype, name))
    from pearnly_core.transaction import conflicts

    frappe.db.commit()  # 只读过：结束读视图。几个人同时答时撞上死锁、等锁，记答案这一步整笔重来，不把数据库的话给人看（D-184）
    kept = conflicts.attempt(_record, doctype, name, answers, busy=True)
    if kept is None:
        return _late(doctype, name)
    if kept:
        push.send_answered(doctype, name)
    return _view(doctype, _document(doctype, name))


def _record(doctype, name, answers) -> bool | None:
    """:func:`answer` 记下答案、放回排队那一步，做完提交；回要不要接着写。提交以后的重写自己会重来（`push.send_answered`），不在这里面：
    整笔重来时单已放回排队，会被当成「不用答了」。回 None：这一题已经不用答了（别人先答掉、单已换了别的题、撤回了……），什么都没记（D-184、D-186）。"""
    row = _document(doctype, name, write=True)
    _require_enabled(row)
    if row.get("ledger_target") == LEDGER_MRERP:
        # 停下时问的是 MR.ERP 的题，公司已改接 Express：答案不记（会记成 Express 的，下一张当真），标已断开（D-171）
        mrerp_push.left_behind(doctype, name)
        frappe.db.commit()
        return None
    job = jobs.find_by_name(row.ledger_job) if row.ledger_job else None
    blocked = _party_blocked(doctype, row, job)
    if row.ledger_state != contracts.HELD or (row.ledger_job and not blocked):
        return None
    answers = frappe.parse_json(answers) if isinstance(answers, str) else answers
    if not isinstance(answers, list) or not answers:
        frappe.throw(_("Invalid request"))
    data = facts.load(row.ledger_book) if row.ledger_book else None
    needed = {(item["kind"], item["subject"]): item for item in (blocked or _needed(row))}
    if not any(isinstance(given, dict) and (given.get("kind"), given.get("subject")) in needed for given in answers):
        return None  # 答的那几题一道都不在问了：别人答完、重新准备后停在别的题上，或停在没有题的原因上
    if not blocked and _beyond(needed, answers):
        # 弹窗里选了物料当场补出来的题（W8）一起答了：照补题那一份判定核对、记下
        from pearnly_erp_portal.express import precheck as write_precheck

        write_precheck.save(row.company, write_precheck.collect_document(doctype, name, write_precheck.given_of(answers)), answers)
        return _saved(doctype, name)
    try:  # 存货题选「新建」时一起交来的「允许负库存」勾选（12-17）：配上同一批的「新建」才认
        answers, ticks = new_item_negallow.split_answers(answers)
    except new_item_negallow.Unpaired:
        frappe.throw(_("Invalid request"))
    for subject, value, label in ticks:
        if ("item", subject) not in needed:
            frappe.throw(_("Invalid request"))
    for given in answers:
        if not isinstance(given, dict):
            frappe.throw(_("Invalid request"))
        item = needed.get((given.get("kind"), given.get("subject")))
        value = str(given.get("value") or "").strip()
        offered = _options(item, data) if item else []
        options = {option["code"]: option["name"] for option in offered if not option.get("entry")}
        if value and card.entry_answer(offered, value) == value:   # 已有物料的单位题能填换算「码:数」（12-30 D-276），同卡片一样核
            options = {**options, value: book_questions.answer_name(offered, value)}
        if not item or value not in options:
            frappe.throw(_("Invalid request"))
        if item["kind"] == pos_day.VAT_REGISTERED:
            companies.set_vat_registered(row.company, value)  # 公司属性，记在公司上（收银小票按它拆税额），不进 Express 选择
            continue
        # 同税号几个对方档：记在这张单自己的键上（12-14 每批必选，不进公司记忆）
        # overwrite-ok: 人答的，几个人答同一题以后到的为准（D-169）
        choices.remember(row.company, item["kind"], item.get("record_subject") or item["subject"], value,
                         options[value] or value or item.get("label") or "", book=row.ledger_book or "")
        item_codes.keep(row.company, item, value, options[value] or "", row.ledger_book or "")  # overwrite-ok: 同上，人刚答的值  # loop-query: 一张单上人答的几题
    for subject, value, label in ticks:
        choices.remember(row.company, new_item_negallow.KIND, subject, value, label, book=row.ledger_book or "")  # loop-query: 一张单几件新建物料
    if blocked:
        jobs.cancel(job["job"], "replaced")  # 拦下的那件没写进去（整笔回滚）：撤掉，按选的对方档重新准备一件
        push._set(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_job": None})
    return _saved(doctype, name)


def _beyond(needed, answers) -> bool:
    """答案里有单据停下时没列的题（``negallow`` 是随物料题来的勾选，不算）。"""
    return any(isinstance(given, dict) and given.get("kind") != new_item_negallow.KIND
               and (given.get("kind"), given.get("subject")) not in needed for given in answers)


def _saved(doctype, name) -> bool | None:
    """答完记下了：放回排队中、清掉停下的原因，回要照新答案再准备一次；那一次没准备成，每分钟巡检接着来（同 `precheck.resume`）。
    锁里一看已不是停在要人选的（同一刻别人先答完、撤回了）：回 None。"""
    requeued = push.requeue_answered(doctype, name)
    if not requeued and frappe.db.get_value(doctype, name, "ledger_job", for_update=True):
        frappe.db.rollback()  # 每分钟那一轮刚把它写进选过的那本（D-213）：这次的答案不记，不然公司的选择被改掉、单却写在原来那本
        return None
    frappe.db.commit()
    return True if requeued else None


def remember_party_account(doctype, row, value) -> dict:
    """按公司、这张单所在的账套记住「这家对方的单记到某科目」（CC ``erp_party_account_save``，欠账 B52）。调用方已按单据页的写权限取到 ``row``、
    过了公司闸。科目码按这张单所在账套报来的科目表核过才记；归类键 = 共用写账规则的 `supplier_subject`（税号，没有按名称），
    之后这家对方的单准备写账时规则直接用它（`prepare` → `choice_rules.resolve`）。"""
    if doctype != push.PURCHASE:  # 记住的对方科目只有进项的费用科目用（`choice_rules`：销项收入科目按任务默认 / 账套记一个）
        return {"status": "not_saved", "reason": "purchase_only: only a purchase document's party account is remembered"}
    company_row = frappe.db.get_value(push.COMPANY, row.company, ["name", "tax_id", "branch"], as_dict=True) or {}
    from pearnly_erp_portal.express import conversation

    # 这张单写进的那一本：CC 对话里是本对话账套，单上记过的照它，其余按单据日期（12-30：原来只按日期，记进了另一本）
    noted = push.noted_book(doctype, getattr(row, "name", None))
    book = target.pick(company_row, str(row.doc_date), conversation.wanted_for({**company_row, "name": row.company}, noted)).get("book")
    data = facts.load(book["key"]) if book else None
    if not book or data is None:
        return {"status": "not_saved", "reason": "account_set_not_read: the account set's chart of accounts is not read yet"}
    value = str(value or "").strip()
    found = next((account for account in facts.reported(data).get("reported_accounts") or ()
                  if str(account.get("code") or "").strip() == value), None)
    if not value or not found:
        return {"status": "not_saved", "reason": "account_not_in_book: pass an account code from this account set"}
    party = push._party(doctype, row)
    subject = choice_rules.supplier_subject(push.DIRECTIONS[doctype], party.get("tax_id"), party.get("name"))
    label = str(found.get("name") or "")
    choices.remember(row.company, "account", subject, value, label, book=book["key"])
    for line in choices.under(row.company, "account", subject + "|", book["key"]):
        # 人说「这家对方的单记到这个科目」：这家对方按品名记过的（写成后按行记下的，12-10）一并改成它，不再盖过这一句
        choices.remember(row.company, "account", line, value, label, book=book["key"])  # loop-query: 这家对方按品名记过的几条
    frappe.db.commit()
    return {"status": "saved", "company": row.company, "party": party.get("name") or party.get("tax_id") or "",
            "subject": subject, "account": value, "account_name": label}


ENTERED_VALUES = {"1": True, "true": True, "0": False, "false": False}  # 网页 / CC 交来的「已入账」


@frappe.whitelist(methods=["POST"])
def resolve_unknown(doctype, name, entered, docnum=None):
    """停在结果不明的单：人去账本里核对后记下（「已在 Express / MR.ERP 核对」）。``entered``：已入账（可带单号）记已写入，没有入账回到可
    「重试」。权限同「重试」（这张单的写权限）；别的状态拒。库存单的原生作废：``entered`` 是「已作废」，没有作废的接着作废。"""
    row = _document(doctype, name, write=True)
    found = ENTERED_VALUES.get(str(entered).strip().lower())
    if found is None:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    if doc_ledger(row) != LEDGER_MRERP:
        return _resolve_express(doctype, name, row, found, docnum)
    from pearnly_core.transaction import conflicts

    frappe.db.commit()  # 同 :func:`_resolve_express`
    if not _mrerp_unknown(row) or not conflicts.attempt(mrerp_push.resolve_unknown, doctype, name, found, docnum, busy=True):
        return _late(doctype, name)  # 别人先核过了、系统自己找到了
    return _view(doctype, _document(doctype, name))


def _resolve_express(doctype, name, row, entered, docnum) -> dict:
    """:func:`resolve_unknown` 的 Express 那一半。答的这会儿原来那台电脑刚领走去核、或刚有了结论的不改，回单据此刻的样子，页面照它显示。"""
    from pearnly_core.transaction import conflicts

    def change():
        if row.get("ledger_void_state"):
            if row.ledger_void_job and (jobs.resolve(row.ledger_void_job, True) if entered else jobs.release(row.ledger_void_job)):
                push.answered(doctype, name, entered, before=row.ledger_void_reason)
        else:
            push.resolve_unknown(doctype, name, entered, " ".join(str(docnum or "").split()))
        frappe.db.commit()

    frappe.db.commit()  # 只读过：结束读视图，撞上电脑领单 / 回执的锁整笔重来（同 :func:`withdraw`）
    conflicts.attempt(change, busy=True)
    return _view(doctype, _document(doctype, name))


@frappe.whitelist(methods=["POST"])
def withdraw(doctype, name):
    """撤回还在等电脑写进 Express 的直写（不另确认，同 Cowork 录入页「撤回」）：没被领走的当场撤，单据停下、可【重试】；电脑正在写的
    记「撤回中」，没写成就撤掉、写成了照实记单号。已写入、结果不明、归代录的拒；账本是 MR.ERP 的只有停在「没有账套」的能撤
    （`mrerp.push.take_back`，D-174）。重复点回同一结果。"""
    from pearnly_core.transaction import conflicts

    row = _document(doctype, name, write=True)
    on_mrerp = doc_ledger(row) == LEDGER_MRERP
    if not on_mrerp:
        _require_enabled(row)
    frappe.db.commit()  # 只读过：结束读视图，下面撞上领单的锁整笔重来
    try:
        if on_mrerp:
            if not conflicts.retried(mrerp_push.take_back, doctype, name, busy=True):
                return _late(doctype, name)
            frappe.db.commit()
            return _view(doctype, _document(doctype, name))
        done = conflicts.retried(withdrawing.pull_back, doctype, name, contracts.WITHDRAWN, busy=True)
    except (conflicts.Exhausted, conflicts.RollbackFailed):
        frappe.throw(_("Please try again later"))
    if done == withdrawing.SETTLED:
        frappe.throw(_("Already has a result. Cannot withdraw."))
    frappe.db.commit()
    return _view(doctype, _document(doctype, name))


SEEN = ("ledger_state", "ledger_reason", "ledger_job")  # 点「保存」那一刻看到的样子（:func:`resend`）


def resend(doctype, name, seen=None) -> bool:
    """没写成、而且确定没写进去的单再交一次（LINE 上再点卡片「保存」，D-165）：同单据页【重试】，回交了没有。权限同【重试】。

    单据页点【重试】的人看着原因、核对过；这里是随手一点，所以收得更紧，下面都不动、回假：结果不明的，写到一半没撤干净的
    （`ack_rules.undo_incomplete`），写进去了的（含写进去以后才停下的，单上记着账本单号、名下有写成的件），名下还有没撤的件的，要人选的
    （含电脑拦下、要选对方档 / 科目组 / 单位的），归代录的（最近一件是代录交的，不论结果；任务还开着的；代录停止了的），对话里没定账套的，还在排队或会自己
    再试的，单据记的账本与公司现在接的不是同一种的。写之前就停下、从没交给电脑的（票面合计对不上、仓库没对上……）按此刻的内容重新准备
    一次：改好了就写，没改好照旧停下。

    ``seen``：人点的那一刻单据的样子（:data:`SEEN`），由调用方在整笔重来的外面记下：等锁超时重来时单可能刚被人撤回，不能当成新点的一次。"""
    row = _document(doctype, name, write=True)
    if seen is not None and any((row.get(field) or "") != (seen.get(field) or "") for field in SEEN):
        return False
    reason = str(row.ledger_reason or "")
    if doctype not in push.TASK_FIELD or row.status != push.ready(doctype) or contracts.ledger_word(row.ledger_state, reason) != contracts.NOT_DONE \
            or row.ledger_state not in (contracts.HELD, contracts.FAILED) or row.ledger_docnum:
        return False
    if doc_ledger(row) == LEDGER_MRERP:
        return _mrerp_retryable(row) and mrerp_push.send(doctype, name, manual=True).get("status") == "sent"
    if row.ledger_target == LEDGER_MRERP or not push.enabled(row.company) or reason.startswith(contracts.CHOICE) \
            or reason in (contracts.VOIDED_AFTER_WRITE, conversation.LEDGER_NEEDED) \
            or push.taken_back(row) and reason != contracts.WITHDRAWN or ack_rules.undo_incomplete(reason) \
            or push.task_open(frappe.db.get_value(doctype, name, push.TASK_FIELD[doctype][0])):
        return False
    made = [item for item in jobs.of_source(doctype, name) if not str(item.get("request_key") or "").startswith(push.stock_entry.VOID_REQUEST)]
    if made and str(made[-1].get("request_key") or "").startswith(push.OPERATOR_KEY):
        return False
    job, old = jobs.find_by_name(row.ledger_job) if row.ledger_job else None, None
    if any(item["status"] != "cancelled" and (not job or item["job"] != job["job"]) for item in made):
        return False
    if job and job["status"] != "cancelled":
        if job["status"] != "manual" or jobs.unknown(job) or ack_rules.undo_incomplete(job["reason"]) or _party_blocked(doctype, row, job):
            return False
        old = job["job"]
    if not push.requeue_failed(doctype, name, row, old):
        return False  # 这会儿被人撤回、别处先交了：什么都没写，锁随调用方提交放开
    # 到这里提交以后就不许再从头来：不调 `retry`（它提交后直接 `push.send`，撞锁抛出去，外层整笔重来时单可能刚被人撤回，会又放回去写）。
    # 接着交的那一步自己重来，`push.send` 在锁里认得「已撤回」
    frappe.db.commit()
    push.send_answered(doctype, name)  # 撞锁自己重来，用尽留在排队中由巡检接着写
    return True


@frappe.whitelist(methods=["POST"])
def retry(doctype, name):
    """转人工的写账再写一次（人看过、处理好了）。电脑写失败会整笔回滚，所以按单据此刻的内容重新准备一件（重新取编码、
    重新核记住的选择，不对的停下来在这里选），不拿原来那份载荷再试；只有结果不明的（可能已经写进去了）原样再排、钉在原来
    那台电脑上由它核（代录的也一样）；那台核不了的不排，问人（:func:`resolve_unknown`）。"""
    row = _document(doctype, name, write=True)
    if doc_ledger(row) == LEDGER_MRERP:
        if not _mrerp_retryable(row):
            return _late(doctype, name)
        mrerp_push.send(doctype, name, manual=True)  # 人点的：清这个账号的被踢标记、照常登录（同 CC 推送）
        return _view(doctype, _document(doctype, name))
    _require_enabled(row)
    if row.get("ledger_reason") == contracts.MOVED_DURING_WRITE and not row.get("ledger_void_state"):
        return _late(doctype, name)  # 已写进 Express（迟到写成）：再写就是第二张
    if row.get("ledger_void_state"):
        void_job = jobs.find_by_name(row.ledger_void_job) if row.ledger_void_job else None
        if not void_job or void_job["status"] != "manual":
            return _late(doctype, name)
        if _asks(void_job):
            return _view(doctype, row)  # 原来那台核不了：页面照此刻的样子问人
        jobs.retry(void_job["job"])  # 作废载荷不随单据变：原样再排，电脑先核原单再作废
        frappe.db.set_value(doctype, name, {"ledger_void_state": contracts.QUEUED, "ledger_void_reason": ""},
                            update_modified=False)
        frappe.db.commit()
        return _view(doctype, _document(doctype, name))
    job = jobs.find_by_name(row.ledger_job) if row.ledger_job else None
    if withdrawing.can_retry(doctype, row, job):
        if withdrawing.release(doctype, name):
            frappe.db.commit()
            push.send(doctype, name)
        return _view(doctype, _document(doctype, name))
    if doctype == push.POS_DAY and row.ledger_state in (contracts.HELD, contracts.FAILED) and \
            (not job or job["status"] == "cancelled"):
        # 收银日汇总 / 退货单停下了（没交进队列）：按此刻的内容重新准备一次
        frappe.db.set_value(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_reason": "", "ledger_needed": None},
                            update_modified=False)
        frappe.db.commit()
        push.send(doctype, name)
        return _view(doctype, _document(doctype, name))
    if not job or job["status"] != "manual":
        return _late(doctype, name)
    if _asks(job):
        return _view(doctype, row)  # 原来那台核不了（页面开着时关了机、移除了）：不排，页面照此刻的样子问人
    if not jobs.unknown(job) and str(job.get("request_key") or "").startswith(push.OPERATOR_KEY):
        frappe.throw(_("express.reason.operatorOwned"))  # 代录的单由代录再录，这里不改成直写
    if job["reason"] == jobs.LOST:
        jobs.retry(job["job"])
        frappe.db.commit()
    else:
        jobs.cancel(job["job"], "replaced")
        push._set(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_job": None, "ledger_reason": "",
                                  "ledger_needed": None})
        frappe.db.commit()
        push.send(doctype, name)
    return _view(doctype, _document(doctype, name))
