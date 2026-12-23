"""从 LINE 里打开的网页存不下文件（D-73，12-24 三星实测：服务端送完了，手机里什么都没有）：做好之后给一个地址，点一下由手机自己的浏览器
去下。那个浏览器里没有登录，所以地址凭签名放行。

- 签名认一份文件、一个人、导出时那家公司、到期时刻（:data:`LIFE` 秒）；取的时候以那个人的身份再走一遍 `service.download`
  的全部核对（过期、功能权限、能看的范围），停用的人取不到，登录着另一个人的浏览器也取不到。
- 公司：给地址、换新地址、取文件，三处都核「本人此刻在的公司」就是导出时那家（:func:`_same_company`），切走了或不再能用那家的一律拒、
  重新导出。不分公司的产品两边都是空，照样进签名。
- 不做一次即废：手机浏览器会先探一次再真下。过期前最多 :data:`LIMIT` 次，每次记一笔。过期与次数都由服务端判；数不了次数（Redis
  不可用）就不给。
- 签名不进服务器日志：它在地址的 ``#`` 后面，浏览器不发给服务器；小页面 `www/pearnly-download` 把它放进只给下载口的短时 cookie。
"""
import hashlib
import hmac
import json
import re
import time

import frappe
from frappe import _
from frappe.core.doctype.access_log.access_log import make_access_log
from redis.exceptions import RedisError

from pearnly_core.exports import scope, service

LIFE = 5 * 60
LIMIT = 5
COOKIE = "pearnly_download"
PAGE = "/pearnly-download"
TOKEN = re.compile(r"([0-9a-f]{32})\.([0-9]{10})\.([0-9a-f]{64})")


def from_line() -> bool:
    """这次请求是不是 LINE 里的网页（小窗、聊天里点开的内置浏览器）发的。"""
    return bool(getattr(frappe.local, "request", None)) and " Line/" in (frappe.get_request_header("User-Agent") or "")


def _signature(job, user, company, expires) -> str:
    from frappe.utils.password import get_encryption_key

    key = hashlib.sha256(b"pearnly-export-link:" + get_encryption_key().encode()).digest()
    return hmac.new(key, json.dumps([job, user, company, expires]).encode(), hashlib.sha256).hexdigest()


def _same_company(row) -> str:
    """导出时那家公司；本人此刻不在那家（切走了、不再能用了）、或没记下是哪家的，拒。"""
    company = scope.made_in(row.scope)
    if company is None or company != scope.company(page=False):
        frappe.throw(_("The company has changed. Export the file again."), frappe.PermissionError)
    return company


def make(job) -> dict:
    """本人做好的那份的下载地址与文件名。第一次给和之后每次换新都重核一遍：别人的、没做好的、过期的、功能权限被收回的、能看的范围
    变窄了的照 `service.ready` 拒，公司照 :func:`_same_company` 拒。"""
    row = service.ready(job)
    company = _same_company(row)
    expires = int(time.time()) + LIFE
    lang = (frappe.local.lang or "")[:5]
    return {"url": f"{PAGE}?openExternalBrowser=1&_lang={lang}#{job}.{expires}.{_signature(job, row.user, company, expires)}",
            "filename": row.filename}


def _expired():
    frappe.throw(_("This file has expired. Export it again."), frappe.PermissionError)


def _taken(signature) -> int:
    """这个地址第几次来取。数不了（Redis 不可用）就不给，不能变成不限次数。"""
    key = frappe.cache.make_key(f"pearnly:export-link:{signature}")  # incrby / expire 是 redis 原生的，要传完整键
    try:
        times = int(frappe.cache.incrby(key, 1))
        frappe.cache.expire(key, LIFE)
    except RedisError:
        frappe.logger("pearnly_exports").exception("export link refused: downloads cannot be counted")
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    return times


def fetch():
    """手机浏览器来取（不用登录）。"""
    found = TOKEN.fullmatch(frappe.request.cookies.get(COOKIE) or "")
    if not found:
        _expired()
    job, expires, signature = found.group(1), int(found.group(2)), found.group(3)
    row = frappe.db.get_value(service.DOCTYPE, job, ["user", "scope"], as_dict=True)
    if expires < time.time() or not row or not hmac.compare_digest(
            signature, _signature(job, row.user, scope.made_in(row.scope), expires)):
        _expired()
    user = row.user
    # 浏览器登录着另一个人：地址不是给他的。没登录的分不出是谁，靠 5 分钟和次数限住
    if frappe.session.user not in ("Guest", user) or not frappe.db.get_value("User", user, "enabled"):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    if _taken(signature) > LIMIT:
        _expired()
    # 只在这一次取文件里当那个人：取完这个浏览器原来是谁（多半没登录）还是谁
    before = (frappe.session.user, frappe.session.sid, frappe.session.data)
    frappe.set_user(user)
    try:
        _same_company(row)
        # 每次记一笔框架自带的访问记录（谁、哪一份、什么时候；签名不记）
        make_access_log(doctype=service.DOCTYPE, document=job, file_type="link download")
        return service.download(job)
    finally:
        frappe.set_user(before[0])
        frappe.session.sid, frappe.session.data = before[1], before[2]


__all__ = ["COOKIE", "LIFE", "LIMIT", "fetch", "from_line", "make"]
