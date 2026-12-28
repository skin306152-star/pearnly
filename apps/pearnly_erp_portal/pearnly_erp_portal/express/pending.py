"""ERP 版 CC 的「待处理」（ADR-020 同一形状，2026-11-02）：本人看得到的公司里，写账本没成、要人处理的单据：采购、销售，
以及同样写账本的收银日汇总 / 退货单、出入库（入库、出库、调拨）、过账后的盘点（第 6 步账本列改通用时补齐，主会话 11-02 同意）。

- 从单据上现有的状态现算，不新增存储。范围 = `contracts.needs_person`：停下等人（要人选一次、单据本身不对、电脑转了人工…，
  不含每分钟会自己再试的）、失败、写进去了但核对不上。单据要是「可以写了」的（采购、销售、出入库、日汇总已提交，盘点已过账；
  作废、草稿不算）。
- 要人选的单（12-22，用户定：待处理都在对话里答）：本人有这类单据开单权的带 ``guide`` 与 ``doc_id``，CC 里点了在这家公司这个月的对话
  原处出题；没有开单权的照下一条。采购 / 销售交采购 / 销售引导，收银日汇总、出入库、盘点交「待处理的单」引导（`cc_guides`，不上菜单）。
- 只回 Cowork 页面已有的形状（`PendingItem`），字段是子集：`action` 一律 ``open``，`url` 是这张单在 ERP 里的页面（点开去那里处理，
  选一次、再写一次、标记已处理都在单据页的 Express 弹窗上）：采购 / 销售 / 盘点是单据页，出入库是对应的入库 / 出库 / 调拨页并打开
  这张单，收银日汇总是收银记录页并打开这张日汇总的 Express 弹窗。归哪家公司：单据上的公司；出入库与盘点按仓库的公司。
- 权限：公司在本人可见公司里（`masters.company.allowed_companies`），有这类单据的读权限（与单据上 Express 弹窗同一判据
  `express.api.CAPABILITIES`；出入库另要这个方向的权限，同出入库单的读权限），看这类单据的全部（岗位勾了只看自己的才只看本人录入的，`guard.scope_filters`），
  同单据列表。收银日汇总是全天合计，没有归属人：只有主账号与勾了「看全部记录」的人看得到（`guard.WHOLE_OF`）。
- **读账本状态的地方只有 `_ledger_rows` 一个函数**（单据上的通用账本栏 ``ledger_state`` / ``ledger_reason``，评估 2026-11-02
  §12 第 6 条）。
- 状态变了（共用写账通道交回 `push.job_changed`）：这张单进出「待处理」时，经共用层 `projects.announce` 给能看这家公司的人推
  ``pearnly.project``（``upsert``，``part = "pending"``），页面重取计数与列表（`notify`）。
"""
from __future__ import annotations

import re
from typing import NamedTuple

import frappe
from frappe import _

from pearnly_erp_portal.access import guard
from pearnly_erp_portal.express import contracts, conversation

PURCHASE = "Purchase Document"
SALES = "ERP Sales Document"
STOCK = "ERP Stock Entry"
COUNT = "ERP Stock Count"
POS_DAY = "ERP POS Day Summary"


class Kind(NamedTuple):
    capability: str  # 读权限（同 `express.api.CAPABILITIES` 的查看权）
    route: str  # 单据页（出入库按方向另取，`STOCK_ROUTES`）
    party: str  # 对方名称字段（没有对方的单据为空）
    tax: str  # 对方税号字段（销售单自己没存，取客户主档上的）
    number: str  # 单号字段
    date: str  # 日期字段
    total: str  # 金额字段（没有金额的单据为空）
    ready: str  # 「可以写了」的状态（同 `push.ready`）
    by_warehouse: bool  # 单据上没有公司栏，按仓库的公司


