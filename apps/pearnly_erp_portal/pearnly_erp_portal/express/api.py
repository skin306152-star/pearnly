"""ERP 页面的 Express 入口：单据上看写进 Express 的情况、要人拿主意的项在这里选一次（ADR-025）、管理员手动发起主档与库存同步
（后台落库）。

权限都在服务端：看单据要有这类单据的查看权与这家公司；选、再写一次要有开单权；同步只给管理员。选的值只认这份账套里有的
（主档、科目表、部门、存货科目组），选过记在这家公司名下（`choices`），之后同类自动套用。
"""
import hashlib
import json

import frappe
from frappe import _

from pearnly_core.cc_desktop import jobs
from pearnly_core.cc_desktop.wire import ack_rules
from pearnly_core.express_rules.push import choices as choice_rules

from pearnly_erp_portal.access import guard
from pearnly_erp_portal.express import choices, contracts, facts, masters, pos_day, prepare, push, target, waiting
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.mrerp import contracts as mrerp_contracts, push as mrerp_push

CAPABILITIES = {push.SALES: ("sales.read", "sales.write"), push.PURCHASE: ("purchase.read", "purchase.write"),
                push.STOCK: ("stock.read", "stock.write"), push.POS_DAY: ("cashier.read", "cashier.write"),
                push.COUNT: ("count.read", "count.write")}
FIXED = {"payment": choice_rules.PAYMENT_VALUES, "vat": choice_rules.VAT_VALUES}
# 网页弹窗里选项多的项（整张存货 / 对方档 / 科目表，可上千条）不整张下发、不在浏览器里筛（AGENTS「列表、选择与搜索」）：
# 整张留在服务端缓存（按本人 + 按内容算的令牌），弹窗用 Frappe 原生 Autocomplete 的 get_query 打字时到 :func:`choice_options` 按页取。
# 「新建」这类动作项不是主档里的一行：永远排在最前、不参与筛选（12-02 真机：887 项里「新建」排最后，手机下拉只显示前 99 项）
CHOICE_SMALL = 20        # 不多于这么多条照旧整张给（同写账前置判定 `precheck.SMALL`）
CHOICE_PAGE = 20         # 搜索一页几条
CHOICE_PAGE_MAX = 50
CHOICE_TTL = 2 * 60 * 60  # 弹窗开着的这段时间够用；过期了重开弹窗重取
CHOICE_ACTIONS = (choice_rules.NEW,)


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
              "ledger_book", "ledger_target"]
    if doctype == push.STOCK:
        fields += ["ledger_void_state", "ledger_void_reason", "ledger_void_job"]  # 作废原单（B 段 ①，先只开出入库单）
    if doctype == push.POS_DAY:
        fields += ["vat_whole_document"]  # 按账套设置整张计税（主会话 10-26）：Express 弹窗标明
    from pearnly_erp_portal.express import pending

    day = pending.KINDS[doctype].date if doctype in pending.KINDS else ""
    row = frappe.db.get_value(doctype, name, fields + ([day] if day else []), as_dict=True)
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
    target = row.get("ledger_target") or ""
    if target == LEDGER_MRERP or (not target and mrerp_push.handles(row.company)):
        return LEDGER_MRERP if mrerp_push.handles(row.company) else LEDGER_EXPRESS
    return LEDGER_EXPRESS


# MR.ERP 要人选的项 → 说明文字（导入菜单按单据类型、默认值按主档字段；同 Cowork `intake.mrerpMenu.*` / `intake.mrerpDefault.*`）
MRERP_SUBJECTS = {
    "purchase": "mrerp.menu.purchase", "purchase_expense": "mrerp.menu.purchase_expense",
    "sales_credit": "mrerp.menu.sales_credit", "sales_cash": "mrerp.menu.sales_cash",
    "branch": "mrerp.default.branch", "dept": "mrerp.default.dept", "job": "mrerp.default.job",
    "store": "mrerp.default.store", "employee": "mrerp.default.employee", "area": "mrerp.default.area",
    "delivery": "mrerp.default.delivery", "customer_type": "mrerp.default.customer_type",
    "ar_account": "mrerp.default.ar_account", "supplier_type": "mrerp.default.supplier_type",
    "ap_account": "mrerp.default.ap_account", "bank_account": "mrerp.default.bank_account",
    "product_group": "mrerp.default.product_group", "unit": "mrerp.default.unit",
    "expense_account": "mrerp.default.expense_account",
}


