"""复核卡的票面与标记（多产品共用的纯契约；第 2 批识别后复核卡，设计 0.2 / 0.3，主会话 11-10 审定）。

复核卡 = 写账前确认卡（`write_precheck`）+ 一批票的票面与标记。这里只定**形状与规则**，不读不存（产品经钩子读票面、存改动）：

- 票面行（:func:`face`）：``{doc_no, party_name, party_tax, party_branch, date, subtotal, vat, total, lines: [{description, qty, unit,
  unit_price, amount}]}``，金额是字符串（原样保留人填的值，算的时候换 ``Decimal``）。
- 标记码（:data:`MARKS`，前端按码出四语，行上写最短的词）：number 单号、duplicate 重复、tax_id 税号、amount 金额、date 日期。
- 校验（:func:`check`）：税号 13 位校验位、分店 5 位；未税 + 税额 = 合计（到 0.01）；税额 ≈ 未税 × 7%（差 1 泰铢内算平）；明细
  金额 = 数量 × 单价、明细合计 = 未税；日期是真日期（佛历年换公历）。校验不过只标格子、保留人填的值，**不拦开始**（Express
  不拦的我们不拦），唯一例外是写不进 Express 的（``blocking``：单号空、日期不是日期、金额不是数字），那一张这次不写。
- 就地改一格（:func:`edit`）：只收 :data:`EDITABLE` 里的格，佛历日期换公历，改完重算标记（改对了标记消失）；明细另有两个操作
  :data:`ADD_LINE`（末尾加一行空行）与 ``lines.<行>.remove``（:data:`REMOVE`，删那一行），产品在行的 ``editable`` 里给了才显示
  （手工新建的空白票、Cowork 改识别结果；评估 2026-11-30-cc-erp-parity-docs P3）。
- 确认（:func:`still_confirmed`）：只写确认过、确认后没再改过的票（按票面版本比）。

纯函数：只依赖标准库与 `tax_documents.amounts` / `tax_documents.unsure`（同样是纯函数）。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Mapping, Tuple

from pearnly_core.tax_documents import codes, unsure
from pearnly_core.tax_documents.amounts import digits, quantity, valid_tax_id

NUMBER, DUPLICATE, TAX_ID, AMOUNT, DATE = "number", "duplicate", "tax_id", "amount", "date"
MARKS = (NUMBER, DUPLICATE, TAX_ID, AMOUNT, DATE)
FIELDS = ("doc_no", "party_name", "party_tax", "party_branch", "date", "due_date", "subtotal", "vat", "total")
LINE_FIELDS = ("description", "qty", "unit", "unit_price", "amount")   # unit = 票面写的单位原文，空 = 票面没写
EDITABLE = frozenset(FIELDS)
MONEY_FIELDS = ("subtotal", "vat", "total")
CENT = Decimal("0.01")
VAT_RATE = Decimal("0.07")
VAT_TOLERANCE = Decimal("1")  # 税额与 7% 差 1 泰铢内算平（同 Cowork `history.review._AMOUNT_TOLERANCE`）
BUDDHIST_OFFSET = 543
TEXT_MAX = 200
ADD_LINE = "lines.add"          # 明细末尾加一行空行
REMOVE = "remove"               # ``lines.<行>.remove``：删那一行
# 「单据类型」一格（用户 12-22：误判成借项 / 贷项单，都能改）：只有判成借项 / 贷项的票、或人改过类型的票才有，别的票的卡不变
DOC_TYPE = "doc_type"


class ReviewError(ValueError):
    """程序错（改了不能改的格、行号越界）：调用方照抛。"""


def _text(value, limit=TEXT_MAX) -> str:
    return str(value if value is not None else "").strip()[:limit]


def amount(value):
    """金额字符串 → ``Decimal``；空回 None；不是数字回 :data:`NOT_A_NUMBER`。"""
    text = _text(value).replace(",", "").replace("฿", "")
    if not text:
        return None
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return NOT_A_NUMBER


NOT_A_NUMBER = object()


def day(value):
    """日期字符串（``YYYY-MM-DD``，佛历年也认）→ ``date``；空回 None；不是日期回 :data:`NOT_A_DATE`。"""
    text = _text(value)
    if not text:
        return None
    try:
        year, month, dom = (int(part) for part in text[:10].split("-"))
        if year > 2400:
            year -= BUDDHIST_OFFSET
        return date(year, month, dom)
    except (ValueError, TypeError):
        return NOT_A_DATE


NOT_A_DATE = object()


def face(fields: Mapping[str, Any]) -> Dict[str, Any]:
    """产品给的票面 → 复核卡一行的形状（只留认识的格，文字截长，日期按 :func:`day` 规整成公历写法）。"""
    out = {key: _text(fields.get(key)) for key in FIELDS}
    for key in ("date", "due_date"):
        parsed = day(out[key])
        if isinstance(parsed, date):
            out[key] = parsed.isoformat()
    # 明细不设行数上限（12-15：原截到 200 行，260 行长单后 60 行看不到、改不了，行合计按截断后的行算会误标；写账用的是完整明细）
    out["lines"] = [{key: quantity(line.get(key)) if key == "qty" else _text(line.get(key)) for key in LINE_FIELDS}
                    for line in (fields.get("lines") or ()) if isinstance(line, Mapping)]
    return out


# 识别定不下来的栏（``claude_ocr.segments.unsettle``，识别字段名）→ 票面格与标记码；本方税号票面上没有格，只标在行上。
_UNSETTLED = {"invoice_number": ("doc_no", NUMBER), "date": ("date", DATE), "subtotal": ("subtotal", AMOUNT),
              "vat": ("vat", AMOUNT), "total": ("total", AMOUNT)}
OWN_TAX = "own_tax"


def unsettled_face(unsettled: Any, party: str, now: Mapping[str, Any] | None = None) -> Dict[str, str]:
    """识别记下的 ``{识别栏: 读出的值}`` → ``{票面格: 读出的值}``。``party`` 是对方（进项 ``seller``、销项 ``buyer``）。
    ``now``：这张票现在的值（识别栏名）；给了且某栏已不是读出的值（识别后补上了本方税号、人改过）就不再算（`tax_documents.unsure`）。"""
    names = {field: face for field, (face, _code) in _UNSETTLED.items()}
    names.update({f"{party}_tax": "party_tax", f"{party}_branch": "party_branch", unsure.own_tax(party): OWN_TAX})
    return unsure.still(unsettled, now, names)


def check(row: Mapping[str, Any], unsettled: Mapping[str, str] | None = None) -> Dict[str, Any]:
    """一行票面的标记：``{"marks": [码…]（按 MARKS 顺序、去重）, "cells": {格: 码}, "blocking": [格…]}``。
    ``blocking`` 是写不进 Express 的格（这一张这次不写），其余只标不拦。
    ``unsettled``（:func:`unsettled_face`）：识别定不下来的格，格里还是读出的值就标出来（人改过就不标），不拦。"""
    cells: Dict[str, str] = {}
    blocking: List[str] = []
    codes = {face: code for face, code in _UNSETTLED.values()} | {"party_tax": TAX_ID, "party_branch": TAX_ID}
    own_mark = []
    for key, value in (unsettled or {}).items():
        if key == OWN_TAX:
            own_mark.append(TAX_ID)
        elif key in codes and _text(row.get(key)) == _text(value):
            cells[key] = codes[key]
    if not _text(row.get("doc_no")):
        cells["doc_no"] = NUMBER
        blocking.append("doc_no")
    parsed = day(row.get("date"))
    if parsed is None or parsed is NOT_A_DATE:
        cells["date"] = DATE
        blocking.append("date")
    due = day(row.get("due_date"))
    if due is NOT_A_DATE or (isinstance(due, date) and isinstance(parsed, date) and due < parsed):
        cells["due_date"] = DATE  # 只标出：写账时不合理的到期日不下发、照对方档的账期
    tax = digits(row.get("party_tax"))
    if row.get("party_tax") and (len(tax) != 13 or not valid_tax_id(tax)):
        cells["party_tax"] = TAX_ID
    branch = digits(row.get("party_branch"))
    if row.get("party_branch") and len(branch) != 5:
        cells["party_branch"] = TAX_ID
    values = {key: amount(row.get(key)) for key in MONEY_FIELDS}
    for key, value in values.items():
        if value is NOT_A_NUMBER:
            cells[key] = AMOUNT
            blocking.append(key)
    sub, vat, total = (values[key] if isinstance(values[key], Decimal) else None for key in MONEY_FIELDS)
    if sub is not None and vat is not None and total is not None and abs(sub + vat - total) > CENT:
        cells["total"] = AMOUNT
    if sub is not None and vat is not None and vat > 0 and abs(sub * VAT_RATE - vat) > VAT_TOLERANCE:
        cells["vat"] = AMOUNT
    line_sum = Decimal(0)
    lines_ok = bool(row.get("lines"))
    for index, line in enumerate(row.get("lines") or ()):
        qty, price, line_amount = (amount(line.get(key)) for key in ("qty", "unit_price", "amount"))
        for key, value in (("qty", qty), ("unit_price", price), ("amount", line_amount)):
            if value is NOT_A_NUMBER:   # 明细里不是数字的格写不进账本：标出来、这一张这次不写（同表头金额）
                cells[f"lines.{index}.{key}"] = AMOUNT
                blocking.append(f"lines.{index}.{key}")
        if not all(isinstance(value, Decimal) for value in (qty, price, line_amount)):
            lines_ok = False
            continue
        if abs(qty * price - line_amount) > CENT:
            cells[f"lines.{index}.amount"] = AMOUNT
        line_sum += line_amount
    if lines_ok and sub is not None and abs(line_sum - sub) > CENT:
        cells["subtotal"] = AMOUNT
    marks = [code for code in MARKS if code in cells.values() or code in own_mark]
    return {"marks": marks, "cells": cells, "blocking": blocking}


def lacking_cells(reason: Any) -> List[str]:
    """写不了的原因码（``low_confidence:<缺项>``、只缺日期的那个码）→ 复核卡上要补的几格；不是票面缺项、或有认不得的缺项回 []。"""
    from pearnly_core.express_rules.push import ledger, missing

    if str(reason or "") == ledger.EXPRESS_REASON[ledger.ledger_guard.DATE_MISSING]:
        return ["date"]
    cells = {missing.SUPPLIER: "party_name", missing.CUSTOMER: "party_name", missing.NUMBER: "doc_no", missing.DATE: "date",
             missing.TOTAL: "total", missing.SUBTOTAL: "subtotal", missing.VAT: "vat", missing.LINES: "lines"}
    return [cells[item] for item in missing.items(reason)]


def blocked_text(row: Mapping[str, Any], translate, lang) -> str:
    """这一行为什么写不了（``blocking`` 的格）：没填的一次说全「缺少单号、供应商」，日期、金额填错的各一句，「 · 」隔开（用户 12-26：
    原来一律「单号、日期或金额有误」）。产品对某一格另有现成说法的（票面合计）放在 ``blocking_text``，照用。说不出的回空。"""
    from pearnly_core.express_rules.push import missing

    lacks = {"doc_no": missing.NUMBER, "party_name": missing.CUSTOMER if row.get("direction") == "sales" else missing.SUPPLIER,
             "lines": missing.LINES, "date": missing.DATE}
    face_now, given = row.get("face") or {}, row.get("blocking_text") or {}
    lacking, wrong = [], []
    for field in row.get("blocking") or ():
        if given.get(field):
            wrong.append(str(given[field]))
        elif field in lacks and not (field == "date" and _text(face_now.get("date"))):
            lacking.append(lacks[field])
        elif field == "date":
            wrong.append(str(translate("guide.reason.date_invalid")))
        elif field in MONEY_FIELDS or field.startswith("lines."):
            wrong.append(str(translate("guide.reason.amount_invalid")))
    said = [str(translate("guide.reason.missing")).format(missing.words([item for item in missing.WORDS if item in lacking], translate, lang))] \
        if lacking else []
    return " · ".join(dict.fromkeys(said + wrong))


def line_op(field: Any) -> Tuple[str, int]:
    """明细的加行 / 删行操作：``("add", -1)``、``("remove", 行号)``；别的格回 ``("", -1)``。"""
    text = str(field or "")
    if text == ADD_LINE:
        return "add", -1
    head, _sep, rest = text.partition(".")
    index, _sep, column = rest.partition(".")
    if head == "lines" and column == REMOVE and index.isdigit():
        return REMOVE, int(index)
    return "", -1


def edit(row: Mapping[str, Any], field: str, value: Any) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """就地改一格：``field`` 是 :data:`EDITABLE` 里的格、``lines.<行>.<列>``，或明细的 :data:`ADD_LINE` / ``lines.<行>.remove``
    （``value`` 不用）。回 (改后的票面, 改后的标记)。值原样保留（校验不过也存，只标格子）；日期能认就换成公历写法。"""
    out = face(row)
    op, at = line_op(field)
    if op == "add":
        out["lines"].append({key: "" for key in LINE_FIELDS})
    elif op == REMOVE:
        if at >= len(out["lines"]):
            raise ReviewError(f"not editable: {field!r}")
        del out["lines"][at]
    elif field in EDITABLE:
        text = _text(value)
        if field in ("date", "due_date"):
            parsed = day(text)
            text = parsed.isoformat() if isinstance(parsed, date) else text
        out[field] = text
    else:
        head, _sep, rest = str(field or "").partition(".")
        index, _sep, column = rest.partition(".")
        if head != "lines" or column not in LINE_FIELDS or not index.isdigit() or int(index) >= len(out["lines"]):
            raise ReviewError(f"not editable: {field!r}")
        out["lines"][int(index)][column] = _text(value)
    return out, check(out)


def with_type(row: Dict[str, Any], shown: str, note: str, translate, chosen: bool = False) -> Dict[str, Any]:
    """给一行加「单据类型」一格：``shown`` 是此刻显示的类型（票种码或 ``debit_note``），``note`` 是判成的贷项 / 借项通知单（不是为空）。
    判成的这一格标出来、算写不进账本的格（这一张这次不写），人改成别的类型就放开；``chosen``：人改过类型的照样留着这一格，能改回去。
    都不是的原样回。名称用全平台票种名（``tax_documents.codes``），按 ``translate`` 翻好交给页面。"""
    if not note and not chosen:
        return row
    names = {**codes.LABELS, **codes.NOTE_LABELS}
    out = {**row, DOC_TYPE: {"label": str(translate("Document type")), "value": shown,
                             "options": [{"code": code, "name": str(translate(name))} for code, name in names.items()]},
           "editable": sorted({*(row.get("editable") or ()), DOC_TYPE})}
    if note:
        out.update(marks=[DOC_TYPE, *(row.get("marks") or ())], cells={**(row.get("cells") or {}), DOC_TYPE: DOC_TYPE},
                   blocking=[DOC_TYPE, *(row.get("blocking") or ())])
    return out


def picked_type(value: Any) -> str:
    """「单据类型」一格交来的值：在选项里的原样回，不在的抛 :class:`ReviewError`。"""
    text = _text(value)
    if text not in codes.LABELS and text not in codes.NOTE_LABELS:
        raise ReviewError(f"not a document type: {text!r}")
    return text


def still_confirmed(confirmed_version, current_version) -> bool:
    """确认过、确认后没再改过（票面版本号没变）才写；没确认过（None）不写。"""
    return confirmed_version is not None and str(confirmed_version) == str(current_version)


# 给模型的说法（不经 _()）：写不进 Express 的那几格
BLOCKING_NOTE = "blocking cells cannot go into Express (no number, not a date, not a number): that document is not written this time"

__all__ = ["ADD_LINE", "AMOUNT", "BLOCKING_NOTE", "DATE", "DOC_TYPE", "DUPLICATE", "EDITABLE", "FIELDS", "LINE_FIELDS", "MARKS", "NOT_A_NUMBER", "NUMBER", "REMOVE",
           "ReviewError", "TAX_ID", "amount", "check", "day", "edit", "face", "line_op", "picked_type", "still_confirmed", "with_type"]
