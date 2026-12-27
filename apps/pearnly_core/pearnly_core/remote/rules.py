"""远程控制的纯约定（ADR-030）：不连库、不依赖框架、不做 IO。

- 一次连接：手机生成一对临时密钥，公钥随请求交给电脑；电脑开被控、换一次性密码，把连接信息用这把公钥加密后交回。
  服务端只经手密文，看不到连接密码。
- 添加的电脑跟着账号走（用户 12-27 定）：任一设备扫过一次，登录同一账号的手机、电脑都看得到、连得上。每台控制端另有一个只有服务器读得到的 Cookie，
  只用来分清是哪台设备（列表里标「本机」、一次连接只由发起的那台续命），库里只存摘要。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets
from datetime import datetime, timezone
from typing import Any, Optional

KIND = "remote_control"
OPEN, CLOSE = "open", "close"
# 手机点了设备以后，电脑这么久没交回连接信息就算没有响应；领单 3 秒一次、写账时 15 秒一次，都在里面
CONNECT_SECONDS = 60
CLOSE_SECONDS = 15 * 60  # 比电脑连不上时最久隔多久来问一次（companion remote_control/line.py 的 WAIT_MAX_SECONDS）长
# 连着的时候手机每 ALIVE_EVERY 秒报一次；这么久没报就算已经断开（只影响显示与「有人正在控制」的判断）
ALIVE_EVERY = 30
ALIVE_SECONDS = 90
KEEP_DAYS = 90
# 中转通行证管多久：只在连上中转那一刻验；断线重连会重新发一张
RELAY_PASS_SECONDS = 12 * 3600
MAX_ACTIONS = 100
LIVE = ("requested", "connected")
LINKS = ("direct", "relay")
FILE_ACTIONS = ("delete", "overwrite")
# 电源操作做之前先记（记不下就不做）；resumed = 手机点的重启之后，在登录界面用那份一次性密码接了回来
POWER_ACTIONS = ("lock", "sleep", "restart", "shutdown", "resumed")
ACTIONS = FILE_ACTIONS + POWER_ACTIONS
_PHONE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_NAME = re.compile(r"^[0-9a-f]{20}$")


class RemoteError(ValueError):
    def __init__(self, code: str = "remote.invalid"):
        self.code = code
        super().__init__(code)


def new_name() -> str:
    return secrets.token_hex(10)


def name(value: Any) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise RemoteError()
    return value


COMPUTER_PREFIX, TOKEN_PREFIX = "PRC-", "prc_"
SEEN_WRITE_SECONDS = 30
_COMPUTER = re.compile(r"^PRC-[0-9a-f]{20}$")
_SECRET = re.compile(r"^[A-Za-z0-9_-]{43}$")
_CODE = re.compile(r"^[a-z_]{1,40}$")
MAX_ANSWER = 16 * 1024


def is_computer(value: Any) -> bool:
    """只能远程控制的那种电脑的编号（两条产品通道的编号都不是这个前缀）。"""
    return isinstance(value, str) and bool(_COMPUTER.fullmatch(value))


def new_computer() -> str:
    return COMPUTER_PREFIX + secrets.token_hex(10)


def computer_token(computer: str) -> str:
    return f"{TOKEN_PREFIX}{computer}_{secrets.token_urlsafe(32)}"


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def parse_computer_token(token: Any) -> Optional[tuple]:
    """``prc_<电脑>_<随机串>`` → (电脑编号, 摘要)；形状不对回 None。"""
    if not isinstance(token, str) or len(token) > 120 or not token.startswith(TOKEN_PREFIX):
        return None
    computer, _, secret = token[len(TOKEN_PREFIX):].partition("_")
    return (computer, token_digest(token)) if is_computer(computer) and _SECRET.fullmatch(secret) else None


def computer_online(last_seen: Optional[datetime], now: datetime) -> bool:
    """3 秒来问一次、半分钟记一次：漏记两次就算不在。"""
    return last_seen is not None and abs((now - last_seen).total_seconds()) <= SEEN_WRITE_SECONDS * 3


def answer(value: Any) -> str:
    """电脑交回的密文（JSON 文本）；太大、不是文字的不收。"""
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or len(value) > MAX_ANSWER or not value.isascii():
        raise RemoteError()
    return value


def code(value: Any) -> str:
    return value if isinstance(value, str) and _CODE.fullmatch(value) else ""


def alias(value: Any) -> str:
    """给电脑起的名字，同一账号各处一样；清空就回到电脑自己的名字。"""
    text = " ".join(value.split()) if isinstance(value, str) else None
    if text is None or len(text) > 60 or any(ord(ch) < 32 for ch in text):
        raise RemoteError()
    return text


def new_phone() -> str:
    return secrets.token_urlsafe(32)


def phone_digest(site: str, value: Any) -> str:
    """控制端 Cookie → 库里存的摘要；形状不对回空串。"""
    if not isinstance(value, str) or not _PHONE.fullmatch(value):
        return ""
    return hashlib.sha256(f"pearnly-remote-phone\n{site}\n{value}".encode("utf-8")).hexdigest()


def login_digest(sid: Any) -> str:
    """登录会话编号的摘要；没登录、访客是空串。"""
    return hashlib.sha256(f"pearnly-remote-login\n{sid}".encode("utf-8")).hexdigest() if isinstance(sid, str) and sid and sid != "Guest" else ""


def link_name(site: str, user: str, device: str) -> str:
    """一个账号添加的一台电脑只有一行：编号由这三样定，两台设备同时扫也不会变成两行。"""
    return hashlib.sha256(f"pearnly-remote-link\n{site}\n{user}\n{device}".encode("utf-8")).hexdigest()[:20]


def handheld(label: Any) -> bool:
    """:func:`phone_label` 认出来的是手机、平板（电脑的是「系统 · 浏览器」两段）。"""
    return bool(label) and " · " not in label


def public_key(value: Any) -> str:
    """手机这一次的 P-256 公钥（未压缩点，65 字节，base64）。"""
    try:
        raw = base64.b64decode(value, validate=True) if isinstance(value, str) and len(value) <= 120 else b""
    except (binascii.Error, ValueError):
        raw = b""
    if len(raw) != 65 or raw[0] != 4:
        raise RemoteError()
    return value


def phone_label(agent: Any) -> str:
    """从浏览器标识认出是哪种手机，或哪种电脑上的哪个浏览器（``Mac · Chrome``），给被控电脑上的提示与名单显示；认不出回空串。"""
    text = str(agent or "")[:400]
    if "iPhone" in text:
        return "iPhone"
    if "iPad" in text:
        return "iPad"
    found = re.search(r"Android[^;)]*;\s*([^;)]{1,40}?)(?:\s+Build/[^;)]*)?[;)]", text)
    model = found.group(1).strip() if found else ""
    if model and model not in ("K", "wv", "Mobile"):
        return model
    if "Android" in text:
        return "Android"
    system = next((name for sign, name in (("Windows", "Windows"), ("Macintosh", "Mac"), ("CrOS", "ChromeOS"), ("Linux", "Linux")) if sign in text), "")
    browser = next((name for sign, name in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"), ("Safari/", "Safari")) if sign in text), "")
    return " · ".join(part for part in (system, browser) if system and part)


def live(status: Any, requested_at: Optional[datetime], alive_at: Optional[datetime], now: datetime) -> bool:
    """这次连接此刻还算不算在（正在连、或连着）。"""
    if status == "requested":
        return requested_at is not None and (now - requested_at).total_seconds() <= CONNECT_SECONDS
    if status == "connected":
        return alive_at is not None and (now - alive_at).total_seconds() <= ALIVE_SECONDS
    return False


def relay_pass(master: str, who: str, now: datetime) -> str:
    """中转的通行证：``p1.<到期的 Unix 秒>.<谁的摘要>.<签名>``，用总钥匙签。摘要只为查得出是哪一次连接在滥用。没设总钥匙回空串。
    与 `infrastructure/remote-relay/meter.py` 的 ``pass_ok`` 是同一套（tests/test_remote_relay_meter.py 对着验）。"""
    if not master:
        return ""
    until = int(now.replace(tzinfo=timezone.utc).timestamp()) + RELAY_PASS_SECONDS
    body = f"p1.{until}.{hashlib.sha256(who.encode('utf-8')).hexdigest()[:16]}"
    return body + "." + hmac.new(master.encode("utf-8"), body.encode("ascii"), hashlib.sha256).hexdigest()


def usage(link: Any = None, relay_kb: Any = None, direct_kb: Any = None, switches: Any = None) -> dict:
    """手机报来的这次连接走了哪条路、各多少 KB（供排查与统计，不当收费依据）：形状不对的那一项不记。"""
    found = {"link": link} if link in LINKS else {}
    for key, value in (("relay_kb", relay_kb), ("direct_kb", direct_kb), ("switches", switches)):
        if type(value) is int and 0 <= value < 2 ** 31:
            found[key] = value
    return found


def ended_reason(end_reason: Any) -> str:
    """这次连接是怎么结束的，手机上说哪一句（页面 rc.reason 的键）。"""
    if end_reason == "replaced":
        return "replaced"
    if end_reason in ("unbound_on_computer", "removed_on_phone", "disabled_on_computer", "user_disabled"):
        return "removed"
    return "ended"


def add_action(stored: Any, action: Any, path: Any, at: datetime) -> str:
    """连接记录里的一行：删除 / 覆盖了哪个文件（动作与路径），或对电脑做了什么电源操作（动作与电脑名），最多留最近 MAX_ACTIONS 行。"""
    if action not in ACTIONS or not isinstance(path, str) or not path.strip():
        raise RemoteError()
    line = f"{at:%Y-%m-%d %H:%M:%S} {action} " + " ".join(path.split())[:300]
    return "\n".join([*str(stored or "").splitlines(), line][-MAX_ACTIONS:])
