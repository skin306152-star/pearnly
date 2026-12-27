"""以前提交、还没写进账本的采购 / 销售单：补记「这张单的对方就用挂着的这个」（`express.push.keep_attached_party`，12-27 D-139 / D-140）。
上线后单上的档分「人选的」与「系统挂的」，旧单没有这一项，不补的话人选过的会被更早的答案改掉。幂等：记过的不再记。"""
import frappe

from pearnly_erp_portal.express import choices, contracts, push

PAGE = 200


def execute():
    if not frappe.db.table_exists(choices.CHOICE):
        return
    for doctype in (push.SALES, push.PURCHASE):
        after = ""
        while True:
            names = frappe.get_all(doctype, filters={"status": "submitted", "ledger_state": ["in", list(contracts.PENDING_STATES)], "name": [">", after]},
                                   pluck="name", order_by="name asc", limit_page_length=PAGE)
            for name in names:
                push.keep_attached_party(doctype, name)
            if len(names) < PAGE:
                break
            after = names[-1]
