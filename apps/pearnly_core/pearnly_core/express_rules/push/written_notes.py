# -*- coding: utf-8 -*-
"""写成了、但有内容没能原样写进 Express 的说明：缩过的票号（`ref_numbers`）、没写全的地址（`address_cut`）。单照样算写成。

显示在写成结果处：ERP 单据的 Express 弹窗、LINE 结果；Cowork 录入详情与列表、LINE 结果。各处都从这里取整句，加一种说明只改这里。
纯函数，不依赖框架。
"""
from __future__ import annotations

from typing import Any, Callable

from pearnly_core.express_rules.push import address_cut, ref_numbers

METAS = (ref_numbers.META, address_cut.META)


def text(source: Any, translate: Callable[[str], str]) -> str:
    """``source``：一份回执 meta（原样存的或净化过的），或带同名两栏的任务行（`cc_desktop.jobs` 的 ``view``）。没有回空串。"""
    return "\n".join(part for part in (rule.text(rule.of(source), translate) for rule in (ref_numbers, address_cut)) if part)


__all__ = ["METAS", "text"]
