"""各家公司各会计年度最近一次写成的是哪本账套（`choices.WRITTEN_BOOK`，D-309，01-02）：从已写进账本的单据与收款补上。

没选过账套、只是一直写着其中一本的公司，那本不见了、只剩同名的另一本时靠它停下问；不补的话，要等上线后再写过一张才认得出。

年度按那本账套报的期初；已不在名单里的，按这家同一天管得着的另一本的期初，再没有按单据日期的年份。幂等：上线后已经记过的年度不动。
只跑一次，按「公司 × 年 × 账套」汇总，不逐张读。"""
import frappe

from pearnly_core.cc_desktop import books
from pearnly_erp_portal.express import choices, contracts, own_book, push, target

STATES = (contracts.WRITTEN, contracts.MISMATCH)


def execute():
    if not frappe.db.table_exists(choices.CHOICE):
        return
    latest = {}
    for company, key, day, at in _written():
        row = frappe.db.get_value("ERP Company", company, ["name", "tax_id", "branch"], as_dict=True)  # loop-query: 只在迁移跑一次，一家每年一两行（下同）
        if not row or not target.of_ledger(company, key):  # loop-query: 同上；换过账本的，以前那种账本的账套不算
            continue
        subject = target.year_subject(day, _book(row, key, day))  # loop-query: 同上
        if str(at) > latest.get((company, subject), ("", ""))[0]:
            latest[(company, subject)] = (str(at), key)
    for (company, subject), (_at, key) in latest.items():
        if not choices.chosen(company, choices.WRITTEN_BOOK, subject):  # loop-query: 同上
            choices.remember(company, choices.WRITTEN_BOOK, subject, key, target.option_name(books.find(key) or {}))  # loop-query: 同上


def _book(row, key, day) -> dict:
    return books.find(key) or next(iter(target.candidates(row, str(day))), None) or {}


def _written() -> list:
    """``[(公司, 账套键, 那一年最晚的单据日期, 最近写成的时刻)]``。"""
    found = []
    for doctype in (push.PURCHASE, push.SALES, push.STOCK, push.COUNT, push.POS_DAY):
        if not frappe.db.table_exists(doctype) or not frappe.db.has_column(doctype, "ledger_book"):
            continue
        day = own_book.DATES[doctype]
        company, join = ("w.company", "JOIN `tabERP Warehouse` w ON w.name = d.warehouse") if doctype in (push.STOCK, push.COUNT) else ("d.company", "")
        found += frappe.db.sql(f"""SELECT {company}, d.ledger_book, MAX(DATE(d.{day})), MAX(COALESCE(d.ledger_sent_at, d.modified))
            FROM `tab{doctype}` d {join} WHERE d.ledger_state IN %s AND COALESCE(d.ledger_book, '') != '' AND d.{day} IS NOT NULL
            GROUP BY {company}, d.ledger_book, YEAR(d.{day})""", (STATES,))  # loop-query: 固定五种单
    if frappe.db.table_exists("ERP Collection"):
        found += frappe.db.sql("""SELECT company, book_key, MAX(doc_date), MAX(COALESCE(written_at, modified)) FROM `tabERP Collection`
            WHERE status = 'written' AND COALESCE(book_key, '') != '' AND doc_date IS NOT NULL GROUP BY company, book_key, YEAR(doc_date)""")
    return [row for row in found if row[0]]