KINDS = {PURCHASE: Kind("purchase.read", "pearnly-purchase", "supplier_name", "supplier_tax_id", "system_no", "doc_date", "grand_total",
                        "submitted", False),
         SALES: Kind("sales.read", "pearnly-sales", "buyer_name", "customer.tax_id", "system_no", "doc_date", "grand_total", "submitted", False),
         POS_DAY: Kind("cashier.read", "pearnly-pos-receipts", "", "", "name", "day", "grand_total", "submitted", False),
         STOCK: Kind("stock.read", "", "", "", "doc_no", "posting_date", "", "submitted", True),
         COUNT: Kind("count.read", "pearnly-stock-count", "", "", "title", "posted_at", "", "Posted", True)}
STOCK_ROUTES = {"in": "pearnly-stock-in", "out": "pearnly-stock-out", "transfer": "pearnly-stock-transfer",
                "adjust": "pearnly-stock-adjust"}  # 物料调整（岳父 11-06）
# 写账前置判定的单号前缀（`express.precheck`）：采购、销售同代录；收银日汇总 / 退货单、出入库单、盘点另起
PRECHECK_PREFIXES = {"P": PURCHASE, "S": SALES, "D": POS_DAY, "T": STOCK, "C": COUNT}
# 要人选的单在 CC 里交给哪项按单据的引导、要什么开单权（同 `express.precheck.WRITE`，采购 / 销售另同对话收单
# `integrations.intake.DIRECTION_CAPABILITY`，测试比对；那两个模块重，列表不导入）
POSTED = "posted"   # 只办待处理交来的单的引导（`cc_guides`，声明 ``handed``）
GUIDED = {PURCHASE: ("purchase", "purchase.write"), SALES: ("sales", "sales.write"), POS_DAY: (POSTED, "cashier.write"),
          STOCK: (POSTED, "stock.write"), COUNT: (POSTED, "count.write")}
LIMIT_MAX = 200  # 接口一页最多几张（一次回包别太大）；要后面的带 ``start`` 再取，张数与计数永远按全部算
# 停下的原因码 → 文案词条（与单据页 `public/desk/transactions.js` 的 EXPRESS_REASONS 同一张表，契约测试比对）
REASONS = {
    "express.company_tax_missing": "express.reason.taxMissing", "express.account_set_missing": "express.reason.noBook",
    "express.no_writer": "express.reason.noWriter", "express.masters_reading": "express.reason.reading",
    "express.masters_offline": "express.reason.offline", "express.masters_update_needed": "CC Desktop needs an update",
    "express.masters_failed": "company.syncExpress.failed",
    "cc_desktop.result_unknown": "express.reason.resultUnknown",
    "push.result_unknown": "express.reason.resultUnknown",  # 同上，原来那台电脑核不了、问人的（`push.UNKNOWN_ASK`，代录任务的原因）
    "mrerp.confirmed_not_entered": "mrerp.reason.checkedNotEntered",
    "express.confirmed_not_entered": "mrerp.reason.checkedNotEntered",  # 人在 Express 核对过、没有入账（`push.resolve_unknown`）
    "express.account_period_mismatch": "express.reason.periodOutside",
    "express.stock_book_missing": "express.reason.noStockBook", "express.pos_net_negative": "express.reason.posNetNegative",
    "express.pos_refund_waiting": "express.reason.refundWaiting", "pos_refund_items_invalid": "express.reason.refundItems",
    "express.pos_refund_cross_year": "express.reason.refundCrossYear",
    "express.pos_refund_original_manual": "express.reason.refundOriginalManual",
    "express.warehouse_unmapped": "express.reason.warehouseUnmapped",
    "express.item_unmapped": "express.reason.itemUnmapped",
    "express.operator_owned": "express.reason.operatorOwned",
    "express.printed_total_missing": "express.reason.printedTotalMissing",
    "express.printed_total_mismatch": "express.reason.printedTotalMismatch",
    "express.printed_vat_missing": "express.reason.printedVatMissing",
    "express.cc_desktop_not_connected": "No computer connected", "express.cc_desktop_offline": "express.reason.offline",
    "express.voided_after_write": "express.reason.voidedAfterWrite",
    "cc_desktop.result_unknown:moved_during_write": "express.reason.writtenNeedsHandling",  # 迟到写成转人工（单号在单据上）
    # 账本是 MR.ERP 的公司（`mrerp.contracts`；开关 MRERP_LEDGER_ENABLED 关着时不会出现）
    "mrerp.not_configured": "mrerp.reason.notConfigured", "mrerp.login_missing": "mrerp.reason.loginMissing",
    "mrerp.account_busy": "mrerp.reason.accountBusy",
    "mrerp.importing": "mrerp.reason.importing", "mrerp.voided_after_write": "mrerp.reason.voidedAfterWrite",
    # 写账件被撤下（共用通道 `cc_desktop.jobs.cancel` 的原因，11-15 线上右栏露出英文 cancelled）：撤销 / 换了一件 / 来源作废 → 已取消；
    # 断开 Express 时撤的 → 未写入（已断开）
    "cancelled": "Cancelled", "replaced": "Cancelled", "voided": "Cancelled", "express.withdrawn": "Cancelled",
    "disconnected": "express.state.detached", "express.disconnected": "express.state.detached",
    "mrerp.disconnected": "mrerp.state.detached",  # 公司已改接 Express，单据还没写进 MR.ERP
}
# 电脑回报的「[错误码] 原文」里认得的码（同单据页 EXPRESS_CODES）；其余码用 `express.error.<码>`，没有译文的原样
CODES = {"PERIOD_LOCKED": "express.reason.periodLocked", "STOCK_INSUFFICIENT": "express.reason.stockInsufficient",
         "OPERATOR_STOPPED": "Cancelled"}  # 代录点了停止（`operator.withdraw`）：同直写撤回
