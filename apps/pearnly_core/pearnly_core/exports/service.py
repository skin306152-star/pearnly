"""导出：小的当场给文件，大的排后台任务，做完推给本人下载（多产品共用）。

为什么：ERP 销售 / 采购 / 盘点、Cowork 对账 / 盘点 / 任务、账单明细的导出原来都是同步请求、没有时间上限，数据多就超过
网页进程 120 秒被掐断（2026-10-02 压测窗口转用户）。现在每个导出交两样东西：

- ``count``：数这次要导多少行，同时做和生成文件**同一套**的权限检查（没权限就在这里抛错）。只需要知道够不够阈值，
  可以数到阈值 + 1 就停。下载时再调一次，权限被收回的人拿不到已经生成好的文件；能看的范围比发起时窄了（取消「看全部记录」、
  移出某家公司）也不给，重新导出（:mod:`pearnly_core.exports.scope`）。
- ``build``：生成文件，回 ``bytes`` 或 ``{"filename", "content"}``。后台跑时照样以发起人的身份、发起时的语言跑。

行数不超过 ``pearnly_export_sync_rows``（站点配置，默认 1000）就在这次请求里生成并直接回文件，与原来一样；超过就建一条
``Pearnly Export``、排进 default 队列（long 队列里有等识别的对账，最长 25 分钟，不能排在它后面），回 ``{"export_job"}``。
做完原生实时推送 ``pearnly_export`` 给本人，页面断线时由轮询兜底（``api.status``）。

文件按用户隔离：存在站点私有目录下的 ``pearnly-exports/``（不经 /files、/private/files，不建 File 记录），
名字是随机的 32 位十六进制；只有发起人通过 ``api.download`` 能拿，1 小时后过期，由定时清理删掉。
"""
from __future__ import annotations

import json
import os
import secrets
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import add_to_date, get_datetime, now_datetime

from pearnly_core.exports import disposition, scope

DOCTYPE = "Pearnly Export"
EVENT = "pearnly_export"
FOLDER = "pearnly-exports"
DEFAULT_SYNC_ROWS = 1000
LIFETIME = timedelta(hours=1)
# 一个导出最多跑多久（后台任务时限）；没做完的到期一并清理。
TIMEOUT_SECONDS = 25 * 60
QUEUE = "default"
HERE = "pearnly_core.exports.service."
EMPTY = {"export_empty": 1}  # 按弹窗里的条件一条都没有


def sync_rows() -> int:
    """当场给文件的行数上限：没配（或空）用默认值；配了 0 就是每个导出都排后台（不能被当成没配）。"""
    configured = frappe.conf.get("pearnly_export_sync_rows")
    if configured is None or configured == "":
        return DEFAULT_SYNC_ROWS
    try:
        return max(0, int(configured))
    except (TypeError, ValueError):
        return DEFAULT_SYNC_ROWS


def respond(filename, content, content_type=None):
    """把文件放进这次请求的原生下载响应。"""
    if isinstance(content, str):
        content = content.encode("utf-8")
    response = {"type": "download", "filename": filename, "filecontent": content,
                "display_content_as": "attachment"}
    if content_type:
        response["content_type"] = content_type
    frappe.local.response.update(response)


def give(filename, content, content_type=None):
    """当场就做好的文件（导入模板、复核工作簿）发给页面：接口直接回它的返回值，页面用 ``p.export_file`` 收。
    从 LINE 来的存不下当场给的文件（D-73）：先存成一份做好的导出，页面照导出那样给「下载」。只在 POST 里存（GET 不提交）。"""
    from pearnly_core.exports import link

    if not (link.from_line() and frappe.request.method == "POST"):
        respond(filename, content, content_type)
        return None
    name = secrets.token_hex(16)
    content = content.encode("utf-8") if isinstance(content, str) else content
    frappe.get_doc({"doctype": DOCTYPE, "name": name, "user": frappe.session.user, "status": "done", "count_method": HERE + "given",
                    "build_method": HERE + "given", "arguments": "{}", "lang": frappe.local.lang or "", "filename": filename,
                    "content_type": content_type or "", "scope": scope.snapshot(), "file_key": _store(content), "size": len(content),
                    "expires_at": now_datetime() + LIFETIME}).insert(ignore_permissions=True)
    return {"export_job": name}


def given() -> int:
    """`give` 存下的那份取的时候没有别的可重查：谁能取、权限变没变窄由 :func:`own` 判。"""
    return 1


