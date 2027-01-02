"""分段做的导出：要取很多文件、一次做不完的（收款凭证打包，用户 12-23）。登记、推送、下载、过期都用 `exports.service` 那一套，
不同的只有生成这一步：

- 产品交一个 ``step``（``step(args, state, path, more) -> (state, 做完没有)``），把结果**写进磁盘上的 ``path``**，不回字节；
  ``more()`` 为假就停手返回。``state`` 里写着 ``total``（一共几张），再用 ``more(做完几张)`` 问，页面就看得到真实进度
  （`desk.sheet_import` 那份缓存，与后台导入同一套；只作展示，接着做靠的是 ``state``）。``state`` 是它自己的进度（能转 JSON 的字典），第一次给空字典：那次定下要做什么（填 ``bytes``）就
  返回，看过磁盘再接着叫；做完时可带 ``filename``。
- 每段最多约 :data:`STEP_SECONDS` 秒，没做完就提交、把自己排到队尾：ERP 普通后台只有一个进程，写账回执、LINE 回复不用等整包打完，
  总时长也不受单个后台任务 :data:`service.TIMEOUT_SECONDS` 的限制；每段开头把过期时刻往后推，没做完不会过期。
- 取文件之前、每段开头都看磁盘：``state["bytes"]`` 是预计还要写多少；放不下（还要留 :data:`KEEP_FREE` 给数据库与日志）就报没做成，
  不写满磁盘、不截断。包大小只受这个限制（zip64，单包可超 4 GB）；放不下就缩小条件分几次。
- 多少要多久：线上取一张约 0.9 秒、同时取 4 张合每张约 0.3 秒（12-23 只读量了 19 张，26–117 KB；更大的图没量过）。照此推算 1000 张约 5 分钟、
  10000 张约 50 分钟。整包跑过的是模拟（每张 300 KB、0.5 秒、同时取 4 张）：1000 张 178 秒，10000 张 1812 秒、包 2.86 GB。
  做好的只留 1 小时：几 GB 的包要在这之内开始下载，下载开始后到期清理不打断它。
- 同一个人同样的条件还在做，回同一条任务，不重复打包；两个人各打各的。
- 后台进程中途没了（部署、被系统杀掉）：再点一次、或每 10 分钟的定时（:func:`revive_silent`）接着做（:func:`revive`），从上一段做完的地方继续；
  一段没做成就连着断 :data:`MAX_REVIVALS` 次，明确报没做成。``step`` 要能在上一次写了一半的 ``path`` 上从 ``state`` 说的地方重来。
"""
import fcntl
import json
import os
import secrets
import shutil
import time
from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import add_to_date, get_datetime, now_datetime

from pearnly_core.desk import sheet_import
from pearnly_core.exports import scope, service

# LINE 回复与它排同一个后台进程：等不了太久。10 秒一段，1000 张模拟实测见 docs/work/2026-12-23-collections-download.md
STEP_SECONDS = 10
KEEP_FREE = 5 * 1024 ** 3
# 每段开头都把过期时刻往后推；这么久没推过就去看它是不是没人在做了
SILENT_SECONDS = 2 * 60
MAX_REVIVALS = 3
WORKING = ("queued", "running")


def enqueue(*, count, step, args=None, filename="export.zip", content_type="application/zip") -> str:
    """排一条分段导出，回任务名。``count`` 同 `service.deliver`：下载那一刻再调一次，权限被收回的人拿不到。"""
    arguments = json.dumps(dict(args or {}), ensure_ascii=False, sort_keys=True, default=str)
    seen = scope.snapshot()  # 能看的范围变了就不是同一条：不接着用按原来范围打的那包
    same = frappe.db.get_value(service.DOCTYPE, {"user": frappe.session.user, "build_method": step, "arguments": arguments,
                                                 "lang": frappe.local.lang or "", "status": ["in", WORKING], "scope": seen,
                                                 "expires_at": [">", now_datetime()]}, ["name", "expires_at"], as_dict=True)
    if same and revive(same.name, frappe.session.user, same.expires_at):
        return same.name
    name = secrets.token_hex(16)
    frappe.get_doc({"doctype": service.DOCTYPE, "name": name, "user": frappe.session.user, "status": "queued", "count_method": count,
                    "build_method": step, "arguments": arguments, "lang": frappe.local.lang or "", "filename": filename,
                    "content_type": content_type, "file_key": name, "scope": seen, "expires_at": _expires()}).insert(ignore_permissions=True)
    _again(name, 0)
    return name


