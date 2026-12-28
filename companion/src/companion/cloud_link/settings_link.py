# -*- coding: utf-8 -*-
"""CC「设置 → 连接」里「云端 Express」一行背后的桥动作（用户 11-16 同意的示意；评估第 4.2 节、施工短版步 E）。

``tomo_bridge`` 只在对话页调 ``cloud_prefill`` / ``cloud_connect`` / ``cloud_disconnect`` / ``cloud_status`` 时按需导入本模块：

- ``prefill``：连接弹窗的预填。已存过云端连接就回那条的主机、端口、用户名；没有就读本机 TSplus 留下的 ``Session.rdp``
  （``rdp.find_session_rdp`` / ``read_session_rdp``，只取主机、端口；用户名那个文件按设计不读），读不到就空着让人填。
  **不回任何密码**，也不回域（域只在桥里用，作用户只填用户名时的默认域）。
- ``connect``：地址来自设置页的连接弹窗，账号和密码来自桥弹的 CC 原生小窗（``login_dialog.ask``，同 MR.ERP 授权，ADR-026
  第 7 条：网页不收密码；页面上填的账号只作小窗的预填）。密码只存进本机凭据管理器两处——Generic ``Pearnly CC/cloud/<主机>``
  （``link_store.store_password``，给连接窗口的 ``password_provider``）与域凭据 ``TERMSRV/<主机>``（``credentials.store``，
  网络级身份验证用）；不写文件、不传服务器、不进日志、不回页面。然后存连接配置（新连接生成云端那台电脑的设备密钥）。
  换了另一台主机：先删旧的那条（吊销令牌、删两条本机凭据），一个桥只有一条。本函数只存、回「未连接」；存好后由
  ``tomo_bridge`` 在界面线程起这条连接的宿主（``host.CloudHost.start``：隧道盘、会话交接、中转、连接窗口），回包里的状态
  换成宿主会话的实况。起不来（不是 Windows、没有 PySide6 或 comtypes、映射不上隧道盘）照样存着、回「未连接」。
  密码可由页面的连接弹窗交来（``cloud_login_inline``，同 MR.ERP inline）；页面不带密码时，同一账号、本机已存过就用存的
  （D5：输一次记住），否则回 ``password_required``。CC 启动时存有云端连接与密码就自动连（``tomo_bridge.cloud_autoconnect``）。
- ``disconnect``：``tomo_bridge`` 先停宿主（关窗即断开、停中转、删会话交接、撤隧道盘）；这里有会话再按人断开一次
  （``CloudSession.user_close``，不重连），再 ``LinkStore.remove``（吊销令牌、删配置与两条凭据）。
- ``status``：连接（主机、端口、用户名、云端电脑名）与状态词；状态来自宿主窗口的 ``session.CloudSession``，宿主没起（没点过
  「连接」、窗口已关）时是「未连接」。
  ``places`` 是云端那份 CC 报上来的数据目录与账套数（``ctl\\status.json``，D4，宿主 ``cloud_state``；还没报过就是空列表）；
  报过时另带 ``cloud``：云端 CC 版本、成员结果码（``ready`` / ``no_books`` / ``none``）、最近一次查找与「添加文件夹」的结果。
  「重新查找」「添加文件夹」（手填云端主机上的路径）由 ``tomo_bridge`` 的 ``cloud_rescan`` / ``cloud_add_place`` 经 ctl 交云端去做。

状态词只有五个：``idle`` 未连接 / ``connecting`` 正在连接 / ``connected`` 已连接 / ``login_failed`` 登录失败 /
``replaced`` 账号在别处使用。登录失败、被挤都停住不自动重连（``session``），这里照实回。等重连（普通断线退避中）算「未连接」：
人点「连接」立刻重连（``CloudSession.connect``）。
"""
from __future__ import annotations

import ntpath
from pathlib import Path
from typing import Callable, Optional

from ..logger import get_logger
from . import credentials as rdp_credentials
from . import link_store as links
from . import rdp
from .reasons import Outcome
from .session import State

log = get_logger(__name__)

