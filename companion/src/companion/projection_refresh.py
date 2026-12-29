"""State and collector helpers for cloud-requested ERP projection refreshes."""

from __future__ import annotations

import json
import time
from typing import Any, Optional

from .logger import get_logger

log = get_logger(__name__)

# 网页「重新读取」:首次带公司名全扫近千份账套在共享盘上要一两分钟,放足余量。
_REFRESH_TIMEOUT_S = 300.0


def command(state: dict) -> tuple[str, str, str]:
    pending = state.get("master_refresh_request")
    if not isinstance(pending, dict):
        return "", "", ""
    return (
        str(pending.get("request_id") or "").strip(),
        str(pending.get("scope_kind") or "").strip(),
        str(pending.get("account_set_key") or "").strip(),
    )


def remember(state: dict, incoming: Any) -> bool:
    if not isinstance(incoming, dict) or not incoming.get("request_id"):
        return False
    current_id, _, _ = command(state)
    if str(incoming.get("request_id")) != current_id:
        state["master_refresh_received_at"] = time.time()
        state.pop("master_refresh_held", None)
    state["master_refresh_request"] = incoming
    return True


def clear(state: dict) -> None:
    state.pop("master_refresh_request", None)
    state.pop("master_refresh_received_at", None)
    state.pop("master_refresh_held", None)


def merge_account_sets(previous: list[dict], incoming: list[dict]) -> list[dict]:
    previous_by_path = {
        _norm_path(item.get("path")): item
        for item in previous
        if isinstance(item, dict) and _norm_path(item.get("path"))
    }
    merged = []
    for item in incoming:
        if not isinstance(item, dict):
            continue
        old = previous_by_path.get(_norm_path(item.get("path"))) or {}
        merged.append({**old, **item})
    return merged


def _sets_cache_file(profile_id: str):
    from .config import APPDATA_DIR

    name = "".join(ch for ch in str(profile_id or "default") if ch.isalnum() or ch in "-_") or "default"
    return APPDATA_DIR / f"account_sets_{name}.json"


