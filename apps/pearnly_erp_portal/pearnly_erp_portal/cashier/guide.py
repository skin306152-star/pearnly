"""ERP 收银查询的引导式（CC 对话里点「收银」，评估 docs/work/2026-11-30-cc-erp-parity-docs.md P4）：声明 `cashier.cc_guide.GUIDES` 点名的产品函数。

只读：看什么（当前班次 / 班次汇总 / 班次记录导出 / 收银记录）→ 班次（汇总时，服务端翻页）→ 日期段（导出、收银记录时必答，推荐本对话月份，点一下即可）
→ 收银记录的类型、状态、搜索词（都可不答；搜索同收银记录页搜索框：单号、客户名）→ 确定 → 结果卡。全部只转调收银三页同一组服务函数：
当前班次 `shifts.current_shift`（收银台 `api_current_shift`）、班次汇总 `shifts.summary`（交班记录页 `api_shift_summary`）、
班次记录 `shifts.list_shifts` + 导出 `output.workbook`（交班记录页按筛选出的行导出，`api_shifts_export`）、
收银记录 `sales.count_sales`（收银记录页 `api_sale_total`，同一份条件）。权限（cashier.read / shifts.read / receipts.read）、
公司收银开关、看谁的单 / 班（默认本公司全部，`guard.own_only`）都由这些函数自己判；在本对话公司下执行（`masters.company.acting`）。
退款、作废、开关班、柜台收款不进 CC（主会话 11-30 ②；地图 cc_na）。
"""
from __future__ import annotations

import calendar
import contextlib

import frappe
from frappe import _
from pearnly_core.assistant.guide import reasons

CURRENT, SUMMARY, SHIFTS, RECEIPTS = "current", "summary", "shifts", "receipts"
# 码、选项上的字、要的能力码（有其一就列；同各接口取数前的 guard）
ACTIONS = ((CURRENT, "guide.option.cashier.current", ("cashier.read",)),
           (SUMMARY, "guide.option.cashier.summary", ("cashier.read", "shifts.read")),
           (SHIFTS, "nav.posShifts", ("shifts.read",)),
           (RECEIPTS, "nav.posReceipts", ("receipts.read",)))
CAPABILITIES = ("cashier.read", "shifts.read", "receipts.read")
SALE_TYPES = (("sale", "trade.kind.sale"), ("refund", "trade.kind.refund"))
STATES = (("completed", "trade.state.completed"), ("void", "trade.state.void"))
REFUSED = (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError)


@contextlib.contextmanager
def _acting(ctx):
    from pearnly_erp_portal.masters import company as companies

    with companies.acting(str(ctx.get("company") or "")):
        yield


def _has(capability, user=None) -> bool:
    from pearnly_erp_portal.access import guard

    return guard.has(capability, user)


def allowed(user) -> bool:
    """菜单上出不出「收银」：同侧栏收银三页——有收银读取的任一能力，且能用的公司里有一家开了收银台（`masters.company.pos_enabled_any`）。"""
    if not user or user == "Guest" or not any(_has(code, user) for code in CAPABILITIES):
        return False
    from pearnly_erp_portal.masters import company as companies

    return companies.pos_enabled_any(user)


def _answer(ctx, key, default=""):
    return (ctx.get("answers") or {}).get(key) or default


def _only(rows, codes):
    wanted = {str(code) for code in codes}
    return {"options": [row for row in rows if row["code"] in wanted], "more": False}


def _fixed(pairs, codes):
    rows = [{"code": code, "name": _(label)} for code, label in pairs]
    return _only(rows, codes) if codes is not None else {"options": rows, "more": False}


def action_options(ctx, txt="", start=0, page_length=20, codes=None):
    return _fixed([(code, label) for code, label, needs in ACTIONS if any(_has(need) for need in needs)], codes)


def sale_type_options(ctx, txt="", start=0, page_length=20, codes=None):
    return _fixed(SALE_TYPES, codes)


def status_options(ctx, txt="", start=0, page_length=20, codes=None):
    return _fixed(STATES, codes)


def _shift_row(row) -> dict:
    opened = str(row.get("opened_at") or "")[:16]
    note = " · ".join(part for part in (row.get("terminal") or "", row.get("cashier_name") or "", opened) if part)
    return {"code": row["name"], "name": row["name"], **({"note": note} if note else {})}


def shift_options(ctx, txt="", start=0, page_length=20, codes=None):
    """交班记录页同一个列表（`shifts.list_shifts`：本公司的收银台、默认全部班次（岗位勾了只看自己的才只看本人的），服务端翻页、开班时间新的在前）；
    ``codes`` 给了只核这几个（同一道权限，越权的取不到）。"""
    from pearnly_erp_portal.cashier import shifts

    with _acting(ctx):
        if codes is not None:
            wanted = [str(code) for code in codes]
            rows = shifts.list_shifts(names=wanted, limit=len(wanted) or 1) if wanted else []
            return {"options": [_shift_row(row) for row in rows], "more": False}
        start, size = max(0, int(start or 0)), max(1, int(page_length or 20))
        rows = shifts.list_shifts(start=start, limit=size + 1)
    return {"options": [_shift_row(row) for row in rows[:size]], "more": len(rows) > size}