# MR.ERP 导入结论存的原因：结果不明是「mrerp.result_unknown: <码>」；失败是共用层的「码」「码:细节」「码; 原文」（不带方括号；
# 大写 ERR_ 码与小写防呆码），
# 译文在 `mrerp.error.<码>`（同 Cowork `intake.error.<码>` 的四语），没有译文的原样
MRERP_UNKNOWN = "mrerp.result_unknown"
MRERP_RETRY = "mrerp.retry:"  # 「mrerp.retry:<第几次>:<上一次的原因>」（`mrerp.contracts.RETRY`）
_MRERP_CODE = re.compile(r"^(ERR_[A-Z0-9_]+|[a-z][a-z0-9_]*)(?=$|[:;])")  # 共用层的 ERR_ 码与防呆码（mrerp_credit_note、date_future…）
_BARE_CODE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*$")
# 「码:细节」也只是码（low_confidence:vendor_missing,invoice_no_missing）：没有译文时同样不原样给人看
_CODE_DETAIL = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*:[a-z0-9_,.:]*$")  # 只有小写码、没有原文的原因（cancelled、cc_desktop.result_unknown…）
STATES = {contracts.HELD: "Pending", contracts.FAILED: "Failed", contracts.MISMATCH: "Mismatch"}


def line_key(doctype, name) -> str:
    """LINE 卡片「保存」后在等这张单写账结果的键（`pearnly_core.line_ui.receipt`，`integrations.handlers._await`）。"""
    return f"erp:doc:{doctype}:{name}"


def line_changed(doctype, name, values) -> None:
    """账本栏刚写了新状态（`express.push._set` / `mrerp.push._set`）：有了结论（`contracts.ledger_settled`，或清空了状态）、或停在
    要人处理的等待上（`contracts.waiting_on_person`，12-03）而 LINE 上有人在等这张的结果，就排提交后的短任务回结果（用户 11-22）。没人在等只读一次 Redis。"""
    if "ledger_state" not in values:
        return
    state = values["ledger_state"]
    reason = values.get("ledger_reason")
    if state is not None and not contracts.ledger_settled(state, reason) and not contracts.waiting_on_person(state, reason):
        return
    from pearnly_core.line_ui import receipt as line_receipt

    line_receipt.wake(line_key(doctype, name))


