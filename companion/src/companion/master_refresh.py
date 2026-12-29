"""Shared, non-blocking refresh for Express account sets and chart accounts.

目录同步(用户 2026-09-27):网页打开「新建录入」用服务端存着的目录,不再每次现扫。
小助手这边:
- 平时每分钟在后台看一眼各年度文件夹的登记表 `secure/SCCOMP.DBF`(和当前账套的科目表)有没有变,
  变了才重扫、上报;另有每天一次的兜底全扫(科目表以外的改动也能跟上);
- 网页点「重新读取」(强制刷新)时整套重扫,配对时选了「全部授权」的还会重新找一遍盘上的年度文件夹
  (新建了 70EXP 这种);
- 扫描一律带公司名(读 ISINFO 有按修改时间的缓存,见 account_probe),不再有只读登记表、
  把公司名丢掉的快扫。
所有读盘都在后台线程里,不占拉取任务那条线。

增量扫描(2026-10-18,老电脑也不长时间占核;办公室测试机 1353 份账套原来每次启动重扫 5 分钟、21.8 秒 CPU):
- 每份账套读到的公司名 / 税号 / 默认科目 / 会计期间、各登记表的行、科目表连同文件的(大小, 修改时间)存在本机
  (account_index);重启后的第一遍只 stat,没变的不开 DBF,变了的才重读。启动时心跳先报上次的清单与科目表。
- 扫描线程主动让出 CPU(scan_pace.Pace,平时最多 15% 个核;不改 Windows 线程优先级,见 scan_pace 文件头);读完所选账套所在的数据根就先交一份「进行中」快照
  (``partial``,心跳把这些数据根换成新的、其余沿用上次报的),扫得慢时之后每隔一会儿再交一份,全部读完交完整快照。
- 局域网服务器断开 / 很慢:每台服务器每轮先限时问一次(scan_pace.HostGate),不在就整台跳过、按 1–15 分钟退避,
  不反复卡在超时上,也不因为它反复整套重扫。
- 没读成的数据根 / 账套(服务器不在、读到一半卡住、登记表或 ISINFO 被 Express 占着)沿用上次报的,不当成没有了;读成了的照报
  (真删了的照样消失),12-22 M4,见 account_probe.Unread。
- 找新年度文件夹(整盘、共享盘深层查找)不再每次启动都做:距上次超过 24 小时才做(时间记在本机),「重新读取」照旧马上找。
"""

from __future__ import annotations

import ntpath
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

from .express_places import trim_root
from .logger import get_logger

log = get_logger(__name__)

_WATCH_INTERVAL_S = 60.0  # 多久看一次登记表有没有变
_FULL_RESCAN_S = 24 * 3600.0  # 兜底全扫
_DISCOVER_INTERVAL_S = 24 * 3600.0  # 多久找一次新的年度文件夹(重启不重找;网页「重新读取」马上找)
# 扫得慢时交「进行中」快照:开始读账套这么久后第一次(读完所选账套所在的数据根就交),之后每隔这么久一次。
# 扫得快(几秒内读完)就只交完整快照,与原来一样。
_PARTIAL_AFTER_S = 3.0
_PARTIAL_EVERY_S = 10.0
# 有没读成的（登记表 / ISINFO 被 Express 占着、够不着）：隔这么久自己再读，连着没读成就越隔越久，读成了清零。登记表没再变，
# 平时每分钟那一眼看不出要重读，不自己读就得等每天一次的重扫。封顶一小时：坏了的登记表不让老电脑每几分钟整套看一遍
_UNREAD_RETRY_S = (60.0, 120.0, 300.0, 900.0, 3600.0)


@dataclass
class _Refresh:
    running: bool = False
    payload: Optional[Dict[str, Any]] = None
    completed_at: float = 0.0
    error: str = ""
    checked_at: float = 0.0
    signature: tuple = ()
    generation: int = 0  # 上一次整套重扫时的 _rescan_generation
    unread_passes: int = 0  # 连着几遍有没读成的
    away: tuple = ()  # 「Express 位置」里所在服务器这会儿不在的：回来了马上在它下面找年度文件夹，不等每天一次
    retry_at: float = 0.0  # 有没读成的：到这时整套再读（_UNREAD_RETRY_S）


