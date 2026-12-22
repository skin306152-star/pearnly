"""搜公司认哪些字（S1 12-22 用户「都按建议」）：CC 公司列表、选公司弹窗、「从连接添加」、收款引导、LINE 同一份字段——
记录号、名称、简称、税号、分店号（`search_rules.COMPANY`），另加这家账套的目录名、键、年度。"""
from __future__ import annotations

import re

import frappe

from pearnly_core.cc_desktop import books
from pearnly_core.desk import text_search
from pearnly_erp_portal.masters import search_rules


def years(day) -> list:
    year = str(day or "")[:4]
    return [year, str(int(year) + 543)] if re.fullmatch(r"\d{4}", year) else []


def book_words(rows) -> dict:
    """``{税号: [账套目录名、键、年度…]}``：这几家公司的账套一次查回（只用来搜，已停用的旧本也认）。"""
    taxes = sorted({"".join(ch for ch in str(row.get("tax_id") or "") if ch.isdigit()) for row in rows} - {""})
    out = {}
    for row in frappe.get_all(books.BOOK, filters={"tax_id": ["in", taxes]}, limit_page_length=0,  # bounded: 一个租户的账套
                              fields=["tax_id", "path", "book_key", "root", "period_end"]) if taxes else []:
        folder = str(row.path or "").replace("/", "\\").rstrip("\\").rsplit("\\", 1)[-1]
        out.setdefault(row.tax_id, []).extend([folder, str(row.book_key or ""), str(row.root or ""), *years(row.period_end)])
    return out


def pick(rows, text) -> list:
    """公司行（带 `search_rules.COMPANY` 那几列）里搜到的：顺序对的在前。没打字原样回、不查账套。"""
    rows = list(rows)
    if not text_search.words(text):
        return rows
    known = book_words(rows)
    return text_search.pick(rows, text, lambda row: [*(row.get(field) for field in search_rules.COMPANY),
                                                     *known.get(str(row.get("tax_id") or ""), ())])