# ---------------- 纯判断 ----------------


def reason_code(state, reason) -> str:
    """粗分（同 Cowork `PendingItem.reason_code` 的取值）：要人选 / 失败 / 其余停下。对话里停在「未选账套」的（``ledger_needed``）
    也是要人选：在对话里出卡问一次本对话账套（12-05：原来只能打开单据页、按日期选，对话账套没有入口）。"""
    if str(reason or "").startswith(contracts.CHOICE) or (state == contracts.HELD and reason == conversation.LEDGER_NEEDED):
        return "choice_needed"
    return "failed" if state == contracts.FAILED else "manual"


def stock_shortages(reason) -> list:
    """库存不足的原因里逐件缺货的说法（「物料 · 仓 01：需要 1，现有 0」，解析同 Cowork，共用 `express_rules.push.common.shortages_in_text`）；
    没有回 []。没有分仓结存的账套仓记 all（写「全部」）。"""
    from pearnly_core.express_rules.push import common as push_common

    return [_("express.reason.stockShort").format(row["item"], _("All") if row["loccod"] == "all" else row["loccod"],
                                                   row["need"], row["have"])
            for row in push_common.shortages_in_text(reason)]


def unfit_lines(reason) -> list:
    """换算后放不下的原因里是哪一行、哪个数（「第 2 行 น้ำดื่ม：25 ชิ้น = 2.083333 กล่อง」，写 Express 与 MR.ERP 同一句）；不是这种原因回 []。"""
    from pearnly_core.express_rules.push import book_questions

    found = book_questions.unfit_line(reason)
    return [_("express.reason.unfitLine").format(found[0], found[5], *found[1:5])] if found else []


def reason_label(state, reason) -> str:
    """给人看的一句（按当前语言）：认得的原因码给译文；要人选一次的、没有原因的写状态；电脑回报的码有译文给译文，
    没有译文的不露原文、说状态（12-03 NLT：原文是 CC 桌面版的中文技术信息）。"""
    reason = str(reason or "")
    computer = contracts.waiting_computer_of(reason)
    if computer is not None:
        # 排队中钉在一台不在线的电脑上（单据页同一句）；取不到名称只写「等待电脑」
        return " · ".join(part for part in (_("Waiting for computer"), computer) if part)
    if reason == contracts.BOOK_AWAY:
        return _("Choose the account set")  # 等选过的那本账套回来：自己会接着写，也可以改选（D-213）
    if not reason or reason.startswith(contracts.CHOICE):
        return _(STATES.get(state, "Pending"))
    known = known_label(reason)
    if known:
        return known
    from pearnly_core.cc_desktop.wire import ack_rules

    if ack_rules.error_code(reason) or _BARE_CODE.match(reason) or _CODE_DETAIL.match(reason):
        # 认不得的码不原样给人看，说状态：电脑回的「[码] 原文」原文是 CC 桌面版的中文技术信息（12-03 NLT）；
        # 小写码（11-15 右栏露出 cancelled）、「码:细节」（11-20 露出 low_confidence:…）同
        return _(STATES.get(state, "Pending"))
    return reason  # 服务端存的整句（MR.ERP 回报的「码; 原文」等）照旧