IDLE, CONNECTING, CONNECTED, LOGIN_FAILED, REPLACED = "idle", "connecting", "connected", "login_failed", "replaced"
STATES = (IDLE, CONNECTING, CONNECTED, LOGIN_FAILED, REPLACED)


def status_of(snapshot) -> str:
    """会话快照（``session.Snapshot``）→ 状态词；没有会话（宿主没起、窗口已关）是「未连接」。"""
    if snapshot is None:
        return IDLE
    if snapshot.state is State.CONNECTING:
        return CONNECTING
    if snapshot.state is State.CONNECTED:
        return CONNECTED
    if snapshot.state is State.HALTED:
        if snapshot.halt is Outcome.REMOTE_ENDED:
            return IDLE   # 服务器断开、原因不明：停住不重连，页面照「未连接」显示、给「重新连接」
        return REPLACED if snapshot.halt is Outcome.REPLACED else LOGIN_FAILED
    return IDLE


def _first(store) -> Optional[links.CloudLink]:
    return store.links[0] if store is not None and store.links else None


def _session_target(session_rdp: Optional[Path]) -> Optional[rdp.CloudTarget]:
    if session_rdp is None:
        return None
    try:
        return rdp.read_session_rdp(session_rdp)
    except (OSError, rdp.RdpValueError) as exc:
        log.info("读 Session.rdp 失败（预填留空）: %s", type(exc).__name__)
        return None


def prefill(store, session_rdp: Optional[Path], program: str = "") -> dict:
    """连接弹窗的预填：已存的连接，否则本机服务商登录程序留下的 ``Session.rdp``。``program``：这次选的登录程序（没选回已存的）；
    ``rdp``：本机读得到 ``Session.rdp``（12-17 用户：没有时不让填端口 / 域，先用登录程序登录一次）；``domain``：只显示。"""
    link = _first(store)
    target = _session_target(session_rdp)
    name = ntpath.basename(program or (link.program if link is not None else ""))   # Windows 路径（单测在别的系统上跑也按 \ 切）
    extra = {"program": name, "rdp": target is not None}
    if link is not None and program and target is not None:
        # 这次在弹窗里选了登录程序（「更换…」）、本机 Session.rdp 读得到：地址 / 端口 / 域以它为准（服务商换了地址或端口时，
        # 不再拿已存连接里的旧值去连，code-review 12-17）；用户名照已存的
        return {"ok": True, "host": target.host, "port": target.port, "user": link.user, "domain": target.domain, **extra}
    if link is not None:
        return {"ok": True, "host": link.host, "port": link.port, "user": link.user, "domain": link.domain, **extra}
    if target is not None:
        return {"ok": True, "host": target.host, "port": target.port, "user": "", "domain": target.domain, **extra}
    return {"ok": True, "host": "", "port": rdp.DEFAULT_PORT, "user": "", "domain": "", **extra}


def _invalid(field: str) -> dict:
    return {"ok": False, "code": "invalid", "field": field}


def check_address(host, port) -> Optional[dict]:
    """弹小窗之前先核地址：主机、端口不合规回 ``{ok: false, code: invalid, field}``，合规回 None。"""
    try:
        rdp.host(host)
    except rdp.RdpValueError:
        return _invalid("host")
    try:
        rdp.port(port if port not in (None, "") else rdp.DEFAULT_PORT)
    except rdp.RdpValueError:
        return _invalid("port")
    return None


def remembered(host: str, *, has=None) -> bool:
    """本机凭据管理器里存着这台主机的云端密码（D5：输一次记住）。不是 Windows、读不了都当没有。"""
    try:
        return bool((has or links.has_password)(host))
    except Exception:  # noqa: BLE001
        return False


