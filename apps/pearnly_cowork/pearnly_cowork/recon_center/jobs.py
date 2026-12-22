"""对账后台任务：接两份文件 → 排队 → 按阶段报进度 → 出任务（照旧线上 recon_jobs 的做法）。

旧线上提交后拿 job_id，前端每 1.5 秒问一次状态，只显示阶段文字（解析 / 核对 / 保存），不显示百分比；
用户 2026-09-26 定的也是“只显示阶段文字”。这里同样：状态只有 queued / running / done / failed，
另带当前阶段；PDF 走识别时可能要几十秒，所以放到后台队列，不占网页请求。

两份文件先存成本人的私有 File（不挂任何单据），任务读完即删；状态放缓存（24 小时），
只有发起的人能查。对账结果本身落在各自的任务表里，缓存丢了也不影响结果。
"""
import json
import time
import uuid

import frappe
from frappe import _
from pearnly_core.execution import state as pearnly_state
from pearnly_core.transaction import conflicts

from pearnly_cowork.access import scope
from pearnly_cowork.recon_center import progress, rerun, slots, waiting
from pearnly_cowork.reconciliation import bank_recon_access, bank_recon_service, income_recon_access
from pearnly_cowork.reconciliation import income_recon_service, vat_check_access

KINDS = {"bank": bank_recon_access, "income": income_recon_access, "vat": vat_check_access}
# 每个上传口可以放几份：收入各一份；销项税核查的报告可多份（同卖方同期间合并）、发票可很多张；
# 银行对账两边都可多份（旧线上 `bank_v2_submit` 收多个账单 / 总账文件逐份读再合并，存折一页一张照片就靠它）。
MULTIPLE = {"vat": ("left", "right"), "bank": ("left", "right"),
            # 收入对账的税报可多份（一页一张照片；用户 2026-09-30 定），总账一份。
            "income": ("right",)}
# 一套对账两边合计最多几份。要有上限：一套是一个后台任务从头读到尾、一起出结果，发票一份一次识别、按识别名额分批，读太多会撞上
# 下面的任务时限（销项核查 5 小时，按 72 张小票的压测定的）、整套作废。超过时照实说几份。
MAX_FILES = 200
MAX_BYTES = 25 * 1024 * 1024
TTL = 24 * 3600
# 后台任务时限：销项核查的发票可能上百张、按识别名额分批读（2026-09-30 压测 V01 72 张小票），给到一小时。
# 银行、收入同样给到一小时：识别名额挤的时候一份还在一页一页读完就接着等（document_ocr.WAIT_LIMIT 50 分钟），
# 不能先被后台任务时限杀掉（2026-09-30 压测 B02）。
# 排队时间另算（document_ocr.QUEUE_LIMIT 90 分钟，之后才起算读取的 50 分钟）：后台任务时限给到三小时。
# 销项核查多给两小时：发票排队最多 90 分钟、开始读后最多 150 分钟（invoice_ocr，2026-09-30 压测 rQ）。
TIMEOUTS = {"vat": 5 * 3600, "bank": 3 * 3600, "income": 3 * 3600}
# 页面上的阶段先后（三种对账各走其中几步）：等识别的对账每轮从头跑，阶段只往前走。
STAGES = {"queued": 0, "reading": 1, "statement": 2, "ledger": 3, "report": 4, "invoice": 5, "matching": 6,
          "saving": 7, "done": 8}
# 出结果撞数据库冲突（死锁 / 保存前比对，``conflicts.is_conflict``）：不判失败、不删源文件，挂起等下一轮按原参数从头再跑——
# 读过的识别按对账号找回已存的结果，不再付费（④ B7，11-28：原来判「系统繁忙」并删源文件，用户只能重新提交，新对账号 →
# 新识别任务 → 识别再付一次）。最多挂起这么多次（次数记在参数 options 里，跟着放回队列），用尽才按原来的失败处理；
# 隔几秒再跑（实际由每分钟的 ``waiting.tick`` 放回队列）。
CONFLICT_RETRIES = 5
CONFLICT_RETRY_SECONDS = 5


class _Conflicted(waiting.Pending):
    """这一轮出结果撞上数据库冲突：已回滚，挂起等下一轮重跑（``run`` 把参数里的次数加一）。"""


def _key(job_id):
    return f"cowork:recon-job:{job_id}"


def _state(job_id, **values):
    current = pearnly_state.store().get_value(_key(job_id)) or {}
    current.update(values)
    pearnly_state.store().set_value(_key(job_id), current, expires_in_sec=TTL)
    return current


