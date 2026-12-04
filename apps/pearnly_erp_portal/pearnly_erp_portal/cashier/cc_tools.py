"""ERP 版 CC 的收银只读工具（评估 docs/work/2026-11-30-cc-erp-parity-docs.md P4）：当前班次、班次汇总、班次记录、收银记录、一张小票，
只转调收银三页同一组服务函数（权限、公司收银开关、看谁的（`guard.own_only`）都由它们判；工具执行期间当前公司 = 本对话公司，`masters.cc_tools.acting_filed`）。
退款、作废、开关班、柜台收款不进 CC（主会话 11-30 ②）；导出班次记录走「收银」引导卡。
"""
import json

import frappe

PAGE = 20


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _start(tool_input) -> int:
    try:
        return max(0, int(tool_input.get("start") or 0))
    except (TypeError, ValueError):
        return 0


def cashier(tool_input) -> str:
    from pearnly_erp_portal.cashier import sales, shifts

    kind = str(tool_input.get("kind") or "")
    try:
        if kind == "current_shift":
            return _json({"shift": shifts.current_shift()})
        if kind == "shift_summary":
            return _json(shifts.summary(str(tool_input.get("shift") or "")))
        if kind == "receipt":
            return _json(sales.get_sale(str(tool_input.get("receipt") or "")))
        start = _start(tool_input)
        dates = {key: tool_input[key] for key in ("date_from", "date_to") if tool_input.get(key)}
        if kind == "shifts":
            rows = shifts.list_shifts(**dates, start=start, limit=PAGE + 1)
            return _json({"more": len(rows) > PAGE, "shifts": rows[:PAGE]})
        if kind == "receipts":
            query = {**dates, **{key: tool_input[key] for key in ("shift", "sale_type", "status", "q") if tool_input.get(key)}}
            rows = sales.list_sales(**query, start=start, limit=PAGE + 1)
            return _json({"total": sales.count_sales(**query), "more": len(rows) > PAGE, "receipts": [
                {key: row.get(key) for key in ("name", "receipt_no", "sold_at", "sale_type", "status", "customer_name",
                                               "grand_total", "paid_total", "shift", "ledger_docnum")} for row in rows[:PAGE]]})
    except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
        frappe.clear_messages()
        return _json({"error": str(error)[:300]})
    return _json({"error": "kind must be current_shift, shift_summary, shifts, receipts or receipt"})


TOOLS = [
    {"name": "erp_cashier", "label": "Viewed cashier records",
     "description": "Read the cashier of this company, the same data as the cashier, shift records and cashier records pages: "
                    "kind current_shift (the user's open shift with its summary), shift_summary (one shift: sales and refund "
                    "counts, gross, net, totals by payment method, expected cash), shifts (shift list, newest first), receipts "
                    "(receipts with total count; shift keeps one shift's receipts, sale_type sale or refund, status completed or void, "
                    "q matches the receipt number or customer name), receipt (one receipt with its lines and payments). date_from and date_to are YYYY-MM-DD, "
                    "20 per page from start. Read only: refunds, voids, opening or closing a shift and taking payment are done "
                    "at the cashier page; to export shift records open the cashier card with pearnly_guide.",
     "input_schema": {"type": "object", "properties": {
         "kind": {"type": "string", "enum": ["current_shift", "shift_summary", "shifts", "receipts", "receipt"]},
         "shift": {"type": "string"}, "receipt": {"type": "string"}, "date_from": {"type": "string"}, "date_to": {"type": "string"},
         "sale_type": {"type": "string", "enum": ["sale", "refund"]}, "status": {"type": "string", "enum": ["completed", "void"]},
         "q": {"type": "string"}, "start": {"type": "integer"}}, "required": ["kind"]},
     "handler": "pearnly_erp_portal.cashier.cc_tools.cashier"},
]

STEP_NAMES = {"erp_cashier": "Viewing cashier records"}
