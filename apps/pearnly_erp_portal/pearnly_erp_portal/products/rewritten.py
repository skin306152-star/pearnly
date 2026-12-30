"""旧版换账套时被改写成另一件的物料（12-30 D-271）。

D-260 之前，换现用账套按编码认档，把旧物料改成新账套里那一件的名称。凭「品名 → 物料」记住的东西还指着它，再用就认错。改名经 `doc.save`，
框架的修改记录（``Version``，物料开着 track_changes，不在自动清理之列）里留着，所以不用读账套：上那一版之前改过名、此刻又不叫票面这个名的，
记住的不作数，重新问人一次。

- 只有一本账套、换过几本、接 MR.ERP 的都是这一条；没有改名记录的一律不问。店里的叫法原来对着改写前那件的，一样拦得住。
- 那时在 Express 里正常改名的，记录上分不出，也会问一次。
- ERP 自己建的物料（没挂公司）同步改不到，人自己改名不算。记录查不到、解析不了的当没改过。
- 从别处导入、没带修改记录的站点查不到改名，会照旧放行。
- 「之前」以 :data:`STOPPED_BY` 这一步迁移跑完为准：旧版从那以后不再落库。没有这条记录的站点没跑过旧版，不问；新装的站点安装时就记下了。
"""
import json

import frappe

STOPPED_BY = "pearnly_erp_portal.patches.v1_43_choice_book"   # 与 D-260 同一版上线
PRODUCT, TITLE = "ERP Product", "product_name"


def stopped_at():
    return frappe.db.get_value("Patch Log", {"patch": STOPPED_BY}, "creation")


def _changed_name(data) -> bool:
    from pearnly_erp_portal.express import book_codes

    try:
        rows = json.loads(data or "{}").get("changed") or []
        return any(row[0] == TITLE and not book_codes.same_name(row[1], row[2]) for row in rows)
    except (ValueError, TypeError, AttributeError, IndexError):
        return False


def suspects(pairs) -> set:
    """``[(品名, 物料)]`` 里物料早被改写成别的、不叫这个名的那几对。"""
    return find(pairs)[0]


def find(pairs) -> tuple:
    """:func:`suspects` 与换上新版的时刻（没有可疑的不查，回 ``None``）。整张单一次交来：物料、时刻、修改记录各查一次。"""
    from pearnly_erp_portal.express import book_codes
    from pearnly_erp_portal.masters import access as master_access

    pairs = {(str(description or ""), product) for description, product in pairs if product}
    if not pairs:
        return set(), None
    names = {row["name"]: row.get(TITLE) for row in frappe.get_all(  # bounded: 一张单上的物料
        PRODUCT, filters={"name": ["in", sorted({product for _description, product in pairs})], master_access.OWNER: ["is", "set"]},
        fields=["name", TITLE], limit_page_length=0)}
    other = {(description, product) for description, product in pairs
             if product in names and not book_codes.same_name(description, names[product])}
    since = stopped_at() if other else None
    if not since:
        return set(), None
    # 按「表 + 档名」走索引，再只取提到名称的
    rows = frappe.get_all("Version", filters={"ref_doctype": PRODUCT, "docname": ["in", sorted({product for _description, product in other})],  # bounded: 一张单上名称对不上的那几件
                                              "creation": ["<", since], "data": ["like", f"%{TITLE}%"]}, fields=["docname", "data"], limit_page_length=0)
    renamed = {row["docname"] for row in rows if _changed_name(row.get("data"))}
    found = {pair for pair in other if pair[1] in renamed}
    return found, since if found else None


def in_old(doc, pairs=None) -> set:
    """``doc`` 是换上新版以前建的单时，它各行（或 ``pairs``）里可疑的那几对。新版里提交的单，可疑的物料都由人选过（`line_memory.require_picked`），不核。"""
    pairs = [(row.get("description"), row.get("product")) for row in doc.get("lines") or ()] if pairs is None else pairs
    found, since = find(pairs)
    return found if found and str(doc.get("creation") or "") < str(since) else set()


__all__ = ["STOPPED_BY", "find", "in_old", "stopped_at", "suspects"]