def _save(content, filename):
    # 原生 File 插入，按站点上限（默认 25MB，与 MAX_BYTES 一致）；旧的 file_manager.save_file 另有 10MB 默认上限，
    # 10.7MB / 14.8MB 的发票扫描件整单被拒（2026-09-29 压测 V03）。与发票原件同内容的另存（storage）。
    from pearnly_cowork.recon_center import storage

    return storage.save(content, filename)


def start(kind, title, sides, options=None):
    """sides: {"left": [(filename, bytes), ...], "right": [...]}——左、右两个上传口。"""
    if kind not in KINDS:
        frappe.throw(_("reconciliation.type_invalid"))
    workspace = scope.default_workspace()
    KINDS[kind].require(workspace)
    everything = [item for side in ("left", "right") for item in sides.get(side) or []]
    if (any(not sides.get(side) for side in ("left", "right")) or any(not content for _name, content in everything)
            or any(len(sides[side]) != 1 for side in ("left", "right") if side not in MULTIPLE.get(kind, ()))):
        frappe.throw(_("reconciliation.files_required"))
    if len(everything) > MAX_FILES:
        frappe.throw(_("reconciliation.files_too_many").format(MAX_FILES))
    if any(len(content) > MAX_BYTES for _name, content in everything):
        frappe.throw(_("reconciliation.file_too_large"))
    title = str(title or "").strip() or " / ".join(name for name, _content in everything[:2])
    job_id = uuid.uuid4().hex
    saved = {side: [_save(content, name) for name, content in sides[side]] for side in ("left", "right")}
    for side in ("left", "right"):
        for (name, content), file in zip(sides[side], saved[side]):
            # 看板要的页数与原文件名（原文件名显示给人看；页数是真数：PDF 数页、照片 1 页、表格不按页）
            progress.update(file, name=name, pages=progress.page_count(name, content), state="waiting")
    enqueue(job_id, kind, workspace, title, saved, options)
    return {"job": job_id}


def enqueue(job_id, kind, workspace, title, files, options):
    """排一个对账后台任务（新建，或答了预设问题后用原文件重跑：``rerun.start``）。"""
    _state(job_id, user=frappe.session.user, kind=kind, state="queued", stage="queued", task=None, error=None,
           title=str(title)[:140], files=[{"file": file, "side": side} for side in ("left", "right")
                                          for file in files.get(side) or []])
    progress.active_add(frappe.session.user, job_id, kind, title)
    _mark_latest(kind, files, job_id)
    frappe.enqueue("pearnly_cowork.recon_center.jobs.run", queue="long", timeout=TIMEOUTS.get(kind, 1800),
                   job_id=f"cowork-recon-{job_id}",
                   enqueue_after_commit=True, recon_job=job_id, kind=kind, workspace=workspace, title=str(title)[:140],
                   files=files, options=json.dumps(options or {}))


# 三种对账任务的任务名都由「站点 | 用户 | 请求号」算出（请求号就是本任务号），前缀各自不同。
TASK_NAMES = {"bank": ("Cowork Bank Reconciliation", "CBR"), "income": ("Cowork Income Reconciliation", "CIR"),
              "vat": ("Cowork VAT Check", "CVC")}


def status(job_id):
    job_id = str(job_id or "")
    current = pearnly_state.store().get_value(_key(job_id))
    if current and current.get("user") == frappe.session.user:
        if current.get("state") in ("queued", "running") and _job_ended(job_id):
            # 后台任务已经没了（部署 / 重启时被判弃置、移进失败队列），缓存还停在「进行中」：页面会一直转圈
            # （2026-09-29 测试机同步后 5 套对账一直显示 running）。被中途杀掉的先续跑；结果落了库就算完成，否则报失败。
            if resume_if_abandoned(job_id, owner=frappe.session.user) in (RESUMED, INTERRUPTED, SUPERSEDED):
                return status(job_id)  # 续上了，或已写明「中途中断 / 被取代」：按写好的状态回，不说成笼统的失败
            return _recovered(job_id) or {"kind": current.get("kind"), "state": "failed", "stage": "failed",
                                          "task": None, "error": _("reconciliation.system_busy")}
        return {**{key: current.get(key) for key in ("kind", "state", "stage", "task", "error", "title")},
                **progress.job_view(job_id, current)}
    if _job_ended(job_id) and resume_if_abandoned(job_id, owner=frappe.session.user) in (RESUMED, INTERRUPTED,
                                                                                          SUPERSEDED):
        return status(job_id)  # 状态缓存被清过：续上了或已写明原因，都已重建缓存
    recovered = _recovered(job_id)
    if not recovered:
        frappe.throw(_("reconciliation.task_not_found"), frappe.DoesNotExistError)
    return recovered