def known_label(reason) -> str:
    """原因有现成四语说法就回它，没有回空串（不回原文）：服务端原因码（:data:`REASONS`）、MR.ERP 结论、写入前通用检查的码
    （`express.fail.<码>` / `mrerp.error.<码>`）、电脑回报的「[码] 原文」（:data:`CODES`、`express.error.<码>`）、
    存成英文原句的服务端说法（有译文的）。ERP 单据与收款（`collection.texts.reason`）共用。"""
    reason = str(reason or "").strip()
    if not reason:
        return ""
    if reason in REASONS:
        return _(REASONS[reason])
    if reason.startswith(MRERP_UNKNOWN):
        return _("mrerp.reason.resultUnknown")
    if reason.startswith(MRERP_RETRY):  # 没发出去、等着自动再试：说上一次为什么没成
        return known_label(reason[len(MRERP_RETRY):].partition(":")[2])
    from pearnly_core.express_rules.push import missing

    lacking = missing.items(reason)  # 票上缺了哪几项：写出来（用户 12-26）；分不出的旧码照下面那句
    if lacking:
        return _("guide.reason.missing").format(missing.words(lacking, _, getattr(frappe.local, "lang", "")))
    bare = _MRERP_CODE.match(reason)
    if bare:
        # 写入前通用检查的码（`express_rules.push` 的 mapper / confidence / ledger：low_confidence:vendor_missing、
        # bad_or_missing_date…）用 `express.fail.<码>`；MR.ERP 的用 `mrerp.error.<码>`（11-20 线上「需要处理」露出 low_confidence:…）
        for key in (f"express.fail.{bare.group(1)}", f"mrerp.error.{bare.group(1)}"):
            text = _(key)
            if text != key:
                return "\n".join([text, *unfit_lines(reason)])
    from pearnly_core.cc_desktop.wire import ack_rules

    code = ack_rules.error_code(reason)  # 「[码] 原文」：码多为大写，收款单的几个照契约小写
    if code in CODES:
        # 库存不足逐行带物料与仓（12-02 线上：LINE 只说「Express 库存不足」，单据页弹窗才有明细）：LINE、CC、待处理与单据页同一份
        return "\n".join([_(CODES[code]), *stock_shortages(reason)]) if code == "STOCK_INSUFFICIENT" else _(CODES[code])
    if code:
        from pearnly_core.express_rules.push.account_refusal import account_refusal

        said = account_refusal(reason, _)   # 科目不能记账：说清是哪个科目、自己选的还是账套设置的
        if said:
            return said
        key = f"express.error.{code}"
        text = _(key)
        if text != key:
            return text
        if not code.startswith("OPERATOR_"):
            return ""
        # 代录停下的（``[OPERATOR_X]``）：同代录报告的原因句
        from pearnly_core.express_operator import feed

        return feed.reason_line(reason, _)
    if _BARE_CODE.match(reason) or _CODE_DETAIL.match(reason):
        return ""
    text = _(reason)  # 存成英文原句的服务端说法：有译文才给
    return text if text != reason else ""


def counts(items) -> dict:
    """`{"total": n, "companies": {公司: n}, "unassigned": 0}`（同 Cowork `pending.counts`；ERP 的单都有公司）。"""
    by_company = {}
    for item in items:
        by_company[item["company"]] = by_company.get(item["company"], 0) + 1
    return {"total": sum(by_company.values()), "companies": by_company, "unassigned": 0}


def matches(item, search) -> bool:
    """页面搜索的口径（同 Cowork `pending.matches`）：单号、对方、对方税号（不论横线）、单据号、原因、金额、日期。"""
    needle = str(search or "").strip().lower()
    if not needle:
        return True
    from pearnly_erp_portal.masters import search_rules

    if search_rules.tax_matches(item.get("party_tax"), needle):
        return True
    parts = (item.get("invoice_no"), item.get("counterparty"), item.get("document"), item.get("reason_label"),
             item.get("amount"), item.get("date"))
    from pearnly_core.desk import text_search

    return text_search.matches(parts, needle)


# ---------------- 读 ----------------


def visible(user=None) -> list:
    from pearnly_erp_portal.masters import company as companies

    return list(companies.allowed_companies(user or frappe.session.user))