def _mrerp_view(doctype, row):
    """账本是 MR.ERP 的单：同一个弹窗的出口——停在要人选导入菜单 / 默认值的选一次（`mrerp.push.answer`），失败 / 停下的再推
    （`mrerp.push.send`，人点的、清被踢标记）；结果不明的不再推（可能已写进 MR.ERP）；已写入、排队中、正在导入的只看。"""
    reason = str(row.ledger_reason or "")
    # 导入菜单 / 默认值写 MR.ERP 的项目名；同期两本选哪本（`mrerp.catalog.pick`）同 Express 那项，标签是公司名
    needed = paged([dict(item, label=_(MRERP_SUBJECTS.get(item["subject"], item["subject"])))
                    if item["kind"] != choices.ACCOUNT_SET else item
                    for item in _needed(row)]) if row.ledger_state == contracts.HELD and reason == mrerp_contracts.CHOICE else []
    writer = guard.has(CAPABILITIES[doctype][1])
    from pearnly_erp_portal.mrerp import catalog  # 公司接入一侧：用到时导入（同 `mrerp.push`）

    return {"ledger": LEDGER_MRERP, "state": row.ledger_state or "", "docnum": row.ledger_docnum or "", "reason": reason,
            # 「没有账套」说出日期与这家各年度账套的期间（同 Express 那句的写法）
            "reason_text": catalog.no_book_text(row.company, row.day)
            if reason == contracts.NO_BOOK and row.get("day") else "",
            "void": "", "needed": needed, "can_answer": bool(needed) and writer,
            "can_retry": _mrerp_retryable(row) and not needed and writer, "can_mark_handled": False,
            # 结果不明（可能已写进 MR.ERP）：不再推，人去 MR.ERP 核对后在这里记下（:func:`resolve_unknown`）
            "can_check": _mrerp_unknown(row) and writer,
            "vat_whole": False, "waiting": ""}


def _mrerp_unknown(row) -> bool:
    return row.ledger_state == contracts.HELD and str(row.ledger_reason or "").startswith(mrerp_contracts.UNKNOWN)


def _mrerp_retryable(row) -> bool:
    reason = str(row.ledger_reason or "")
    return row.ledger_state in (contracts.FAILED, contracts.HELD) and reason != mrerp_contracts.CHOICE \
        and not reason.startswith(mrerp_contracts.UNKNOWN)


def _needed(row):
    try:
        needed = json.loads(row.ledger_needed or "[]")
    except ValueError:
        needed = []
    return [item for item in needed if isinstance(item, dict) and item.get("kind") and item.get("subject")]


