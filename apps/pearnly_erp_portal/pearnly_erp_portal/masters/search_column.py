"""三张大主档（客户、供应商、物料）多存一列「统一好写法」的可搜内容，搜索按它在库里取候选（`link_search`）。

12-26 实测 7.5 万个客户：每次搜索现算统一写法要 0.4–1.5 秒，存好的 0.1 秒左右。这一列由数据库自己算、自己跟着改
（MariaDB 生成列，STORED），不靠保存单据的代码维护：主档同步有直接写列、成批插入的路径（`express.masters`），靠代码维护会漏。
它不在 DocType 里：框架同步表结构时不认识、也不动它，读写单据都不带它；整站备份照常导出、恢复时重新算。

安装与每次迁移后核一遍（``hooks`` 的 ``after_install`` / ``after_migrate``）：没有就加，可搜的列或写法变了就重建。
还没加上的站点照样能搜，只是慢（`link_search.hay` 回退成现算）。
"""
import hashlib

import frappe

from pearnly_erp_portal.masters import search_rules

COLUMN = "search_key"
DOCTYPES = tuple(search_rules.TITLES)


def expression(doctype) -> str:
    """一行里可搜的几栏接成一串（换行隔开，不跨栏对上），去掉声调、空白与标点，同 `text_search.squeeze`（大小写、全半角、泰文数字
    由库的排序规则管）。两边写法由 `masters.test_search_sql_parity` 在真库上逐条对照。"""
    cells = ", ".join(f"ifnull(`{column}`, '')" for column in _columns(doctype))
    kept = "[^\\\\p{L}\\\\p{N}\\\\n\u0e31\u0e34-\u0e3a\u0e4d]"
    return (f"replace(replace(regexp_replace(concat_ws(char(10), {cells}), '{kept}', ''), '\u0e4d\u0e32', '\u0e33'), "
            "'\u0e40\u0e40', '\u0e41')")


def _columns(doctype) -> list:
    meta = frappe.get_meta(doctype)
    return [column for column in search_rules.fields(doctype) if column == "name" or meta.has_field(column)]


def _mark(doctype) -> str:
    return "pearnly search " + hashlib.sha256(expression(doctype).encode()).hexdigest()[:12]


def _stored(doctype):
    found = frappe.db.sql("""select column_comment from information_schema.columns where table_schema = database() and table_name = %s
        and column_name = %s""", ("tab" + doctype, COLUMN))
    return found[0][0] if found else None


def ready(doctype) -> bool:
    """这个站点的这张表有没有这一列、是不是现在这份写法（同一请求内只查一次）。"""
    known = getattr(frappe.local, "pearnly_search_column", None)
    if known is None:
        known = frappe.local.pearnly_search_column = {}
    if doctype not in known:
        known[doctype] = _stored(doctype) == _mark(doctype)
    return known[doctype]


def ensure() -> None:
    """没有就加、过时就重建；一致的不动（可重复跑）。"""
    for doctype in DOCTYPES:
        stored, mark = _stored(doctype), _mark(doctype)  # loop-query: 固定三张表
        if stored == mark:
            continue
        drop = f"drop column `{COLUMN}`, " if stored is not None else ""
        frappe.db.sql_ddl(f"alter table `tab{doctype}` {drop}add column `{COLUMN}` text character set utf8mb4 collate utf8mb4_unicode_ci "
                          f"generated always as ({expression(doctype)}) stored comment '{mark}'")
    frappe.local.pearnly_search_column = None


__all__ = ["COLUMN", "DOCTYPES", "ensure", "expression", "ready"]
