"""选过的答案（`express.choices`）补上答时接的是哪种账本（12-28 D-147）：以后断开再连同一本账，答过的不再当成另一本账的。

只补分得出的：没接过 MR.ERP 的公司（只可能是 Express）全部补；接过的只补这次接上之后答的。更早的分不出，留空——照原来按时刻判，不算、
重新问一次。断开着的公司不补（接回来时再按时刻判）。不动 ``modified``（按它判新旧）。幂等：补过的不再碰。"""
import frappe

from pearnly_erp_portal.express import choices


def execute():
    if not frappe.db.table_exists(choices.CHOICE) or not frappe.db.has_column(choices.CHOICE, "ledger"):
        return
    companies = frappe.get_all("ERP Company", fields=["name", "express_enabled", "express_linked_at", "mrerp_enabled", "mrerp_linked_at",
                                                      "mrerp_connection"], limit_page_length=0)
    for row in companies:
        now = choices.ledger_kind(row)
        since = row.get("express_linked_at") if now == "express" else row.get("mrerp_linked_at")
        if not row.get("mrerp_connection"):
            now, since = "express", None  # 断开着的也算：没接过 MR.ERP，只可能是 Express 的
        elif not now or not since:
            continue
        frappe.db.sql(f"""UPDATE `tab{choices.CHOICE}` SET ledger = %(ledger)s WHERE company = %(company)s AND COALESCE(ledger, '') = ''
            AND (%(since)s IS NULL OR modified >= %(since)s)""", {"ledger": now, "company": row.name, "since": since})  # loop-query: 只在迁移跑一次，一家公司一句
