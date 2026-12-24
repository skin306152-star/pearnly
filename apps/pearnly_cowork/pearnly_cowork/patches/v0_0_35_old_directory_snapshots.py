"""收掉攒下的旧账套目录（12-24，规则见 `connections.snapshots.trim`）：以后每次存新目录时顺手收，这里只收存量。

一次最多删 `TRIM_BATCH` 份、删一批提交一次，每批只锁这一条连接；中途断了重跑接着删，删完再跑什么也不做。指针读不出来的连接整条跳过。
删完表文件不变小，空出来的地方给以后的写入用；每日备份是逻辑导出，当天就变小。"""
import frappe

from pearnly_cowork.connections import snapshots, state


def execute():
    for name in frappe.get_all(state.CONNECTION, pluck="name", limit_page_length=0):  # bounded: 本租户的连接（每台电脑一条）
        try:
            while snapshots.trim(state.read(state.CONNECTION, name)):
                frappe.db.commit()
        except Exception:  # noqa: BLE001
            frappe.db.rollback()
            frappe.log_error(title="Cowork old directory snapshots", message=f"connection={name}\n{frappe.get_traceback()}")
        frappe.db.commit()  # 放开这条连接的锁