def _month(ctx):
    period = str(ctx.get("period") or "")
    try:
        year, month = int(period[:4]), int(period[5:7])
    except ValueError:
        return None
    return (year, month) if 1 <= month <= 12 else None


def date_from_default(ctx):
    """推荐本对话月份的第一天（点了才算）。"""
    found = _month(ctx)
    return {"value": f"{found[0]:04d}-{found[1]:02d}-01", "source": "conversation"} if found else None


def date_to_default(ctx):
    found = _month(ctx)
    if not found:
        return None
    return {"value": f"{found[0]:04d}-{found[1]:02d}-{calendar.monthrange(*found)[1]:02d}", "source": "conversation"}


def to_check(ctx, value) -> str:
    """截止日不早于起始日。"""
    start = str(_answer(ctx, "date_from"))
    return "trade.export.error.dateOrder" if start and value and str(value) < start else ""


def draft(ctx, values) -> dict:
    return {"draft": "|".join(str(values.get(key) or "") for key in ("action", "shift", "date_from", "date_to",
                                                                       "sale_type", "status", "search"))}


def _money(value) -> str:
    return f"{float(value or 0):,.2f}"


def _facts(data) -> str:
    """班次汇总的一行事实（收银台交班那张汇总同一组字段与词）。"""
    return " · ".join((f"{_('trade.salesCount')} {int(data.get('sales_count') or 0)}",
                       f"{_('trade.refundCount')} {int(data.get('refund_count') or 0)}",
                       f"{_('trade.gross')} {_money(data.get('gross'))}",
                       f"{_('trade.net')} {_money(data.get('net'))}",
                       f"{_('trade.expectedCash')} {_money(data.get('expected_cash'))}"))


def _shift_done(data) -> dict:
    shift = data.get("shift") or {}
    state = _(f"trade.state.{shift.get('status')}") if shift.get("status") else ""
    return {"status": "entered", "label": str(shift.get("name") or ""),
            "state_text": " · ".join(part for part in (state, _facts(data)) if part)}


def confirm(ctx, values, draft, consent) -> dict:
    """只读：转调收银三页同一组服务函数，回结果卡（汇总一行事实 / 导出文件 / 笔数）；业务拒绝原句退回第一步。"""
    action = values["action"]
    try:
        with _acting(ctx):
            if action == CURRENT:
                from pearnly_erp_portal.cashier import shifts

                data = shifts.current_shift()
                if not data:
                    return {"status": "held", "reason_text": _("trade.noShift")}
                return _shift_done(data)
            if action == SUMMARY:
                from pearnly_erp_portal.cashier import shifts

                return _shift_done(shifts.summary(values["shift"]))
            if action == SHIFTS:
                return _shifts_file(ctx, values)
            from pearnly_erp_portal.cashier import sales

            query = {key: values[key] for key in ("date_from", "date_to", "sale_type", "status") if values.get(key)}
            if values.get("search"):
                query["q"] = values["search"]
            count = sales.count_sales(**query)
            return {"status": "entered", "label": _("nav.posReceipts"), "state_text": _("guide.fact.cashier.receipts").format(count)}
    except REFUSED as error:
        frappe.db.rollback()
        frappe.clear_messages()
        return {"returned": {"action": {"reason": "cashier_refused", "text": reasons.said(error)}}}


def _shifts_file(ctx, values) -> dict:
    """交班记录页先按日期筛、再「导出」那几行（`output.workbook(names)`，同一份取数与权限）；一个班次都没有不出文件。"""
    from pearnly_erp_portal.cashier import shifts
    from pearnly_erp_portal.masters import company_export

    names = [row["name"] for row in shifts.list_shifts(date_from=values.get("date_from"), date_to=values.get("date_to"), limit=0)]
    if not names:
        return {"status": "held", "reason_text": _("No Data")}
    before = getattr(frappe.local, "pearnly_assistant", None)
    frappe.local.pearnly_assistant = {**(before or {}), "session_id": str(ctx.get("session") or "")}
    try:
        # 放进对话要在这段对话里做（同收发存报表引导）；行数多的同网页转后台（12-22）
        made = company_export.deliver(ctx.get("company"), count="pearnly_erp_portal.cashier.output.export_size",
                                      build="pearnly_erp_portal.cashier.output.workbook", args={"names": names},
                                      filename=f"{_('Shift Records')}.xlsx",
                                      content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    finally:
        frappe.local.pearnly_assistant = before
    return {**made, "label": f"{_('Shift Records')}.xlsx"}