def _directions(user=None) -> list:
    """出入库单本人能看的方向（同出入库单的读权限 `inventory.access.entry_permission`）。"""
    return [key for key in STOCK_ROUTES if guard.has("stock." + key, user=user)]


def _ledger_rows(doctype, *, companies=None, names=None, attention=True, user=None) -> list:
    """**账本状态只在这里读**（单据上的通用账本栏 ``ledger_state`` / ``ledger_reason``），回的行统一成同名的键。

    - ``attention``（默认）：这几家公司（``companies``）里「写账本没成、要人处理」的单，可以写了的、按 `guard.scope_filters` 看（默认全部），
      新 → 旧，全部（12-22：原来每类只取最新 500 张，旧的不进列表、计数、早报）；出入库只看本人能看的方向；
    - ``attention=False`` + ``names``：这几张单此刻的账本状态（状态变了时比对进出「待处理」用，不按人筛）。"""
    kind = KINDS[doctype]
    fields = ["name", "status", kind.date, kind.number, "ledger_state", "ledger_reason", "ledger_book", "ledger_book_from",
              "modified"]
    fields += [field for field in (kind.party, kind.total) if field]
    fields += [f"{kind.tax} as party_tax"] if kind.tax else []
    fields += ["warehouse"] if kind.by_warehouse else ["company"]
    fields += ["direction"] if doctype == STOCK else []
    owners = {}
    if attention:
        if not companies:
            return []
        if kind.by_warehouse:
            owners = {row.name: row.company for row in frappe.get_all(  # bounded: 这几家公司的仓
                "ERP Warehouse", filters={"company": ["in", list(companies)]}, fields=["name", "company"],
                limit_page_length=0)}
            if not owners:
                return []
            mine = {"warehouse": ["in", list(owners)]}
        else:
            mine = {"company": ["in", list(companies)]}
        if doctype == STOCK:
            directions = _directions(user)
            if not directions:
                return []
            mine["direction"] = ["in", directions]
        filters = {**mine, "status": kind.ready, "ledger_state": ["in", list(contracts.ATTENTION_STATES)],
                   **guard.scope_filters(doctype, user)}
    else:
        if not names:
            return []
        filters = {"name": ["in", list(names)]}
    rows = frappe.get_all(doctype, filters=filters, fields=fields, order_by="modified desc, name desc",  # bounded: 写账本没成、要人处理的单
                          limit_page_length=0)
    out = []
    for row in rows:
        if attention and not contracts.needs_person(row.ledger_state, row.ledger_reason):
            continue
        company = row.get("company")
        if kind.by_warehouse:
            company = owners.get(row.warehouse) if attention else \
                frappe.db.get_value("ERP Warehouse", row.warehouse, "company") if row.warehouse else None
        out.append({"doctype": doctype, "name": row.name, "company": company or "", "status": row.status,
                    "ready": row.status == kind.ready, "date": str(row.get(kind.date) or "")[:10],
                    "number": row.get(kind.number) or row.name, "party": (row.get(kind.party) or "") if kind.party else "", "party_tax": row.get("party_tax") or "",
                    "total": row.get(kind.total) if kind.total else None, "direction": row.get("direction") or "",
                    "ledger_state": row.ledger_state or "", "ledger_reason": row.ledger_reason or "",
                    # 单上记着本对话账套（建单时，`push.queue`）：「没有账套」说的是那本没连接，不是日期不在期间里
                    "recorded": bool(conversation.recorded(row)),
                    "modified": str(row.modified or "")})
    return out


def ledger_of(doctype, name) -> dict | None:
    """一张单此刻的账本状态（`_ledger_rows` 读）；不是写账本的单据、没有这张回 None。"""
    if doctype not in KINDS or not name:
        return None
    found = _ledger_rows(doctype, names=[name], attention=False)
    return found[0] if found else None


