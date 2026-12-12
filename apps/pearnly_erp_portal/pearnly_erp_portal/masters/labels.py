"""主档在列表里的名称：同名的几条补上分得开的信息（12-10 走查 O3 / O4）。纯函数，不碰站点。

LINE 选公司 / 选供应商 / 选客户（`integrations.line_flow`）、收款选公司（LINE、网页、CC：`collection.service.companies_for`）同一份；
怎么挑补哪几项见共用层 `pearnly_core.line_ui.labels.distinguish`。网页采购 / 销售单的下拉在第二行显示同样的几项（`entry-choice.js`）。
"""
from pearnly_core.line_ui.labels import distinguish


def _value(row, key):
    """行可以是 ``frappe._dict`` / dict，也可以是只有属性的对象。"""
    return row.get(key) if hasattr(row, "get") else getattr(row, key, None)


def company_labels(rows, key=None) -> list:
    """公司：同名的几家（总部 00000 与分店 00012）补分店号，分店号也相同再补税号、公司编号。
    ``rows`` 要有 name、company_name、tax_id、branch；``key``：按什么算同名（默认名称本身，LINE 按钮按短名）。"""
    names = [_value(row, "company_name") or _value(row, "name") for row in rows]
    return distinguish(names, [(_value(row, "branch") or "", _value(row, "tax_id") or "", _value(row, "name") or "") for row in rows],
                       keys=[key(name) for name in names] if key else None)


def branch_code(row) -> str:
    """供应商 / 客户的分店号：分店写分店号，总部（供应商 head、客户 hq）记 00000；没税号的不写。"""
    if str(_value(row, "branch_type") or "") == "branch":
        return str(_value(row, "branch_no") or "").strip()
    return "00000" if _value(row, "tax_id") and _value(row, "branch_type") else ""


def party_labels(rows, title="title", key=None) -> list:
    """供应商 / 客户：同名的几条补税号、分店号、账本编码、主档编号里分得开的那几项（同税号的 ERP 档与 Express 档靠账本编码分开）。
    ``rows`` 要有 name、名称列 ``title``、tax_id，有 branch_type / branch_no / express_code 的一并给。"""
    names = [_value(row, title) or _value(row, "name") for row in rows]
    return distinguish(names, [(_value(row, "tax_id") or "", branch_code(row), _value(row, "express_code") or "", _value(row, "name") or "")
                               for row in rows], keys=[key(name) for name in names] if key else None)
