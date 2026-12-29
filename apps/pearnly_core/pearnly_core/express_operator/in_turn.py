"""代录交单里逐张交的那一圈（多产品共用：ERP、Cowork 的 ``submit``）。每张之前做两件事：

- **看停止**：一次当场最多交 200 张，产品逐张提交、任务行的锁放开，用户这时点的停止已经落库。原来要等这一批全交完才一起撤，这段时间电脑领走的
  照写；现在下一张之前就看到，后面的不再交。没交的几张照「已交」的样子回，由任务那边（`tasks.attach` / `tasks.stopped_since` / `tasks._reclaim`）
  连同交出去的一起撤回来、记已停止：那是原来就有的路，产品对没交过的回「已撤」。一次操作会分几次交（答完带交其余、探路后交其余、整批报错改逐张）：
  从哪一刻起的停止算数，由任务那边整次定一个（:func:`watch`），不是每次交单各自重取，不然头一次交的途中点的停止，第二次就看不到了（D-245）。
- **排队**：同一家公司的交单一张一张来（跨任务、跨用户）。两个任务同一瞬间各交同一张票时，查重都看不到对方，会写出两张；现在后交的那张等前一张落定、
  重新读过再查，查得到就停下问那一题（`same_ticket`）。锁只罩一张单。有人在等的，刚交完一张的先让一下（:func:`_give_way`）：不让的话它放开马上又
  拿走，等的那边一直轮不到。等满 :data:`WAIT_SECONDS` 还轮不到的不硬交：照「排着等交」回（`tasks.HANDING_IN`），后台接着交，答案由任务那边留着；
  不属于任务的回「请稍后重试」。锁服务用不了时照旧往下交，不拦单。
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, List, Sequence
from uuid import uuid4

import frappe

from pearnly_core.express_operator import isolate

HOLD_SECONDS = 60  # 一张单最多占这么久：交单的进程中途没了，锁到点自己放开
WAIT_SECONDS = 15
POLL_SECONDS = 0.1  # 等的那边多久试一次
GIVE_WAY_SECONDS = 0.3  # 让的那边停多久：要长过对方试两次
WAITING_MS = 1000  # 「有人在等」记多久：等的那边每试一次续一次，不等了自己过期


def _key(company: str) -> str:
    return f"{frappe.local.site}:pearnly_operator_ticket:{company}"


def _take(company: str):
    """排到了回那把锁；等满了回 False；锁服务用不了回 None（同没有这把锁时一样交）。"""
    try:
        lock, until = frappe.cache.lock(_key(company), timeout=HOLD_SECONDS), time.monotonic() + WAIT_SECONDS
        while not lock.acquire(blocking=False):
            if time.monotonic() >= until:
                return False
            frappe.cache.set(_key(company) + ":waiting", _me(), px=WAITING_MS)
            time.sleep(POLL_SECONDS)
        return lock
    except Exception:  # noqa: BLE001 — 锁服务用不了
        frappe.log_error(title="Express operator ticket lock is not available")
        return None


def _me() -> str:
    """这一趟（请求 / 后台任务）自己的记号：自己刚才等的时候留下的不用让。"""
    mine = getattr(frappe.local, "pearnly_operator_turn", None)
    if not mine:
        mine = frappe.local.pearnly_operator_turn = uuid4().hex
    return mine


@contextmanager
def _turn(company: str):
    """排到了（或锁服务用不了）给真，等满了还没轮到给 False。"""
    lock = _take(company)
    try:
        yield lock is not False
    finally:
        try:
            if lock:
                lock.release()
        except Exception:  # noqa: BLE001 — 锁到点自己过期了
            pass


def _give_way(company: str) -> None:
    """刚交完一张、还要接着交：别处有人在等这家的，先让它。"""
    try:
        waiting = frappe.cache.get(_key(company) + ":waiting")
        waiting = waiting.decode() if isinstance(waiting, bytes) else waiting
    except Exception:  # noqa: BLE001 — 锁服务用不了：没有人在排
        return
    if waiting and waiting != _me():
        time.sleep(GIVE_WAY_SECONDS)


def watch(task: str, since) -> None:
    """这次操作里，任务 ``task`` 从 ``since`` 起点的停止都算（之后几次交单共用）。要与任务那边判「停过没有」的同一刻：早了会把以前的停止算进来，
    没交的单被当成已交。"""
    frappe.local.pearnly_operator_watch = (str(task), since)


def _stop_watch(batch: Dict[str, Any]) -> Callable[[], bool]:
    """这次操作里这个任务点没点过停止（:func:`watch`；没定过的从现在起）；不属于任务的一批没有停止。"""
    if not batch.get("task"):
        return lambda: False
    from pearnly_core.express_operator import tasks

    name, since = getattr(frappe.local, "pearnly_operator_watch", None) or ("", None)
    since = since if name == str(batch["task"]) and since else tasks.now_datetime()
    return lambda: tasks.stopped_after(batch["task"], since)


def _not_reached(batch: Dict[str, Any], doc_ids) -> List[dict]:
    """没轮到的几张。"""
    from pearnly_core.express_operator import tasks
    from pearnly_core.transaction import conflicts

    how = {"status": tasks.HANDING_IN, "reason": ""} if batch.get("task") else {"status": "failed", "reason": frappe._(conflicts.BUSY)}
    return [{"doc_id": doc_id, **how} for doc_id in doc_ids]


def hand(company: str, doc_ids: Sequence[str], batch, work: Callable[[int, str], dict], where: str) -> List[dict]:
    """``work(第几张, 单)`` 回这一张的结论。读坏的只坏它自己（`isolate.one`）。"""
    batch, results = batch or {}, []
    stopped = _stop_watch(batch)
    for index, doc_id in enumerate(doc_ids, start=1 + int(batch.get("offset") or 0)):  # 分批交的接着前面的数
        frappe.db.commit()  # 等之前放开任务行：不挡住用户点停止
        if results:
            _give_way(company)
        with _turn(company) as mine:
            frappe.db.commit()  # 结束读快照：读得到刚点的停止、别的任务刚交的那一张
            rest = list(doc_ids)[len(results):]
            if stopped():  # loop-query: 每张看一眼停止，一次最多 200 张
                return [*results, *({"doc_id": left, "status": "queued"} for left in rest)]
            if mine is False:
                return [*results, *_not_reached(batch, rest)]
            results.append(isolate.one(doc_id, lambda: work(index, doc_id), where) or isolate.failed(doc_id))
            frappe.db.commit()  # 放开之前落定：下一个查得到
    return results


__all__ = ["hand", "watch"]