def needs_person(row) -> bool:
    """`ledger_of` 的一行算不算「待处理」（同 `_ledger_rows` 的口径：可以写了、状态要人处理）。"""
    return bool(row) and bool(row.get("ready")) and contracts.needs_person(row.get("ledger_state"),
                                                                          row.get("ledger_reason"))


def _amount(value) -> str:
    return contracts.money(value) if value not in (None, "") else ""


def _url(row) -> str:
    route = STOCK_ROUTES.get(row["direction"], "") if row["doctype"] == STOCK else KINDS[row["doctype"]].route
    return f"/desk/{route}/{row['name']}"


def _item(row, no_book=None, writable=()) -> dict:
    """待处理的一行；``writable``：本人有开单权的单据类型（:func:`writable`，一批算一次）。"""
    item = {"document": row["name"], "company": row["company"], "doctype": row["doctype"],
            "reason_code": reason_code(row["ledger_state"], row["ledger_reason"]),
            # 「没有账套」说出日期与已连接各本的期间（用户 11-14；每家公司只查一次，`target.no_book_texts`）
            "reason_label": _no_book_label(row, no_book) if row["ledger_reason"] == contracts.NO_BOOK
            else reason_label(row["ledger_state"], row["ledger_reason"]),
            "invoice_no": row["number"], "counterparty": row["party"], "party_tax": row.get("party_tax") or "", "amount": _amount(row["total"]),
            "date": row["date"], "filename": "", "month": row["date"][:7], "action": "open", "url": _url(row)}
    if item["reason_code"] == "choice_needed":
        # 要人选的单（含对话里停在未选账套的）：带写账前置判定的单号（`express.precheck`），对话尾部的确认卡片、待处理引导交给单据
        # 引导时按它判、答——对话里的卡最前面问本对话账套（`guide.documents.ledger_question`）；单据页照旧能打开
        item["doc_id"] = precheck_id(row["doctype"], row["name"])
        # 本人有开单权的：带上业务，CC 里点这一行在这家公司这个月的对话开单据引导，原处出题、答完接着写（12-05 起停在未选账套的，
        # 12-22 起全部要人选的、五种单同一条）。没有开单权的引导开不成，照旧只给 ``url`` 打开单据页
        if row["ledger_state"] == contracts.HELD and row["doctype"] in writable:
            item["guide"] = GUIDED[row["doctype"]][0]
    return item


def writable(user=None) -> tuple:
    """本人有开单权的写账本单据类型（按 :data:`GUIDED`）。"""
    return tuple(doctype for doctype, (_business, capability) in GUIDED.items() if guard.has(capability, user=user))


def guide_of(doc_id) -> str:
    """待处理的单号（``P:`` / ``S:`` / ``D:`` / ``T:`` / ``C:``）交给哪项引导；别的回空。"""
    prefix, _sep, name = str(doc_id or "").partition(":")
    return GUIDED[PRECHECK_PREFIXES[prefix]][0] if prefix in PRECHECK_PREFIXES and name else ""


def _no_book_label(row, no_book) -> str:
    """「没有账套」那一句：单上记的本对话账套没连接时照实说那本（`target.recorded_missing_text`）；否则说出日期与已连接各本的期间。"""
    if row.get("recorded"):
        from pearnly_erp_portal.express import target

        return target.recorded_missing_text()
    if row["company"] in (no_book or {}) and row["date"]:
        return no_book[row["company"]](row["date"])
    return reason_label(row["ledger_state"], row["ledger_reason"])


def precheck_id(doctype, name) -> str:
    """单据 → 写账前置判定的单号（``P:<名>`` 等）；不是写账本的单据回空。"""
    prefix = next((key for key, value in PRECHECK_PREFIXES.items() if value == doctype), "")
    return f"{prefix}:{name}" if prefix and name else ""