def _expires():
    return add_to_date(now_datetime(), seconds=service.TIMEOUT_SECONDS) + service.LIFETIME


def _again(job, turn):
    frappe.enqueue("pearnly_core.exports.stepped.run", queue=service.QUEUE, timeout=service.TIMEOUT_SECONDS, job=job, turn=turn,
                   enqueue_after_commit=True)


@contextmanager
def _alone(final):
    """同一时刻只有一个进程在做这一条：给 ``.json`` 上文件锁（各后台进程同一个站点目录；进程没了系统自动放开）。拿不到给 ``None``。"""
    os.makedirs(service.folder(), mode=0o700, exist_ok=True)
    descriptor = os.open(final + ".json", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
            return
        yield descriptor
    finally:
        os.close(descriptor)


def _load(descriptor) -> dict:
    """``{"turn": 该做第几段, "began": 这一段有没有进程动过手, "revived": 动过手又断了几次, "state": 产品的进度}``。"""
    os.lseek(descriptor, 0, os.SEEK_SET)
    text = b""
    while piece := os.read(descriptor, 1024 * 1024):
        text += piece
    try:
        return json.loads(text) if text else {"turn": 0, "revived": 0, "state": {}}
    except ValueError:  # 正写着进度时进程没了：从头做
        return {"turn": 0, "revived": 0, "state": {}}


def _save(descriptor, progress):
    text = json.dumps(progress, ensure_ascii=False).encode("utf-8")
    os.lseek(descriptor, 0, os.SEEK_SET)
    os.ftruncate(descriptor, 0)
    while text:
        text = text[os.write(descriptor, text):]
    os.fsync(descriptor)


def revive(job, user, expires_at) -> bool:
    """这条还算数吗。几分钟没动静、又没有进程拿着它的锁：重新排它该做的那一段（还排在队里的旧任务到时发现段号不对就不做）。
    断的次数到顶：记没做成，回 ``False``。"""
    if get_datetime(expires_at) > add_to_date(_expires(), seconds=-SILENT_SECONDS):
        return True
    with _alone(service.path_of(job)) as lock:
        if lock is None:
            return True  # 正做着，只是这一段慢
        progress = _load(lock)
        if progress["revived"] >= MAX_REVIVALS:
            _failed(job, user, frappe.ValidationError(_("The export could not be created.")))
            return False
        # 没人动过手的只是还在排队（后台被别的长任务占着），不算断
        progress.update(turn=progress["turn"] + 1, revived=progress["revived"] + bool(progress.get("began")), began=False)
        _save(lock, progress)
    frappe.db.set_value(service.DOCTYPE, job, "expires_at", _expires(), update_modified=False)
    _again(job, progress["turn"])
    return True


def revive_silent():
    """定时：没人在做的接着做。"""
    silent = ["between", [now_datetime(), add_to_date(_expires(), seconds=-SILENT_SECONDS)]]
    for row in frappe.get_all(service.DOCTYPE,  # bounded: 只有还没做完、几分钟没动静的，一个人同样条件至多一条
                              filters={"status": ["in", WORKING], "expires_at": silent}, fields=["name", "user", "file_key", "expires_at"],
                              limit_page_length=0):
        if row.file_key == row.name:
            revive(row.name, row.user, row.expires_at)
            frappe.db.commit()


def run(job, turn=0):
    """后台做一段。以发起人的身份、发起时的语言跑；进度放在文件旁边的 ``<任务>.json``，文件在做完前叫 ``<任务>.part``。"""
    row = frappe.db.get_value(service.DOCTYPE, job, ["user", "status", "build_method", "arguments", "lang", "filename", "file_key"],
                              as_dict=True)
    if not row or row.status not in WORKING:
        return
    final = service.path_of(row.file_key)
    part = final + ".part"
    with _alone(final) as lock:
        progress = _load(lock) if lock is not None else {"turn": None}
        if progress["turn"] != turn:
            return  # 别的进程正做着，或这是断过之后留在队里的旧任务
        _save(lock, {**progress, "began": True})
        frappe.db.set_value(service.DOCTYPE, job, {"status": "running", "expires_at": _expires()}, update_modified=False)
        frappe.db.commit()
        frappe.set_user(row.user)
        if row.lang:
            from pearnly_core.execution import language

            language.settle(row.lang)
        try:
            state, done, until = progress["state"], False, time.monotonic() + STEP_SECONDS
            if not state:
                os.close(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
            while not done and time.monotonic() < until:
                _room(state)
                state, done = frappe.get_attr(row.build_method)(json.loads(row.arguments or "{}"), state, part,
                                                                _asking(job, state, until))
            if not done:
                _save(lock, {"turn": turn + 1, "revived": 0, "state": state})
                frappe.db.commit()
            else:
                size = os.path.getsize(part)
                os.replace(part, final)
        except Exception as error:
            frappe.db.rollback()
            _failed(job, row.user, error)
            return
        if done:
            frappe.db.set_value(service.DOCTYPE, job, {"status": "done", "filename": state.get("filename") or row.filename,
                                                       "size": min(size, 2 ** 31 - 1),  # 列是 int；只作记录，下载按磁盘上的实际大小
                                                       "expires_at": now_datetime() + service.LIFETIME}, update_modified=False)
            frappe.db.commit()
            _remove(final + ".json")
    if done:
        service._publish(row.user, job, "done")
        return
    # 放开锁再排下一段：别的后台进程可能马上就领到，拿不到锁会当成「有人在做」放弃
    _again(job, turn + 1)
    frappe.db.commit()


def _asking(job, state, until):
    """交给 ``step`` 的 ``more``：还有没有时间；顺带报了做完几张的，记给页面看。"""
    total = int(state.get("total") or 0)

    def more(done=None) -> bool:
        if done is not None and total:
            try:
                sheet_import.save(job, done=int(done), total=total)
            except Exception:  # noqa: BLE001 — 只作展示：缓存一时写不进不该让整包做不成，下一批再报
                frappe.logger("pearnly.exports").warning("export progress not kept", exc_info=True)
        return time.monotonic() < until

    return more


def _failed(job, user, error):
    frappe.local.message_log = []
    if not isinstance(error, (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError)):
        frappe.log_error(title="Export failed", reference_doctype=service.DOCTYPE, reference_name=job)
    sweep(job)
    frappe.db.set_value(service.DOCTYPE, job, {"status": "failed", "error": service.failure_text(error),
                                               "expires_at": now_datetime() + service.LIFETIME}, update_modified=False)
    frappe.db.commit()
    service._publish(user, job, "failed")


def _room(state):
    if shutil.disk_usage(service.folder()).free < KEEP_FREE + int(state.get("bytes") or 0):
        frappe.throw(_("Not enough storage space. The export could not be created."))


def _remove(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def sweep(file_key):
    """过期清理（`service.sweep`）：没做完的那两份也删。"""
    for ending in (".part", ".json"):
        _remove(service.path_of(file_key) + ending)


def respond(row):
    """从磁盘分段发，不把整包读进网页进程的内存。文件没了回 ``None``。"""
    from werkzeug.wrappers import Response
    from werkzeug.wsgi import wrap_file

    from pearnly_core.exports import disposition

    path = service.path_of(row.file_key)
    try:
        handle = open(path, "rb")  # noqa: SIM115  # 响应发完由 wrap_file 关
    except FileNotFoundError:
        return None
    response = Response(wrap_file(frappe.local.request.environ, handle, 256 * 1024), mimetype=row.content_type or "application/zip",
                        direct_passthrough=True)
    response.headers["Content-Length"] = os.path.getsize(path)
    response.headers["Content-Disposition"] = disposition.header("attachment", row.filename)
    return response


__all__ = ["KEEP_FREE", "MAX_REVIVALS", "SILENT_SECONDS", "STEP_SECONDS", "enqueue", "respond", "revive", "revive_silent", "run", "sweep"]