def _store(content) -> str:
    key = secrets.token_hex(16)
    os.makedirs(folder(), mode=0o700, exist_ok=True)
    descriptor = os.open(path_of(key), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(content)
    return key


def unpack(result, filename):
    if isinstance(result, dict):
        return result.get("filename") or filename, result.get("content")
    return filename, result


def deliver(*, count, build, args=None, filename="export.xlsx", content_type=None, refuse_empty=False):
    """导出入口调用：数行（含权限检查）→ 小的当场回文件（返回 None），大的排任务（返回 ``{"export_job": 名}``）。
    ``refuse_empty``：弹窗里选条件的导出（``desk/export-dialog.js``）一条都没有就回 :data:`EMPTY`，不出空文件。"""
    args = dict(args or {})
    from pearnly_core.exports import link

    size = int(frappe.get_attr(count)(**args) or 0)
    if refuse_empty and not size:
        return EMPTY
    if size <= sync_rows() and not link.from_line():  # LINE 里的网页存不下当场给的文件：一律排任务，做好了给地址
        name, content = unpack(frappe.get_attr(build)(**args), filename)
        respond(name, content, content_type)
        return None
    return {"export_job": enqueue(count=count, build=build, args=args, filename=filename,
                                  content_type=content_type)}


def enqueue(*, count, build, args, filename, content_type=None):
    name = secrets.token_hex(16)
    frappe.get_doc({"doctype": DOCTYPE, "name": name, "user": frappe.session.user, "status": "queued",
                    "count_method": count, "build_method": build,
                    "arguments": json.dumps(args, ensure_ascii=False, default=str),
                    "lang": frappe.local.lang or "", "filename": filename, "content_type": content_type or "",
                    "scope": scope.snapshot(),
                    "expires_at": add_to_date(now_datetime(), seconds=TIMEOUT_SECONDS) + LIFETIME,
                    }).insert(ignore_permissions=True)
    # 导出接口一律 POST（10-29）：这条任务随请求一起提交，提交后再排队（后台任务读得到它）。不在这里手动提交——
    # 原来导出接口是 GET、请求结束不提交，才要先自己提交（测试机 2026-10-03 点页查出）。
    frappe.enqueue("pearnly_core.exports.service.run", queue=QUEUE, timeout=TIMEOUT_SECONDS, job=name,
                   enqueue_after_commit=True)
    return name


def folder() -> str:
    return frappe.get_site_path("private", FOLDER)


def path_of(key: str) -> str:
    if not key or not all(char in "0123456789abcdef" for char in key):
        raise frappe.PermissionError
    return os.path.join(folder(), key)


def _publish(user, name, status):
    # 调用前已经提交：马上推（不等下一次提交，任务收尾时框架未必再提交）。
    frappe.publish_realtime(EVENT, {"job": name, "status": status}, user=user, after_commit=False)


def failure_text(error) -> str:
    """给人看的失败原因：业务上的拒绝（权限、找不到、校验）照原话；程序错误只给一句，细节记错误日志。"""
    if isinstance(error, (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError)):
        text = str(error).strip()
        if text:
            return text[:500]
    return _("The export could not be created.")


def run(job):
    """后台任务：以发起人的身份、发起时的语言生成文件，存好后推给本人。"""
    row = frappe.db.get_value(DOCTYPE, job, ["user", "status", "build_method", "arguments", "lang", "filename"],
                              as_dict=True)
    if not row or row.status != "queued":
        return
    frappe.db.set_value(DOCTYPE, job, "status", "running", update_modified=False)
    frappe.db.commit()
    frappe.set_user(row.user)
    if row.lang:
        from pearnly_core.execution import language

        language.settle(row.lang)  # 发起时的页面语言，不被 Frappe 第一次翻译按任务用户重设
    try:
        filename, content = unpack(frappe.get_attr(row.build_method)(**json.loads(row.arguments or "{}")),
                                   row.filename)
        if isinstance(content, str):
            content = content.encode("utf-8")
        if not isinstance(content, (bytes, bytearray)):
            raise TypeError("export builder returned no file content")
        key = _store(content)
    except Exception as error:
        frappe.db.rollback()
        frappe.local.message_log = []
        if not isinstance(error, (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError)):
            frappe.log_error(title="Export failed", reference_doctype=DOCTYPE, reference_name=job)
        frappe.db.set_value(DOCTYPE, job, {"status": "failed", "error": failure_text(error),
                                           "expires_at": now_datetime() + LIFETIME}, update_modified=False)
        frappe.db.commit()
        _publish(row.user, job, "failed")
        return
    frappe.db.set_value(DOCTYPE, job, {"status": "done", "file_key": key, "filename": filename,
                                       "size": len(content), "expires_at": now_datetime() + LIFETIME},
                        update_modified=False)
    frappe.db.commit()
    _publish(row.user, job, "done")


def own(job):
    """本人的那条任务；别人的、没有的一律同一句拒绝（不透露有没有这条），过期的、能看的范围变窄了的各说一句。"""
    row = frappe.db.get_value(DOCTYPE, job, ["name", "user", "status", "count_method", "arguments", "filename",
                                             "content_type", "file_key", "error", "expires_at", "scope"], as_dict=True) \
        if isinstance(job, str) and job else None
    if not row or row.user != frappe.session.user or frappe.session.user == "Guest":
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    if row.expires_at and get_datetime(row.expires_at) < now_datetime():
        frappe.throw(_("This file has expired. Export it again."), frappe.PermissionError)
    if scope.narrowed(row.scope):
        frappe.throw(_("Your permissions have changed. Export the file again."), frappe.PermissionError)
    return row


def status(job):
    """``{job, status, error}``；分段做的（`exports.stepped`）没做完时另带 ``done``、``total``（还没数出来是 0）。"""
    row = own(job)
    found = {"job": row.name, "status": row.status, "error": (row.error or "") if row.status == "failed" else ""}
    if row.status in ("queued", "running") and row.file_key == row.name:
        from pearnly_core.desk import sheet_import

        held = sheet_import.read(row.name) or {}
        found.update(done=held.get("done") or 0, total=held.get("total") or 0)
    return found


def ready(job):
    """本人做好的那条任务；没做好、过期、权限被收回的拒。"""
    row = own(job)
    if row.status != "done" or not row.file_key:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    # 下载时再查一次权限：生成后被收回权限的人拿不到。
    frappe.get_attr(row.count_method)(**json.loads(row.arguments or "{}"))
    return row


def read(job) -> tuple:
    """本人做好的那份：``(文件名, 内容, 类型)``；下载与引导卡放进对话同用。没做好、过期、权限被收回的拒。"""
    return _content(ready(job))


def _content(row) -> tuple:
    try:
        with open(path_of(row.file_key), "rb") as handle:
            content = handle.read()
    except FileNotFoundError:
        frappe.throw(_("This file has expired. Export it again."), frappe.PermissionError)
    return row.filename, content, row.content_type or None


def download(job):
    row = ready(job)
    if row.file_key == row.name:  # 分段做的（`exports.stepped`）：可能很大，从磁盘分段发
        from pearnly_core.exports import stepped

        response = stepped.respond(row)
        if response is None:
            frappe.throw(_("This file has expired. Export it again."), frappe.PermissionError)
        frappe.local.pearnly_export_response = True
        return response
    respond(*_content(row))
    frappe.local.pearnly_export_response = True


def sweep():
    """定时：删掉过期的任务和文件（含没跑完的）。"""
    expired = frappe.get_all(DOCTYPE, filters={"expires_at": ("<", now_datetime())}, fields=["name", "file_key"],
                             limit_page_length=500)
    for row in expired:
        if row.file_key:
            try:
                os.remove(path_of(row.file_key))
            except (FileNotFoundError, frappe.PermissionError):
                pass
            if row.file_key == row.name:
                from pearnly_core.exports import stepped

                stepped.sweep(row.file_key)
        frappe.db.delete(DOCTYPE, {"name": row.name})
    if expired:
        frappe.db.commit()


def has_permission(doc, ptype=None, user=None):
    return bool(doc) and doc.user == (user or frappe.session.user)


def query_conditions(user=None):
    user = user or frappe.session.user
    return f"`tab{DOCTYPE}`.`user` = {frappe.db.escape(user)}"


def protect_response(response):
    if getattr(frappe.local, "pearnly_export_response", False):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"


DOWNLOAD_TYPES = frozenset({"download", "binary", "pdf"})


def encode_filename(response):
    """所有框架原生下载（三个产品的导出、原件、模板）：中文 / 泰文文件名改写成 RFC 5987 的响应头，别让浏览器解成乱码。

    框架按 latin-1 原样写文件名；只含可打印 ASCII 的名字不动，其余按 ``disposition.header`` 重写（保留 attachment / inline）。
    """
    data = getattr(frappe.local, "response", None) or {}
    name = data.get("filename")
    current = response.headers.get("Content-Disposition")
    if (data.get("type") not in DOWNLOAD_TYPES or not isinstance(name, str) or not current
            or not disposition.needs_encoding(name)):
        return
    response.headers["Content-Disposition"] = disposition.header(current.split(";", 1)[0], name)


__all__ = ["DEFAULT_SYNC_ROWS", "DOCTYPE", "DOWNLOAD_TYPES", "EMPTY", "EVENT", "deliver", "download", "encode_filename", "enqueue",
           "failure_text", "give", "given", "own", "read", "ready",
           "respond", "run", "status", "sweep", "sync_rows", "unpack"]