_lock = threading.Lock()
_refreshes: dict[str, _Refresh] = {}
# rescan_soon() 每调一次加一：比它旧的扫描结果下一次都整套重扫（账套目录换了文件号时，见 worker 写前核对）。
_rescan_generation = 0


def rescan_soon() -> None:
    """下一次心跳整套重扫一遍账套（不等登记表变化或每天一次），之前扫的结果不再交出去：写前核文件号对不上
    （ERR_ACCOUNT_UID_MISMATCH）时服务端要这台整份重报，报上去的文件号得是现在的；设置里「重新查找」之后同理（账套目录改名、
    挪走不改登记表，平时每分钟那一眼看不出来）。"""
    global _rescan_generation
    with _lock:
        _rescan_generation += 1


def _norm(path: str) -> str:
    value = str(path or "").strip().replace("/", "\\").rstrip("\\")
    return ntpath.normcase(ntpath.normpath(value)) if value else ""


def _roots(express_root: str, authorized_roots: Optional[list[str]]) -> list[str]:
    roots: list[str] = []
    seen: set[str] = set()
    for value in [express_root, *(authorized_roots or [])]:
        root = trim_root(value)
        identity = _norm(root)
        if not identity or identity in seen:
            continue
        seen.add(identity)
        roots.append(root)
    return roots


def _key(
    express_root: str,
    account_dir: str,
    account_sets_only: bool,
    authorized_roots: Optional[list[str]],
    discover: tuple = (),
) -> str:
    """``discover``：还没有数据根的成员按要找的位置分开（位置分给不同成员时不共用一份结果）。"""
    mode = "sets" if account_sets_only else "full"
    roots = ";".join(_norm(root) for root in _roots(express_root, authorized_roots))
    if not roots:
        roots = "?" + ";".join(_norm(place) for place in discover)
    return f"{roots}|{_norm(account_dir)}|{mode}"


def _sccomp_stamp(root: str) -> Optional[tuple]:
    """登记表的(大小, 修改时间, 文件号);读不到 / 所在服务器这会儿不在(退避期内不做网络读)回 None。

    文件号（系统给的 st_ino，拿不到时是 0）：同一个文件经映射盘和共享路径各见一次时相同，整个年度文件夹复制出来的
    （大小、修改时间原样带过去）不同——原来只比大小和修改时间，复制出的新年度被当成已有那一个、找不进来（10-24 验收 72EXP）。"""
    from .scan_pace import GATE

    if not GATE.reachable(root):
        return None
    try:
        from .express_locate import sccomp_path

        stat = os.stat(sccomp_path(root))
    except OSError:
        return None
    return (stat.st_size, stat.st_mtime_ns, int(getattr(stat, "st_ino", 0) or 0))


def _signature(roots: list[str], account_dir: str, with_chart: bool) -> tuple:
    """各年度文件夹登记表(+ 当前账套科目表)的大小与修改时间:没变就不必重扫。"""
    stamps = [(_norm(root), _sccomp_stamp(root)) for root in roots]
    if with_chart and account_dir:
        try:
            stat = os.stat(os.path.join(account_dir, "GLACC.DBF"))
            stamps.append((_norm(account_dir), (stat.st_size, stat.st_mtime_ns)))
        except OSError:
            stamps.append((_norm(account_dir), None))
    return tuple(stamps)


def _discover(roots: list[str], places) -> list[str]:
    """在「Express 位置」下面重新找年度文件夹(新建的 71EXP 等,express_places,用户 10-24:不再整台电脑、局域网去搜);
    同一份登记表经映射盘和共享路径各见一次的只算一次。"""
    from .express_locate import sccomp_company_count
    from .express_machine import places_roots

    known = {_norm(root) for root in roots}
    stamps = {_sccomp_stamp(root) for root in roots} - {None}
    found = []
    for candidate in places_roots(places):
        root = trim_root(candidate)
        stamp = _sccomp_stamp(root) if root else None
        if not root or _norm(root) in known or stamp is None or stamp in stamps:
            continue
        if sccomp_company_count(root) <= 0:
            continue
        known.add(_norm(root))
        stamps.add(stamp)
        found.append(root)
    return found