def _options(item, data):
    """一项能选的值：写账规则给了就用给的，没给的（存货、费用科目、部门）从这份账套的主档里取。"""
    if item.get("options"):
        options = item["options"]
        if item["kind"] == "party":
            # 票面读出的分店（归类键第 3 段）：同税号的档里有这个分店的就只列这个分店的
            wanted = (str(item.get("subject") or "").split("|") + ["", "", ""])[2]
            options = [row for row in options if row.get("branch") == wanted] or options
        rows = [{"code": str(row.get("code") or ""), "name": str(row.get("name") or row.get("code") or ""),
                 **({"branch": row["branch"]} if row.get("branch") else {})} for row in options]
        if item["kind"] == "party" and not item.get("existing_only"):
            rows.append({"code": choice_rules.NEW, "name": ""})
        return rows
    reported = facts.reported(data)
    accounts = reported.get("reported_accounts") or []
    # 收银日汇总非现金付款方式的收款科目（kind receipt）、收银退货单的退货科目（kind refund）也是从这份账套的科目表里选
    source = {"item": [row for row in reported.get("reported_products") or [] if row.get("kind", "stock") == "stock"],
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


def _choice_key(token) -> str:
    return f"pearnly:express-choice:{frappe.session.user}:{token}"


def paged(needed) -> list:
    """给网页弹窗的要人定的项（Express 与 MR.ERP 的单据弹窗、提交前弹窗）：选项多于 :data:`CHOICE_SMALL` 条的项只带动作项（「新建」）与预选的那一条，整张存进缓存、
    回一个 ``choice_token``，页面打字时到 :func:`choice_options` 按页取。少的照旧整张给。"""
    out = []
    for item in needed or ():
        rows = list(item.get("options") or ())
        if len(rows) <= CHOICE_SMALL:
            out.append(item)
            continue
        # 令牌按这份选项的内容算：同一项重开弹窗、答完回来的那一次都落同一份缓存，不越存越多（键里另有本人）
        token = hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:32]
        frappe.cache.set_value(_choice_key(token), rows, expires_in_sec=CHOICE_TTL)
        current = str(item.get("current") or "")
        keep = [row for row in rows if row.get("code") in CHOICE_ACTIONS] \
            + [row for row in rows if current and row.get("code") == current and row.get("code") not in CHOICE_ACTIONS]
        out.append({**item, "options": keep, "choice_token": token})
    return out


def _require_any_writer() -> None:
    """取弹窗选项：要有任一类单据的开单权（能答题的人，同 :func:`answer` / :func:`preflight` 的口径）；缓存本身只认本人。"""
    if not any(guard.has(write) for _read, write in CAPABILITIES.values()):
        frappe.throw(_("Not Permitted"), frappe.PermissionError)


def _choice_label(row) -> str:
    code = str(row.get("code") or "")
    if code == choice_rules.NEW:
        return _("New")
    return " · ".join(part for part in (code, str(row.get("name") or ""), str(row.get("branch") or "")) if part)


@frappe.whitelist()
def choice_options(token, txt="", start=0, page_length=CHOICE_PAGE):
    """弹窗里一项的可选值（Frappe Autocomplete 的 ``get_query``，回 ``[{value, label}]``）：动作项在最前、不参与筛选；其余按编码、
    名称、分店包含 ``txt``（不分大小写）分页。范围就是弹窗打开时服务端算好的那一份（:func:`paged`，只本人的令牌认得）；答的值
    照旧由 :func:`answer` / :func:`preflight` 按这一项能选的值核。令牌过期回空（重开弹窗重取）。"""
    _require_any_writer()
    try:
        start, page_length = max(0, int(start or 0)), max(1, min(int(page_length or CHOICE_PAGE), CHOICE_PAGE_MAX))
    except (TypeError, ValueError):
        frappe.throw(_("Invalid request"))
    rows = frappe.cache.get_value(_choice_key(str(token or "")[:64])) or []
    needle = " ".join(str(txt or "").split()).casefold()[:100]
    actions = [row for row in rows if row.get("code") in CHOICE_ACTIONS]
    data = [row for row in rows if row.get("code") not in CHOICE_ACTIONS and (not needle or any(
        needle in str(row.get(key) or "").casefold() for key in ("code", "name", "branch")))]
    return [{"value": str(row.get("code") or ""), "label": _choice_label(row)}
            for row in actions + data[start:start + page_length]]