def _job_ended(job_id):
    """后台任务已结束或已被弃置（失败、停止、取消）；查不到任务时不下结论。"""
    from frappe.utils.background_jobs import get_job

    job = get_job(f"cowork-recon-{job_id}")
    return bool(job) and job.get_status(refresh=False) in ("failed", "stopped", "canceled")


# ── 中途被杀的对账续跑（2026-09-30 测试机重载打断压测 rI：部署、OOM、worker 重启都会让正在跑的对账整份失败）─────
# 后台任务被判弃置（AbandonedJobError：跑它的 worker 没了）、结果还没落库：用原来那几份源文件按原参数重新入队。识别任务
# 按「对账号:口:类型」认领，读过的页有检查点、不再付费，所以续跑基本不花钱；状态缓存（文件列表、标题）由重新入队重建。
# 只续一次；源文件没了或又被杀，标「中途中断，请重新提交」。真失败（抛了错、超时）不续。
RESUMED, INTERRUPTED, SUPERSEDED = "resumed", "interrupted", "superseded"


class Superseded(frappe.ValidationError):
    """本人后来交了同内容的对账：这一份不出结果。"""


def _digest(kind, files):
    """这次对账交的内容：对账种类 + 左右两边源文件的内容哈希（不看标题、文件名）。有文件查不到哈希回 None。"""
    import hashlib

    sides = []
    for side in ("left", "right"):
        from pearnly_cowork.recon_center import storage

        hashes = [storage.content_hash(name) for name in (files or {}).get(side) or []]
        if not hashes or not all(hashes):
            return None
        sides.append(",".join(sorted(hashes)))
    return hashlib.sha256(f"{kind}|{'|'.join(sides)}".encode()).hexdigest()


def _latest_key(kind, files):
    digest = _digest(kind, files)
    return f"cowork-recon-latest:{frappe.local.site}:{frappe.session.user}:{digest}" if digest else None


def _mark_latest(kind, files, job_id):
    """记下本人这份内容最新一次提交的任务号（队列 Redis，清缓存不丢；24 小时）。"""
    from frappe.utils.background_jobs import get_redis_conn

    try:
        key = _latest_key(kind, files)
        if key:
            get_redis_conn().set(key, job_id, ex=24 * 3600)
    except Exception:
        pass  # 只用于判断被取代；记不下就当没有后来的提交


def _superseded(kind, files, job_id):
    """本人后来交过同内容的对账（最新一次提交不是这一份）。查不到就当没有。"""
    from frappe.utils.background_jobs import get_redis_conn

    try:
        key = _latest_key(kind, files)
        latest = get_redis_conn().get(key) if key else None
    except Exception:
        return False
    latest = latest.decode() if isinstance(latest, bytes) else latest
    return bool(latest) and latest != job_id
MAX_RESUMES = 1
RESUME_WINDOW_HOURS = 6
# 跑它的进程没了才算被杀：worker 没了被判弃置（部署、重启），或者干活的子进程被系统杀掉（OOM），或者 worker 刚从队列
# 取出、还没登记开跑就被杀（RQ 2.6 维护时判「卡在中间队列」；2026-10-01 测试机强杀 long worker 实测）。
KILLED = ("AbandonedJobError", "Work-horse terminated unexpectedly", "stuck in intermediate queue")


def resume_if_abandoned(job_id, owner=None):
    """被杀的对账续跑：``RESUMED`` / ``INTERRUPTED``（续不了，已标失败）/ ``None``（不是被杀的，或已有结果）。
    ``owner``：页面问状态时只续本人发起的。"""
    from frappe.utils.background_jobs import get_job, get_redis_conn

    job = get_job(f"cowork-recon-{job_id}")
    if not job or job.get_status(refresh=False) != "failed" or not any(mark in str(job.exc_info or "") for mark in KILLED):
        return None
    arguments = job.kwargs or {}
    values = arguments.get("kwargs") or {}
    user = arguments.get("user") or ""
    if not user or values.get("recon_job") != job_id or (owner is not None and owner != user):
        return None
    # 同一份只让一个人续（页面问状态、识别任务、定时扫描可能同时发现）
    claim = f"cowork-recon-resume:{frappe.local.site}:{job_id}"
    if not get_redis_conn().set(claim, 1, nx=True, ex=3600):
        return None
    previous, language = frappe.session.user, getattr(frappe.local, "lang", None)
    try:
        return _resume(job, job_id, values, user)
    except Exception:
        get_redis_conn().delete(claim)  # 这次没续上：放开，下一次扫描再试（不能占着一小时让对账一直卡在进行中）
        raise
    finally:
        frappe.set_user(previous)
        frappe.local.lang = language


