# 销项税报告核查（Cowork，用户 2026-09-26 定迁）：生成核查工作簿（services/vat/vat_excel_build.py::build_excel）
# 来源：旧线上 ec2e5c957e6b4be7dee93ffdd2dae9fa83f69188 的同名逻辑，逐字移植，只改导入路径；
# 有意改动：汇总多一个 n_void（作废行的计数，用户 2026-09-30 定）。
"""VAT 对账 4-sheet Excel 生成 · 编排器 + Sheet1/2/4 builder · vat_excel_export 拆分。

样式 → vat_excel_styles · Sheet3(一对一对账)→ vat_excel_sheet3 · sheet body 0 逻辑改。"""

import io
import logging
from typing import List, Dict, Any, Optional

import openpyxl
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from pearnly_cowork.reconciliation.vat_check_core import _derive_period, _get_rep_total, _ocr_validate_invoice
from pearnly_cowork.reconciliation.export.vat_check_i18n import _I18N
from pearnly_cowork.reconciliation.export.vat_check_sheet3 import _build_sheet3
from pearnly_cowork.reconciliation.export.vat_check_styles import (
    FONT_NAME,
    F_NORM,
    F_BOLD,
    F_TITLE,
    FILL_SUM,
    FILL_OK,
    FILL_MISS,
    BORDER_TH,
    AL_R,
    AL_L,
    ROW_HEIGHT,
    _style_header,
    _zebra,
)

logger = logging.getLogger(__name__)


def _build_sheet1(wb, invoices, L):
    # ════════════ Sheet 1 · 发票明细 ════════════
    ws1 = wb.active
    ws1.title = L["sh1"]
    ws1.sheet_properties.tabColor = "2563EB"  # Tab 蓝
    headers1 = L["h_inv"]
    ws1.append(headers1)
    _style_header(ws1, 1, len(headers1))

    # v4.10.22 · OCR 校验色
    FILL_OCR_WARN = FILL_MISS  # 有问题 → 红底(复用)
    FILL_OCR_OK = FILL_OK  # 全通过 → 绿底(复用)
    F_OCR_WARN = Font(name=FONT_NAME, size=10, color="DC2626")
    F_OCR_OK = Font(name=FONT_NAME, size=10, color="16A34A", bold=True)

    # 校验问题 key → 发票明细列号对应关系
    _WARN_COL = {
        "w_invoice_no_empty": 4,
        "w_buyer_name_empty": 3,
        "w_tax_id_bad_length": 2,
        "w_date_parse_fail": 5,
        "w_total_zero": 9,
        "w_vat_rate_mismatch": 8,
        "w_amount_sum_mismatch": 9,
    }

    # v4.10.22 · 先收集每行 OCR 校验结果(稍后在样式循环后应用)
    _inv_ocr_warns: List[List[str]] = []
    for i, inv in enumerate(invoices, 1):
        # Bug 1 · 期间降级
        period_val = _derive_period(inv.get("invoice_date") or "", inv.get("period") or "")
        warn_keys = _ocr_validate_invoice(inv)
        _inv_ocr_warns.append(warn_keys)
        warn_text = " · ".join(L.get(k, k) for k in warn_keys)
        ws1.append(
            [
                i,
                inv.get("buyer_tax_id") or "",
                inv.get("buyer_name") or "",
                inv.get("invoice_no") or "",
                inv.get("invoice_date") or "",
                period_val,
                inv.get("amount_pre_vat") or 0,
                inv.get("vat_amount") or 0,
                inv.get("total_amount") or 0,
                inv.get("filename") or "",
                warn_text if warn_text else L.get("ocr_ok", "✓ OK"),
            ]
        )

    # 合计行
    if invoices:
        last1 = len(invoices) + 1
        sum_row = last1 + 1
        ws1.cell(row=sum_row, column=1, value=L["sum"]).font = F_BOLD
        for col in (7, 8, 9):
            cell = ws1.cell(
                row=sum_row,
                column=col,
                value=f"=SUM({get_column_letter(col)}2:{get_column_letter(col)}{last1})",
            )
            cell.font = F_BOLD
            cell.fill = FILL_SUM
        for c in range(1, len(headers1) + 1):
            ws1.cell(row=sum_row, column=c).fill = FILL_SUM
            ws1.cell(row=sum_row, column=c).border = BORDER_TH
            ws1.cell(row=sum_row, column=c).font = F_BOLD

    # 列宽 + 数字格式 + 斑马 + 行高(先统一设 F_NORM · 后面 OCR pass 再覆盖)
    widths1 = [5, 18, 28, 18, 13, 10, 14, 14, 14, 28, 30]
    for i, w in enumerate(widths1, 1):
        ws1.column_dimensions[get_column_letter(i)].width = w
    for r in range(2, len(invoices) + 2):
        ws1.row_dimensions[r].height = ROW_HEIGHT
        for c in range(1, len(headers1) + 1):
            cell = ws1.cell(row=r, column=c)
            cell.font = F_NORM
            cell.border = BORDER_TH
        for col in (7, 8, 9):
            ws1.cell(row=r, column=col).alignment = AL_R
            ws1.cell(row=r, column=col).number_format = "#,##0.00"
        ws1.cell(row=r, column=11).alignment = AL_L
    _zebra(ws1, 2, len(invoices) + 1, len(headers1))

    # v4.10.22 · OCR 高亮 pass(在通用样式之后应用 · 确保覆盖 F_NORM)
    for i, warn_keys in enumerate(_inv_ocr_warns, 1):
        data_row = i + 1
        ocr_cell = ws1.cell(row=data_row, column=11)
        if warn_keys:
            ocr_cell.fill = FILL_OCR_WARN
            ocr_cell.font = F_OCR_WARN
            for wk in warn_keys:
                col = _WARN_COL.get(wk)
                if col:
                    ws1.cell(row=data_row, column=col).fill = FILL_OCR_WARN
        else:
            ocr_cell.fill = FILL_OCR_OK
            ocr_cell.font = F_OCR_OK

    ws1.freeze_panes = "A2"