def _party_blocked(doctype, row, job):
    """电脑拦下、要在 ERP 里选一次才能再写的（转人工）：对方档（疑似重复 / 同税号分店认不准）、新建库存品的存货科目组、
    赊购单服务品的进项税口径。
    回要人选的那一项；其余情形回 []（只能「重试」）。"""
    code = ack_rules.error_code(job["reason"]) if job and job["status"] == "manual" else ""
    if code in prepare.PARTY_CODES:
        needed = prepare.party_needed(push.document(doctype, row.name), push._company(row.company))
    elif code in prepare.GROUP_CODES:
        if doctype in (push.STOCK, push.COUNT):
            # 库存单里新建的存货判不出存货科目（多仓闭环 P3x）：按这张单的日期用的那份账套问存货科目组
            needed = prepare.book_group_needed(push._company(row.company), push.document(doctype, row.name)["date"])
        else:
            needed = prepare.group_needed(push.document(doctype, row.name), push._company(row.company))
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
        value, at = choices.answered(row.company, item["kind"], item["subject"])  # loop-query: 被拦的只有一两项（对方档 / 存货组 / 服务口径），有界
        if value and at and at > stopped and value in {option["code"] for option in _options(item, data)}:
            continue
        still.append(item)
    return still


def blocked_needed(doctype, name) -> list:
    """这张单上次被电脑拦下、要在 ERP 里选一次才能再写的那一项（:func:`_party_blocked`：对方档、新建库存品的存货科目组、服务品进项
    税口径）；不是这种停法回 []。单据页、开始前确认卡片（`precheck.collect_document`）、代录中途那张卡同一个出口（11-16 真机 H5：
    代录对话里只给「重试」）。只读。"""
    row = frappe.db.get_value(doctype, name, ["name", "company", "ledger_job", "ledger_book"], as_dict=True)
    job = jobs.find_by_name(row.ledger_job) if row and row.get("ledger_job") else None
    return _party_blocked(doctype, row, job) if job else []


