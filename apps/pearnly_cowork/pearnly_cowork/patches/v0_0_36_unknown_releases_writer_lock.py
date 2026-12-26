"""结果不明的推送不再占着写者锁（用户 12-26，与 ERP 同一条规则）：放开升级前留下的。只清锁，推送记录不动；没有就什么也不做，重跑无副作用。"""
import frappe


def execute():
    frappe.db.sql("""UPDATE `tabCowork Push Writer Lock` l INNER JOIN `tabCowork Push Record` r ON r.name=l.holder
        SET l.holder=NULL, l.holder_fence=0, l.lease_expires_at=NULL WHERE r.status='manual' AND r.result_unknown=1""")