def _resume(job, job_id, values, user):
    """续跑本身（已认领、已切到发起人身份）。"""
    frappe.set_user(user)
    if _recovered(job_id, finished_only=True):
        return None
    options = json.loads(values.get("options") or "{}")
    files = values.get("files") or {}
    if options.get("lang") in ("th", "zh", "en", "ja"):
        frappe.local.lang = options["lang"]  # 「中途中断 / 被取代」按提交时的语言写（压测 rK：写成了英文）
    if _superseded(values.get("kind"), files, job_id):
        # 本人后来交过同内容的对账：旧的这份不续，说清楚被取代了（比「中途中断」准确）
        _state(job_id, user=user, kind=values.get("kind"), title=str(values.get("title") or "")[:140],
               state="failed", stage="failed", task=None, error=_("reconciliation.superseded"))
        progress.active_remove(user, job_id)
        return SUPERSEDED
    present = all(frappe.db.exists("File", file) for side in ("left", "right") for file in files.get(side) or [])
    if int(options.get("resumed") or 0) >= MAX_RESUMES or not present:
        _state(job_id, user=user, kind=values.get("kind"), title=str(values.get("title") or "")[:140],
               state="failed", stage="failed", task=None, error=_("reconciliation.interrupted"))
        progress.active_remove(user, job_id)
        return INTERRUPTED
    # 与「等识别的对账放回队列」（waiting.wake）同一把锁、锁里再看一次：只有一方把它放回队列。
    with waiting.lock(job_id):
        if not _job_failed(job_id):
            return None
        waiting.drop(job_id)  # 被杀的那一轮刚记下的等待不要了：续跑从头来，到时再记
        _delete_job(job)  # 失败队列里那一份删掉，同一个任务号重新入队
        enqueue(job_id, values.get("kind"), values.get("workspace"), values.get("title") or "", files,
                {**options, "resumed": int(options.get("resumed") or 0) + 1})
    frappe.db.commit()
    return RESUMED


def _delete_job(job):
    """删掉上一份后台任务（同一个任务号要重新排）。RQ 2.6：被强杀的任务执行记录已不在，``delete`` 清执行记录时报
    「Execution … not found」——它已先把任务移出各登记表，这里把任务本身删掉即可（2026-10-01 测试机强杀 long worker：
    原来续跑在这一步出错，续跑锁又占着一小时，对账一直卡在进行中）。"""
    try:
        job.delete()
    except ValueError:
        job.connection.delete(job.key, job.dependents_key, job.dependencies_key)


def _job_failed(job_id):
    from frappe.utils.background_jobs import get_job

    job = get_job(f"cowork-recon-{job_id}")
    return bool(job) and job.get_status(refresh=False) == "failed"


def job_alive(recon_job):
    """这套对账有排着队 / 在跑的后台任务。"""
    from frappe.utils.background_jobs import get_job

    job = get_job(f"cowork-recon-{recon_job}")
    return bool(job) and job.get_status(refresh=False) in waiting.ALIVE


def resume_abandoned():
    """定时（每 5 分钟）：本站点被杀的对账续跑（没人开着页面、也没有识别任务在等的，例如只有表格的对账）。"""
    from datetime import datetime, timedelta, timezone

    from frappe.utils.background_jobs import get_queue
    from rq.job import Job
    from rq.registry import FailedJobRegistry, StartedJobRegistry

    queue = get_queue("long")
    StartedJobRegistry(queue=queue).cleanup()  # 跑它的 worker 没了的，此时才判为弃置
    prefix = f"{frappe.local.site}||cowork-recon-"
    for rq_id in FailedJobRegistry(queue=queue).get_job_ids():
        # 只看今天之内的：更早的早已标过「中途中断」，不再每 5 分钟翻一遍
        job = Job.fetch(rq_id, connection=queue.connection) if rq_id.startswith(prefix) else None
        if job and job.enqueued_at and (datetime.now(timezone.utc) - job.enqueued_at.replace(tzinfo=timezone.utc)) \
                < timedelta(hours=RESUME_WINDOW_HOURS):
            try:
                resume_if_abandoned(rq_id[len(prefix):])
            except Exception:
                frappe.log_error(title="cowork recon resume", message=frappe.get_traceback())


