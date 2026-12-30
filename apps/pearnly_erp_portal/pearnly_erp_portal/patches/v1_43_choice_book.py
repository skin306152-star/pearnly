"""选过的答案（`express.choices`）补上属于哪一本账套（用户 12-29：每条答案只在答的那本里用，换一本重新问）。

- 归类键里本来就带着账套键的（仓库、部门、散客、存货科目组、代录菜单、服务税口径……）：就是那一本。
- 其余的：这家公司这种账本从头到尾只连过一本的，认它属于那一本；连过两本以上分不清的留空，不再沿用，下次碰到重新问一次。「连过」看此刻的
  账套名单、选过的年度账套、单据上记过的账套、主档上次落的那本，不只看名单（夜里电脑可能没报全）。
- 「这一年用哪本」的值就是账套，不动。从没接过账本的公司不动（没有账套可记）。

不动 ``modified``。幂等：补过的不再碰；补成的那一项已经有新答案的，旧的留空不用。"""
import re

import frappe

from pearnly_erp_portal.express import book_switch, choices, contracts, push, target
from pearnly_erp_portal.mrerp import catalog
from pearnly_erp_portal.mrerp.contracts import LEDGER_MRERP

COMPANY = "ERP Company"
KEY = re.compile(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])")   # Express 账套键（`cc_desktop.books`）
DOCUMENTS = (push.SALES, push.PURCHASE, push.STOCK, push.COUNT, push.POS_DAY)


def execute():
    if not frappe.db.table_exists(choices.CHOICE) or not frappe.db.has_column(choices.CHOICE, "book"):
        return
    rows = frappe.get_all(choices.CHOICE, filters={"book": ["is", "not set"], "kind": ["!=", choices.ACCOUNT_SET]},  # bounded: 迁移跑一次，全站的选择
                          fields=["name", "company", "kind", "subject", "ledger"], order_by="modified desc, name desc", limit_page_length=0)
    known = {}
    for row in rows:
        if row.company not in known:
            known[row.company] = _connected(row.company)  # loop-query: 只在迁移跑一次，一家公司一次（下同）
        book = _book(row, known[row.company])
        if not book:
            continue
        name = choices._name(row.company, row.kind, row.subject or "", book)
        if not frappe.db.exists(choices.CHOICE, name):  # loop-query: 同上
            frappe.db.sql(f"UPDATE `tab{choices.CHOICE}` SET name = %s, book = %s WHERE name = %s", (name, book, row.name))  # loop-query: 同上


def _book(row, connected) -> str:
    named = KEY.search(str(row.subject or ""))
    if named:
        return named.group()
    keys = connected[row.ledger] if row.get("ledger") in connected else set().union(*connected.values())
    return next(iter(keys)) if len(keys) == 1 else ""


def _connected(company) -> dict:
    """``{账本种类: {这家公司连过的账套键…}}``。"""
    found = {contracts.LEDGER_EXPRESS: set(), LEDGER_MRERP: set()}
    row = frappe.db.get_value(COMPANY, company, ["name", "tax_id", "branch", "mrerp_connection", "mrerp_account_set", "mrerp_company"], as_dict=True)
    if not row:
        return found
    found[contracts.LEDGER_EXPRESS].update(book["key"] for book in target.books_of(row))
    if row.mrerp_connection:
        found[LEDGER_MRERP].update(book["key"] for book in catalog.books_of(row))
        found[LEDGER_MRERP].add(row.mrerp_account_set)
    others = {book_switch.last_landed(company)}
    others.update(frappe.get_all(choices.CHOICE, filters={"company": company, "kind": choices.ACCOUNT_SET}, pluck="value", limit_page_length=0))  # bounded: 一个年度一行
    for doctype in DOCUMENTS:
        others.update(_written(company, doctype))  # loop-query: 五种单据各一次
    for key in others - {None, "", book_switch.UNKNOWN}:
        found[contracts.LEDGER_EXPRESS if KEY.fullmatch(str(key)) else LEDGER_MRERP].add(key)
    for keys in found.values():
        keys -= {None, ""}
    return found


def _written(company, doctype) -> list:
    """这家公司这种单上记过的账套键。出入库、盘点单没有公司栏，按仓库的公司。"""
    if not frappe.db.has_column(doctype, "ledger_book"):
        return []
    if frappe.db.has_column(doctype, "company"):
        where = "company = %(company)s"
    else:
        where = "warehouse IN (SELECT name FROM `tabERP Warehouse` WHERE company = %(company)s)"
    return frappe.db.sql_list(f"SELECT DISTINCT ledger_book FROM `tab{doctype}` WHERE {where} AND COALESCE(ledger_book, '') != ''", {"company": company})