def login_reason(snapshot) -> str:
    """登录失败时给页面的原因（D5：只有登录失败才再要密码，并说明原因）：``password`` 账号或密码不对 /
    ``password_change`` 密码过期或要改 / ``account`` 账号被停用、锁定、过期或受限 / ``""`` 其它。只看原因名，不含账号。"""
    name = str(getattr(snapshot, "last_reason", "") or "").upper()
    if any(key in name for key in ("PASSWORD_EXPIRED", "PASSWORD_MUST_CHANGE", "UPDATE_PASSWORD")):
        return "password_change"
    if any(key in name for key in ("ACCOUNT_DISABLED", "ACCOUNT_LOCKED", "ACCOUNT_EXPIRED", "ACCOUNT_RESTRICTION",
                                   "INSUFFICIENTPRIVILEGES", "ACCESS_DENIED")):
        return "account"
    if any(key in name for key in ("LOGON_FAILURE", "NO_SUCH_USER", "BAD_PASSWORD", "INVALIDCREDENTIALS",
                                   "LOGON_FAILED")):
        return "password"
    return ""


def connect(store, *, new_store: Callable[[], object], session_rdp: Optional[Path], host, port, user, password,
            via: str = "", has=None, program: str = "") -> dict:
    """存一条云端连接与它的密码。回 ``{ok, state, host}`` 或 ``{ok: false, code[, field]}``，从不回密码。

    ``password`` 为 None（D5，页面没要密码）：同一台主机、同一个账号、本机已存密码时直接用存的（连接 / 重新登录）；
    否则回 ``password_required``，页面在弹窗里显示密码框。"""
    try:
        host = rdp.host(host)
    except rdp.RdpValueError:
        return _invalid("host")
    try:
        port = rdp.port(port if port not in (None, "") else rdp.DEFAULT_PORT)
    except rdp.RdpValueError:
        return _invalid("port")
    # 只填用户名时的默认域：同一台主机已存的那条，或 Session.rdp 里同一台主机的域
    current = store.get(host) if store is not None else None
    default_domain = current.domain if current is not None else ""
    if current is None:
        target = _session_target(session_rdp)
        if target is not None and target.host == host:
            default_domain = target.domain
    try:
        name, domain = rdp.split_account(str(user or ""), default_domain)
    except rdp.RdpValueError:
        return _invalid("user")
    typed = password is not None
    if not typed:
        same = current is not None and (current.user, current.domain) == (name, domain or current.domain)
        if not (same and remembered(host, has=has)):
            return {"ok": False, "code": "password_required"}
        domain = current.domain
    elif not isinstance(password, str) or not password:
        return _invalid("password")
    else:
        if current is not None and current.proven:
            try:   # 先把「登录成功过」清掉再换密码：清不成就不换，免得新密码顶着旧密码的记录（D-232）
                store.set_halted(host, current.halted, proven=False, reason=current.login_reason)
            except (OSError, links.LinkStoreError) as exc:
                log.warning("存云端连接失败 · 主机=%s: %s", host, type(exc).__name__)
                return {"ok": False, "code": "save_failed"}
        try:
            links.store_password(host, name, domain, password)
            rdp_credentials.store(host, name, domain, password)
        except rdp_credentials.NotWindows:
            return {"ok": False, "code": "unsupported"}
        except (OSError, ValueError, links.LinkStoreError) as exc:
            log.warning("存云端连接的本机凭据失败 · 主机=%s: %s", host, type(exc).__name__)
            _forget(host)
            return {"ok": False, "code": "credential_failed"}
        finally:
            password = None
    target_store = store if store is not None else new_store()
    try:
        for old in [link for link in target_store.links if link.host != host]:
            target_store.remove(old.host)
        target_store.save_link(host=host, port=port, user=name, domain=domain, via=via, program=program, new_password=typed)
    except (OSError, links.LinkStoreError) as exc:
        log.warning("存云端连接失败 · 主机=%s: %s", host, exc if isinstance(exc, links.LinkStoreError) else type(exc).__name__)
        if target_store.get(host) is None:
            _forget(host)
        return {"ok": False, "code": "save_failed"}
    return {"ok": True, "state": IDLE, "host": host}


def _forget(host: str) -> None:
    for forget in (links.forget_password, rdp_credentials.forget):
        try:
            forget(host)
        except Exception as exc:  # noqa: BLE001 - 清理尽力而为
            log.info("清理云端连接的本机凭据失败 · 主机=%s: %s", host, type(exc).__name__)


