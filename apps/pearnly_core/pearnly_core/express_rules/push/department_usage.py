"""一份账套平时记哪个部门（纯函数，多产品共用一处口径：Cowork 按批预选、ERP 单据的建议部门）。

依据是 CC 桌面版报的部门用法 ``{单种: {部门码: 张数}}``（近 12 个月有效单，``""`` = 没填；`cc_desktop.wire.report_rules.
sanitize_department_usage` 净化过的）。张数太少定不了；填部门的不到一成 = 基本不填；填了的里同一个至少 95% = 固定用它；其余在变。
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, Iterable, Mapping, Optional

USAGE_MIN = 20                 # 少于这么多张不据此定（统计口径同 12-15 的 143 本账）
UNUSED_SHARE = Decimal("0.1")  # 填了部门的不到 1 成 = 基本不填
FIXED_SHARE = Decimal("0.95")  # 填了的里同一个部门至少 95% = 固定用一个
UNKNOWN, UNUSED, FIXED, MIXED = "unknown", "unused", "fixed", "mixed"


def counts(usage: Any, kinds: Iterable[str]) -> Optional[Dict[str, int]]:
    """这几种单合起来各部门几张；一种都没报回 None。"""
    if not isinstance(usage, Mapping):
        return None
    total: Dict[str, int] = {}
    seen = False
    for kind in kinds:
        found = usage.get(kind)
        if not isinstance(found, Mapping):
            continue
        seen = True
        for code, number in found.items():
            try:
                total[str(code or "").strip()] = total.get(str(code or "").strip(), 0) + max(0, int(number))
            except (TypeError, ValueError):
                continue
    return total if seen else None


def usual(found: Optional[Mapping[str, int]], codes: Iterable[str]) -> tuple:
    """``(状态, 部门码)``：:data:`FIXED` 才带码；固定用的那个已不在部门主档（``codes``）里算 :data:`MIXED`（要人定）。"""
    total = sum(found.values()) if found else 0
    if not found or total < USAGE_MIN:
        return UNKNOWN, ""
    filled = {code: number for code, number in found.items() if code}
    used = sum(filled.values())
    if Decimal(used) < UNUSED_SHARE * total:
        return UNUSED, ""
    top, number = max(filled.items(), key=lambda item: (item[1], item[0]))
    return (FIXED, top) if top in set(codes) and Decimal(number) >= FIXED_SHARE * used else (MIXED, "")


__all__ = ["FIXED", "FIXED_SHARE", "MIXED", "UNKNOWN", "UNUSED", "UNUSED_SHARE", "USAGE_MIN", "counts", "usual"]
