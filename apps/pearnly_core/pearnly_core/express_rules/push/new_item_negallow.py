# -*- coding: utf-8 -*-
"""新建库存物料的「允许负库存」（Express 物料主档「ส/คติดลบได้?」= ``STMAS.NEGALLOW``；评估 docs/work/2026-12-17-allow-negative-stock.md）。

纯函数，不依赖框架、不做 IO。只管**随单新建**的库存物料：选已有物料、记费用、服务 / 非库存行不涉及（CC 桌面版复用既有物料时一个字节不改）。

- 取值：``Y`` 允许 / ``N`` 不允许 / 空 = 跟账套设置（``ISINFO.NEGALLOW``）。``A`` 原生 174 万件里没出现过，不出也不写。
- 用户 12-17 定（「涉及到新建的是否允许负库存由用户自由决定，我们系统不决定」，并确认「没勾就留空跟账套」）：
  **勾了写 ``Y``；没勾、没答、无人在场的入口都不写**（留空 = 跟账套，同今天）。系统不预勾、不按账套推、不主动写 ``N``。
  答案记 ``Y`` / ``N``（``N`` = 人看过、没勾，用来判「问过了」），只有 ``Y`` 进载荷。
- 凡人在场、触发新建的入口都让人定：网页 / CC 引导卡 / 代录是「新建」下面的勾选框，LINE 选了「新建」后追加一题（同一批同名只问一次）。
- 写后读回（:func:`readback` / :func:`mark_verify`）：CC 桌面版写成回执 ``meta.new_masters`` 的物料行带建出的 ``negallow``（1.12.28 起），
  拿载荷里新建行要的值比；不符进推后核对的不符项 :data:`READBACK_FIELD`（只记不拦，同 `written_check`）。回执行没带这一键（旧版、
  或建出来是空）不判：我们只写 Y / N，写对了一定带着。
"""

from __future__ import annotations

from typing import Any, Mapping

KIND = "negallow"  # 答案的类（``remembered[KIND][存货对照归类键]``，同存货题的 ``item_subject``）
YES, NO = "Y", "N"
ANSWERS = (YES, NO)
READBACK_FIELD = "negallow"  # 推后核对的不符项（`written_check.READBACK_FIELDS`）
# 存货题上的标记：这一题答「新建」建出来的不是库存品（销售服务行那一题建非库存服务品，`choices._sales_service_lines`），或新建写不进
# Express（MR.ERP、没接账本）——各入口「新建」下面都不出「允许负库存」，答了也不收（12-19 真机 B6：卡上勾了、建出 STKTYP 3、NEGALLOW 空）。
# 与写入同一个判据：载荷只给定成库存行的新建行带 ``negallow``（`choices._new_item_negallow`）
QUESTION_FLAG = "no_negallow"


def answered(value: Any) -> str:
    """人给的答案：``Y`` / ``N``，别的（空、``A``、乱值）当没答。"""
    text = str(value or "").strip().upper()
    return text if text in ANSWERS else ""


def value_for(answer: Any) -> str:
    """这件新物料写进载荷行 ``negallow`` 的值：勾了（``Y``）写 ``Y``，其余一律不写（空 = 跟账套）。"""
    return YES if answered(answer) == YES else ""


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


class Unpaired(ValueError):
    """「允许负库存」的答案没有配上同一批里答了「新建」的存货题（或值不是 Y / N）。"""


def split_answers(answers: Any) -> tuple:
    """一批答案 ``[{kind, subject, value, ...}]`` → ``(其余答案, [(归类键, Y / N, label)])``。

    「允许负库存」不是单独出的题，是存货题选了「新建」时紧跟的勾选框：只认同一批里同一归类键的存货题（``kind = item``）答了
    ``__new__`` 的；值只收 Y / N。配不上或值不对抛 :class:`Unpaired`（调用方当请求不对拒掉，同别的题答了不能选的值）。"""
    from pearnly_core.express_rules.push.choices import NEW  # choices 导入本模块：这里晚导入

    rows = [row for row in answers or () if isinstance(row, Mapping)]
    new_items = {str(row.get("subject") or "") for row in rows
                 if row.get("kind") == "item" and str(row.get("value") or "").strip() == NEW}
    rest, ticks = [], []
    for row in rows:
        if row.get("kind") != KIND:
            rest.append(row)
            continue
        subject, value = str(row.get("subject") or ""), answered(row.get("value"))
        if not subject or subject not in new_items or not value:
            raise Unpaired(subject)
        ticks.append((subject, value, str(row.get("label") or "")))
    return rest, ticks
