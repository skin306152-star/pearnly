# -*- coding: utf-8 -*-
"""新建库存物料的「允许负库存」（Express 物料主档「ส/คติดลบได้?」= ``STMAS.NEGALLOW``；评估 docs/work/2026-12-17-allow-negative-stock.md）。

纯函数，不依赖框架、不做 IO。只管**随单新建**的库存物料：选已有物料、记费用、服务 / 非库存行不涉及（CC 桌面版复用既有物料时一个字节不改）。

- 取值：``Y`` 允许 / ``N`` 不允许 / 空 = 跟账套设置（``ISINFO.NEGALLOW``）。``A`` 原生 174 万件里没出现过，不出也不写。
- 人动过（答案是 ``Y`` / ``N``）照写；没动按 :data:`DEFAULT_POLICY` 定默认值（主会话 12-17：第 3 条按评估建议）。
- 默认值两种口径待用户定（评估第 12 节问题 1），**只在这里切换**：

  - :data:`FOLLOW_BOOK`（甲，今天的行为）：留空，跟账套；
  - :data:`BOOK_MAJORITY`（乙）：照这本账套库存品的多数值（Express 原生新建是把当前那条物料的值带出来，结果就是账套多数）。
    多数值要主档目录带每件物料的 ``negallow``（ERP 整套主档读回带；Cowork 心跳目录要 CC 桌面版另报），没带就退回空。

- LINE 选「新建」后加不加一题（评估问题 2）同样只在这里切换：:data:`LINE_ASKS`。
- 写后读回（:func:`readback` / :func:`mark_verify`）：CC 桌面版写成回执 ``meta.new_masters`` 的物料行带建出的 ``negallow``（1.12.28 起），
  拿载荷里新建行要的值比；不符进推后核对的不符项 :data:`READBACK_FIELD`（只记不拦，同 `written_check`）。回执行没带这一键（旧版、
  或建出来是空）不判：我们只写 Y / N，写对了一定带着。
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Iterable, Mapping, Optional

KIND = "negallow"  # 答案的类（``remembered[KIND][存货对照归类键]``，同存货题的 ``item_subject``）
YES, NO = "Y", "N"
ANSWERS = (YES, NO)
FOLLOW_BOOK, BOOK_MAJORITY = "follow_book", "book_majority"
POLICIES = (FOLLOW_BOOK, BOOK_MAJORITY)
DEFAULT_POLICY = FOLLOW_BOOK  # 用户定之前维持今天的行为
LINE_ASKS = False  # LINE 选「新建」后不另问，用默认值
READBACK_FIELD = "negallow"  # 推后核对的不符项（`written_check.READBACK_FIELDS`）


def answered(value: Any) -> str:
    """人给的答案：``Y`` / ``N``，别的（空、``A``、乱值）当没答。"""
    text = str(value or "").strip().upper()
    return text if text in ANSWERS else ""


def book_default(products: Optional[Iterable[Mapping[str, Any]]], policy: Optional[str] = None) -> str:
    """没答时写什么。``products`` 是主档目录的行（只看库存品，``kind`` 缺省算库存品）。"""
    policy = policy or DEFAULT_POLICY
    if policy != BOOK_MAJORITY:
        return ""
    counts: Counter = Counter()
    for row in products or ():
        if not isinstance(row, Mapping) or str(row.get("kind") or "stock") != "stock" or "negallow" not in row:
            continue
        value = str(row.get("negallow") or "").strip().upper()
        counts[value if value in ANSWERS else ""] += 1
    if not counts:
        return ""  # 目录没带物料的 negallow（旧版 CC 桌面版）：不猜，跟账套
    ranked = counts.most_common(2)
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return ""  # 并列：跟账套
    return ranked[0][0]


def value_for(answer: Any, products: Optional[Iterable[Mapping[str, Any]]], policy: Optional[str] = None) -> str:
    """这件新物料写进载荷行 ``negallow`` 的值：人答了照答案，没答按默认口径。"""
    return answered(answer) or book_default(products, policy)


def line_asks() -> bool:
    """LINE 里选了「新建」后要不要另问一题。"""
    return LINE_ASKS


def readback(payload: Any, new_masters: Any) -> list:
    """载荷里带了 ``negallow`` 的新建行（没有存货码），回执新建物料里同名那一件的值对不上的品名（按载荷顺序、去重）。"""
    from pearnly_core.express_rules.push.choices import norm_name  # choices 导入本模块：这里晚导入

    items = (payload or {}).get("items") if isinstance(payload, Mapping) else None
    rows = (new_masters or {}).get("products") if isinstance(new_masters, Mapping) else None
    got = {norm_name(row.get("name")): str(row.get("negallow") or "").strip().upper()
           for row in rows or () if isinstance(row, Mapping) and "negallow" in row and norm_name(row.get("name"))}
    out: list = []
    for item in items or ():
        if not isinstance(item, Mapping) or str(item.get("code") or "").strip():
            continue
        want = answered(item.get("negallow"))
        name = str(item.get("name") or "").strip()
        key = norm_name(name)
        if want and key in got and got[key] != want and name not in out:
            out.append(name)
    return out


def mark_verify(verify: Any, payload: Any, new_masters: Any) -> Any:
    """CC 桌面版回的 ``verify``（``{state, fields, party}``）加上这一项读回：不符就记成 mismatch、不符项加 :data:`READBACK_FIELD`。
    没有 ``verify``（旧版）原样回：照旧当没核过。"""
    if not isinstance(verify, Mapping) or verify.get("state") not in ("ok", "mismatch") or not readback(payload, new_masters):
        return verify
    fields = [str(name) for name in verify.get("fields") or [] if str(name) != READBACK_FIELD]
    return {**verify, "state": "mismatch", "fields": fields + [READBACK_FIELD]}