def _view(doctype, row):
    if doc_ledger(row) == LEDGER_MRERP:
        return _mrerp_view(doctype, row)
    if not push.enabled(row.company):
        # 断开了：只看状态、Express 单号与原因（已断开的照实写），不再给选、再写一次
        return {"state": row.ledger_state or "", "docnum": row.ledger_docnum or "", "reason": row.ledger_reason or "",
                "void": row.get("ledger_void_state") or "", "needed": [], "can_answer": False, "can_retry": False,
                "can_mark_handled": False, "vat_whole": bool(row.get("vat_whole_document")), "waiting": ""}
    data = facts.load(row.ledger_book) if row.ledger_book else None
    job = jobs.find_by_name(row.ledger_job) if row.ledger_job else None
    blocked = _party_blocked(doctype, row, job)
    needed = paged([{**item, "options": _options(item, data)} for item in (blocked or _needed(row))]) \
        if row.ledger_state == contracts.HELD else []
    if row.get("ledger_void_state"):
        # 已写进 Express、又在 ERP 作废的：看作废那一件（转人工的能重试，电脑重核原单再作废）
        void_job = jobs.find_by_name(row.ledger_void_job) if row.ledger_void_job else None
        return {"state": row.ledger_state or "", "docnum": row.ledger_docnum or "", "reason": row.ledger_void_reason or "",
                "void": row.ledger_void_state, "needed": [], "can_answer": False,
                "can_retry": bool(void_job and void_job["status"] == "manual") and guard.has(CAPABILITIES[doctype][1]),
                # 作废那一件排队中、此刻在等 Express 关闭（同下）
                "waiting": waiting.of_job(row.ledger_void_state, row.ledger_void_job)}
    stuck = _pos_stuck(doctype, row, job)
    return {"state": row.ledger_state or "", "docnum": row.ledger_docnum or "", "reason": row.ledger_reason or "",
            # 「没有账套」说出日期与已连接各本的期间（用户 11-14）
            "reason_text": target.company_no_book_text(row.company, row.day)
            if row.ledger_reason == contracts.NO_BOOK and row.get("day") else "",
            "needed": needed, "can_answer": bool(needed) and guard.has(CAPABILITIES[doctype][1]),
            # 代录交的那件不给「再写一次」（`retry` 拒：代录的单由代录再录；被拦那一项答过后不再列，按钮出来也只会报错）
            # 迟到写成转人工（已写进 Express、单号在单据上）不给「再写一次」：再写就是第二张（主会话 11-28；`retry` 也拒）
            "can_retry": bool((job and job["status"] == "manual" and not blocked
                               and not str(job.get("request_key") or "").startswith(push.OPERATOR_KEY))
                              or (stuck and not needed and (not job or job["status"] in ("manual", "cancelled"))))
            and row.ledger_reason != contracts.MOVED_DURING_WRITE and guard.has(CAPABILITIES[doctype][1]),
            # 收银日汇总 / 退货单停住（定不了、跨年、原单是手工处理的…）的出口：人标记「已在 Express 手工处理」（主会话 10-26）
            "can_mark_handled": bool(stuck) and guard.has(CAPABILITIES[doctype][1]),
            "vat_whole": bool(row.get("vat_whole_document")),
            # 排队中、此刻在等 Express 关闭（有人开着这本账套；读的时候算、不写单据的原因栏）：弹窗显示现成那句
            "waiting": waiting.of_job(row.ledger_state, row.ledger_job)}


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
def mark_handled(doctype, name, reason=None):
    """人在 Express 里手工处理好了这张收银日汇总 / 退货单：标「已在 Express 手工处理」，不再写；撤掉还挂着的写账件。库存对齐把它
    当作已写进 Express（`masters.WRITTEN_STATES`）。"""
    row = _document(doctype, name, write=True)
    _require_enabled(row)
    reason = " ".join(str(reason or "").split())[:500]
    if not reason:
        frappe.throw(_("Reason"), frappe.MandatoryError)
    job = jobs.find_by_name(row.ledger_job) if row.ledger_job else None
    if not _pos_stuck(doctype, row, job):
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    # 还挂着的撤掉；写成的（迟到写成转人工的，`push.job_changed`）、已撤的没有要撤的（共用通道撤不了、会拒）；电脑正在写的照旧拒
    if job and job["status"] not in ("success", "cancelled"):
        jobs.cancel(job["job"], "replaced")
    frappe.db.set_value(doctype, name, {"ledger_state": contracts.HANDLED, "ledger_reason": "", "ledger_needed": None,
                                        "ledger_job": None}, update_modified=False)
    # 审计：谁、什么时候标的、原因（单据时间线里原生的一条评论，带标记人和时间；标错了在 Express 里核对后照实处理，不另做撤销）
    frappe.get_doc(doctype, name).add_comment("Comment", f"{_('express.state.handled')}: {reason}")
    frappe.db.commit()
    return _view(doctype, _document(doctype, name))


@frappe.whitelist(methods=["POST"])
def document_express(doctype, name):
    """单据上的 Express 写账状态（单据页 `p.express`）。POST：转人工要人选对方档 / 存货科目组时，要先按单据此刻的内容准备一遍
    （`push.document`，日汇总会重算小票税额、存回合计），Frappe 不提交 GET 请求，这些写在 GET 里白做、被回滚。"""
    return _view(doctype, _document(doctype, name))


