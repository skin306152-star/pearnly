"""按任务名去重排后台任务（多产品共用；12-03 窗口 11，`docs/work/2026-12-03-concurrency-leftovers.md` #9）。

锁定版本 `frappe.utils.background_jobs.enqueue(deduplicate=True)`（Frappe 16.33.0、RQ 2.6.1，实验栈镜像核过）在调用当下
``get_job(job_id)``：同名旧任务排着 / 在跑就不再排；已结束就 ``job.delete()`` 再排。``Job.delete`` → ``_remove_from_registries``
→ ``is_finished`` → ``get_status()``（默认 refresh）重读状态键，旧任务的哈希此刻刚好过期、读回空，就抛
``rq.exceptions.InvalidJobOperation("Failed to retrieve status for job …")``，这一次没排上（11-28 生产 Error Log「ERP ledger
check-at-use not queued」）。旧任务已经不在了：这时不带去重再排一次就是原本想要的那一件，不会多出一件排着的。

:func:`enqueue_once` 只接这一个异常；别的异常照原样抛给调用方（各入口原有的处理不变）。新写 ``deduplicate=True`` 一律经这里，
`scripts/check-enqueue-dedupe.py` 拦（存量基线只许减少）。
"""
import frappe


def enqueue_once(method, *, job_id, **kwargs):
    """同 ``frappe.enqueue(method, job_id=job_id, deduplicate=True, **kwargs)``；撞上旧任务刚过期（见模块说明）就不带去重补排一次。"""
    try:
        return frappe.enqueue(method, job_id=job_id, deduplicate=True, **kwargs)
    except Exception as error:
        from rq.exceptions import InvalidJobOperation  # 只在出错时才要（队列客户端随 Frappe 装着）

        if not isinstance(error, InvalidJobOperation):
            raise
    return frappe.enqueue(method, job_id=job_id, **kwargs)
