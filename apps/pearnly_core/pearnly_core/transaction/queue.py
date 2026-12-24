"""按任务名去重排后台任务（多产品共用；12-03 窗口 11，`docs/work/2026-12-03-concurrency-leftovers.md` #9）。

锁定版本 `frappe.utils.background_jobs.enqueue(deduplicate=True)`（Frappe 16.33.0、RQ 2.6.1，实验栈镜像核过）在调用当下
``get_job(job_id)``：同名旧任务排着 / 在跑就不再排；已结束就 ``job.delete()`` 再排。``Job.delete`` → ``_remove_from_registries``
→ ``is_finished`` → ``get_status()``（默认 refresh）重读状态键，旧任务的哈希此刻刚好过期、读回空，就抛
``rq.exceptions.InvalidJobOperation("Failed to retrieve status for job …")``，这一次没排上（11-28 生产 Error Log「ERP ledger
check-at-use not queued」）。旧任务已经不在了：这时不带去重再排一次就是原本想要的那一件，不会多出一件排着的。

:func:`enqueue_once` 只接这一个异常；别的异常照原样抛给调用方（各入口原有的处理不变）。新写 ``deduplicate=True`` 一律经这里，
`scripts/check-enqueue-dedupe.py` 拦（存量基线只许减少）。

:func:`enqueue_latest`：任务要读「此刻的样子」、少跑一次就会停在旧样子的用它（12-24，D-93）。``deduplicate`` 把**在跑**的同名任务也当
重复：在跑的那趟读的是变动之前的，新排的这趟被丢，之后没有人再叫它（代录：单已写成，任务一直显示「排队」）。只要「别排两件一样的」、
在跑的那趟也算数的（去 MR.ERP 登录读取等），照旧用 :func:`enqueue_once`。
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


def enqueue_latest(method, *, job_id, enqueue_after_commit=False, **kwargs):
    """按任务名去重，但保证这次提交之后一定还有一趟会从头读：同名的还排着没跑就不再排；已经在跑的（读过旧的了）另排一趟，多次变动也
    只多排一趟。``enqueue_after_commit``：提交之后才看同名的在不在跑——叫的时候还排着、提交之前开跑的，读到的也是旧的。
    两趟可能同时在跑（几个后台进程），任务自己要经得起重复跑。"""
    if not enqueue_after_commit:
        return _enqueue_latest(method, job_id, kwargs)
    user = frappe.session.user

    def after():
        # 任务以叫它的人的身份跑（同 ``frappe.enqueue(enqueue_after_commit=True)`` 在调用当下取用户），提交前可能换过身份
        now, frappe.session.user = frappe.session.user, user
        try:
            _enqueue_latest(method, job_id, kwargs)
        finally:
            frappe.session.user = now

    frappe.db.after_commit.add(after)


def _enqueue_latest(method, job_id, kwargs):
    from frappe.utils.background_jobs import get_job

    name, turn = job_id, 0
    while True:
        job = get_job(name)
        status = job.get_status(refresh=False) if job else None
        if status == "queued":
            return None
        if status != "started":
            return enqueue_once(method, job_id=name, **kwargs)
        turn += 1
        name = f"{job_id}:again{turn}"
