"""识别重读后仍定不下来的栏：各入口取「拿不准」标记的同一个函数（多产品共用；12-14 识别第三车）。

识别（`claude_ocr.segments.unsettle`）把定向重读后仍不过的栏记在票上：``unsettled = {识别栏: 读出的值}``。各入口
（Cowork 复核页与复核原因、ERP 采购 / 销售网页与复核码、两产品 CC 复核卡、两产品 LINE 卡）都经 :func:`still` 取要标的栏：
人改过、识别后补上了的栏不再算；入口自己的栏名按 ``names`` 对。只标不拦，不加文案。

纯函数：只依赖标准库。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Mapping, Optional

KEY = "unsettled"  # 票上的键（= `claude_ocr.segments.UNSETTLED`）
CODE = "uncertain"  # 复核原因 / 复核码（Cowork 复核原因与 ERP 识别复核码同一个码）


def text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def own_tax(party: str) -> str:
    """本方税号的识别栏：对方是 ``seller``（进项）时本方是买方，反之是卖方。"""
    return "buyer_tax" if party == "seller" else "seller_tax"


def still(unsettled: Any, now: Optional[Mapping[str, Any]] = None, names: Optional[Mapping[str, str]] = None,
          skip: Iterable[str] = ()) -> Dict[str, str]:
    """``{识别栏: 读出的值}`` → ``{入口的栏: 读出的值}``，只留还要标的栏。

    - ``now``：这张票现在的值（按识别栏名）；给了、有这一栏、且已不是读出的值（人改过、识别后补上），这一栏就不算。
    - ``names``：识别栏 → 入口的栏；不在表里的栏这个入口没有对应的格，不要。不给就用识别栏名。
    - ``skip``：这个入口不算的识别栏（例如本方税号不算复核原因）。
    """
    out: Dict[str, str] = {}
    if not isinstance(unsettled, Mapping):
        return out
    skipped = set(skip)
    for field, value in unsettled.items():
        if field in skipped:
            continue
        if isinstance(now, Mapping) and field in now and text(now.get(field)) != text(value):
            continue
        target = names.get(field) if names is not None else field
        if target:
            out[target] = text(value)
    return out


# LINE 卡片（Cowork、ERP 两张「核对单据」卡）：拿不准的那一行，值用这个颜色（只换颜色，不加字）。
LINE_COLOR = "#DC2626"
_CARD_ROWS = {"invoice_number": "doc_no", "date": "date", "subtotal": "subtotal", "vat": "vat", "total": "total"}


def card_rows(unsettled: Any, party: str, now: Optional[Mapping[str, Any]] = None) -> frozenset:
    """LINE 卡片上要换颜色的行：``doc_no`` / ``date`` / ``party_tax`` / ``party_branch`` / ``subtotal`` / ``vat`` / ``total``。
    ``party`` 是对方（卡片只列对方，本方税号不在卡上）；``now`` 同 :func:`still`。"""
    names = dict(_CARD_ROWS, **{f"{party}_tax": "party_tax", f"{party}_branch": "party_branch"})
    return frozenset(still(unsettled, now, names))
