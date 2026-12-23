"""给 test-worker-tracking-native.py 用的两个后台任务（worker 进程经 PYTHONPATH 按函数对象导入）。只读写本检查自己的键。"""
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
