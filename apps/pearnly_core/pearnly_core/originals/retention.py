"""没生成票的原图留 180 天（用户 12-26）：各产品的每日清理共用这里的一轮怎么跑（哪些算到期由产品自己判）。

一份一个事务：先删存放处、再删记录（:func:`run` 的 ``drop`` 里做），所以中途断了、存放处删不掉，记录都还在，明天接着来。
每站每天最多 :data:`DAILY` 份、:data:`SECONDS` 秒：第一次上线或攒了一批时也不会一次删太多、不占着后台进程。
"""
import time
from datetime import timedelta

import frappe
from frappe.utils import now_datetime

KEEP = timedelta(days=180)
DAILY = 200
SECONDS = 60
CANDIDATES = 1000  # 一次最多取这么多份来判：个别一直删不掉的排在最前面也挡不住后面的


def cutoff(now=None):
    """最后一次动静早于这一刻的才算到期。"""
    return (now or now_datetime()) - KEEP


def run(names, drop, title) -> int:
    """逐份 ``drop(name)``（自己加锁重判，删了回真），回删了几份。存放处连不上就整轮停下；单份出错的跳过，一轮只记一条日志。"""
    import requests

    from pearnly_core.execution.errors import Deferred
    from pearnly_core.transaction import conflicts

    began, gone, failed, first = time.monotonic(), 0, [], ""
    for name in names:
        if gone >= DAILY or time.monotonic() - began > SECONDS:
            break
        frappe.db.commit()  # 结束上一份的读视图：``drop`` 从加锁读开始，看到的是此刻的
        try:
            done = drop(name)
            frappe.db.commit()
            gone += bool(done)
        except Exception as error:  # noqa: BLE001
            frappe.db.rollback()
            if conflicts.is_conflict(error):
                continue  # 正好有人在动这一份：明天再看
            frappe.clear_messages()
            failed.append(name)
            first = first or frappe.get_traceback()[-1500:]
            if isinstance(error, (Deferred, requests.ConnectionError, requests.Timeout)):
                break  # 连不上：后面的一样删不掉。对方答了错误码的只跳过这一份，不挡别的
    if failed:
        frappe.log_error(title=title, message=f"{len(failed)}: {', '.join(failed[:20])}\n{first}")
        frappe.db.commit()
    return gone


__all__ = ["CANDIDATES", "DAILY", "KEEP", "SECONDS", "cutoff", "run"]