def _scan_order(roots: list[str], account_dir: str) -> list[str]:
    """读的顺序:所选账套所在的数据根先读(通常就是第一个主根),其余按原顺序。上报顺序不变(见 _snapshot)。"""
    selected = _norm(account_dir)
    owner = next((root for root in roots if selected and selected.startswith(_norm(root) + "\\")), None)
    if owner is None:
        return list(roots)
    return [owner, *(root for root in roots if root is not owner)]


def _snapshot(roots: list[str], done: dict, chart: Optional[list], unread, *, partial: bool) -> Dict[str, Any]:
    """按数据根原来的顺序拼账套清单(同一数据根下同一路径只报一次);``partial`` 时只含读完的数据根，并注明哪些还没读到。
    没读成的(``account_probe.Unread``)一并带上,交给 ``projection_refresh.with_unread`` 沿用上一份;它们不算读完。"""
    failed = {_norm(root) for root in unread.roots}
    seen_accounts: set[tuple[str, str]] = set()
    account_sets: list[dict] = []
    scanned: list[str] = []
    for root in roots:
        normalized_root = _norm(root)
        if normalized_root not in done:
            continue
        if normalized_root not in failed:
            scanned.append(root)
        for account in done[normalized_root]:
            identity = (normalized_root, _norm(account.get("path")))
            if not identity[1] or identity in seen_accounts:
                continue
            seen_accounts.add(identity)
            account_sets.append(account)
    payload: Dict[str, Any] = {"account_sets": account_sets}
    for name, values in (("unread_roots", unread.roots), ("unread_paths", unread.paths), ("refill_paths", unread.refill)):
        if values:
            payload[name] = list(values)
    payload["scanned_roots"] = scanned
    if partial:
        payload["partial"] = True
        payload["waiting_roots"] = [root for root in roots if _norm(root) not in done]  # 还没读到的，含这一遍新找到的（D-233）
    if chart is not None:
        payload["accounts"] = chart
    return payload


def _publish_partial(key: str, payload: Dict[str, Any]) -> None:
    with _lock:
        refresh = _refreshes.get(key)
        if refresh is None:
            return
        refresh.payload = payload
        refresh.completed_at = max(time.time(), refresh.completed_at + 1e-6)


