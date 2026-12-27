"""导出弹窗交上来的条件（多产品共用，页面一侧是 ``desk/export-dialog.js``）。

导出的范围只由弹窗里看得见的几格决定（用户 12-27）：各产品的导出接口在这里声明自己有哪几格、每格收什么，别的键一律不理
（列表上的搜索与筛选带不进来），不在选项里的值拒绝——不悄悄丢掉，丢掉就比人选的多。权限不在这里：各页取数那一层照旧判。
"""
from __future__ import annotations

import math

import frappe
from frappe import _

DATE, TEXT, NUMBER = "date", "text", "number"  # TEXT：主档的记录名；是不是本公司的由取数那一层管
BLANK = (None, "", "all")


def chosen(values, allowed: dict) -> dict:
    """``allowed``：``{格: DATE | TEXT | NUMBER | 选项}``；选项那种一格可以带几个码（同一个词的几个码）。空着的、「全部」不带。"""
    values = frappe.parse_json(values) if isinstance(values, str) else values
    if values and not isinstance(values, dict):
        _refuse()
    out = {}
    for key, kind in allowed.items():
        value = (values or {}).get(key)
        if isinstance(value, (list, tuple)):
            if not value:
                continue
        elif value in BLANK:
            continue
        out[key] = _checked(value, kind)
    return out


def _checked(value, kind):
    if kind not in (DATE, TEXT, NUMBER):
        several = isinstance(value, (list, tuple))
        if any(not isinstance(item, str) or item not in kind for item in (value if several else [value])):
            _refuse()
        return list(value) if several else value
    if isinstance(value, (list, tuple, dict)):
        _refuse()
    if kind == TEXT:
        return str(value)
    try:
        if kind == NUMBER:
            number = float(str(value).replace(",", ""))
            if not math.isfinite(number):
                _refuse()
            return number
        return str(frappe.utils.getdate(value))
    except Exception:  # noqa: BLE001 - 认不出的日期、数字都是同一句
        _refuse()


def _refuse():
    frappe.throw(_("Invalid value"))


def options(doctype, fieldname) -> tuple:
    """DocType 那一栏的选项，与弹窗里的下拉同一处来源。"""
    found = frappe.get_meta(doctype).get_field(fieldname).options or ""
    return tuple(option for option in found.split("\n") if option)


__all__ = ["DATE", "NUMBER", "TEXT", "chosen", "options"]
