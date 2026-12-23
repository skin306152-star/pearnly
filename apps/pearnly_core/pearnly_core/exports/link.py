"""从 LINE 里打开的网页存不下文件（D-73，12-24 三星实测：服务端送完了，手机里什么都没有）：做好之后给一个地址，点一下由手机自己的浏览器
去下。那个浏览器里没有登录，所以地址凭签名放行。

- 签名认一份文件、一个人（公司写在任务里，跟着任务定死）、:data:`LIFE` 秒；取的时候以那个人的身份再走一遍 `service.download`
  的全部核对（过期、功能权限、能看的范围），停用的人取不到。
- 不做一次即废：手机浏览器会先探一次再真下。过期前最多 :data:`LIMIT` 次，每次记一笔。
- 签名不进服务器日志：它在地址的 ``#`` 后面，浏览器不发给服务器；小页面 `www/pearnly-download` 把它放进只给下载口的短时 cookie。
"""
import hashlib
import hmac
import re
import time

import frappe
from frappe import _
from frappe.core.doctype.access_log.access_log import make_access_log

from pearnly_core.exports import service

LIFE = 5 * 60
LIMIT = 5
COOKIE = "pearnly_download"
PAGE = "/pearnly-download"
TOKEN = re.compile(r"([0-9a-f]{32})\.([0-9]{10})\.([0-9a-f]{64})")


def from_line() -> bool:
    """这次请求是不是 LINE 里的网页（小窗、聊天里点开的内置浏览器）发的。"""
    return bool(getattr(frappe.local, "request", None)) and " Line/" in (frappe.get_request_header("User-Agent") or "")


def _signature(job, user, expires) -> str:
    from frappe.utils.password import get_encryption_key

    key = hashlib.sha256(b"pearnly-export-link:" + get_encryption_key().encode()).digest()
    return hmac.new(key, f"{job}\n{user}\n{expires}".encode(), hashlib.sha256).hexdigest()


def make(job) -> dict:
    """本人做好的那份的下载地址与文件名；别人的、没做好的、权限变窄的照 `service.own` 拒。"""
    row = service.own(job)
    if row.status != "done":
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    expires = int(time.time()) + LIFE
    lang = (frappe.local.lang or "")[:5]
    return {"url": f"{PAGE}?openExternalBrowser=1&_lang={lang}#{job}.{expires}.{_signature(job, row.user, expires)}",
            "filename": row.filename}


def _expired():
    frappe.throw(_("This file has expired. Export it again."), frappe.PermissionError)


def _taken(signature) -> int:
    """这个地址第几次来取。"""
    key = frappe.cache.make_key(f"pearnly:export-link:{signature}")  # incrby / expire 是 redis 原生的，要传完整键
    times = int(frappe.cache.incrby(key, 1))
    frappe.cache.expire(key, LIFE)
    return times


def fetch():
    """手机浏览器来取（不用登录）。"""
    found = TOKEN.fullmatch(frappe.request.cookies.get(COOKIE) or "")
    if not found:
        _expired()
    job, expires, signature = found.group(1), int(found.group(2)), found.group(3)
    user = frappe.db.get_value(service.DOCTYPE, job, "user")
    if expires < time.time() or not user or not hmac.compare_digest(signature, _signature(job, user, expires)):
        _expired()
    if not frappe.db.get_value("User", user, "enabled"):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    if _taken(signature) > LIMIT:
        _expired()
    # 只在这一次取文件里当那个人：这个浏览器原来是谁（没登录，或登录着另一个人）取完还是谁
    before = (frappe.session.user, frappe.session.sid, frappe.session.data)
    frappe.set_user(user)
    try:
        # 每次记一笔框架自带的访问记录（谁、哪一份、什么时候；签名不记）
        make_access_log(doctype=service.DOCTYPE, document=job, file_type="link download")
        return service.download(job)
    finally:
        frappe.set_user(before[0])
        frappe.session.sid, frappe.session.data = before[1], before[2]


__all__ = ["COOKIE", "LIFE", "LIMIT", "fetch", "from_line", "make"]