def _scan(
    key: str,
    express_root: str,
    account_dir: str,
    account_sets_only: bool,
    authorized_roots: Optional[list[str]],
    discover: tuple = (),
    previous: Optional[tuple] = None,
    force: bool = False,
    away: tuple = (),
) -> None:
    """后台线程:`previous` 给了(平时的变化检查)就先比登记表,没变就不扫、不出新快照。
    整套重扫时先扫、先把结果交出去,再记登记表的修改时间 —— 够不到的共享盘读修改时间会卡好几秒,
    不能让它拖住这次结果。`discover`(要在其下找新年度的位置)给了时,距上次找满 24 小时(或 `force`、
    一个数据根都还没有)才真去找；`away`(上次服务器不在的位置)里回来了的马上找。"""
    error = ""
    payload = None
    signature: Optional[tuple] = None
    roots: list[str] = []
    looked = False
    try:
        from . import device_facts, scan_pace
        from .account_index import INDEX
        from .account_probe import Unread, account_sets_payload, chart_accounts_payload
        from .express_machine import place_away

        locator = device_facts.Locator()  # 本机共享表、各盘符的映射这一遍只问一次
        roots = _roots(express_root, authorized_roots)
        back = [place for place in away if not place_away(place)]
        if discover and (force or not roots or INDEX.discovery_due(time.time(), _DISCOVER_INTERVAL_S)):
            roots += _discover(roots, discover)
            INDEX.mark_discovered(time.time())
            looked = True
        elif back:
            roots += _discover(roots, back)
            looked = True
        still_away = tuple(place for place in (discover or away) if place_away(place))
        with _lock:
            if key in _refreshes:
                _refreshes[key].away = still_away
        if previous is not None:
            signature = _signature(roots, account_dir, not account_sets_only)
            if signature == previous:
                with _lock:
                    refresh = _refreshes.get(key)
                    if refresh is not None:
                        refresh.running = False
                return
        pace = scan_pace.Pace(gate=scan_pace.GATE, duty=scan_pace.FORCED_DUTY if force else scan_pace.DUTY)
        # 科目表先读(所选账套一张表):进行中的快照就带上,网页「科目映射」不用等整套扫完
        chart = None
        if not account_sets_only:
            # 读不到回 None：快照不带 accounts，服务端与本机都留着上一份（不拿空表盖，12-14 K）
            chart = chart_accounts_payload(account_dir) if account_dir else None
        done: dict = {}
        unread = Unread()
        began = time.monotonic()
        published = None
        for root in _scan_order(roots, account_dir):
            if scan_pace.GATE.reachable(root, retry=force):
                rows = account_sets_payload(root, locator=locator, pace=pace, reuse_registry=True, unread=unread)
            else:
                rows = []  # 所在服务器这会儿不在(退避期内):不读,这个数据根沿用上次报的
                unread.roots.append(root)
                unread.offline.append(root)
            done[_norm(root)] = rows
            now = time.monotonic()
            if len(done) < len(roots) and now - began >= _PARTIAL_AFTER_S and (
                published is None or now - published >= _PARTIAL_EVERY_S
            ):
                INDEX.save()  # 扫到一半关机 / 退出也不白读：已读到的下次启动直接用
                _publish_partial(key, _snapshot(roots, done, chart, unread, partial=True))
                published = now
        payload = _snapshot(roots, done, None if account_sets_only else chart, unread, partial=False)
        if looked:
            payload["roots"] = roots
        if still_away:
            payload["away"] = list(still_away)
        if pace.slept:
            log.info("[accounts] 账套清单读完：%d 份，让出 CPU %.1f 秒", len(payload["account_sets"]), pace.slept)
        try:
            INDEX.save()  # 先存本机索引再交完整快照（本机盘，几十毫秒）：交出去的与下次启动读到的是同一份
        except Exception:
            log.exception("account index save failed")
    except Exception:
        log.exception("Express master refresh failed: %s", account_dir)
        payload = None
        error = "ERR_MASTER_SCAN_FAILED"
    with _lock:
        refresh = _refreshes.get(key)
        if refresh is None:
            return
        refresh.payload = payload
        refresh.completed_at = max(time.time(), refresh.completed_at + 1e-6)
        refresh.error = error
        if payload is None or unread.retry:   # 整遍出错的同样隔一阵自己再读（D-206）
            wait = _UNREAD_RETRY_S[min(refresh.unread_passes, len(_UNREAD_RETRY_S) - 1)]
            refresh.unread_passes, refresh.retry_at = refresh.unread_passes + 1, time.time() + wait
        else:
            refresh.unread_passes, refresh.retry_at = 0, 0.0
        if payload is None:
            refresh.running = False
            return
    if signature is None:
        try:
            signature = _signature(roots, account_dir, not account_sets_only)
        except Exception:
            log.exception("Express registry stamp failed: %s", account_dir)
            signature = ()
    # 这一遍服务器不在 / 读到一半卡住的：按「没看到登记表」记，它一回来下一眼就会重扫（记成登记表的样子就要等每天一次的重扫）
    offline = {_norm(root) for root in unread.offline}
    signature = tuple((path, None if path in offline else stamp) for path, stamp in signature)
    with _lock:
        refresh = _refreshes.get(key)
        if refresh is not None:
            refresh.signature = signature
            refresh.running = False