def load_account_sets(state: dict, profile_id: str, account_dir: str = "") -> None:
    """这次启动还没扫完账套时，先用上次扫到的清单（大数据根一次要扫几分钟）。

    2026-09-28 真机复测：刚启动那几分钟心跳没有账套清单，服务端认不出按账套刷新带回的主档，
    刷新一直停在「处理中」；这期间推的票也准备不出小助手凭据。扫完后照常换成新清单。
    2026-10-18：所选账套的科目表也先用本机索引里上次读到的（account_probe.cached_chart，不碰账套文件），
    心跳不再先报「科目 0」；后台扫描先读科目表，读到就换成现在的。"""
    if state.get("_sets_cache_tried"):
        return
    state["_sets_cache_tried"] = True
    _load_settled(state, profile_id)
    if "reported_account_sets" not in state:
        try:
            rows = json.loads(_sets_cache_file(profile_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rows = None
        if isinstance(rows, list) and rows:
            state["reported_account_sets"] = rows
            log.info("[heartbeat] 先用上次扫到的账套清单 %d 个（这次还在扫）", len(rows))
    if "reported_accounts" not in state and str(account_dir or "").strip():
        try:
            from .account_probe import cached_chart

            chart = cached_chart(account_dir)
        except Exception:  # noqa: BLE001 - 本机索引读不了就等扫描
            log.warning("[heartbeat] 本机索引里的科目表读不了", exc_info=True)
            chart = []
        if chart:
            state["reported_accounts"] = chart
            log.info("[heartbeat] 先用上次读到的科目表 %d 个", len(chart))


def _settled_file(profile_id: str):
    return _sets_cache_file(profile_id).with_suffix(".settled.json")


def _load_settled(state: dict, profile_id: str) -> None:
    try:
        keys = json.loads(_settled_file(profile_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(keys, list):
        state["sets_settled"] = [str(key) for key in keys]


def settle(state: dict, profile_id: str) -> None:
    """名单照报了：最近扫完的那一遍里的数据根、账套、位置都算有过结论（读到了，或等满了还没读成），以后再读不到不重等。存在本机：
    授权里有早就关掉的服务器时，每天开机不再等一次（D-233）。只留最近一遍的，不会越积越多。"""
    seen = state.pop("sets_seen", None)
    if seen is None or seen == state.get("sets_settled"):
        return
    state["sets_settled"] = seen
    try:
        _settled_file(profile_id).write_text(json.dumps(seen, ensure_ascii=False), encoding="utf-8")
    except OSError:
        log.warning("[heartbeat] 读过哪些数据根存不进本机", exc_info=True)


def seen_keys(master: dict, settled: list[str]) -> list[str]:
    """扫完的一份快照里提到的全部数据根、没读成的账套与位置；整个数据根这一遍没读成的，它下面原来有过结论的账套留着（服务器每晚关机的，
    第二天不为同一本够不着的账套再等）。"""
    names = ("scanned_roots", "unread_roots", "unread_paths", "refill_paths", "away")
    off = tuple(_root_key(root) + "\\" for root in master.get("unread_roots") or ())
    return sorted({_root_key(value) for name in names for value in master.get(name) or ()} | {key for key in settled if off and key.startswith(off)})


def gaps(master: dict, base: list[dict], settled: list[str]) -> list[str]:
    """这份快照缺着的里面，上次的名单 ``base`` 也补不出来、又没有过结论的（D-233）：电脑早有名单、刚加了一个位置时，新的数据根没读完或
    没读成，``with_unread`` 没有旧的可沿用，缺着它报上去服务端就当没有那几本。

    这一份多出了上次没有的账套时不认 ``settled``：等满过的服务器回来了，同期两本先读到一本，另一本那个数据根虽有过结论也得等它读完。"""
    from .express_places import reaches

    roots = {_root_key(item.get("root")) for item in base}
    paths = {_norm_path(item.get("path")) for item in base}
    fresh = any(_norm_path(item.get("path")) not in paths for item in master.get("account_sets") or () if isinstance(item, dict))
    known = set() if fresh else set(settled)
    found = [root for name in ("waiting_roots", "unread_roots") for root in master.get(name) or () if _root_key(root) not in roots]
    found += [path for name in ("unread_paths", "refill_paths") for path in master.get(name) or () if _norm_path(path) not in paths]
    found += [place for place in master.get("away") or () if not any(reaches(item.get("root"), [place]) for item in base)]
    return [value for value in found if _root_key(value) not in known]


def save_account_sets(state: dict, profile_id: str) -> None:
    rows = state.get("reported_account_sets")
    if not rows or rows is state.get("_sets_cache_saved"):
        return
    try:
        _sets_cache_file(profile_id).write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        state["_sets_cache_saved"] = rows
    except OSError:
        log.warning("[heartbeat] 账套清单存不进本机缓存", exc_info=True)


def _root_key(value: object) -> str:
    return _norm_path(str(value or "").replace("/", "\\"))


def with_unread(previous: list[dict], master: dict) -> list[dict]:
    """这一份快照的账套清单，没读到的沿用上次报的 ``previous``：

    - 「进行中」快照（``partial``，扫得慢时先交的）里还没读完的数据根：重启后清单不会先缩水再长回来；
    - 没读成的数据根（``unread_roots``：服务器不在、登记表被占着、读到一半卡住）与够不着的账套（``unread_paths``），12-22 M4；
    - 报了但有几样没读成的账套（``refill_paths``）：空着的几格用上次的；上次没有、这次又没取到文件号的先不报（服务端认不出身份会
      另登记一份），下一遍读成了再报。

    读成了而名单里没有的照样消失；不再授权的数据根不在任何一种里，它的账套也不留。"""
    before = {_row_key(item): item for item in previous if isinstance(item, dict)}
    refill = {_norm_path(path) for path in master.get("refill_paths") or ()}
    rows = []
    for item in master.get("account_sets") or []:
        if isinstance(item, dict) and _norm_path(item.get("path")) in refill:
            old = before.get(_row_key(item))
            if old is None and "uid" not in item:
                continue
            item = {**(old or {}), **{key: value for key, value in item.items() if value not in ("", None, {})}}
        rows.append(item)
    partial = bool(master.get("partial"))
    scanned = {_root_key(root) for root in master.get("scanned_roots") or ()}
    roots = {_root_key(root) for root in master.get("unread_roots") or ()}
    paths = {_norm_path(path) for path in master.get("unread_paths") or ()}
    have = {_row_key(item) for item in rows if isinstance(item, dict)}
    kept = [item for key, item in before.items()
            if key not in have and (key[0] in roots or key[1] in paths or (partial and key[0] not in scanned))]
    if kept and not partial:
        log.info("[heartbeat] 有没读成的数据根或账套，%d 份沿用上次报的", len(kept))
    return [*rows, *kept]


def _row_key(item: dict) -> tuple[str, str]:
    return _root_key(item.get("root")), _norm_path(item.get("path"))


def apply_endpoint_snapshot(state: dict, master: dict, version: float) -> None:
    previous = state.get("reported_account_sets") or []
    incoming_sets = with_unread(previous, master)
    if not master.get("partial") and not incoming_sets and previous:
        # 重扫一个账套都没读到（登记表这会儿打不开，如 Express 正在打开账套）：保留上一份，
        # 不让网页和服务端看到「0 个账套」（2026-09-28 录制：心跳连续 2 分钟报 0 个，之后自行恢复）。
        log.warning("[heartbeat] 重扫没读到账套，沿用上一份 %d 个", len(previous))
        incoming_sets = previous
    state["reported_account_sets"] = (
        incoming_sets
        if "accounts" in master
        else merge_account_sets(previous, incoming_sets)
    )
    if "accounts" in master:
        state["reported_accounts"] = master.get("accounts") or []
    state["last_master"] = version


def heartbeat_ack(
    request_id: str,
    scope: str,
    account_set_key: str,
    *,
    endpoint_ready: bool,
    account_ready: bool,
    error: str,
) -> tuple[dict[str, Optional[str]], bool]:
    acknowledged = (
        account_ready or (scope == "endpoint" and endpoint_ready) or bool(error)
    )
    return (
        {
            "master_refresh_request_id": request_id if acknowledged else None,
            "master_refresh_scope": scope if acknowledged else None,
            "master_refresh_account_set": (
                account_set_key if scope == "account_set" else None
            ),
            "master_refresh_error": error or None,
        },
        acknowledged,
    )


def _timed_out(state: dict, now: float, extra: float = 0.0) -> bool:
    received_at = float(state.get("master_refresh_received_at", now))
    return now - received_at >= _REFRESH_TIMEOUT_S + extra


def held_account(state: dict, now: float, wait: float) -> bool:
    """名单还在等、单本读取先不读：这一拍要不要接着压着。读取的时限从能读那一拍重新算（:func:`release_account`），不然等到了却当场答超时；
    连等带读都过了时限的不再压，照样答超时，不让请求一直挂着（D-234）。"""
    state["master_refresh_held"] = True
    return not _timed_out(state, now, wait)


def release_account(state: dict, now: float) -> None:
    if state.pop("master_refresh_held", None):
        state["master_refresh_received_at"] = now


def collect_endpoint(
    state: dict,
    express_root: str,
    account_dir: str,
    now: float,
    force: bool,
    authorized_roots: list[str] | None = None,
    discover: tuple = (),
) -> tuple[Optional[dict], float, str]:
    from .master_refresh import refresh_error, request_master

    # 整份重读出错的时刻只管重读自己（再点时不拿这次的旧错误当结果）：不能算进 ``last_master``，不然平时那遍已经扫好、还没交的名单
    # 会被当成旧的，一直交不出去（D-214）
    newer_than = float(state.get("last_master", 0.0) or 0.0)
    if force:
        newer_than = max(newer_than, float(state.get("last_failed_refresh", 0.0) or 0.0))
    master, version = request_master(
        express_root,
        account_dir,
        newer_than=newer_than,
        force=force,
        account_sets_only=force,
        authorized_roots=authorized_roots,
        discover=discover,
    )
    if master is not None or not force:
        return master, version, ""
    error = refresh_error(
        express_root,
        account_dir,
        newer_than=newer_than,
        account_sets_only=True,
        authorized_roots=authorized_roots,
        discover=discover,
    )
    if error and version:
        state["last_failed_refresh"] = version
    if not error and _timed_out(state, now):
        error = "ERR_MASTER_REFRESH_TIMEOUT"
    return None, version, error


def _probe_account(account_set_key: str, roots: list[str]) -> Optional[dict]:
    """缓存的账套清单里没有时,照推送时的做法直接读一次各数据根的登录清单(worker._task_settings 同一口径)。"""
    from .account_probe import probe_account_sets

    for root in roots:
        if not str(root or "").strip():
            continue
        try:
            accounts = probe_account_sets(root)
        except Exception:
            log.warning("[refresh] 读不了数据根的登录清单: %s", root, exc_info=True)
            continue
        for account in accounts:
            if _norm_path(account.path) == _norm_path(account_set_key):
                return {"path": str(account.path), "writable": bool(account.writable)}
    return None


def _under(item: dict, roots: Optional[list[str]]) -> bool:
    """这份账套在本机授权的数据根下（与推送写入同一条规则，`worker._task_settings`）：清单行带了数据根就要在授权里。"""
    root = _norm_path(item.get("root"))
    allowed = {_norm_path(value) for value in roots or () if _norm_path(value)}
    return not root or not allowed or root in allowed


def collect_account(
    state: dict,
    account_sets: list[dict],
    account_set_key: str,
    now: float,
    roots: Optional[list[str]] = None,
) -> tuple[Optional[dict], Optional[list], float, str, bool]:
    """云端请读的那一份账套（可以不是本机当前选的那份：一台电脑管着很多家客户的账套）。

    只读（目录、科目表、商品 / 客户 / 供应商 / 部门、存货科目组），不改本机所选账套；能读哪些与推送写入同一条规则：
    在授权的数据根下、登录清单里有、可写（`worker._task_settings`）。"""
    from .catalog_refresh import request_target_catalog, target_refresh_error

    if _timed_out(state, now):
        return None, None, 0.0, "ERR_MASTER_REFRESH_TIMEOUT", False

    target = next(
        (
            item
            for item in account_sets
            if _norm_path(item.get("path")) == _norm_path(account_set_key)
            and item.get("writable") is not False
            and _under(item, roots)
        ),
        None,
    )
    if target is None and roots:
        # 2026-09-28:推送能写的账套(SINCTEST),按账套刷新却报「账套不可用」—— 缓存清单里没有它。
        probed = _probe_account(account_set_key, list(roots))
        if probed is not None and probed["writable"]:
            target = probed
        log.info(
            "[refresh] 账套 %s 不在缓存清单(%d 个)里,直接读登录清单:%s",
            account_set_key,
            len(account_sets),
            "找到" if probed else "没有",
        )
    if target is None:
        return None, None, 0.0, "ERR_ACCOUNT_SET_UNAVAILABLE", False
    refreshed, version = request_target_catalog(
        str(target.get("path") or account_set_key),
        newer_than=float(state.get("master_refresh_received_at", now)),
    )
    if refreshed is None:
        error = target_refresh_error(
            account_set_key,
            newer_than=float(state.get("master_refresh_received_at", now)),
        )
        return None, None, version, error, False
    catalog = refreshed.get("catalog")
    accounts = refreshed.get("accounts")
    return catalog, accounts, version, "", isinstance(catalog, dict)


def _norm_path(value: object) -> str:
    return str(value or "").strip().rstrip("\\/").casefold()


__all__ = [
    "apply_endpoint_snapshot",
    "clear",
    "collect_account",
    "collect_endpoint",
    "command",
    "heartbeat_ack",
    "merge_account_sets",
    "remember",
]
