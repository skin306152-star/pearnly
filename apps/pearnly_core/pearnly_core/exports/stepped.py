"""分段做的导出：要取很多文件、一次做不完的（收款凭证打包，用户 12-23）。登记、推送、下载、过期都用 `exports.service` 那一套，
不同的只有生成这一步：

- 产品交一个 ``step``（``step(args, state, path, more) -> (state, 做完没有)``），把结果**写进磁盘上的 ``path``**，不回字节；
  ``more()`` 为假就停手返回。``state`` 是它自己的进度（能转 JSON 的字典），第一次给空字典：那次定下要做什么（填 ``bytes``）就
  返回，看过磁盘再接着叫；做完时可带 ``filename``。
- 每段最多约 :data:`STEP_SECONDS` 秒，没做完就提交、把自己排到队尾：ERP 普通后台只有一个进程，写账、LINE 回复不用等整包打完。
- 取文件之前、每段开头都看磁盘：``state["bytes"]`` 是预计还要写多少；放不下（还要留 :data:`KEEP_FREE` 给数据库与日志）就报没做成，不写满磁盘。
- 同一个人同样的条件还在做，回同一条任务，不重复打包；几分钟没动静的不算在做。
"""
import json
import os
import secrets
import shutil
import time

import frappe
from frappe import _
from frappe.utils import add_to_date, now_datetime

from pearnly_core.exports import service

# LINE 回复与它排同一个后台进程：等不了太久。10 秒一段，1000 张模拟实测见 docs/work/2026-12-23-collections-download.md
STEP_SECONDS = 10
KEEP_FREE = 5 * 1024 ** 3
# 每段开头都把过期时刻往后推；这么久没推过，就当做它的进程没了（部署、被系统杀掉），同样的条件重新打一份
SILENT_SECONDS = 5 * 60
WORKING = ("queued", "running")


def enqueue(*, count, step, args=None, filename="export.zip", content_type="application/zip") -> str:
    """排一条分段导出，回任务名。``count`` 同 `service.deliver`：下载那一刻再调一次，权限被收回的人拿不到。"""
    arguments = json.dumps(dict(args or {}), ensure_ascii=False, sort_keys=True, default=str)
    same = frappe.db.get_value(service.DOCTYPE, {"user": frappe.session.user, "build_method": step, "arguments": arguments,
                                                 "lang": frappe.local.lang or "", "status": ["in", WORKING],
                                                 "expires_at": [">", add_to_date(_expires(), seconds=-SILENT_SECONDS)]}, "name")
    if same:
        return same
    name = secrets.token_hex(16)
    frappe.get_doc({"doctype": service.DOCTYPE, "name": name, "user": frappe.session.user, "status": "queued", "count_method": count,
                    "build_method": step, "arguments": arguments, "lang": frappe.local.lang or "", "filename": filename,
                    "content_type": content_type, "file_key": name, "expires_at": _expires()}).insert(ignore_permissions=True)
    _again(name)
    return name


def _expires():
    return add_to_date(now_datetime(), seconds=service.TIMEOUT_SECONDS) + service.LIFETIME


def _again(job):
    frappe.enqueue("pearnly_core.exports.stepped.run", queue=service.QUEUE, timeout=service.TIMEOUT_SECONDS, job=job,
                   enqueue_after_commit=True)


def run(job):
    """后台做一段。以发起人的身份、发起时的语言跑；进度放在文件旁边的 ``<任务>.json``，文件在做完前叫 ``<任务>.part``。"""
    row = frappe.db.get_value(service.DOCTYPE, job, ["user", "status", "build_method", "arguments", "lang", "filename", "file_key"],
                              as_dict=True)
    if not row or row.status not in WORKING:
        return
    frappe.db.set_value(service.DOCTYPE, job, {"status": "running", "expires_at": _expires()}, update_modified=False)
    frappe.db.commit()
    frappe.set_user(row.user)
    if row.lang:
        from pearnly_core.execution import language

        language.settle(row.lang)
    final = service.path_of(row.file_key)
    part, progress = final + ".part", final + ".json"
    try:
        os.makedirs(service.folder(), mode=0o700, exist_ok=True)
        state, done, until = _load(progress), False, time.monotonic() + STEP_SECONDS
        if not state:
            os.close(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
        while not done and time.monotonic() < until:
            _room(state)
            state, done = frappe.get_attr(row.build_method)(json.loads(row.arguments or "{}"), state, part,
                                                            lambda: time.monotonic() < until)
        if not done:
            _save(progress, state)
            frappe.db.commit()
            _again(job)
            frappe.db.commit()
            return
        size = os.path.getsize(part)
        os.replace(part, final)
        _remove(progress)
    except Exception as error:
        frappe.db.rollback()
        frappe.local.message_log = []
        if not isinstance(error, (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError)):
            frappe.log_error(title="Export failed", reference_doctype=service.DOCTYPE, reference_name=job)
        _remove(part)
        _remove(progress)
        frappe.db.set_value(service.DOCTYPE, job, {"status": "failed", "error": service.failure_text(error),
                                                   "expires_at": now_datetime() + service.LIFETIME}, update_modified=False)
        frappe.db.commit()
        service._publish(row.user, job, "failed")
        return
    frappe.db.set_value(service.DOCTYPE, job, {"status": "done", "filename": state.get("filename") or row.filename,
                                               "size": min(size, 2 ** 31 - 1),  # 列是 int；只作记录，下载按磁盘上的实际大小
                                               "expires_at": now_datetime() + service.LIFETIME}, update_modified=False)
    frappe.db.commit()
    service._publish(row.user, job, "done")


def _room(state):
    if shutil.disk_usage(service.folder()).free < KEEP_FREE + int(state.get("bytes") or 0):
        frappe.throw(_("Not enough storage space. The export could not be created."))


def _load(path) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return {}


def _save(path, state):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False)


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


__all__ = ["KEEP_FREE", "STEP_SECONDS", "enqueue", "respond", "run", "sweep"]