def request_master(
    express_root: str,
    account_dir: str,
    *,
    newer_than: float = 0.0,
    refresh_interval: float = _FULL_RESCAN_S,
    force: bool = False,
    account_sets_only: bool = False,
    authorized_roots: Optional[list[str]] = None,
    discover: tuple = (),
) -> tuple[Optional[Dict[str, Any]], float]:
    """Return one newer snapshot while DBF scans run off the poll lane.

    平时:每 `_WATCH_INTERVAL_S` 秒在后台比一次登记表,变了才重扫;`refresh_interval` 是兜底全扫间隔。
    `force`(网页「重新读取」):立刻整套重扫;`discover`(「Express 位置」)给了就同时在这些位置下重新找年度文件夹。
    `account_sets_only` 只表示不读科目表(科目表跟着所选账套另行刷新)。
    """
    if not (_norm(express_root) or _norm(account_dir) or authorized_roots or discover or force):
        return None, 0.0
    identity = _key(express_root, account_dir, account_sets_only, authorized_roots, discover)
    now = time.time()
    with _lock:
        refresh = _refreshes.setdefault(identity, _Refresh())
        # rescan_soon() 之后（设置里「重新查找」、写前核文件号对不上）之前扫的结果不再交出去：取任务线程重启后头一拍
        # 拿到的也是新扫的，不把上一遍里已经不在的账套再报一次（2026-10-20 测试机：目录改回原名后仍报旧行到重启 CC）
        stale = refresh.generation < _rescan_generation
        # 整遍出错的那次没有名单可交，时刻却比上次用过的新：到了再读的时候不能再拿它搪塞，不然永远不会重扫（D-206）
        again = refresh.payload is None and bool(refresh.retry_at) and now >= refresh.retry_at
        if refresh.completed_at > newer_than and not stale and not again:
            return refresh.payload, refresh.completed_at
        if refresh.running:
            return None, 0.0
        if not force and not stale and refresh.completed_at and now - refresh.checked_at < _WATCH_INTERVAL_S:
            return None, 0.0
        full = (force or stale or not refresh.completed_at or now - refresh.completed_at >= refresh_interval
                or bool(refresh.retry_at and now >= refresh.retry_at))
        if stale:  # 新的一遍交出（含「进行中」快照）之前，上一代的结果谁都不再拿到
            refresh.payload, refresh.completed_at = None, 0.0
        refresh.generation = _rescan_generation
        refresh.running = True
        refresh.error = ""
        refresh.checked_at = now
        thread = threading.Thread(
            target=_scan,
            args=(
                identity,
                express_root,
                account_dir,
                account_sets_only,
                authorized_roots,
                # 找新年度文件夹：网页「重新读取」时马上找；整套重扫时距上次满 24 小时才找（记在本机，重启不重找，
                # 2026-10-18；原来每次启动都整盘找一遍）—— 新建的年度（如明年的 71EXP）不用等人去点（2026-10-08）。
                tuple(discover or ()) if (force or full) else (),
                None if full else refresh.signature,
                force,
                () if (force or full) else refresh.away,
            ),
            name="pearnly-master-refresh",
            daemon=True,
        )
        thread.start()
    return None, 0.0


def complete_after(
    express_root: str,
    account_dir: str,
    newer_than: float,
    authorized_roots: Optional[list[str]] = None,
) -> bool:
    """这个成员（同 :func:`request_master` 的键，平时那种：带科目表）有没有比 ``newer_than`` 新、已经扫完的完整快照（不算「进行中」
    快照）。心跳据此不等下一拍：加 / 删 Express 位置、「重新查找」、新年度文件夹之后扫完就马上整份上报（11-06 用户：加了位置要等
    一分钟网页「添加公司」才有）。只看这个成员自己的键，别的成员扫完的不算（不然它永远拿不走、这个成员每拍都报）。"""
    if not _norm(express_root) and not _norm(account_dir):
        return False
    identity = _key(express_root, account_dir, False, authorized_roots)
    with _lock:
        refresh = _refreshes.get(identity)
        return bool(refresh is not None and not refresh.running and refresh.payload is not None
                    and not refresh.payload.get("partial") and refresh.completed_at > newer_than)


def refresh_error(
    express_root: str,
    account_dir: str,
    *,
    newer_than: float,
    account_sets_only: bool = False,
    authorized_roots: Optional[list[str]] = None,
    discover: tuple = (),
) -> str:
    identity = _key(express_root, account_dir, account_sets_only, authorized_roots, discover)
    with _lock:
        refresh = _refreshes.get(identity)
        if refresh and refresh.completed_at > newer_than and refresh.payload is None:
            return refresh.error or "ERR_MASTER_SCAN_FAILED"
    return ""


def _reset_for_tests() -> None:
    global _rescan_generation
    with _lock:
        _refreshes.clear()
        _rescan_generation = 0


__all__ = ["refresh_error", "request_master", "rescan_soon"]
