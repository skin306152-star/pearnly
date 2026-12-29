"""代录交单里逐张交的那一圈（多产品共用：ERP、Cowork 的 ``submit``）。每张之前做两件事：

- **看停止**：一次当场最多交 200 张，产品逐张提交、任务行的锁放开，用户这时点的停止已经落库。原来要等这一批全交完才一起撤，这段时间电脑领走的
  照写；现在下一张之前就看到，后面的不再交。没交的几张照「已交」的样子回，由任务那边（`tasks.attach` / `tasks.stopped_since` / `tasks._reclaim`）
  连同交出去的一起撤回来、记已停止：那是原来就有的路，产品对没交过的回「已撤」。
- **排队**：同一家公司的交单一张一张来（跨任务、跨用户）。两个任务同一瞬间各交同一张票时，查重都看不到对方，会写出两张；现在后交的那张等前一张落定、
  重新读过再查，查得到就停下问那一题（`same_ticket`）。锁只罩一张单；等不到或锁用不了照旧往下交，不拦单。
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Callable, Dict, List, Sequence

import frappe

from pearnly_core.express_operator import isolate

HOLD_SECONDS = 60  # 一张单最多占这么久：交单的进程中途没了，锁到点自己放开
WAIT_SECONDS = 15


@contextmanager
def _turn(company: str):
    lock = None
    try:
        lock = frappe.cache.lock(f"{frappe.local.site}:pearnly_operator_ticket:{company}", timeout=HOLD_SECONDS, blocking_timeout=WAIT_SECONDS)
        lock = lock if lock.acquire() else None
    except Exception:  # noqa: BLE001 — 锁服务用不了：同没有这把锁时一样交
        frappe.log_error(title="Express operator ticket lock is not available")
        lock = None
    try:
        yield
    finally:
        try:
            if lock is not None:
                lock.release()
        except Exception:  # noqa: BLE001 — 锁到点自己过期了
            pass


def _stop_watch(batch: Dict[str, Any]) -> Callable[[], bool]:
    """从现在起这个任务点没点过停止；不属于任务的一批没有停止。"""
    if not batch.get("task"):
        return lambda: False
    from pearnly_core.express_operator import tasks

    since = tasks.now_datetime()
    return lambda: tasks.stopped_after(batch["task"], since)


def hand(company: str, doc_ids: Sequence[str], batch, work: Callable[[int, str], dict], where: str) -> List[dict]:
    """``work(第几张, 单)`` 回这一张的结论。读坏的只坏它自己（`isolate.one`）。"""
    batch, results = batch or {}, []
    stopped = _stop_watch(batch)
    for index, doc_id in enumerate(doc_ids, start=1 + int(batch.get("offset") or 0)):  # 分批交的接着前面的数
        with _turn(company):
            frappe.db.commit()  # 结束读快照：读得到刚点的停止、别的任务刚交的那一张
            if stopped():  # loop-query: 每张看一眼停止，一次最多 200 张
                return [*results, *({"doc_id": rest, "status": "queued"} for rest in list(doc_ids)[len(results):])]
            results.append(isolate.one(doc_id, lambda: work(index, doc_id), where) or isolate.failed(doc_id))
            frappe.db.commit()  # 放开之前落定：下一个查得到
    return results


__all__ = ["hand"]
