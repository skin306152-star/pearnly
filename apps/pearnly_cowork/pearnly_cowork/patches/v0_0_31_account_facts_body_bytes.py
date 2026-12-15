"""账套资料记下每份的体积（12-15，`connections.pool.FACTS_BYTES_PER_CONNECTION` 每条连接合计 2 GB 的上限按它算）：新加的 ``body_bytes``
给已有的每份补上（字节数，同写入时 ``len(body.encode())``）。只补还没记的；重跑只会得到同样的值。"""
import frappe


def execute():
    frappe.db.sql("""UPDATE `tabCowork Express Account Facts` SET body_bytes = LENGTH(body)
        WHERE COALESCE(body_bytes, 0) = 0 AND body IS NOT NULL""")
