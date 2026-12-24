"""「科目不能记账」（``[ACCOUNT_NOT_POSTABLE] 原文``）说清是哪个科目、怎么办（用户 12-11 / 12-14 定的两句，多产品共用一份）。

CC 桌面版的原文里已经写着科目与用途（`companion`：dbf_writer / dbf_sales 的未到期进项、销项税科目，dbf_receipt 的应收科目，
pos_journal 的收款科目，guided 的现金科目，dbf_stock 的库存单科目），这里认出来分两种：

- 用户自己选的科目（收款、现金、库存单）：所选科目 {代码}…请另选科目；
- 来自账套设置的（:data:`SETTINGS`）：{用途}科目 {代码}…请在 Express 中改为可记账的科目。账套里没填这个科目时没有代码，不写；
- 付款 / 收款方式的科目在 Express 里改过的（:data:`CHANGED`）：付款方式 {代码} 在 Express 中的科目已变更，请重新提交。

两个未到期科目的泰文名照 Express 账套科目表里的叫法（12-22 读 107 份账套：ACCNUM28 91 份「ภาษีซื้อ-ยังไม่ถึงกำหนด」、
ACCNUM27 84 份「ภาษีขาย-รอเรียกเก็บ」）。认不出的回空串，由产品写自己那条不带代码的说法。改了 CC 桌面版的原文要同步这里（`tests/test_account_refusal.py` 对着源码核）。
纯函数：``say`` 是按本轮语言翻词条的函数（`frappe._`）。网页列表的同一套在 Cowork `public/desk/intake-upload.js`。
"""
from __future__ import annotations

import re
from typing import Any, Callable

CODE = "ACCOUNT_NOT_POSTABLE"
CHOSEN_KEY, SETTING_KEY, USE_KEY = "express.account.chosen", "express.account.setting", "express.account.use."
CHANGED_KEY = "express.account.pay_method_changed"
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


def account_refusal(reason: Any, say: Callable[[str], str]) -> str:
    text = str(reason or "").strip()
    if not text.startswith(f"[{CODE}]"):
        return ""
    for use, pattern in SETTINGS:
        found = pattern.search(text)
        if found:
            return " ".join(say(SETTING_KEY).format(say(USE_KEY + use), found.group(1)).split())
    found = CHANGED.search(text)
    if found:
        return say(CHANGED_KEY).format(found.group(1))
    found = CHOSEN.search(text)
    return say(CHOSEN_KEY).format(found.group(1)) if found else ""


__all__ = ["CHANGED_KEY", "CHOSEN_KEY", "CODE", "SETTING_KEY", "USE_KEY", "account_refusal"]
