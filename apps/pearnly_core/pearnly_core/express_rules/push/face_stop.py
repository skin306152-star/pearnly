"""这张票的票面在推送前一定会停在哪（12-22）：把推送前现有的两条票面判据合成一处——单据防呆（``doc_sanity``：外币、贷项 / 借项、
日期不合理）与写账前的通用护栏（``ledger``：缺总额、金额不闭合、缺单号 / 日期）。只把现有判据提前给出卡 / 出题用，不新增拦截条件。

- Express：推送准备（``preflight``）与 LINE 出卡、CC 出题前同调 :func:`express`。
- MR.ERP：分流（``mrerp.push.routing``）调 :func:`mrerp_kind`，各模块预检（``mrerp.push.transport``）调 ``ledger.mrerp_reason``——
  分流也给代录备稿用，那里没有第二条，所以不在分流里合并；LINE 出卡调 :func:`mrerp`（两条都算，先后同直写）。

都是纯函数：入参是推送用的展平 history（``history.flatten_history_for_mrerp``），回现有原因码，没有回 None。
"""
from __future__ import annotations

from datetime import date
from typing import Any, Mapping, Optional

from pearnly_core.express_rules.push import ledger
from pearnly_core.express_rules.push.doc_sanity import check_document

# 防呆的原因里写到账本名字的几种（词条「需在 Express 中处理」「仅…推送至 Express」）：MR.ERP 这边换成自己的码，词条说 MR.ERP；其余照原码
MRERP_CODES = {"credit_note": "mrerp_credit_note", "debit_note": "mrerp_debit_note", "currency_not_thb": "mrerp_currency_not_thb"}
# 单据本身就不能当普通采购 / 销售写的几种：改票面数字没用，CC 出题前就说；其余（金额、单号、日期）在复核卡上能当场补
KIND_CODES = frozenset({*MRERP_CODES, *MRERP_CODES.values()})


def _kind(flat: Mapping[str, Any], today: date) -> Optional[str]:
    fields = flat.get("fields")
    return check_document(fields if isinstance(fields, dict) else {}, flat, today=today)


def express(flat: Mapping[str, Any], *, today: date) -> Optional[str]:
    return _kind(flat, today) or ledger.express_reason(flat)


def mrerp_kind(flat: Mapping[str, Any], *, today: date) -> Optional[str]:
    reason = _kind(flat, today)
    if not reason:
        return None
    code, sep, rest = reason.partition(":")
    return MRERP_CODES.get(code, code) + sep + rest


def mrerp(flat: Mapping[str, Any], *, today: date) -> Optional[str]:
    return mrerp_kind(flat, today=today) or ledger.mrerp_reason(flat)


def of(adapter: str, flat: Mapping[str, Any], *, today: date) -> Optional[str]:
    """推往这种账本（``express`` / ``mrerp``）的票面停在哪；别的账本不判。"""
    judge = {"express": express, "mrerp": mrerp}.get(str(adapter or ""))
    return judge(flat, today=today) if judge else None


def by_kind(reason: Any) -> bool:
    """是不是单据本身的种类（借项 / 贷项 / 外币），不是票面缺了、错了什么。"""
    return str(reason or "").partition(":")[0] in KIND_CODES


__all__ = ["KIND_CODES", "MRERP_CODES", "by_kind", "express", "mrerp", "mrerp_kind", "of"]
