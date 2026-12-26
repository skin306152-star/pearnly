# -*- coding: utf-8 -*-
"""写成了、随结果要说一声的：缩过的票号（`ref_numbers`）、没写全的地址（`address_cut`）、跟着重算了成本的旧单与没能重算的存货
（`cost_recalc`，12-26）。单照样算写成。

显示在写成结果处：ERP 单据的 Express 弹窗、LINE 结果；Cowork 录入详情与列表、LINE 结果。各处都从这里取整句，加一种说明只改这里。
纯函数，不依赖框架。
"""
from __future__ import annotations

from typing import Any, Callable

from pearnly_core.express_rules.push import address_cut, cost_recalc, ref_numbers

RULES = (ref_numbers, address_cut, cost_recalc.Left, cost_recalc.Done)
METAS = tuple(rule.META for rule in RULES)


def text(source: Any, translate: Callable[[str], str]) -> str:
    """``source``：一份回执 meta（原样存的或净化过的），或带同名两栏的任务行（`cc_desktop.jobs` 的 ``view``）。没有回空串。"""
    return "\n".join(part for part in (rule.text(rule.of(source), translate) for rule in RULES) if part)


__all__ = ["METAS", "RULES", "text"]