def _recovered(job_id, finished_only=False):
    """缓存里的状态没了（部署迁移、clear-cache 会清掉；2026-09-29 压测：页面显示任务不存在，后台照跑、结果照落库）。

    结果已落库：按同一规则算出任务名直接找到。还在队列里：看后台任务本身（只认本人发起的）。都没有就是不存在。
    """
    if not job_id or len(job_id) > 64:
        return None
    import hashlib

    key = hashlib.sha256(f"{frappe.local.site}|{frappe.session.user}|{job_id}".encode()).hexdigest()
    for kind, (doctype, prefix) in TASK_NAMES.items():
        name = f"{prefix}-{key[:40]}"
        if frappe.db.exists(doctype, name):
            return {"kind": kind, "state": "done", "stage": "done", "task": name, "error": None}
    if finished_only:
        return None
    # 在等识别（后台任务这一轮已结束、交还了进程）或在本站点的排队表里：照旧是进行中 / 排队中（只认本人发起的）。
    parked = waiting.record(job_id)
    if parked and parked.get("user") == frappe.session.user:
        return {"kind": (parked.get("arguments") or {}).get("kind"), "state": "running", "stage": "reading",
                "task": None, "error": None}
    held = slots.held(job_id)
    if held and held.get("user") == frappe.session.user:
        return {"kind": (held.get("arguments") or {}).get("kind"), "state": "queued", "stage": "queued", "task": None,
                "error": None}
    from frappe.utils.background_jobs import get_job

    job = get_job(f"cowork-recon-{job_id}")
    arguments = (job.kwargs or {}) if job else {}
    if not job or arguments.get("user") != frappe.session.user:
        return None
    kind = (arguments.get("kwargs") or {}).get("kind")
    state = job.get_status(refresh=False)
    if state in ("queued", "deferred", "scheduled"):
        return {"kind": kind, "state": "queued", "stage": "queued", "task": None, "error": None}
    if state == "started":
        return {"kind": kind, "state": "running", "stage": "reading", "task": None, "error": None}
    return {"kind": kind, "state": "failed", "stage": "failed", "task": None, "error": _("reconciliation.failed")}


def _announce(recon_job, kind, title, task=None, error=None):
    """对账结束推给发起人（原生实时推送）：页面在哪都弹原生提示并响一声（用户 2026-09-30：「结果完成时用原生带声音的
    通知」）。只作提醒，推送失败不影响结果。"""
    try:
        frappe.publish_realtime("cowork_recon_finished", {"job": recon_job, "kind": kind, "title": str(title or "")[:140],
                                                           "task": task, "error": error},
                                user=frappe.session.user, after_commit=False)
    except Exception:
        pass  # 只是提醒：推送不可用时结果照常，页面仍按状态接口走


def _names(files, limit=140):
    """几份文件存一个名字：放得下就全列，放不下写「第一份 +其余份数」（21 张税报照片的名字连起来超过 140 字，
    识别费都付了、最后存档时整单失败；2026-09-30 压测第 19 轮 I01）。"""
    joined = "、".join(name for name, _content in files)
    if len(joined) <= limit:
        return joined
    suffix = f" +{len(files) - 1}"
    return files[0][0][:limit - len(suffix)] + suffix


def _read(names):
    from pearnly_cowork.recon_center import storage

    return [storage.read(name) for name in names]


def requeue(recon_job, arguments, user=None):
    """排队的对账被放进来（``slots.promote``）、等的识别有了结论（``waiting.wake``）：同一个任务号原参数重新排后台任务
    （上一次排进队或交出识别就结束了）。按发起人排（后台任务以排队时的会话用户运行）：放它进来的可能是同站点别人的对账
    结束时、或者定时任务，不能让它以别人的身份跑——结果、文件、任务名都按发起人。"""
    from frappe.utils.background_jobs import get_job

    previous = get_job(f"cowork-recon-{recon_job}")
    if previous:
        _delete_job(previous)
    current = frappe.session.user
    if user and user != current:
        frappe.set_user(user)
    try:
        frappe.enqueue("pearnly_cowork.recon_center.jobs.run", queue="long",
                       timeout=TIMEOUTS.get(arguments.get("kind"), 1800), job_id=f"cowork-recon-{recon_job}",
                       enqueue_after_commit=False, **arguments)
    finally:
        if user and user != current:
            frappe.set_user(current)


