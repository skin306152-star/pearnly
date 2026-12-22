"""单据列表按打的字找（记录页、导出、CC 找单据、引导选单据）：字段在 `search_rules.DOCUMENTS`，几个词怎么算在共用层 `text_search`。"""
import frappe

from pearnly_erp_portal.masters import search_rules


def searched(doctype, filters, strict, loose, *, read=None) -> tuple:
    """列表的 ``(filters, or_filters)``：先只按先后找（``strict``），这个范围里一条都没有才放宽成不论先后（``loose``，原生嵌套条件，
    且进 ``filters``）——列表要保留人选的排序，不能把两种混在一起排。打一个词的不多查。``read``：这个入口取数用的那个函数
    （按本人权限的给 ``frappe.get_list``），默认 ``get_all``。"""
    if not strict or not loose:
        return filters, strict
    read = read or frappe.get_all
    if read(doctype, filters=filters, or_filters=strict, pluck="name", limit_page_length=1):
        return filters, strict
    rows = [[key, *value] if isinstance(value, (list, tuple)) else [key, "=", value] for key, value in filters.items()] \
        if isinstance(filters, dict) else list(filters or [])
    nested = len(rows) > 1 and isinstance(rows[1], str)  # 已经是嵌套条件（「Express 状态」那一组）：整组再且一次
    return [rows, "and", loose] if nested else search_rules.every([*rows, loose]) if rows else [loose], None


def documents(doctype, filters, text, *, read=None) -> tuple:
    """单据列表按打的字找：字段在 `search_rules.DOCUMENTS`，先后规则见 :func:`searched`。"""
    return searched(doctype, filters, search_rules.document_filters(doctype, text), search_rules.loose_document_filters(doctype, text), read=read)