def _items(companies, user=None) -> list:
    rows = []
    for doctype, kind in KINDS.items():
        if guard.has(kind.capability, user=user):
            rows += _ledger_rows(doctype, companies=companies, user=user)
    rows.sort(key=lambda row: (row["modified"], row["name"]), reverse=True)
    stopped = {row["company"] for row in rows
               if row["ledger_reason"] == contracts.NO_BOOK and row["company"] and not row.get("recorded")}
    no_book = None
    if stopped:
        from pearnly_erp_portal.express import target

        no_book = target.no_book_texts(stopped)
    mine = writable(user) if rows else ()
    return [_item(row, no_book, mine) for row in rows]


def _shown(items) -> list:
    """给页面 / CC 的行：只供搜索比的对方税号不带出去（行的形状不变）。"""
    return [{key: value for key, value in item.items() if key != "party_tax"} for item in items]


def listed(companies=None, search=None) -> list:
    """要人处理的单，全部（当前用户看得到的，新 → 旧）；``companies`` 给了只看这几家（不在本人可见公司里的不算）。"""
    mine = visible()
    if companies is not None:
        mine = [name for name in mine if name in companies]
    return _shown(item for item in _items(mine) if matches(item, search))


def pending(company=None, limit=None, search=None, start=None) -> dict:
    """:func:`listed` 的一页：`{"items": [...], "count": 全部几张}`；给了 `company` 只看这家。"""
    try:
        limit = max(1, min(int(limit or LIMIT_MAX), LIMIT_MAX))
    except (TypeError, ValueError):
        limit = LIMIT_MAX
    try:
        start = max(0, int(start or 0))
    except (TypeError, ValueError):
        start = 0
    items = listed([company] if company else None, search)
    return {"items": items[start:start + limit], "count": len(items)}


def pending_counts() -> dict:
    """侧栏用：按公司计数与总数（`counts`）。`months`（Code 版 CC B3）：按「公司 · 月份」的数与本人这家这个月的对话
    （共用层 `sessions.pending_months`，同 Cowork，只读）。"""
    from pearnly_core.assistant import sessions

    items = _items(visible())
    return {**counts(items), "months": sessions.pending_months(items)}


# ---------------- 状态变了 ----------------


def notify(doctype, name, before) -> None:
    """单据的账本状态刚改过（共用写账通道交回的同一事务里）：``before`` 是改之前的 `ledger_of`。进出「待处理」时给能看
    这家公司的人推一次（提交后）。推不出去不影响写回。"""
    if doctype not in KINDS:
        return
    try:
        after = ledger_of(doctype, name)
        if not after or not after["company"] or needs_person(before) == needs_person(after):
            return
        from pearnly_erp_portal.masters import cc_service

        cc_service.announce(after["company"], part="pending")
    except Exception:
        frappe.log_error(title="ERP pending announce failed")
    finally:
        _operator_receipt(doctype, name)


def _operator_receipt(doctype, name) -> None:
    """代录事件源的只读入口（共用层，统一对话框架 14.2）：代录的单据编号是 ``P:<名>`` / ``S:<名>``（``operator.KINDS``）；CC 放票
    提交出的单，代录任务里记的是放票时的收单记录 ``I:<记录>``，一并交上（11-17 验收：只交 ``P:`` 时任务按旧编号找不到，一直「排队中」）。"""
    try:
        from pearnly_core.express_operator import feed
        from pearnly_erp_portal.express import operator

        prefix = next((key for key, value in operator.KINDS.items() if value[0] == doctype), "")
        if prefix:
            feed.receipt([f"{prefix}:{name}", *operator.intake_ids(doctype, name)])
    except Exception:
        frappe.log_error(title="ERP operator receipt failed")


__all__ = ["GUIDED", "KINDS", "POSTED", "PRECHECK_PREFIXES", "REASONS", "guide_of", "writable", "STOCK_ROUTES", "counts", "ledger_of", "listed", "matches", "needs_person", "notify", "pending", "pending_counts",
           "precheck_id", "reason_code", "reason_label", "stock_shortages", "unfit_lines"]