@frappe.whitelist(methods=["POST"])
def preflight(doctype, payload, answers=None, name=None, paged_options=0):
    """提交前（用户 10-23：「点提交后，缺字段应该马上弹窗要求选择」）：表单此刻的内容（不存）按写账规则准备一遍，回要人定的
    项 ``{"needed": [...]}``，页面当场弹窗问；``answers`` 给了先照选的记住（同 :func:`answer` 的核对）再判一遍，直到没有要问的。
    要问的一次收齐（写账前置判定 `express.precheck.collect_form`：账套、选择项、存货科目组、库存单科目），``current`` 是预选。
    这家公司没接 Express、主档还没读到、没有账套这类不用人选的：回空，照常提交（提交后自动接着走）。``name``：改的是已有的草稿
    （采购「修改」给原单）—— 开始早于接上时刻的单不写进 Express，也不问（`push.started_linked`）。"""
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

    answers = frappe.parse_json(answers) if isinstance(answers, str) else answers
    if answers:
        if not isinstance(answers, list):
            frappe.throw(_("Invalid request"))
        # 同一份判定（写账前置判定，一次收齐）：带着人选的值判，只认这一项能选的值，记在这家公司名下
        found = write_precheck.collect_form(doctype, payload, company, write_precheck.given_of(answers))
        write_precheck.save(company, found, answers)
        frappe.db.commit()
    items = operator.legacy_needed(write_precheck.collect_form(doctype, payload, company))
    # 网页弹窗（``paged_options``）：选项多的项按页取（:func:`paged`）；服务端自己调的（LINE 卡片、库存引导）照旧整张
    return {"needed": paged(items) if str(paged_options) in ("1", "true", "True") else items}


