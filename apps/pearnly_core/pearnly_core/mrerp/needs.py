"""MR.ERP 推之前每份账套要选一次的（导入菜单、主档默认值）：按票面方向看哪几项会用到、此刻还要不要人选。纯函数，不碰框架与 IO。

同网页推送前那一步（`public/desk/targets.js::mrerp_menu_ready`）：菜单与默认值的规则在 `mrerp.menus` /
`mrerp.masters`，视图由 `connections.service.mrerp_menu` 给；这里只按方向挑出会用到的、要人选的，给 CC 工具
（`assistant.tools`：推之前先问、`pearnly_precheck`、`cowork_mrerp_setup`、定时任务保存前）用。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from pearnly_core.mrerp import masters as master_rules, menus as menu_rules


RETRY_SECONDS = 600  # 读失败以后这么久（秒）不再为出题去读：照没读到过处理，推送那一步现读再核


def unread(view: Any, now: datetime, direction: Optional[str] = None) -> bool:
    """推这个方向的票要用的导入菜单页、或主档，还没从 MR.ERP 读到过，也不是刚读失败：出题之前先读一次，读完再问（D-301：原来当「没有要选的」，
    出卡前一题不问，保存以后才一项一项停）。按页看，不看「读过没有」：收过款、整读过主档的账套只有收款那一页和几项设置，单据的菜单照样没读过
    （01-02 真租户）。整读一次三页都记下（读不出的记空），不会反复读。``now``：与存回时（``error_at``）同一个钟、不带时区。"""
    view = view if isinstance(view, dict) else {}
    defaults = view.get("defaults") if isinstance(view.get("defaults"), dict) else {}
    kinds = view.get("kinds") if isinstance(view.get("kinds"), dict) else {}
    menus = view.get("known") and all((kinds.get(kind) or {}).get("read", True) for kind in used(direction)[0])
    if menus and defaults.get("read", defaults.get("known")):
        return False
    return not any(_failed_lately(part, now) for part in (view, defaults))


def _failed_lately(part: Dict[str, Any], now: datetime) -> bool:
    if not part.get("error"):
        return False
    try:
        at = datetime.fromisoformat(str(part.get("error_at") or "")).replace(tzinfo=None)
    except ValueError:
        return False
    return (now - at).total_seconds() < RETRY_SECONDS


def used(direction: Optional[str] = None, kinds: Optional[Tuple[str, ...]] = None
         ) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """推这个方向的票会用到的（单据类型, 主档字段）；方向没定两边都算。``kinds``：调用方已知这张单用哪几类菜单（库存单：
    入库 / 按用途的出库，`menus.stock_out_kind`）。"""
    kinds = kinds or menu_rules.KINDS_FOR_DIRECTION.get(direction) or menu_rules.KINDS
    fields = master_rules.FIELDS_FOR_DIRECTION.get(direction) or tuple(dict.fromkeys(
        field for name in master_rules.DOCUMENT_DIRECTIONS for field in master_rules.FIELDS_FOR_DIRECTION[name]))
    return tuple(kinds), tuple(fields)


def needed(view: Any, direction: Optional[str] = None, kinds: Optional[Tuple[str, ...]] = None) -> Dict[str, Any]:
    """菜单视图（`connections.service.mrerp_menu`）里这张票推之前还要人选的：``{"known", "menus": [单据类型],
    "defaults": [主档字段]}``，只看这个方向会用到的。``known`` 为假：菜单或主档还没从 MR.ERP 读到过，这时说不出要不要选
    （推送时 MR.ERP 那边按读到的再核对）。"""
    kinds, fields = used(direction, kinds)
    view = view if isinstance(view, dict) else {}
    defaults = view.get("defaults") if isinstance(view.get("defaults"), dict) else {}
    return {"known": bool(view.get("known") and defaults.get("known")),
            "menus": [kind for kind in kinds if ((view.get("kinds") or {}).get(kind) or {}).get("needed")],
            "defaults": [field for field in fields if ((defaults.get("fields") or {}).get(field) or {}).get("needed")]}


__all__ = ["RETRY_SECONDS", "needed", "unread", "used"]
