"""按固定键记一项（有就改、没有就新建）时，别人同一刻先新建了同一项：不把「记录已存在」报给后到的人，改成它的值（12-28 真库并发）。

先查再新建之间没有锁：两边都查不到，后到的那次插入撞唯一键。先加锁读也不行——没有这一行时锁的是空档，两边插入时互相等，成死锁。
所以照原样先做，撞了退回到这一步之前、按「已经有了」再做一次。只退这一步，调用方前面写的不动。
"""
import frappe

SAVEPOINT = "pearnly_keyed_write"


def write(change):
    """``change(taken)``：``taken`` 为真 = 别人刚建好这一项，要加锁读出来改（普通读在这笔事务里还看不到它）。回 ``change`` 的返回值。"""
    messages = list(getattr(frappe.local, "message_log", None) or [])
    frappe.db.savepoint(SAVEPOINT)
    try:
        return change(False)
    except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
        frappe.db.rollback(save_point=SAVEPOINT)
        frappe.local.message_log = messages  # 框架抛之前先弹了一句「已存在」
    return change(True)


def taken(save) -> bool:
    """只存一次：``save()`` 存成回假；撞了别人同一刻先存的，退回这一步之前、回真，用那一份还是报「已存在」由调用方定。"""
    def change(again):
        if not again:
            save()
        return again

    return write(change)


__all__ = ["taken", "write"]
