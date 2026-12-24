"""写进 MR.ERP 的数量按哪个单位交（D-80，12-24）。纯函数，不碰框架与 IO；ERP 与 Cowork 出题、以及导入那一步同用。

MR.ERP 单据导入表的明细没有单位栏（源码 `impaptran` / `impartran` / `imparse` 的 ``component/importpc.php``）：采购的数量按物料的
**进货单位** ``idunit_ubuy`` 记、再乘 ``amountubuy`` 进库存，销售与现销按**销售单位** ``idunit_usell`` × ``amountusell``；库存按标准
单位 ``idunit_ustd``。所以交之前要把这一行的数量换成那个单位，行金额照票面不动，单价按行金额反推。能不能换、怎么换，依次看：

1. 票面单位就是那个单位：照票面数量；
2. 票面单位是这件物料在 MR.ERP 里的另一个单位：按 MR.ERP 自己的换算率；
3. 来源（ERP）的单位表里有 MR.ERP 认得的单位：先按来源的换算率换到它，再按 2；
4. 人答过的（下面那道题）；
5. 都没有：停下请人选一次，不猜。票面没写单位的不问（同 Express 那道单位题），照那个单位记。

题就是 Express 的「已有物料、票面单位不是它的单位」那一题（`express_rules.push.book_questions`，类别 ``unit``）：选它的一个单位，或填换算；
归类键的写法同 `book_questions.unit_subject`，不分方向，前面另带标准单位（Express 那里放的是账套）——换算是对它说的，MR.ERP 改了标准单位就重新问。填换算有两个方向（「1 ชิ้น = ? กล่อง」
「1 กล่อง = ? ชิ้น」）：MR.ERP 按箱记、票面按个写时，只能填「1 箱 = 12 个」，反过来写成小数除不尽。

出入库（`impstktranrec` / `impstktraniss` 与网页的调拨、调整）记的就是标准单位（:func:`in_stock_unit`）。随单新建的物料四个单位是同一个（:func:`uniform`）。
采购、销售、现销都走 :func:`fit`；交给 MR.ERP 的数量只在本模块折算。

MR.ERP 的数量只存两位小数：换算后放不下的（1 个 ÷ 12）停下（:data:`QTY_UNFIT`），不写成 0.08。
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from pearnly_core.express_rules.push import book_questions as rules, pack_lines
from pearnly_core.mrerp.masters import ITEM_UNITS  # 主档观测里那一栏：下一张票开始前就能问

ANSWERS = "_mrerp_line_units"  # 冻结进载荷的 ``{归类键: 答案}``
ASK = "ask"
QTY_UNFIT = rules.MRERP_UNFIT  # 数量换成 MR.ERP 的单位后两位小数放不下（`mrerp.error.<码>` 四语）
PER = rules.PER  # 填换算的另一个方向：``per:<1 标准单位 = 几票面单位>``；``factor:`` 是 1 票面单位 = 几标准单位（两个选项同 Express 那道题）
TABLE, PRINTED = pack_lines.TABLE, "printed"  # 来源行上带的：单位表 ``[[单位, 几个基本单位], …]``、票面原样 ``{"qty", "unit"}``
# 物料档完整资料（`stkmas/component/dupdata.php`）各栏位置
_RECORD = {"std": (38, 39), "buy": (41, 44), "sell": (43, 45)}
_CENT, _PRICE = Decimal("0.01"), Decimal("0.0001")


def _fraction(value) -> Fraction:
    number = rules._dec(value)
    return Fraction(number) if number > 0 else Fraction(0)


def of_record(record: Any, table: Iterable[Mapping[str, Any]] = ()) -> Dict[str, Any]:
    """物料档完整资料 → ``{"std", "buy", "buy_factor", "sell", "sell_factor", "names": {代码: 名称}}``；缺标准单位、换算率不是正数回空。"""
    if not isinstance(record, list) or len(record) <= max(at for pair in _RECORD.values() for at in pair):
        return {}
    text = {key: str(record[pair[0]] or "").strip() for key, pair in _RECORD.items()}
    factors = {f"{key}_factor": rules._dec(str(record[_RECORD[key][1]] or "").replace(",", "")) for key in ("buy", "sell")}
    if not all(text.values()) or any(value <= 0 for value in factors.values()):
        return {}
    names = {str(row.get("code") or ""): str(row.get("name") or "") for row in table or ()}
    return {**text, **{key: rules._num(value) for key, value in factors.items()},
            "names": {code: names.get(code) or (str(record[39] or "").strip() if code == text["std"] else "") or code for code in dict.fromkeys(text.values())}}


def of_product(row: Mapping[str, Any]) -> Dict[str, Any]:
    """整读物料的一行（`master_export.products`，单位已换成名称也行）→ 同 :func:`of_record` 的形状；不全回空。"""
    names = row.get("names") if isinstance(row.get("names"), Mapping) else {}
    out = {"std": str(row.get("unit") or "").strip(), "buy": str(row.get("purchase_unit") or "").strip(), "sell": str(row.get("sale_unit") or "").strip()}
    factors = {"buy_factor": rules._dec(row.get("purchase_factor")), "sell_factor": rules._dec(row.get("sale_factor"))}
    if not all(out.values()) or any(value <= 0 for value in factors.values()):
        return {}
    return {**out, **{key: rules._num(value) for key, value in factors.items()}, "names": {code: str(names.get(code) or code) for code in dict.fromkeys(out.values())}}


def refreshed(stored: Any, products: Iterable[Mapping[str, Any]], table: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    """整读主档后，把观测里记着的那几件换成这次读到的单位（在 MR.ERP 改过的不再按旧单位出题）；这次没读到的不动。"""
    names = {str(row.get("code") or ""): str(row.get("name") or "") for row in table or ()}
    out = {}
    for row in products or () if isinstance(stored, Mapping) and stored else ():
        if row.get("code") in stored:
            found = of_product({**row, "names": names})
            if found:
                out[row["code"]] = {**found, "name": str(row.get("name") or "")}
    return out


def uniform(code: str, name: str = "") -> Dict[str, Any]:
    """四个单位都是同一个（随单新建的物料；``name``：这个单位说的是来源的哪个单位）。"""
    return {"std": code, "buy": code, "buy_factor": "1", "sell": code, "sell_factor": "1", "names": {code: name or code}}


def _known(units: Mapping[str, Any], direction: str) -> List[Tuple[str, Fraction]]:
    """这件物料在 MR.ERP 的各单位 ``[(代码, 几个标准单位)]``：这个方向记账用的那个排第一（同码时以它的换算率为准），再是标准单位、另一个。"""
    first, other = ("sell", "buy") if direction == "sales" else ("buy", "sell")
    rows = [(units[first], _fraction(units[f"{first}_factor"])), (units["std"], Fraction(1)), (units[other], _fraction(units[f"{other}_factor"]))]
    out: Dict[str, Fraction] = {}
    for code, factor in rows:
        out.setdefault(code, factor)
    return list(out.items())


def _find(units: Mapping[str, Any], direction: str, text: Any) -> Optional[Tuple[str, Fraction]]:
    names = units.get("names") or {}
    return next(((code, factor) for code, factor in _known(units, direction)
                 if str(text or "").strip() and (rules.same_unit(code, text) or rules.same_unit(names.get(code), text))), None)


def printed(item: Mapping[str, Any]) -> Tuple[str, Any]:
    """这一行票面的（单位, 数量）。来源换过基本单位的行带着 :data:`PRINTED`；没写单位而来源知道基本单位的，数量说的是基本单位。"""
    face = item.get(PRINTED) if isinstance(item.get(PRINTED), Mapping) else {}
    unit = str((face.get("unit") if face else item.get("unit") or item.get("uom")) or "").strip()
    table = item.get(TABLE) or ()
    return unit or (str(table[0][0]) if table else ""), face.get("qty") if face else (item.get("qty") or item.get("quantity"))


def subject(code: str, unit: str, units: Mapping[str, Any]) -> str:
    """归类键不分采购、销售：答的是「1 票面单位 = 几个标准单位」，两边是同一个答案；也免得方向要到导入时才定的票对不上键。"""
    std = (units.get("names") or {}).get(units["std"]) or units["std"]
    return f"mrerp:{rules.norm(std)}|{rules.UNIT}|*|{code}|{rules.norm(unit)}"


def options(unit: str, units: Mapping[str, Any], direction: str) -> List[Dict[str, Any]]:
    """这件物料的各单位（包装的写明换算率）+ 两个方向的「填换算」。"""
    names = units.get("names") or {}
    rows = _known(units, direction)
    std = names.get(units["std"]) or units["std"]
    out = [{"code": code, "name": names.get(code) or code if factor == 1 else f"{names.get(code) or code} × {_text(factor)}"} for code, factor in rows]
    return [*out, *rules.conversion_options(unit, std)]


def _text(value: Fraction) -> str:
    return rules._num((Decimal(value.numerator) / Decimal(value.denominator)).quantize(_PRICE, ROUND_HALF_UP))


def _answered(value: str, unit: str, units: Mapping[str, Any], direction: str) -> Optional[Fraction]:
    """答案 → 1 票面单位 = 几个标准单位；不是这道题的合格答案回 None。"""
    if not value or rules.answer_problem({"options": options(unit, units, direction)}, value):
        return None
    return rules.told_factor(value) or dict(_known(units, direction))[value]


def ratio(item: Mapping[str, Any], units: Mapping[str, Any], direction: str, answer: str = "") -> Optional[Fraction]:
    """1 票面单位 = 几个 MR.ERP 记账单位；定不了回 None（要问）。"""
    unit, _qty = printed(item)
    trade = _known(units, direction)[0][1]
    if not unit:
        return Fraction(1)
    found = _find(units, direction, unit)
    if found:
        return found[1] / trade
    table = [(str(name), _fraction(factor)) for name, factor in item.get(TABLE) or ()]
    own = next((factor for name, factor in table if factor and rules.same_unit(name, unit)), None)
    if own:
        for code, factor in _known(units, direction):
            name = (units.get("names") or {}).get(code)
            mate = next((each for text, each in table if each and (rules.same_unit(text, code) or rules.same_unit(text, name))), None)
            if mate:
                return own / mate * factor / trade
    told = _answered(answer, unit, units, direction)
    return told / trade if told else None


def fits(qty: Any, value: Fraction) -> bool:
    """换算后的数量两位小数放不放得下：四舍五入到两位再换回来，还是票面那个数量（到分位）。"""
    number = Fraction(rules._dec(qty))
    if value == 1 or not number:
        return True
    there = Fraction(_rounded(number * value))
    return there != 0 and abs(there / value - number) < Fraction(1, 200)


def _rounded(value: Fraction) -> Decimal:
    return (Decimal(value.numerator) / Decimal(value.denominator)).quantize(_CENT, ROUND_HALF_UP)


def apply(item: Dict[str, Any], value: Fraction, amount: Any) -> None:
    """就地换成 MR.ERP 记账单位的数量；行金额不动，单价按行金额反推。票面就是那个单位时回到票面数量。"""
    _unit, qty = printed(item)
    if value == 1:
        if item.get(PRINTED):
            item["qty"] = qty
            _price(item, rules._dec(qty), amount)
        return
    item["qty"] = rules._num(_rounded(Fraction(rules._dec(qty)) * value))
    item.pop("quantity", None)
    _price(item, rules._dec(item["qty"]), amount)


def fit(item: Dict[str, Any], units: Mapping[str, Any], direction: str, *, answer: str = "", amount: Any = None) -> str:
    """把一行就地换成 MR.ERP 记账的单位。成了回空串；要人选回 :data:`ASK`；两位小数放不下回 :data:`QTY_UNFIT`（都不动这一行）。"""
    value = ratio(item, units, direction, answer)
    if value is None:
        return ASK
    if not fits(printed(item)[1], value):
        return QTY_UNFIT
    apply(item, value, amount if amount is not None else item.get("amount"))
    return ""


def unfit_reason(item: Mapping[str, Any], row: int, label: str, units: Mapping[str, Any], direction: str, answer: str = "") -> str:
    """:data:`QTY_UNFIT` 带上哪一行、哪个数、换成了多少（`book_questions.unfit_reason`）。"""
    unit, qty = printed(item)
    value, code = ratio(item, units, direction, answer) or Fraction(1), _known(units, direction)[0][0]
    return rules.unfit_reason(QTY_UNFIT, row, qty, unit, rules.as_decimal(Fraction(rules._dec(qty)) * value), (units.get("names") or {}).get(code) or code, label)


def in_stock_unit(qty: Any, factor: Any) -> Decimal:
    """出入库、调拨、调整的数量：换成标准单位。来源的物料挂着 MR.ERP 代码，基本单位就是那件的标准单位（同步来、改不了）。"""
    return rules.times(qty, rules._dec(factor) or Decimal(1))


def _price(item: Dict[str, Any], qty: Decimal, amount: Any) -> None:
    if qty and amount is not None:
        item["amount"] = item.get("amount") if item.get("amount") not in (None, "") else format(rules._dec(amount), "f")
        item["unit_price"] = format((rules._dec(amount) / qty).quantize(_PRICE, ROUND_HALF_UP), "f")
        item.pop("price", None)


def rows_of(items: Iterable[Mapping[str, Any]], code_of, stored: Mapping[str, Any]) -> List[tuple]:
    """票面行 → :func:`judge` 的 ``rows``：代码按对照（``code_of(品名)``），没有的按读到过的同名物料认（``stored``：``{代码: {…单位, "name": 品名}}``）。"""
    stored = stored if isinstance(stored, Mapping) else {}
    named = {rules.norm(row.get("name")): code for code, row in stored.items() if isinstance(row, Mapping) and row.get("name")}
    out = []
    for item in items or ():
        label = str(item.get("name") or item.get("description") or "").strip()
        code = str(code_of(label) or named.get(rules.norm(label)) or "")
        if isinstance(stored.get(code), Mapping) and stored[code].get("std"):
            out.append((item, code, label, stored[code]))
    return out


def accepted(asked: Mapping[str, Any], value: Any) -> Optional[Tuple[str, str]]:
    """人答的值 → （记下的值, 显示的字）；不是这道题能答的回 None。两个产品记答案同一处核。"""
    text = str(value or "").strip()
    if not text or rules.answer_problem(asked, text):
        return None
    code, sep, number = text.partition(":")
    return (f"{code}:{number.strip()}" if sep else code, rules.answer_name(asked.get("options"), text) or code)


def question(item: Mapping[str, Any], code: str, label: str, units: Mapping[str, Any], direction: str) -> Dict[str, Any]:
    unit, _qty = printed(item)
    return {"kind": rules.UNIT, "subject": subject(code, unit, units), "label": str(label)[:50], "current": "",
            "options": options(unit, units, direction), "existing": True}


def judge(rows: Iterable[Tuple[Mapping[str, Any], str, str, Mapping[str, Any]]], direction: str,
          remembered: Mapping[str, str]) -> Tuple[Dict[str, str], List[Dict[str, Any]]]:
    """开始前判：``rows`` = ``[(票面行, MR.ERP 代码, 品名, 单位)]`` → (用得上的答案 ``{归类键: 答案}``, 要问的)。单位没读到过的行调用方不放进来，
    由导入那一步现读现判。"""
    answers: Dict[str, str] = {}
    needed: Dict[str, Dict[str, Any]] = {}
    for item, code, label, units in rows:
        if not units or ratio(item, units, direction) is not None:
            continue
        key = subject(code, printed(item)[0], units)
        told = str((remembered or {}).get(key) or "")
        if ratio(item, units, direction, told) is not None:
            answers[key] = told
        else:
            needed.setdefault(key, question(item, code, label, units, direction))
    return answers, list(needed.values())


__all__ = ["ANSWERS", "ASK", "ITEM_UNITS", "PER", "PRINTED", "QTY_UNFIT", "TABLE", "accepted", "apply", "fit", "fits", "in_stock_unit", "judge", "of_product", "of_record",
           "options", "printed", "question", "ratio", "refreshed", "rows_of", "subject", "unfit_reason", "uniform"]