def _prepare_view(kind, task, lang):
    """出结果时把结果页数据生成一次存起来（``view_store``），用户点开就是现成的；放在「完成」通知之前。
    生成失败不影响对账结果：用户打开时现算一次。"""
    from pearnly_cowork.recon_center import sheets

    try:
        sheets.load(kind, task, lang)
    except Exception:
        frappe.db.rollback()
        frappe.log_error(title="cowork recon view prepare")


def run(recon_job, kind, workspace, title, files, options="{}"):
    # 按租户限流（``slots``）：本站点在跑的对账满了就排进队、这次不占进程，前面的一结束就放进来（页面照旧显示排队中）。
    arguments = {"recon_job": recon_job, "kind": kind, "workspace": workspace, "title": title, "files": files,
                 "options": options}
    if not slots.acquire(recon_job, arguments):
        return
    try:
        while True:
            try:
                # 等识别时不占进程（``waiting``）：要等就记下、结束这一轮、让出名额；识别有结论再按原参数放回队列接着跑。
                with waiting.parking(recon_job):
                    _run(recon_job, kind, workspace, title, files, options)
            except waiting.Pending as pending:
                if isinstance(pending, _Conflicted):
                    options = _count_conflict(options)
                    arguments = {**arguments, "options": options}
                outcome = waiting.park(recon_job, arguments, pending)
                if outcome == "parked":
                    return
                if outcome == "failed":
                    waiting.pause()
                continue  # 等的识别刚好有了结论（或记不下等待）：同一个进程接着跑下一轮
            waiting.finish(recon_job)
            return
    finally:
        slots.release(recon_job)


def _count_conflict(options):
    """参数里的冲突挂起次数加一（下一轮 ``_run`` 按它判还能不能再挂起）。"""
    values = json.loads(options or "{}")
    return json.dumps({**values, "conflict_retries": int(values.get("conflict_retries") or 0) + 1})


def _shown_stage(recon_job):
    """页面现在显示的阶段；状态缓存读不到就当没有（只作展示）。"""
    try:
        return (pearnly_state.store().get_value(_key(recon_job)) or {}).get("stage")
    except Exception:
        return None


