"""采购、销售导出共用的取数：列表定下是哪几张之后，单据与明细分批取（原来一张一张地读，几千张要读几万次）。

权限在列表那一层已经判过（`records.rows`：功能、当前公司、只看自己的），这里只按它给的编号取，不另放宽。
"""
import frappe
from frappe.model import float_like_fields
from frappe.utils import cint, flt

CHUNK = 500


def _stored(doctype) -> dict:
    """落库的字段 → 类型；子表、排版用的、虚字段没有列。"""
    from frappe.model import no_value_fields

    return {field.fieldname: field.fieldtype for field in frappe.get_meta(doctype).fields
            if field.fieldtype not in no_value_fields and not field.get("is_virtual")}


def _typed(row, kinds):
    """空的数字写 0、勾选写 0 / 1，同 `Document.as_dict`。"""
    for key, kind in kinds.items():
        if kind == "Check" or kind == "Int":
            row[key] = cint(row.get(key))
        elif kind in float_like_fields:
            row[key] = flt(row.get(key))
    return row


def documents(doctype, names, children):
    """按 ``names`` 的次序逐张给出单据（字典），``children``：``{子表字段: 子表 DocType}``，明细按行号排。取的途中没了的跳过。"""
    kinds = _stored(doctype)
    child_kinds = {field: _stored(child) for field, child in children.items()}
    names = list(names)
    for start in range(0, len(names), CHUNK):
        batch = names[start:start + CHUNK]
        found = {row.name: _typed(row, kinds) for row in frappe.get_all(  # loop-query: 一批一条查询，一批 CHUNK 张  # bounded: 只取这一批
            doctype, filters={"name": ["in", batch]}, fields=["name", *kinds], limit_page_length=0)}
        for field, child in children.items():
            for row in found.values():
                row[field] = []
            for line in frappe.get_all(child,  # loop-query: 每张子表一条查询  # bounded: 只取这一批单据的明细
                                       filters={"parent": ["in", batch], "parenttype": doctype, "parentfield": field},
                                       fields=["name", "parent", *child_kinds[field]], order_by="parent, idx", limit_page_length=0):
                if line.parent in found:
                    found[line.parent][field].append(_typed(line, child_kinds[field]))
        for name in batch:
            if name in found:
                yield found[name]


__all__ = ["CHUNK", "documents"]