@frappe.whitelist(methods=["POST"])
def answer(doctype, name, answers):
    """在单据上选要人拿主意的项：``answers`` = ``[{kind, subject, value}]``。只认这一项能选的值；记在这家公司名下后再准备一次。"""
    row = _document(doctype, name, write=True)
    if doc_ledger(row) == LEDGER_MRERP:
        answers = frappe.parse_json(answers) if isinstance(answers, str) else answers
        if not isinstance(answers, list) or not answers or not mrerp_push.answer(doctype, name, answers):
            frappe.throw(_("Invalid request"))  # 只认停在单据上的那几项、这一项能选的值（记在公司上后再推一次）
        return _view(doctype, _document(doctype, name))
    _require_enabled(row)
    job = jobs.find_by_name(row.ledger_job) if row.ledger_job else None
    blocked = _party_blocked(doctype, row, job)
    if row.ledger_state != contracts.HELD or (row.ledger_job and not blocked):
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    answers = frappe.parse_json(answers) if isinstance(answers, str) else answers
    if not isinstance(answers, list) or not answers:
        frappe.throw(_("Invalid request"))
    data = facts.load(row.ledger_book) if row.ledger_book else None
    needed = {(item["kind"], item["subject"]): item for item in (blocked or _needed(row))}
    for given in answers:
        if not isinstance(given, dict):
            frappe.throw(_("Invalid request"))
        item = needed.get((given.get("kind"), given.get("subject")))
        value = str(given.get("value") or "").strip()
        options = {option["code"]: option["name"] for option in _options(item, data)} if item else {}
        if not item or value not in options:
            frappe.throw(_("Invalid request"))
        if item["kind"] == pos_day.VAT_REGISTERED:
            companies.set_vat_registered(row.company, value)  # 公司属性，记在公司上（收银小票按它拆税额），不进 Express 选择
            continue
        choices.remember(row.company, item["kind"], item["subject"], value, options[value] or item.get("label") or "")
    if blocked:
        jobs.cancel(job["job"], "replaced")  # 拦下的那件没写进去（整笔回滚）：撤掉，按选的对方档重新准备一件
        push._set(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_job": None})
    push._set(doctype, name, {"ledger_reason": "", "ledger_needed": None})
    frappe.db.commit()
    push.send(doctype, name)
    return _view(doctype, _document(doctype, name))


def remember_party_account(doctype, row, value) -> dict:
    """按公司记住「这家对方的单记到某科目」（CC ``erp_party_account_save``，欠账 B52）。调用方已按单据页的写权限取到 ``row``、
    过了公司闸。科目码按这张单所在账套报来的科目表核过才记；归类键 = 共用写账规则的 `supplier_subject`（税号，没有按名称），
    之后这家对方的单准备写账时规则直接用它（`prepare` → `choice_rules.resolve`）。"""
    if doctype != push.PURCHASE:  # 记住的对方科目只有进项的费用科目用（`choice_rules`：销项收入科目按任务默认 / 账套记一个）
        return {"status": "not_saved", "reason": "purchase_only: only a purchase document's party account is remembered"}
    company_row = frappe.db.get_value(push.COMPANY, row.company, ["name", "tax_id", "branch"], as_dict=True) or {}
    book = target.pick(company_row, str(row.doc_date)).get("book")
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
    choices.remember(row.company, "account", subject, value, label)
    frappe.db.commit()
    return {"status": "saved", "company": row.company, "party": party.get("name") or party.get("tax_id") or "",
            "subject": subject, "account": value, "account_name": label}


ENTERED_VALUES = {"1": True, "true": True, "0": False, "false": False}  # 网页 / CC 交来的「已入账」


@frappe.whitelist(methods=["POST"])
def resolve_unknown(doctype, name, entered, docnum=None):
    """账本是 MR.ERP、停在结果不明的单：人去 MR.ERP 核对后记下（「已在 MR.ERP 核对」）。``entered``：已入账（带 MR.ERP 单号）记已写入，
    没有入账回到可「重试」。权限同「重试」（这张单的写权限）；别的状态、别的账本拒。"""
    row = _document(doctype, name, write=True)
    found = ENTERED_VALUES.get(str(entered).strip().lower())
    if doc_ledger(row) != LEDGER_MRERP or not _mrerp_unknown(row) or found is None:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    if not mrerp_push.resolve_unknown(doctype, name, found, docnum):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    return _view(doctype, _document(doctype, name))


@frappe.whitelist(methods=["POST"])
def retry(doctype, name):
    """转人工的写账再写一次（人看过、处理好了）。电脑写失败会整笔回滚，所以按单据此刻的内容重新准备一件（重新取编码、
    重新核记住的选择，不对的停下来在这里选），不拿原来那份载荷再试；只有结果不明的（可能已经写进去了）原样再排、钉在原来
    那台电脑上，由它按单据号查重。"""
    row = _document(doctype, name, write=True)
    if doc_ledger(row) == LEDGER_MRERP:
        if not _mrerp_retryable(row):
            frappe.throw(_("Not permitted"), frappe.PermissionError)
        mrerp_push.send(doctype, name, manual=True)  # 人点的：清这个账号的被踢标记、照常登录（同 CC 推送）
        return _view(doctype, _document(doctype, name))
    _require_enabled(row)
    if row.get("ledger_reason") == contracts.MOVED_DURING_WRITE and not row.get("ledger_void_state"):
        frappe.throw(_("Not permitted"), frappe.PermissionError)  # 已写进 Express（迟到写成）：再写就是第二张
    if row.get("ledger_void_state"):
        void_job = jobs.find_by_name(row.ledger_void_job) if row.ledger_void_job else None
        if not void_job or void_job["status"] != "manual":
            frappe.throw(_("Not Permitted"), frappe.PermissionError)
        jobs.retry(void_job["job"])  # 作废载荷不随单据变：原样再排，电脑先核原单再作废
        frappe.db.set_value(doctype, name, {"ledger_void_state": contracts.QUEUED, "ledger_void_reason": ""},
                            update_modified=False)
        frappe.db.commit()
        return _view(doctype, _document(doctype, name))
    job = jobs.find_by_name(row.ledger_job) if row.ledger_job else None
    if doctype == push.POS_DAY and row.ledger_state in (contracts.HELD, contracts.FAILED) and \
            (not job or job["status"] == "cancelled"):
        # 收银日汇总 / 退货单停下了（没交进队列）：按此刻的内容重新准备一次
        frappe.db.set_value(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_reason": "", "ledger_needed": None},
                            update_modified=False)
        frappe.db.commit()
        push.send(doctype, name)
        return _view(doctype, _document(doctype, name))
    if not job or job["status"] != "manual":
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    if str(job.get("request_key") or "").startswith(push.OPERATOR_KEY):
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
