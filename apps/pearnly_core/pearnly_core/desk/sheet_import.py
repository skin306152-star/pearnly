"""一份表在后台进、页面看真实进度（多产品共用）：排队、进度、结果、进程没了怎么说。

来历：12-31 盘点表导入自己做了一份；01-02「性能与量大」第 2 类把它搬到这里，物料导入等接同一份。用法：

- 接口里行数多就 ``return start("pearnly_x.y.run", total=行数, file_url=…)``，回 ``{job, total}`` 给页面；
- 后台那个函数收 ``job`` 与 ``lang``，把活交给 :func:`work`：``work(job, lang, lambda progress: {...结果...}, title=…)``；
- 页面用 ``p.import_progress({job, total}, 标题)``（`public/desk/product.js`）等到做完，数字是真处理到第几行。

分段导出（`exports.stepped`）的进度也放在这份缓存里（只用 :func:`save` 与 :func:`read`；给谁看由 `exports.service.own` 判）。

进度与结果放缓存，只给发起的本人，留 :data:`KEEP_SECONDS`；不落库，没有要清的东西。业务上的拒绝照原话给页面，程序错误只给一句、
细节进错误日志。
"""
import time

import frappe
from frappe import _
from frappe.utils.background_jobs import is_job_enqueued

PREFIX = "pearnly-sheet-import"
TIMEOUT = 1800
KEEP_SECONDS = 3600  # 进度与结果留多久
STARTING_SECONDS = 5  # 刚发起时请求可能还没提交、任务还没排上
QUIET_SECONDS = 180  # 开始后这么久没有新进度，就当后台进程已经没了（一段最多几秒）
FAILED = "Import failed"


def key(name) -> str:
    return f"{PREFIX}:{name}"


def read(name):
    return frappe.cache.get_value(key(name), expires=True, use_local_cache=False)  # 直读 Redis，不用本次请求里读过的旧值


def put(name, value) -> None:
    frappe.cache.set_value(key(name), value, expires_in_sec=KEEP_SECONDS)


def save(job, **values) -> None:
    put(job, {**(read(job) or {}), **values, "at": time.time()})


def live(job, held) -> bool:
    """还在排队或在跑。进程被杀（重启、内存不够）时缓存里还写着在跑：再看任务本身在不在、多久没动静。"""
    return held.get("status") in ("queued", "running") and is_job_enqueued(key(job)) and (
        held["status"] == "queued" or time.time() - held["at"] < QUIET_SECONDS)


def start(method, *, total, held=None, **kwargs) -> dict:
    """排后台任务，回 ``{job, total}``。``held``：要跟着进度一起给页面的（如盘点号）。"""
    job = frappe.generate_hash(length=32)
    save(job, user=frappe.session.user, status="queued", done=0, total=total, **(held or {}))
    frappe.enqueue(method, queue="default", timeout=TIMEOUT, enqueue_after_commit=True, job_id=key(job), job=job,
                   lang=frappe.local.lang, **kwargs)
    return {"job": job, "total": total}


def work(job, lang, doing, *, title, reference=None, undo=None) -> None:
    """后台任务的身子：``doing(progress)`` 干活、回要给页面的结果；``progress(处理到第几行)``。做完由这里提交。
    以发起人的身份跑（``frappe.enqueue`` 带着）。``undo``：出错后要收拾的，先标失败再叫它。"""
    from pearnly_core.execution import language

    language.settle(lang)
    try:
        save(job, status="running")
        result = doing(lambda done: save(job, done=done))
        frappe.db.commit()
    except Exception as error:  # noqa: BLE001 - 收尾：结果一定写给页面，不让进度条一直等
        frappe.db.rollback()
        refused = isinstance(error, frappe.ValidationError)
        if not refused:
            frappe.log_error(title=title, **(reference or {}))
            frappe.db.commit()
        save(job, status="failed", error=str(error) if refused and str(error) else _(FAILED))
        if undo:
            undo()
        return
    save(job, status="done", **{"done": (read(job) or {}).get("total"), **result})


@frappe.whitelist()
def state(job) -> dict:
    """进度（只给发起的本人）：``{status, done, total}``，做完另带结果，没做成带 ``error``。"""
    held = read(str(job or "")) or {}
    if not held or held["user"] != frappe.session.user:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    if held["status"] in ("queued", "running") and time.time() - held["at"] > STARTING_SECONDS and not live(job, held):
        held = read(job) or held  # 任务可能就在刚才这一下做完了
        if held["status"] in ("queued", "running"):
            held = {**held, "status": "failed", "error": _(FAILED)}
    return {name: value for name, value in held.items() if name not in ("user", "at")}
