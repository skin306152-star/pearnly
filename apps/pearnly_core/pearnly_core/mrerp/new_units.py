"""随单新建到 MR.ERP 的库存物料用哪个单位（用户 12-22「让人选一次」，与 Express 同一口径，`express_rules.push.choices` 的 ``unit``）。
纯函数，不碰框架与 IO；ERP 与 Cowork 推送前、以及导入那一步同用。

MR.ERP 物料导入表（`impstkmas`）每件一行，四个单位栏按单位代码逐行核，不在单位表里就拒那一行；单据导入表的明细没有单位栏，数量照物料
自己的单位算——单位建错，后面每张单都跟着错。所以：

- 来源（ERP）定好包装换算的：数量交之前已换成基本单位，单位也用基本单位（`pack_lines`，12-23 D-61）；
- 票面单位在这份账套的单位表里：用票面的；整张单位表只有一个单位：用它；
- 同一件的几行写了不同单位、都在表里：建成一件，用第一行的；别的单位问一次换算（用户 12-30）；
- 没写、或表里没有：请人选一次，不预选，按物料记住（归类键同存货题 `choices.item_subject`）；
- MR.ERP 里已经有的物料不问（建不了第二次，答了没用）：同名的（MR.ERP 不许同名），或以前按品名自动建过的。物料清单与单位表是同一次
  读回（`item_marks`）；没读到过的判不了，不问，由导入那一步核（`push.defaults`）；
- 费用采购用的那一件通用费用物料不在这里（取这家公司的单位默认值）。
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from pearnly_core.express_rules.push import book_questions, pack_lines
from pearnly_core.express_rules.push.choices import UNIT, item_subject
from pearnly_core.mrerp import item_units, masters
from pearnly_core.mrerp.push.xlsx.lookups import _build_product_lookup, _resolve_product_code

MAPPING = "_mrerp_new_units"  # 冻结进载荷的 ``{自建物料代码: 单位代码}``
# 导入那一步才发现定不了的停下原因；写法同 CC 桌面版回执的 ``[UNIT_CHOICE] …``，两个产品照同一个原因码当「要人选」
STOP = "[UNIT_CHOICE] the unit of a new item needs a choice"


def _digest(name: Any) -> str:
    return hashlib.md5(str(name or "").strip().lower().encode("utf-8"), usedforsecurity=False).hexdigest()


def product_code(name: Any) -> str:
    """物料名 → 自建时用的确定代码（同名永远同一个；≤15 位）。"""
    return ("P" + _digest(name))[:12].upper()


# 这份账套已有哪些物料：每件一个 8 位记号连成一串（``observed[masters.ITEMS]``），只用来判「这件要不要新建」，不当主档用。
# 上万件也只有几十 KB；撞记号的（几万分之一以下）当已有、不问，导入那一步按代码核得出来。
_MARK = 8
_AUTO_CODE = re.compile(r"^P[0-9A-F]{11}$")


def item_mark(name: Any) -> str:
    """物料名的记号：自建代码 `product_code` 的前 8 位摘要（同名同记号，不分大小写）。"""
    return _digest(name)[:_MARK]


def item_marks(payload: Optional[Dict[str, Any]]) -> Optional[str]:
    """物料主档接口（`stkmas`，与单位表同一次回应）带的全部物料 → 记号串：按名称，另加自动建过的代码（在 MR.ERP 改了名也认得）。
    没读到这个接口回 None；一件都没有回空串。"""
    if payload is None:
        return None
    found = set()
    for code, name in masters.known_codes(payload).items():
        found.add(item_mark(name))
        if _AUTO_CODE.match(code):
            found.add(code[1:1 + _MARK].lower())
    return "".join(sorted(found))


def known_items(marks: Any) -> frozenset:
    text = marks if isinstance(marks, str) else ""
    return frozenset(text[at:at + _MARK] for at in range(0, len(text), _MARK))


NAME_MAX = 50  # MR.ERP 物料名栏长：建档时超出的截掉（`push.xlsx.product`），比对同名也要照截过的比


def is_known(name: Any, known: frozenset) -> bool:
    return item_mark(name) in known or item_mark(str(name or "").strip()[:NAME_MAX]) in known


def existing(payload: Optional[Dict[str, Any]], records: Iterable[Mapping[str, Any]]) -> Dict[str, str]:
    """要自建的物料里 MR.ERP 已经有的 → ``{自建代码: MR.ERP 里的代码}``：以前自动建过的（同代码），或别人用别的代码建的同名物料
    （MR.ERP 不许同名，照名只有一件）。"""
    codes = masters.known_codes(payload)
    names = {str(name).strip().lower(): code for code, name in codes.items()}
    out = {}
    for record in records:
        name = str(record.get("name") or "").strip().lower()
        code = record["code"] if record["code"] in codes else names.get(name) or names.get(name[:NAME_MAX].strip())
        if code:
            out[record["code"]] = code
    return out


def items_of(history: Mapping[str, Any]) -> Iterable[Dict[str, Any]]:
    """拍平票面里的商品行（items / fields.items / pages[].fields.items，同明细装配口径）。"""
    fields = history.get("fields") if isinstance(history.get("fields"), dict) else {}
    for source in (history.get("items"), fields.get("items")):
        if isinstance(source, list) and source:
            return [item for item in source if isinstance(item, dict)]
    for page in history.get("pages") or []:
        found = (page.get("fields") or {}).get("items") if isinstance(page, dict) and isinstance(page.get("fields"), dict) else None
        if isinstance(found, list) and found:
            return [item for item in found if isinstance(item, dict)]
    return []


# 明细行的标记：这一行记在通用费用物料上（同费用采购那件，`push.xlsx.purchase._expense_item_code`），不按品名找物料、不随单新建、不问单位。
# 现在只有 ERP 采购单上识别补的「不可抵扣的增值税」那一行带（`pearnly_erp_portal.mrerp.contracts.mark_expensed_vat`，12-25 D-114）
EXPENSE_LINE = "expense_line"


def goods_items_of(history: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """:func:`items_of` 里按品名对物料的那些行（去掉记在通用费用物料上的，:data:`EXPENSE_LINE`）。"""
    return [item for item in items_of(history) if not item.get(EXPENSE_LINE)]


def line_name(item: Mapping[str, Any]) -> str:
    return str(item.get("name") or item.get("description") or "").strip()


def printed_unit(table: List[Dict[str, str]], texts: Iterable[Any]) -> str:
    """同一件物料几行的票面单位 → 单位代码：每一行都认得出时按第一行的建成一件，别的单位由 :func:`rows_of` 问换算（用户 12-30）；有一行认不出、没写回空串，
    请人选。单位表只有一个单位就是它。"""
    if len(table) == 1:
        return table[0]["code"]
    found = [book_questions.resolve_unit({"units": table}, text) for text in texts]
    return found[0] if found and all(found) else ""


def rows_of(items: Iterable[Mapping[str, Any]], units: Mapping[str, str], table: Iterable[Mapping[str, Any]]) -> List[tuple]:
    """随单新建的行 → `item_units.judge` 的 ``rows``。``units``：定好的 ``{自建代码: 单位代码}``。票面写着别的单位的行（同名第二行，或 MR.ERP 的单位表里没有、
    选了另一个的）要人填换算，不照票面数写。MR.ERP 的导入建不了单位（导入表只核单位代码），所以不跟着新建。"""
    names, out = {str(row.get("code") or ""): str(row.get("name") or "") for row in table or ()}, []
    for item in items or ():
        name = line_name(item)
        code = product_code(name) if name else ""
        if code in units and not item.get(EXPENSE_LINE):
            out.append((item, code, name, item_units.uniform(units[code], names.get(units[code], ""))))
    return out


def _party(fields: Mapping[str, Any], direction: str) -> Tuple[Any, Any]:
    side = "buyer" if direction == "sales" else "seller"
    return fields.get(f"{side}_tax") or fields.get(f"{side}_tax_id"), fields.get(f"{side}_name")


def subjects(fields: Mapping[str, Any], direction: str) -> List[str]:
    """这张单各件物料记单位的归类键（取记过的用）。"""
    tax, party = _party(fields, direction)
    return list(dict.fromkeys(item_subject(direction, tax, party, line_name(item)) for item in goods_items_of({"fields": fields}) if line_name(item)))


def judge(fields: Mapping[str, Any], direction: str, *, observed: Optional[Mapping[str, Any]], remembered: Mapping[str, str],
          mapped: Iterable[Mapping[str, Any]] = ()) -> Tuple[Dict[str, str], List[Dict[str, Any]]]:
    """一张货品单 → (``{自建物料代码: 单位代码}``, 要人选的 ``[{kind, subject, label, current, options}]``)。

    ``fields``：票面（``items`` 与对方）；``observed``：这份账套最近读回的主档（`masters.observed_for`）；``remembered``：这一类记过的
    ``{归类键: 单位代码}``；``mapped``：已对到 MR.ERP 代码的明细 ``[{item_name, erp_code}]``。"""
    table = [row for row in (observed or {}).get("unit") or () if row.get("code")]
    marks = (observed or {}).get(masters.ITEMS)
    if direction not in ("purchase", "sales"):
        return {}, []
    asking = bool(table) and isinstance(marks, str)  # 没读到过单位表或物料清单：不问；选过的照带上，导入那一步按读到的单位表核
    known, lookup = known_items(marks), _build_product_lookup({"products": list(mapped or ())})
    tax, party = _party(fields, direction)
    codes = {row["code"] for row in table}
    rows: Dict[str, List[Mapping[str, Any]]] = {}
    for item in goods_items_of({"fields": fields}):
        name = line_name(item)
        if name and not _resolve_product_code(name, lookup) and not is_known(name, known):
            rows.setdefault(product_code(name), []).append(item)
    units: Dict[str, str] = {}
    needed: List[Dict[str, Any]] = []
    for code, items in rows.items():
        label = line_name(items[0])
        subject = item_subject(direction, tax, party, label)
        unit = printed_unit(table, [pack_lines.unit_text(item) for item in items]) or str(remembered.get(subject) or "")
        if unit in codes or (unit and not table):
            units[code] = unit
        elif asking:
            needed.append({"kind": UNIT, "subject": subject, "label": label[:50], "current": "",
                           "options": [{"code": row["code"], "name": row.get("name") or ""} for row in table]})
    return units, needed


__all__ = ["EXPENSE_LINE", "MAPPING", "STOP", "existing", "goods_items_of", "is_known", "item_mark", "item_marks", "items_of", "judge", "known_items", "line_name", "printed_unit", "product_code", "rows_of", "subjects"]
