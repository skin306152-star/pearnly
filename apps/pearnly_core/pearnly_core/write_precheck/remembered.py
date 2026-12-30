"""「记住的选择」每一条怎么写给人看（ERP、Cowork 的 CC 公司栏共用；纯函数，不依赖 Frappe、不读库）。

记忆的归类键与值是给写账规则比对用的内部写法（``purchase|0105…|品名``、``company``、``__new__``），清单上不出它们（D-76，12-24）：

- 对象（:func:`subject_of`）：拆成对方 / 品名 / 账套 / 词条几段，产品补上名称后由 :func:`subject_text` 拼成一句。整家公司一个答案的
  （免税商品写法、退货科目……）没有对象，回空串，页面只写标题与值。
- 固定选项的值（:func:`value_term`）：沿用出题时那道题的选项词条 ``guide.option.*``，不另起说法；主档编码不归这里管。
- 标题在页面（``kindName`` 与 ``co.kind``，``frontend/assistant/src/components/company-cards.tsx``），同样沿用出题的标题。

``KINDS`` 是清单上可能出现的全部类。新加一类要人答的题（``contracts.KIND_GROUPS``、写账规则 ``choices.KINDS``……）而这里没登记写法、
或页面没有标题，``tests/test_remembered_names.py`` 就不过。认不出的写法回空串，不回内部键。
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, Iterable, Mapping, Optional

from pearnly_core.write_precheck import contracts

# 整家公司（或整份账套）一个答案：没有对象可写
_WHOLE = frozenset({"exempt_mode", "vat_registered", "refund", "cash_account", "department", "operator_dialog"})
# 按对方记：``方向|税号或 name:名称``
_PARTY = frozenset({"payment", "vat", "intake_payment", "group"})
# 按「方向 × 对方 × 品名」记
_ITEM = frozenset({"item", "negallow", "location"})
# 其余各有各的写法，见 :func:`subject_of`
_OWN = frozenset({"party", "account", "unit", "service_vat", "account_set", "stock_group", "operator_form", "receipt", "stock_book",
                  "mrerp_menu", "mrerp_default", "pay_method"})
KINDS = _WHOLE | _PARTY | _ITEM | _OWN
# 出过题、但答案不记进清单的类：只管一张单的、记在公司资料或工作空间口径里的、建档即定的
UNLISTED = contracts.PER_DOCUMENT_KINDS | {"current_book", "direction", "document_policy", "goods_posting"}

DIRECTIONS = ("purchase", "sales")
_DIRECTION_TERM = {"purchase": "guide.option.direction.purchase", "sales": "guide.option.direction.sales"}
_MARKERS = {contracts.NEW_ITEM: "guide.option.new", "__expense__": "guide.option.item.__expense__",
            "__none__": "guide.option.department.__none__"}
_OPTIONS = {
    "payment": ("cash", "credit"), "intake_payment": ("cash", "credit"), "vat": ("claim", "expense"),
    "service_vat": ("accrual", "cash_basis"), "exempt_mode": ("split", "whole"), "vat_registered": ("yes", "no"),
}
_NEGALLOW = {"Y": "express.item.negallow.yes", "N": "express.item.negallow.no"}
_MENU = {"purchase": ("mrerp.menu.purchase",), "purchase_expense": ("mrerp.menu.purchase_expense",),
         "sales_credit": ("mrerp.menu.sales_credit",), "sales_cash": ("mrerp.menu.sales_cash",),
         "receipt": ("guide.business.collection",), "stock_in": ("nav.stockIn",),
         "stock_transfer": ("guide.business.stock_transfer",), "stock_adjust": ("guide.business.stock_adjust",)}
# 会出题的 MR.ERP 主档字段（`mrerp.masters.FIELDS_FOR_DIRECTION`，本包不导入产品规则，两边相等由 tests/test_remembered_names.py 守住）
_MRERP_FIELDS = frozenset({"branch", "dept", "job", "store", "employee", "area", "delivery", "customer_type", "supplier_type", "ar_account",
                           "ap_account", "bank_account", "product_group", "unit", "expense_account"})
_PAID_BY = {"transfer": "Transfer", "promptpay": "PromptPay", "cheque": "Cheque", "card": "Card"}
WALK_IN, WALK_IN_NAME = "walkin", "เงินสด"  # 散客记到哪个客户档：``sales|walkin|账套``（`choices.WALK_IN` / ``WALK_IN_CODE``，两边相等由测试守住）
_PURPOSES = ("return", "internal_use", "damage", "sample", "production", "other")


def mrerp_terms(kind: str, subject: str) -> tuple:
    """MR.ERP 导入菜单 / 主档默认值那一项的名字（ERP 术语表的词条，几段用「 · 」连）；认不出回空。单据弹窗、题目、清单同一份。"""
    subject = str(subject or "")
    if kind == "mrerp_default":
        return (f"mrerp.default.{subject}",) if subject in _MRERP_FIELDS else ()
    if subject.startswith("stock_out."):
        purpose = subject.partition(".")[2]
        return ("nav.stockOut", f"stock.purpose.{purpose}") if purpose in _PURPOSES else ("nav.stockOut",)
    return _MENU.get(subject, ())


def _party(text: str) -> Dict[str, str]:
    if text.startswith("name:"):
        return {"party": text[5:]}
    return {"tax": text} if text and text not in ("*", "@service") else {}


def subject_of(kind: str, subject: Any) -> Dict[str, Any]:
    """归类键 → ``{direction, tax, party, branch, item, product, book, terms, text}`` 里有的几段（都没有 = 没有对象）。"""
    subject = str(subject or "").strip()
    if kind == "intake_payment":
        subject = subject.partition(":")[2] if not subject.startswith(DIRECTIONS) else subject
    parts = subject.split("|")
    if kind in _WHOLE or not subject or subject == "*":
        return {}
    if kind == "account_set":
        return {"text": subject[5:9]} if subject.startswith("year:") else {}
    if kind == "stock_group":
        return {"book": subject}
    if kind == "operator_form":
        return {**({"book": "|".join(parts[:-1])} if len(parts) > 1 else {}),
                **({"text": parts[-1]} if re.fullmatch(r"\w{1,20}", parts[-1]) else {})}
    if kind == "receipt":
        return {"text": "|".join(parts[1:])} if parts[0] == "pos" else {}
    if kind == "stock_book":
        purpose = subject.partition(":")[2]
        return {"terms": ("nav.stockIn",) if purpose == "receipt" else (f"stock.purpose.{purpose}",) if purpose in _PURPOSES else ()}
    if kind in ("mrerp_menu", "mrerp_default"):
        return {"terms": mrerp_terms(kind, subject)}
    if kind == "account" and subject.startswith(contracts.STOCK_ACCOUNT_PREFIX):
        return {"text": subject[len(contracts.STOCK_ACCOUNT_PREFIX):]}
    if kind == "service_vat":
        at = next((index for index, part in enumerate(parts) if part in DIRECTIONS), None)
        if at is None:
            return {}
        if parts[at] == "sales":   # 销项按账套记一个：``sales|*|账套``
            return {"terms": (_DIRECTION_TERM["sales"],), "book": "|".join(parts[at + 2:])}
        return {"direction": parts[at], "book": "|".join(parts[:at]), **_party("|".join(parts[at + 1:at + 2]))}
    if kind == "pay_method":                        # 用账套里的哪种付款方式：``[账套|]方向|paid|怎么付的``（12-24 D-56）
        if len(parts) < 3 or parts[-2] != "paid":
            return {}
        return {"terms": tuple(term for term in (_DIRECTION_TERM.get(parts[-3]), _PAID_BY.get(parts[-1])) if term), "book": "|".join(parts[:-3])}
    if kind == "party" and parts[1:2] == [WALK_IN]:
        return {"party": WALK_IN_NAME, "book": "|".join(parts[2:])}
    if kind == "unit":
        if subject.startswith("own|unit|"):        # 收单里已有物料：``own|unit|物料|票面单位``
            if parts[2].startswith("new:"):        # 同一张票上同名两行、第二行的单位（12-30）：物料建出来以前按品名记
                return {"text": " · ".join((parts[2][4:], *parts[3:]))}
            return {"product": parts[2], "item": "|".join(parts[3:])}
        if "unit" in parts[:-3]:                    # 账套里已有物料：``[账套|]unit|方向|物料码|票面单位``
            return {"text": " · ".join(part.removeprefix("new:") for part in parts[-2:] if part)}
    if parts[0] == "stock" and len(parts) == 2:     # 库存单按 ERP 物料记
        return {"product": parts[1]}
    if parts[0] not in DIRECTIONS:
        return {}
    found = {"direction": parts[0], **_party(parts[1] if len(parts) > 1 else "")}
    if kind == "party":
        name = "|".join(parts[3:])
        return {**found, "branch": parts[2] if len(parts) > 2 else "", **({"party": name[5:] if name.startswith("name:") else name} if name else {})}
    if kind in _ITEM | {"unit"}:
        return {"direction": parts[0], "item": parts[-1]} if len(parts) > 2 else found
    if kind == "account" and len(parts) > 2:
        return {**found, "item": "|".join(parts[2:])}
    return found if kind in _PARTY | {"account"} else {}


def subject_text(found: Mapping[str, Any], translate: Callable[[str], str], *, parties: Optional[Mapping[str, str]] = None,
                 products: Optional[Mapping[str, str]] = None, books: Optional[Mapping[str, str]] = None) -> str:
    """:func:`subject_of` 的几段 → 清单上那一句。``parties`` 税号 → 名称、``products`` 物料 → 名称、``books`` 账套键 → 账套名；
    查不到名称的对方写税号，查不到的物料、账套不写（内部编号没人认得）。"""
    tax, branch = str(found.get("tax") or ""), str(found.get("branch") or "")
    product, book = found.get("product"), found.get("book")
    # 对方档票面上的名称最准，其次按税号查到的名称
    party = str(found.get("party") or "") or str((parties or {}).get(tax) or "") or tax
    words = [party, branch if branch.isdigit() and branch.strip("0") else "",
             str((products or {}).get(product) or "") if product else "", str(found.get("item") or ""),
             *(translate(term) for term in found.get("terms") or ()),
             str((books or {}).get(book) or "") if book else "", str(found.get("text") or "")]
    return " · ".join(dict.fromkeys(word.strip() for word in words if word and word.strip()))


def account_group(kind: str, subject: Any) -> str:
    """科目那一类按归类键再分：收入科目 ``sales``、出入库单科目 ``stock``（同开始前卡片的分组，标题各叫各的），其余是费用科目回空。"""
    subject = str(subject or "")
    if kind != "account":
        return ""
    return contracts.STOCK if subject.startswith(contracts.STOCK_ACCOUNT_PREFIX) else contracts.SALES if subject == "revenue" else ""


def value_term(kind: str, value: Any) -> str:
    """固定选项的值 → 出题时那个选项的词条；主档编码、账套自己的文字回空（照原样显示）。"""
    value = str(value or "")
    if value in _MARKERS:
        return _MARKERS[value]
    if kind == "negallow":
        return _NEGALLOW["Y" if value == "Y" else "N"]
    if value in _OPTIONS.get(kind, ()):
        return f"guide.option.{'payment' if kind == 'intake_payment' else kind}.{value}"
    return ""


def terms() -> Iterable[str]:
    """这里会用到的全部词条（检查四语齐全用；``mrerp.default.*`` 按主档字段另核）。"""
    found = {*_DIRECTION_TERM.values(), *_PAID_BY.values(), *_MARKERS.values(), *_NEGALLOW.values(), "nav.stockIn", "nav.stockOut",
             *(term for row in _MENU.values() for term in row), *(f"stock.purpose.{purpose}" for purpose in _PURPOSES)}
    found |= {value_term(kind, value) for kind, values in _OPTIONS.items() for value in values}
    return sorted(found)


__all__ = ["KINDS", "UNLISTED", "account_group", "mrerp_terms", "subject_of", "subject_text", "terms", "value_term"]
