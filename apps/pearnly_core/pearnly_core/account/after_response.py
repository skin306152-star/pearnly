"""登录里用户不必等的事，放到响应发出之后做（Frappe 原生的 `request.after_response`，同一线程、同一数据库连接）。

- 这时框架已经收过尾：要写库的自己提交（`frappe.db.commit()`）。
- 出错不影响已经发出的响应：撤掉没提交的，记一行日志。日志只写事情名与异常类型，不带堆栈里的变量（里面有令牌）。
- 每件事打一行用时（容器标准输出，同登录回调的分段计时），不含账号。
"""
import json
import time

import frappe


def run(name: str, func) -> None:
    """登记到响应之后；没有请求（脚本、测试）时当场做。"""
    callbacks = getattr(getattr(frappe.local, "request", None), "after_response", None)
    if callbacks is None:
        _run(name, func)
    else:
        callbacks.add(lambda: _run(name, func))


def _run(name, func) -> None:
    started, outcome = time.monotonic(), "done"
    try:
        func()
    except Exception as error:
        outcome = type(error).__name__
        try:
            frappe.db.rollback()
        except Exception:
            pass
        frappe.logger("pearnly.identity").warning("after sign-in: %s failed: %s" % (name, outcome))
    print(json.dumps({"event": "login_after", "site": str(getattr(frappe.local, "site", "")), "what": name, "outcome": outcome,
                      "ms": round((time.monotonic() - started) * 1000)}, separators=(",", ":")), flush=True)