def _run(recon_job, kind, workspace, title, files, options="{}"):
    options = json.loads(options or "{}")
    # 后台任务按提交时选的语言写错误与提示（默认是站点语言：2026-09-29 压测 lang=zh 提交，失败提示是英文 /
    # 泰文）。
    if options.get("lang") in ("th", "zh", "en", "ja"):
        from pearnly_core.execution import language

        # Frappe 16 在后台任务里第一次翻译时按任务用户的语言重设 frappe.local.lang（`lang_resolved` 标记），不标「已定」
        # 失败提示照样是泰文（2026-09-30 压测 BBL-CA-01，lang=zh）。
        language.settle(options["lang"])
    def stage(name):
        # 核对前看一眼：同一个人又交了同内容的对账（续跑与重交同时在跑），只让最新那份出结果（压测窗口 2026-09-30）
        if name == "matching" and _superseded(kind, files, recon_job):
            raise Superseded(frappe._("reconciliation.superseded"))
        # 等识别的对账每轮从头跑：页面上的阶段只往前走，不在接着跑时闪回「读取中」。
        shown = _shown_stage(recon_job)
        _state(recon_job, state="running", stage=name if STAGES.get(name, 0) >= STAGES.get(shown, 0) else shown)
    # 答了预设问题后的重跑（``rerun.start``）：识别结果按原对账号取（不再识别、不再扣费），结果替换原来那份；
    # 重跑失败时原文件留着（原来那份结果也还在），可以再答一次。
    ocr_job = options.get("ocr_job") or recon_job
    replace_task = str(options.get("replace_task") or "")
    keep_files = bool(replace_task)
    parked = False
    try:
        if not (pearnly_state.store().get_value(_key(recon_job)) or {}).get("files"):
            # 排队时状态缓存被清掉了（部署 / 重载清缓存）：开跑时按任务参数补回来，看板和「进行中」才看得到文件与标题
            # （压测 rK V01）。只作展示，补不上不影响对账。
            _state(recon_job, user=frappe.session.user, kind=kind, title=str(title)[:140], task=None, error=None,
                   files=[{"file": file, "side": side} for side in ("left", "right") for file in files.get(side) or []])
            progress.active_add(frappe.session.user, recon_job, kind, title)
    except Exception:
        pass
    try:
        stage("reading")
        lefts, rights = _read(files["left"]), _read(files["right"])
        request_id = recon_job
        if kind == "vat":
            from pearnly_cowork.recon_center import vat_check

            result = vat_check.run(workspace, title, request_id, lefts, rights, options.get("lang") or "th",
                                   on_stage=stage, invoice_files=files["right"], recon_job=recon_job,
                                   report_files=files["left"])
        elif kind == "bank":
            from pearnly_cowork.pearnly_cowork.doctype.cowork_bank_reconciliation.cowork_bank_reconciliation import (
                document_model_rows,
            )
            from pearnly_cowork.ocr.enterprise import text_layer
            from pearnly_cowork.recon_center import document_ocr, sources

            account = str(options.get("gl_account_code") or "")
            # 扫描件 / 照片 / 要模型兜底的 PDF：每份文件一个持久识别任务（按读到的是哪一份文件找它存的 File）。
            stored = [(content, file_name, side) for side, loaded in (("left", lefts), ("right", rights))
                      for (_name, content), file_name in zip(loaded, files[side])]

            def read(document_type, content, filename):
                # 带文字层的电子 PDF 先按文字层的坐标拼行（不花钱）；余额链算得平就用，否则才付费识别
                # （2026-09-30 压测 B02 TTB：29 页电子账单每次都付费识别，负载下读超时）。
                free = text_layer.read(content, document_type)
                if free is not None:
                    file = next((item[1] for item in stored if item[0] is content), "")
                    pages = int(progress.get(file).get("pages") or 0)
                    progress.advance(file, via="text", state="done", read=pages, done=pages)
                    for item in progress.legacy_summaries(free, filename)[-progress.LATEST:]:
                        progress.latest(recon_job, item)
                    return free
                index, (_content, file_name, side) = next((index, item) for index, item in enumerate(stored)
                                                          if item[0] is content)
                return document_ocr.reader(ocr_job, f"{side}{index}", file_name, frappe.session.user)(
                    document_type, content, filename)

            # 照片先全部提交识别，识别进程并行读，再按顺序取结果（旧线上一侧多份 4 份并行；一张一张提交再等，18 张
            # 存折照片要排很久，2026-09-29 压测）。同一参考号、同样参数的提交返回同一个识别任务，读取层再提交不会重复付费；
            # PDF 不预先提交：带文字层的银行 PDF 先走免费解析。
            names = [name for loaded in (lefts, rights) for name, _content in loaded]
            for index, ((content, file_name, side), name) in enumerate(zip(stored, names)):
                if name.rsplit(".", 1)[-1].lower() in sources.IMAGES and not replace_task:
                    document_ocr.submit(ocr_job, f"{side}{index}", file_name, name, content,
                                        "bank_statement" if side == "left" else "general_ledger", frappe.session.user)
            frappe.db.commit()
            (left_name, left), (right_name, right) = lefts[0], rights[0]
            result = bank_recon_service.create_from_documents(workspace, title, request_id, left, left_name,
                right, right_name, gl_account_code=account, model_rows=document_model_rows(account, read=read),
                lang=options.get("lang") or "th", on_stage=stage,
                statement_files=[(content, name) for name, content in lefts],
                gl_files=[(content, name) for name, content in rights], replace_task=replace_task)
        else:
            from pearnly_cowork.recon_center import document_ocr, sources

            (left_name, left), (right_name, right) = lefts[0], rights[0]
            stage("ledger")
            gl_source = sources.ledger_source(left, left_name,
                document_ocr.reader(ocr_job, "left", files["left"][0], frappe.session.user))
            stage("report")
            if len(rights) == 1:
                from pearnly_cowork.recon_center import vat_check

                vat_source = sources.report_source(right, right_name,
                    document_ocr.reader(ocr_job, "right", files["right"][0], frappe.session.user))
                notes, by_page = vat_check.report_reading([(right_name, sources.report_pages(vat_source))])
                stage("matching")
                result = income_recon_service.create_from_parsed(workspace, title, request_id, gl_source,
                    vat_source=vat_source, gl_filename=left_name, vat_filename=right_name,
                    report_warnings=notes, photo_pages=by_page)
            else:
                from pearnly_cowork.recon_center import vat_check

                by_page = []
                vat_rows, warnings, tax_id = vat_check.merged_report_rows(ocr_job, rights, files["right"], by_page)
                stage("matching")
                result = income_recon_service.create_from_parsed(workspace, title, request_id, gl_source,
                    vat_rows=vat_rows, gl_filename=left_name, vat_filename=_names(rights),
                    report_warnings=warnings, tax_id=tax_id, photo_pages=by_page)
        if replace_task:
            rerun.drop(replace_task, files=False)
        pending = result.get("questions") or []
        if pending:
            # 结果页要问、答了要用原文件重跑的问题：原文件先留着（KEEP_DAYS 天没人答由每日清理删）。
            rerun.keep(workspace, kind, result["name"], ocr_job, title, files,
                       {key: value for key, value in options.items()
                        if key not in ("ocr_job", "replace_task", "conflict_retries")}, pending)
        frappe.db.commit()
        keep_files = bool(pending)
        _prepare_view(kind, result["name"], options.get("lang"))
        _state(recon_job, state="done", stage="done", task=result["name"])
        _announce(recon_job, kind, title, task=result["name"])
    except waiting.Pending:
        # 要等识别：这一轮到此为止。交出的识别已各自落库；进行中清单、源文件都留着，下一轮接着用。
        parked = True
        frappe.db.commit()
        raise
    except Superseded as error:
        # 已由本人后来的同内容提交取代：不出结果、不弹「对账未完成」（那一份会自己弹完成）
        frappe.db.rollback()
        _state(recon_job, state="failed", stage="failed", error=str(error)[:500])
    except Exception as error:
        frappe.db.rollback()
        if conflicts.is_conflict(error) and int(options.get("conflict_retries") or 0) < CONFLICT_RETRIES:
            # 出结果撞数据库冲突：库内这一轮已整笔回滚（结果按对账号幂等，下一轮再建不会重复），识别结果在各自的检查点里
            # 已提交。挂起、源文件与进行中清单都留着（``parked`` 挡住下面的清理），下一轮按原参数重跑、不再付识别费。
            parked = True
            raise _Conflicted(due=time.time() + CONFLICT_RETRY_SECONDS)
        from pearnly_cowork.reconciliation.messages import error_text

        # 每次失败都记日志：共用一句提示的校验错误原来不记，压测时查不到真正原因（B01，2026-09-29）。数据库锁 / 超时
        # 这类系统问题单独提示稍后重试，不说成文件格式不对。
        frappe.log_error(title="cowork reconciliation job", message=frappe.get_traceback())
        message = _failure_text(error, error_text)
        _state(recon_job, state="failed", stage="failed", error=frappe.utils.strip_html(message)[:500])
        _announce(recon_job, kind, title, error=frappe.utils.strip_html(message)[:500])
    finally:
        if not parked:
            _cleanup(recon_job, files, keep_files)


