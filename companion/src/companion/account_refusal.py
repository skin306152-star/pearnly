# -*- coding: utf-8 -*-
"""「科目不能记账」（``ACCOUNT_NOT_POSTABLE``）在活动日志里说清是哪个科目，与网页、LINE、CC 对话同一句（用户 12-22 定，12-24）。

认法与词照服务端 ``pearnly_core.express_rules.push.account_refusal``（`tests/test_companion_contract.py` 逐条比对）：人自己选的
（收款、现金、库存单科目）说「所选科目 {代码}…请另选科目」；账套设置里的说「{用途}科目 {代码}…请在 Express 中改为可记账的科目」。
只管日志怎么显示，回报给服务端的原文一个字不改。认不出的回空串，由 ``worker._note_failed`` 写不带代码的那句。
"""

from __future__ import annotations

import re

from .i18n import t

CODE = "ACCOUNT_NOT_POSTABLE"
# 用途 → 原文的写法（第一组是科目代码；没填的是空）
SETTINGS = (
    ("deferred_input_vat", re.compile(r"deferred input VAT account '(.*?)'")),
    ("deferred_output_vat", re.compile(r"deferred output VAT account '(.*?)'")),
    ("receivable", re.compile(r"has no receivable account()")),
    ("cash", re.compile(r"the cash account of this account set '(.*?)' is not postable")),
    ("pay_method", re.compile(r"payment method '.*?': account '(.*?)' is not postable")),
)
# 付款 / 收款方式的科目在 Express 里改过、或这种方式没有科目：不是「不能记账」
CHANGED = re.compile(r"payment method '(.*?)': (?!account '.*?' is not postable)")
CHOSEN = re.compile(r"\baccount '(.+?)' is not a postable account")


def sentence(error: object, lang: str) -> str:
    text = str(error or "")
    for use, pattern in SETTINGS:
        found = pattern.search(text)
        if found:
            return " ".join(t("account_setting_refused", lang, use=t(f"account_use_{use}", lang), code=found.group(1)).split())
    found = CHANGED.search(text)
    if found:
        return t("pay_method_changed", lang, prefix=found.group(1))
    found = CHOSEN.search(text)
    return t("account_chosen_refused", lang, code=found.group(1)) if found else ""
