# -*- coding: utf-8 -*-
"""写一张存货单时，同一件存货后面已有的旧单成本跟着重算（12-26，照 Express 手工存单的做法）：改了哪些旧单、哪件存货没能重算，
随写成结果留下来、说出来（两产品共用）。

CC 桌面版回执（``companion stock_recost``）：
- ``meta.notes.cost_recalculated = {"count": 改了成本的旧单张数, "docs": [[单号, 原成本, 新成本], …]}``（清单最多 50 条，张数照实）；
- ``meta.notes.cost_not_recalculated = [{"code": 存货码, "from": "YYYY-MM-DD", "why": 原因码}, …]``：这件存货从这一天起后面的旧单
  没有重算（账上现有的数走不出来、行太多、行型还没有样本、凭证里找不到该改的行），本单照样写成，要人在 Express 对它跑一次重算结存。
服务端净化后原样留在写账记录的回执里（客户问「旧单成本怎么变了」时查得到），并与缩过的票号、没写全的地址一起显示在写成结果处
（`written_notes`）。旧版桌面版不报，照旧。纯函数，不依赖框架。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Mapping

DONE_META = "cost_recalculated"
LEFT_META = "cost_not_recalculated"
DONE_MESSAGE = "push.cost_recalculated"       # 「已照 Express 重算 {0} 张旧单的成本：{1}」
LEFT_MESSAGE = "push.cost_not_recalculated"   # 「{0} 自 {1} 起的旧单成本未重算。请在 Express 重算该商品结存（4 → 7 → 4）」
DOCS_MAX, SHOWN_MAX, LEFT_MAX = 50, 5, 20
WHYS = ("unexplained", "too_many_rows", "kind_without_sample", "voucher_lines", "own_rows", "period_values")


def _notes(meta: Any, key: str) -> Any:
    if not isinstance(meta, Mapping):
        return None
    notes = meta.get("notes")
    return meta.get(key) or (notes.get(key) if isinstance(notes, Mapping) else None)


def _money(value: Any) -> Any:
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def clean_done(raw: Any) -> Dict[str, Any]:
    """改了成本的旧单 → ``{"count", "docs": [[单号, 原成本, 新成本]]}``；认不出的回空字典。"""
    if not isinstance(raw, Mapping) or not isinstance(raw.get("docs"), list):
        return {}
    docs = []
    for row in raw["docs"][:DOCS_MAX]:
        if not isinstance(row, (list, tuple)) or len(row) != 3:
            continue
        doc, old, new = str(row[0] or "").strip()[:20], _money(row[1]), _money(row[2])
        if doc and old is not None and new is not None:
            docs.append([doc, old, new])
    try:
        count = max(int(raw.get("count") or 0), len(docs))
    except (TypeError, ValueError):
        count = len(docs)
    return {"count": count, "docs": docs} if count else {}


def clean_left(raw: Any) -> List[Dict[str, str]]:
    """没能重算的存货 → ``[{code, from, why}]``；认不出的不留。"""
    out = []
    for row in raw[:LEFT_MAX] if isinstance(raw, list) else ():
        if not isinstance(row, Mapping):
            continue
        code, since, why = str(row.get("code") or "").strip()[:40], str(row.get("from") or "").strip()[:10], str(row.get("why") or "")
        if code and since:
            out.append({"code": code, "from": since, "why": why if why in WHYS else ""})
    return out


class Done:
    META, MESSAGE = DONE_META, DONE_MESSAGE

    @staticmethod
    def of(meta: Any) -> Dict[str, Any]:
        return clean_done(_notes(meta, DONE_META))

    @staticmethod
    def text(found: Any, translate: Callable[[str], str]) -> str:
        """给人看的那句：张数与前几张（单号 原成本 → 新成本）；没有回空串。"""
        found = clean_done(found)
        if not found:
            return ""
        shown = "; ".join(f"{doc} {old:,.2f} → {new:,.2f}" for doc, old, new in found["docs"][:SHOWN_MAX])
        return translate(DONE_MESSAGE).format(found["count"], shown + (" …" if found["count"] > SHOWN_MAX else ""))


class Left:
    META, MESSAGE = LEFT_META, LEFT_MESSAGE

    @staticmethod
    def of(meta: Any) -> List[Dict[str, str]]:
        return clean_left(_notes(meta, LEFT_META))

    @staticmethod
    def text(rows: Any, translate: Callable[[str], str]) -> str:
        """给人看的那句（一件存货一行）；没有回空串。"""
        return "\n".join(translate(LEFT_MESSAGE).format(row["code"], row["from"]) for row in clean_left(rows))


__all__ = ["DONE_MESSAGE", "DONE_META", "Done", "LEFT_MESSAGE", "LEFT_META", "Left", "clean_done", "clean_left"]
