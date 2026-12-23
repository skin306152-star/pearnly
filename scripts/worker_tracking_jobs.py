"""给 test-worker-tracking-native.py、test-finalize-site-native.py 用的后台任务（worker 进程经 PYTHONPATH 按函数对象导入）。"""
import time

import frappe

HOT = ("worker_tracking_hot_a", "worker_tracking_hot_b")


def touch(product=None):
    """普通任务：读钩子与两个热键，提交一次。"""
    frappe.get_hooks("app_include_js")
    values = [frappe.client_cache.get_value(key) for key in HOT]
    frappe.db.commit()
    return values


def watch(key, ready, seconds=5):
    """读到旧值、放进进程内缓存后举手，等别的进程改掉它：回读到的最后一个值。"""
    first = frappe.client_cache.get_value(key)
    frappe.cache.set_value(ready, 1)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if frappe.client_cache.get_value(key) != first:
            break
        time.sleep(0.01)
    return [first, frappe.client_cache.get_value(key)]


def refill_defaults_from_an_old_snapshot(ready, go, seconds=4):
    """先在自己的事务里读一次库（快照定在这时），等收尾清完缓存（``go``）再读默认值——缓存空着，就会把旧快照里的值写回去。
    等不到 ``go``（收尾在等本任务结束）过几秒照样读，然后结束。"""
    frappe.db.rollback()
    seen = frappe.db.sql("select defvalue from tabDefaultValue where parent='__default' and defkey='desktop:home_page'")[0][0]
    frappe.cache.set_value(ready, 1)
    deadline = time.monotonic() + seconds
    while not frappe.cache.exists(go) and time.monotonic() < deadline:
        time.sleep(0.01)
    frappe.defaults.get_defaults_for("__default")
    return seen