def disconnect(store, session=None, *, forget_operator: Optional[Callable[[str], object]] = None) -> dict:
    """断开：关会话；连接记录与已存密码留着，记 ``halted=user``（启动不自动连，「重新登录」免输；11-28 用户定）。
    ``forget_operator`` 给了就是「删除连接」：先删桥上的实操登录，再删连接记录（连同远程桌面密码、站点令牌，``LinkStore.remove``）。"""
    if session is not None:
        try:
            session.user_close()
        except Exception:
            log.exception("断开云端连接会话失败")
    if store is not None:
        for link in list(store.links):
            if forget_operator is None:
                store.set_halted(link.host, "user")
                log.info("云端连接已断开（连接与密码留着） · 主机=%s", link.host)
                continue
            try:
                forget_operator(link.host)
            except Exception as exc:  # noqa: BLE001 - 删不掉也照删连接
                log.warning("删云端实操登录失败 · 主机=%s: %s", link.host, type(exc).__name__)
            store.remove(link.host)
    return {"ok": True}


def cloud_summary(state) -> Optional[dict]:
    """云端那份 CC 最近报的状态（``host.CloudHost.cloud_state``）里给页面的几项；没有回 None。"""
    if not isinstance(state, dict):
        return None
    add = state.get("add") if isinstance(state.get("add"), dict) else {}
    return {"version": str(state.get("version") or ""), "members": str(state.get("members") or ""),
            "scan": str(state.get("scan") or ""), "scanned_at": int(state.get("scanned_at") or 0),
            "add": {"id": str(add.get("id") or ""), "code": str(add.get("code") or "")} if add else {},
            "browse": _browse_of(state.get("browse"))}


def _browse_of(raw) -> dict:
    """云端回的「添加文件夹」弹窗那一层目录（``cloud_books.browse``）：只留编号、结果码、路径与各项（名、路径、账套数）。"""
    if not isinstance(raw, dict) or not raw.get("id"):
        return {}
    entries = []
    for item in raw.get("entries") if isinstance(raw.get("entries"), list) else []:
        if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"] and isinstance(item.get("name"), str):
            count = item.get("ledgers")
            entries.append({"name": item["name"][:260], "path": item["path"][:260],
                            "ledgers": count if isinstance(count, int) and not isinstance(count, bool) else None})
    return {"id": str(raw["id"]), "code": str(raw.get("code") or ""), "path": str(raw.get("path") or "")[:260],
            "entries": entries[:300], **({"more": True} if raw.get("more") is True else {})}


def places_of(state) -> list:
    """云端报的数据目录：``[{path, ledgers}]``（路径是云端主机上的，只显示）。"""
    items = state.get("places") if isinstance(state, dict) else None
    found = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"]:
            try:
                ledgers = int(item.get("ledgers"))
            except (TypeError, ValueError):
                ledgers = -1
            found.append({"path": item["path"][:260], "ledgers": ledgers})
    return found[:32]


def status(store, session=None, cloud=None, halted=None) -> dict:
    """``halted``：宿主因停住（被挤 / 登录失败 / 远端断开）已自动关掉时，最后那次停住的快照（窗口关了状态照样显示）。"""
    link = _first(store)
    if link is None:
        return {"ok": True, "link": None, "state": IDLE, "places": []}
    snapshot = session.snapshot() if session is not None else halted
    state = status_of(snapshot)
    if snapshot is None and link.halted == "replaced":
        state = REPLACED   # CC 重启后没自动连：上次被别处登录挤下线，照样显示
    elif snapshot is None and link.halted == "login":
        state = LOGIN_FAILED   # 同上：上次登录失败，没再拿同一个密码试（D-232）
    result = {"ok": True, "state": state, "places": places_of(cloud), "remembered": remembered(link.host),
              "link": {"host": link.host, "port": link.port, "user": link.user, "name": link.host_name}}
    if state == LOGIN_FAILED:
        result["reason"] = login_reason(snapshot) if snapshot is not None else link.login_reason
    summary = cloud_summary(cloud)
    if summary is not None:
        result["cloud"] = summary
    return result


__all__ = ["CONNECTED", "CONNECTING", "IDLE", "LOGIN_FAILED", "REPLACED", "STATES", "check_address", "connect", "disconnect",
           "login_reason", "prefill", "remembered", "status", "status_of"]