def _build_sheet2(wb, report_rows, period_year, period_month, L):
    # ════════════ Sheet 2 · VAT 报告明细 ════════════
    ws2 = wb.create_sheet(L["sh2"])
    ws2.sheet_properties.tabColor = "16A34A"  # Tab 绿
    headers2 = L["h_rep"]
    ws2.append(headers2)
    _style_header(ws2, 1, len(headers2))

    for i, row in enumerate(report_rows, 1):
        # Bug 1 · 期间降级 · 优先用 report_date 算 · fallback period_year/month
        date_str = row.get("report_date") or ""
        period_val = _derive_period(date_str, "")
        if not period_val and period_year and period_month:
            period_val = f"{period_month:02d}/{period_year}"
        # 与核查同一口径：报告只有合计列时合计本身含税，未税按「合计 − VAT」显示，不再把合计当未税再加一遍 VAT。
        vat = row.get("report_vat_amount") or 0
        total = _get_rep_total(row)
        pre = row.get("report_amount_pre_vat")
        if not pre:
            pre = round(total - float(vat or 0), 2) if row.get("report_amount") else 0
        ws2.append(
            [
                i,
                # 发票号、分支配对要用，原来这页没有、屏幕上改不了（2026-09-28 录制读代码发现）
                row.get("report_invoice_no") or "",
                row.get("report_buyer_tax_id") or "",
                row.get("report_buyer_branch") or "",
                row.get("report_buyer_name") or "",
                date_str,
                period_val,
                pre,
                vat,
                total,
            ]
        )

    if report_rows:
        last2 = len(report_rows) + 1
        sum_row2 = last2 + 1
        ws2.cell(row=sum_row2, column=1, value=L["sum"]).font = F_BOLD
        for col in (8, 9, 10):  # Sheet 2 数字列（加了 日期、发票号、分支 列）
            cell = ws2.cell(
                row=sum_row2,
                column=col,
                value=f"=SUM({get_column_letter(col)}2:{get_column_letter(col)}{last2})",
            )
            cell.font = F_BOLD
            cell.fill = FILL_SUM
        for c in range(1, len(headers2) + 1):
            ws2.cell(row=sum_row2, column=c).fill = FILL_SUM
            ws2.cell(row=sum_row2, column=c).border = BORDER_TH
            ws2.cell(row=sum_row2, column=c).font = F_BOLD

    widths2 = [5, 16, 18, 8, 28, 13, 12, 14, 14, 14]
    for i, w in enumerate(widths2, 1):
        ws2.column_dimensions[get_column_letter(i)].width = w
    for r in range(2, len(report_rows) + 2):
        ws2.row_dimensions[r].height = ROW_HEIGHT
        for c in range(1, len(headers2) + 1):
            cell = ws2.cell(row=r, column=c)
            cell.font = F_NORM
            cell.border = BORDER_TH
        for col in (8, 9, 10):
            ws2.cell(row=r, column=col).alignment = AL_R
            ws2.cell(row=r, column=col).number_format = "#,##0.00"
    _zebra(ws2, 2, len(report_rows) + 1, len(headers2))
    ws2.freeze_panes = "A2"


def build_excel(
    invoices: List[Dict[str, Any]],
    report_rows: List[Dict[str, Any]],
    client_name: str = "",
    client_tax_id: str = "",
    period_year: Optional[int] = None,
    period_month: Optional[int] = None,
    lang: str = "th",
    save: bool = True,
):
    """v118.32.4.9.6 · 生成 4-sheet Excel · 返回 (xlsx bytes, task_summary)；``save=False`` 第一项是工作簿本身（结果页照它画）。"""
    if lang not in _I18N:
        lang = "th"
    L = _I18N[lang]
    wb = openpyxl.Workbook()
    _build_sheet1(wb, invoices, L)
    _build_sheet2(wb, report_rows, period_year, period_month, L)
    n_total, n_ok, n_diff, diff_amount_total, task_rows, n_void = _build_sheet3(
        wb, invoices, report_rows, client_name, period_year, period_month, L, lang
    )
    from pearnly_cowork.reconciliation.export import theme

    theme.apply(wb, "vat")  # Cowork 三种复核表统一外观（用户 2026-09-26）
    task_summary = {
        "n_total": n_total,
        "n_ok": n_ok,
        "n_diff": n_diff,
        "n_void": n_void,  # 作废一致 + 作废（无需发票），不在 n_ok / n_diff 里（Cowork 有意改动，2026-09-30）
        "diff_amount_total": round(diff_amount_total, 2),
        "rows": task_rows,
    }
    if not save:
        return wb, task_summary
    bio = io.BytesIO()
    wb.save(bio)
    return bio.getvalue(), task_summary