def _failure_text(error, error_text):
    """对账失败给用户的一句话：数据库锁 / 超时、连接断了这类一时的问题说「系统繁忙、稍后重试」；文件或数据的校验问题
    说具体原因；程序本身出错（类型错误、取不到字段……）说是程序错误、已记录，重试也一样——以前一律说「系统繁忙」，
    用户反复重试照样失败（2026-10-02 多人压测 B08-01 的 TypeError）。"""
    if isinstance(error, (frappe.QueryTimeoutError, frappe.QueryDeadlockError, ConnectionError, TimeoutError)) or \
            type(error).__name__ in ("OperationalError", "InterfaceError"):
        return frappe._("reconciliation.system_busy")
    if isinstance(error, (frappe.ValidationError, ValueError)):
        return error_text(error)
    return frappe._("reconciliation.program_error")


def _cleanup(recon_job, files, keep_files):
    """这套对账结束了：从「进行中」清单拿掉，删掉它存的源文件（答预设问题要用的留着）。"""
    try:
        progress.active_remove(frappe.session.user, recon_job)
    except Exception:
        pass  # 看板用的「进行中」清单只作展示
    # 一份一提交：删除时的文件保护检查会锁住查到的来源行，二十张照片放在一个事务里删，并发的另一个对账
    # 就会等锁超时（2026-09-29 压测）。结果已提交，清理失败只记日志、不把任务改成失败；没删掉的临时文件
    # 是本人私有、不挂单据，按日志里的文件名处理。
    for name in [] if keep_files else files["left"] + files["right"]:
        try:
            from pearnly_cowork.recon_center import storage

            storage.delete(name)  # 原件在原件层（ADR-024）连那边一起删
            frappe.db.commit()
        except Exception:
            frappe.db.rollback()
            frappe.log_error(title="cowork reconciliation cleanup", message=frappe.get_traceback())
