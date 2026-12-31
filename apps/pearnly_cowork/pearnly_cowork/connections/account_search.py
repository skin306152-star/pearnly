"""按用户输入的关键词找账套（LINE 里上传前选账套用；用户 2026-09-27），纯函数，不做 IO。

LINE 快捷回复一次最多 13 个按钮，列不下几十上百份账套：用户打几个字（公司名、账套名、年度文件夹、税号都认），
这里挑出匹配的，由用户从结果里点选。多个词之间是「都要有」，不分大小写。
Express 的结果按年度文件夹新的在前、同一文件夹按登录列表顺序；MR.ERP 按公司、年度。
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from pearnly_core.desk import text_search
from pearnly_cowork.targets.catalog_groups import year_rank

_UNORDERED = 10**9


def _text(value: object) -> str:
    return str(value or "").strip()


def _attributes(row: Mapping[str, Any]) -> Mapping[str, Any]:
    value = row.get("attributes")
    return value if isinstance(value, Mapping) else {}


def usable(adapter: object, rows: Iterable[Any] | None) -> list[Mapping[str, Any]]:
    """能选的账套：在用、有键；Express 还要助手报告可写（写不进的选了也推不进去）。"""
    kind = _text(adapter).lower()
    result = []
    for row in rows or []:
        if not isinstance(row, Mapping) or row.get("active") is False or not _text(row.get("source_id")):
            continue
        if kind == "express" and _attributes(row).get("writable") is False:
            continue
        result.append(row)
    return result


def label(adapter: object, row: Mapping[str, Any]) -> str:
    """结果里显示的全名：Express「年度文件夹 · 登录列表名（公司法定名）」，MR.ERP「公司 · 年度」。"""
    attributes = _attributes(row)
    name = _text(row.get("label")) or _text(row.get("source_id"))
    if _text(adapter).lower() == "express":
        company = _text(attributes.get("company"))
        head = " · ".join(part for part in (_text(attributes.get("root_label")), name) if part)
        return f"{head}（{company}）" if company and company != name else head
    company = " · ".join(part for part in (_text(attributes.get("company")), _text(attributes.get("company_name")))
                         if part)
    return " · ".join(part for part in (company, name) if part)


def _cells(adapter: object, row: Mapping[str, Any]) -> list:
    """搜得到的几个值：账套名、年度文件夹、公司、法定名、账套键、税号。"""
    attributes = _attributes(row)
    return [_text(value) for value in (row.get("label"), attributes.get("root_label"), attributes.get("company"), attributes.get("company_name"),
                                       *str(row.get("source_id") or "").replace("/", "\\").split("\\"), attributes.get("tax_id"))]


def _order(adapter: object, row: Mapping[str, Any]):
    attributes = _attributes(row)
    try:
        number = int(attributes.get("row"))
    except (TypeError, ValueError):
        number = _UNORDERED
    if _text(adapter).lower() == "express":
        return (-year_rank(attributes.get("root_label")), _text(attributes.get("root_label")).casefold(), number)
    return (_text(attributes.get("company")).casefold(), -year_rank(row.get("label")), number)


def search(adapter: object, rows: Iterable[Any] | None, query: object) -> list[dict[str, str]]:
    """→ 匹配的账套 `[{value: 账套键, label: 全名}]`，像的在前（`text_search`）、同分按上面的顺序；没有词就返空。"""
    found = [hit.row for hit in _hits(adapter, rows, query)]
    return [{"value": _text(row.get("source_id")), "label": text} for row, text in zip(found, labels(adapter, found))]


def _hits(adapter, rows, query) -> list:
    return text_search.found(sorted(usable(adapter, rows), key=lambda row: _order(adapter, row)), _text(query), lambda row: _cells(adapter, row))


def certain(adapter: object, rows: Iterable[Any] | None, query: object) -> bool:
    """只对上一份、且不靠容错（`text_search.only`）：能替人直接选上。对上的是「剩下的那本」（``left_over``，D-222）不算，照样请人点。"""
    row = text_search.only(_hits(adapter, rows, query))
    return row is not None and not row.get("left_over")


def similar(adapter: object, rows: Iterable[Any] | None, query: object) -> bool:
    return text_search.similar(_hits(adapter, rows, query))


def labels(adapter: object, rows) -> list:
    """一组账套的显示名（:func:`label`），仍同名的带上位置（`catalog_groups.distinct_labels`，同 CC 账套下拉）；公司用的是另一本、
    只剩这一本的（``left_over``，D-222）只有一本也带。"""
    from pearnly_cowork.targets.catalog_groups import distinct_labels

    rows = list(rows)
    names, places = [label(adapter, row) for row in rows], [_text(row.get("source_id")) for row in rows]
    marked = [bool(row.get("left_over")) and _text(adapter).lower() == "express" for row in rows]
    return [" · ".join((name, place)) if left and shown == name else shown
            for name, place, left, shown in zip(names, places, marked, distinct_labels(names, places))]


__all__ = ["certain", "label", "labels", "search", "similar", "usable"]
