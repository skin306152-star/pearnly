"""结果不明的单系统自己先去 MR.ERP 按单号找一遍（A15 丙案，用户 12-27 夜定；ERP 单据、收款与 Cowork 推送共用）。

导入发出以后没等到回音、或受理了却读不回来，这一张记「结果不明」，原来只能等人去 MR.ERP 看。现在隔 1、5、15 分钟各找一次（:data:`TIMES`；只读，找法同导入后的
回读：发进哪个菜单就在那个菜单的列表里找）：

- 找到、金额也对得上（没有金额可比的库存出库比日期）：按写成记，和当时就读回来的一样；
- 列表读得了却没有、金额对不上、这个单号已记在别的单上：不下结论，照旧等人核——**从不自动重推、从不自动记「没有入账」**；
- 列表也读不了（MR.ERP 还没好）、没有还热着的会话、账号正忙：到下一次再看；看完最后一次就停。

**只接着用刚才导入留下的会话，不为它重新登录**：同一账号只能在一处登录，这时会计多半正登录着 MR.ERP 在核这一张，重新登录会把人踢下线。

后面的单照常发，不等这一张（用户 12-26）；只有真去看了、MR.ERP 连列表都给不出来（超时、断线、5xx、空页）时，同一个 MR.ERP 账号后面的单先排着不发
（:func:`held`，各产品发之前问；用户 12-27 夜定），免得一张接一张都成结果不明。这不是锁：最多排到第 3 次该看的时候，到点自己过期、照旧发；
排着的时候隔 :data:`PEEK` 秒多看一眼，列表一读得了就放开；没能去看的（会话已不在、账号被人登录着、这本账没设好这个菜单）说不上 MR.ERP
坏没坏，不改排不排。第 1 次该看了还没看成的，后面的单也让一让（:func:`doubt`）：一次交了很多张时，去看的任务排在它们后面，不让就一张接一张发完了。

要找的那几样（:func:`sent_of`）在导入发出之前就记进不淘汰的状态 Redis（:func:`remember`）：发出后进程被杀、记结论没记上，之后由巡检转成
结果不明的也找得到。丢了只是少自动看几次。只有单据停在结果不明时才会用到，写成了、没发出去的记着也没人看，一小时后自己过期。规则与读取在这里，记结论归各产品。
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any, Dict, Optional

from pearnly_core.mrerp import session_cache
from pearnly_core.mrerp.push import readback

logger = logging.getLogger(__name__)

TIMES = (60, 360, 1260)     # 记成结果不明以后第几秒各看一次（隔 1、5、15 分钟）
WINDOW = 3600               # 产品每分钟只看这么久以内的不明单；记着的也只留这么久
LOCK_WAIT = 20
PEEK = 180                  # 后面的单排着时，两次之间多看一眼的间隔
YIELD = 180                 # 第 1 次该看了还没看成，后面的单最多让这么久
# DOWN：真去看了，MR.ERP 没给出列表；UNREADABLE：没能去看，说不上它坏没坏
FOUND, ABSENT, DOWN, UNREADABLE, BUSY = "found", "absent", "down", "unreadable", "busy"
_PREFIX, _HOLD, _ROUND, _DOUBT = "pearnly:mrerp-recheck:", "pearnly:mrerp-hold:", "pearnly:mrerp-hold-round:", "pearnly:mrerp-doubt:"


def sent_of(module: str, menu: Any, number: str, total: Any = None, **more) -> Dict[str, Any]:
    """导入发出那一刻记下的：发进哪类单据的哪个菜单、我方单号、应有金额（没有金额可比的不给）。"""
    return {"module": module, "menu": str(menu), "number": str(number), "total": None if total is None else str(total), **more}


# ── 什么时候看 ─────────────────────────────────────────────────────────────


def key(site, doctype, name) -> str:
    return f"{_PREFIX}{site}:{doctype}:{name}"


def _keep(name, entry, now) -> None:
    left = int(entry["at"] + WINDOW - now)
    if left > 0:
        session_cache._store().set(name, json.dumps(entry, ensure_ascii=False, default=str), ex=left)


def note(name, outcome: Dict[str, Any], now: Optional[float] = None, **more) -> bool:
    """刚记成结果不明：从这一刻起算几点来看。不是不明、没有可找的不记。永不抛。"""
    return outcome.get("status") == "unknown" and remember(name, outcome.get("recheck"), now, **more)


def remember(name, sent: Optional[Dict[str, Any]], now: Optional[float] = None, **more) -> bool:
    """记下要找的那几样（``more``：产品记结论要用的）。没有可找的不记。永不抛。"""
    now = time.time() if now is None else now
    if not sent:
        return False
    try:
        _keep(name, {"sent": sent, "at": now, "step": 0, **more}, now)
        return True
    except Exception:  # noqa: BLE001 — 记不上只是不自动看，照旧等人核
        logger.exception("MR.ERP recheck not stored")
        return False


def due(name, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """到点了的那一条；没记过、没到点、看完了回 None。带 ``early`` 的是排着时多看的一眼，不算次数。"""
    now = time.time() if now is None else now
    try:
        raw = session_cache._store().get(name)
        entry = json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(entry, dict) or not entry.get("sent") or int(entry.get("step") or 0) >= len(TIMES):
        return None
    entry.pop("early", None)
    if now >= entry["at"] + TIMES[int(entry["step"])]:
        return entry
    return {**entry, "early": True} if entry.get("peek") and now >= entry["peek"] else None


def restart(name, now: Optional[float] = None) -> None:
    """发出后进程被杀、过了一阵才由巡检转成结果不明的：从此刻起算几点看（记的是发出那一刻）。永不抛。"""
    now = time.time() if now is None else now
    try:
        raw = session_cache._store().get(name)
        if raw:
            _keep(name, {**json.loads(raw), "at": now, "step": 0}, now)
    except Exception:  # noqa: BLE001
        logger.warning("MR.ERP recheck not restarted")


def after(name, entry: Dict[str, Any], state: str, now: Optional[float] = None) -> None:
    """看过这一次：找到的不用再看；账号正忙的这一次不算、下一分钟再来（总共不超过 :data:`WINDOW`）；其余等下一次，看完最后一次就停。
    MR.ERP 没给出列表的（:data:`DOWN`）隔 :data:`PEEK` 秒再多看一眼，不算次数。"""
    now = time.time() if now is None else now
    step = int(entry.get("step") or 0) + (state != BUSY and not entry.get("early"))
    try:
        if state == FOUND or step >= len(TIMES):
            session_cache._store().delete(name)
        else:
            _keep(name, {**{key: value for key, value in entry.items() if key not in ("early", "peek")}, "step": step,
                         **({"peek": now + PEEK} if state == DOWN else {})}, now)
    except Exception:  # noqa: BLE001 — 记不上：到时间自己过期
        pass


def meta_of(sent: Dict[str, Any], found: Dict[str, Any]) -> Dict[str, Any]:
    """找到以后照写成的记：回执里那几样（进了哪类单据、哪个菜单、用到的代码、金额核对），同 `execute.execute` 当时写成的。"""
    given = {"doc_type": sent.get("doc_type"), "mrerp_menu": sent.get("mrerp_menu"), "codes": sent.get("codes"), "verify": found.get("verify")}
    return {key: value for key, value in given.items() if value}


# ── 后面的单先排着 ─────────────────────────────────────────────────────────


def _named(prefix, account) -> str:
    return prefix + account_of(account)


def account_of(account) -> str:
    """账号的摘要：原文（含用户名）不进键名，也不进记着的那一条（同 `kick_mark._name`）。已是摘要的原样回。"""
    text = str(account or "")
    return text if len(text) == 32 and "|" not in text else hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def doubt(account, now: Optional[float] = None) -> None:
    """这个账号刚有一张记成结果不明：第 1 次该看的时候还没看成，后面的单让一让（最多 :data:`YIELD` 秒）。永不抛。"""
    now = time.time() if now is None else now
    try:
        session_cache._store().set(_named(_DOUBT, account), str(now + TIMES[0]), ex=TIMES[0] + YIELD, nx=True)
    except Exception:  # noqa: BLE001 — 记不上只是不让
        logger.warning("MR.ERP doubt not stored")


def held(account, now: Optional[float] = None) -> bool:
    """这个 MR.ERP 账号（`session.lock_key`）后面的单此刻先不发。读不到当没有。永不抛。"""
    now = time.time() if now is None else now
    try:
        store = session_cache._store()
        waiting = store.get(_named(_DOUBT, account))
        return bool(store.get(_named(_HOLD, account))) or bool(waiting) and now >= float(waiting)
    except Exception:  # noqa: BLE001
        return False


def settled(name) -> None:
    """人刚在 MR.ERP 里核过这一张：它好着，因它排着的不用再等，这一张也不用再看。永不抛。"""
    try:
        raw = session_cache._store().get(name)
        account = json.loads(raw).get("account") if raw else ""
        session_cache._store().delete(name)
    except Exception:  # noqa: BLE001 — 到点自己过期
        return
    if account:
        release(account)


def release(account) -> None:
    """放开：列表读得了，或人核过了（:func:`settled`）。永不抛。"""
    try:
        for prefix in (_HOLD, _ROUND, _DOUBT):
            session_cache._store().delete(_named(prefix, account))
    except Exception:  # noqa: BLE001 — 删不掉：到点自己过期
        logger.warning("MR.ERP hold not released")


def _looked(account, entry, state, now) -> None:
    """看过这一次以后，后面的单排不排。MR.ERP 没给出列表：排到这一张第 3 次该看的时候；已经排着的、同一轮里先后不明的几张都不延长
    （这一轮到哪一刻为止记在 ``_ROUND``，放开以后才发出去的那张又不明，才算新的一轮）。第 3 次看过：放开。说不上坏没坏的不动。"""
    entry["account"] = account_of(account)  # 随这一条存着：人核过这一张时据此放开
    if state in (FOUND, ABSENT):
        return release(account)
    try:
        store = session_cache._store()
        store.delete(_named(_DOUBT, account))
        if int(entry.get("step") or 0) >= len(TIMES) - 1 and not entry.get("early"):
            store.delete(_named(_HOLD, account))
        elif state == DOWN:
            until, current = entry["at"] + TIMES[-1], float(store.get(_named(_ROUND, account)) or 0)
            if entry["at"] < current:
                until = current
            left = int(until - now)
            if left > 0:
                store.set(_named(_ROUND, account), str(until), ex=WINDOW)
                store.set(_named(_HOLD, account), "1", ex=left, nx=True)
    except Exception:  # noqa: BLE001 — 记不上：照旧发；删不掉：到点自己过期
        logger.warning("MR.ERP hold not stored")


# ── 去看一眼 ───────────────────────────────────────────────────────────────


def look(lease: Dict[str, str], account_set: str, entry: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
    """→ ``{"state": found | absent | down | unreadable | busy, "docnum"?, "verify"?}``。只读，永不抛。不算人点的：账号有「被踢」标记时不登录去抢。
    ``entry``：:func:`due` 给的那一条。看完顺带定后面的单排不排（:func:`held`）。"""
    comidyear, _, seldb = str(account_set or "").partition(":")
    if not lease.get("username") or not lease.get("password") or not comidyear or not seldb:
        return {"state": UNREADABLE}
    # 连网的那一半去看的时候才载入：每分钟的巡检也用到本模块
    from pearnly_core.mrerp import account as mrerp_account
    from pearnly_core.mrerp.session import SessionError, lock_key
    from pearnly_core.session_lock import SessionLockUnavailable

    try:
        with mrerp_account.use(lease["system_url"], lease["username"], lease["password"], manual=False, lock_wait=LOCK_WAIT,
                               login=False) as session:
            session.select(comidyear, seldb, probe="impstktranrec/formupload.php?idmenu=356")
            found = _find(session, entry["sent"])
    except (mrerp_account.Marked, SessionLockUnavailable):
        return {"state": BUSY}  # 没去看：后面的单排不排照旧
    except SessionError as error:
        logger.info("[mrerp-recheck] stopped: %s", error.code)
        found = {"state": DOWN if error.temporary else UNREADABLE}
    except Exception:  # noqa: BLE001 — 契约：看不了就是看不了
        logger.exception("[mrerp-recheck] raised")
        found = {"state": UNREADABLE}
    _looked(lock_key(lease["system_url"], lease["username"]), entry, found["state"], time.time() if now is None else now)
    return found


def _find(session, sent) -> Dict[str, Any]:
    from pearnly_core.mrerp.push import stock_form

    module, menu, number = sent["module"], sent["menu"], sent["number"]
    home = {"Referer": f"{session.base}/login/mainmenu.php"}
    if module in stock_form.MODULES.values():
        # 调拨、调整走网页表单：列表另有一种读法，单号是 MR.ERP 那边的全号
        page = stock_form.search_page(session, module, menu, number, home)
        if not stock_form.page_reads(page):
            return {"state": DOWN}
        return {"state": FOUND, "docnum": number} if stock_form.listed(page, number) else {"state": ABSENT}
    page = session.request("GET", f"{module}/allview.php?idmenu={menu}", headers=home)
    if page.status_code >= 400 or not (page.text or "").strip():
        return {"state": DOWN}
    if readback.listing_problem(page.text):
        return {"state": UNREADABLE}  # 这本账没设好这个菜单，不是 MR.ERP 坏了
    answer = session.request("POST", f"{module}/component/showdata.php",
                             data={"showdata_numrows": str(readback.PAGE_ROWS), "showdata_pages": "1", "searchdataval": number},
                             headers={"Referer": f"{session.base}/{module}/allview.php", "X-Requested-With": "XMLHttpRequest", "Origin": session.base})
    rows = readback.parse_rows(answer.text or "")
    if answer.status_code >= 400 or not rows and 'id="nodata"' not in (answer.text or ""):
        return {"state": DOWN}
    row = readback.find(rows, number)
    if row is None:
        return {"state": ABSENT}
    if sent.get("total") is None:
        # 我方单号各站点各自从头发，两个站点接同一本账套就会同号：没有金额可比的至少日期要对
        same = sent.get("date") and row.date == stock_form.be_date(sent["date"])
        return {"state": FOUND, "docnum": row.docno} if same else {"state": ABSENT}
    verify = readback.amount_check(row.amount, sent["total"])
    # 金额对不上：可能是同号的另一张（采购票的单号是供应商的），也可能写走样了——都要人看
    return {"state": FOUND, "docnum": row.docno, "verify": verify} if verify["state"] == "ok" else {"state": ABSENT}


__all__ = ["ABSENT", "BUSY", "DOWN", "FOUND", "TIMES", "UNREADABLE", "WINDOW", "after", "doubt", "due", "held", "key", "look", "meta_of", "note", "release", "remember", "restart", "sent_of", "settled"]
