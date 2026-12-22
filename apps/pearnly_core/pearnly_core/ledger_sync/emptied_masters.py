"""电脑读回的某张主档表是空的、原来那份不空（有 → 空）：是没读出来，还是账套里真清空了（Cowork、ERP 同一份判据，12-20 / 12-22）。
不导入框架、不做 IO。

CC 桌面版有些表读不到时给的是空列表，回执照样成功（1.12.49 以前连客户 / 供应商 / 物料也是）。只看这一次分不清，按下面判：

- 说得准的（``trusted``，调用方按版本或同一次读的旁证给）：当场照落；
- 其余先沿用上次，记下第一次读到空的时刻；之后每次读回都还是空、满 :data:`CONFIRM_AFTER` 就认作真清空，照落。中间只要有一次
  读回不空就照那次的落、重新计时。所以真清空最迟在满一天后的下一次读回同步过来，不会一直停在旧的；
- 说不准的（``doubtful``：旧版每次都可能读坏同一张表，空多久都不作数）：一直沿用，等升级或人点「重新读取」。

原来就空、这次有、这次只是少了几条的都不经这里。"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Iterable, List, Mapping, Tuple

# ERP 每天至少整读一次（`express.masters.STALE_AFTER`）、Cowork 用到就读：一天够跨过 Express 整理账套、有人整晚独占一张表
CONFIRM_AFTER = timedelta(hours=24)


def _since(value: Any):
    try:
        return datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None


def review(found: Mapping[str, Any], before: Mapping[str, Any], since: Mapping[str, str], now: datetime, *,
           trusted: Iterable[str] = (), doubtful: Iterable[str] = ()) -> Tuple[List[str], dict]:
    """``found``：这次读回的几张表（没带的键不判）；``before``：原来那份；``since``：上次记下的 ``{键: 第一次读到空的时刻}``；
    ``now`` 与它同一种写法（不带时区的 UTC）。回 ``(这次沿用上次的键（排好）, 该记下的 since)``。"""
    trusted, doubtful = set(trusted), set(doubtful)
    held, marks = [], {}
    for key, rows in found.items():
        if not isinstance(rows, list):
            if since.get(key):
                marks[key] = since[key]   # 这次没带这张：计时照旧
            continue
        if rows or key in trusted or not (isinstance(before.get(key), list) and before[key]):
            continue
        first = _since(since.get(key))
        if first is not None and key not in doubtful and now - first >= CONFIRM_AFTER:
            continue
        held.append(key)
        marks[key] = (first or now).isoformat(timespec="seconds")
    return sorted(held), marks


__all__ = ["CONFIRM_AFTER", "review"]
