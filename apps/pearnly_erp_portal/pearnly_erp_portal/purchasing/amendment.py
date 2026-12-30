"""采购单「修改」（作废重开）在 CC 里办（评估 docs/work/2026-11-30-cc-erp-parity-docs.md P3，主会话 11-30）。

照网页「修改」：网页用原单开表单（`purchase.js` 的 ``amend`` 路由：表单值 = 原单各字段，单号取新号，附件只带人另加的，原单的凭据由
服务端 `files.copy_evidence` 带过去），提交 = 同一个 `entry.post(amended_from=原单)`。CC 里不另起一份表单：

- :func:`form_payload`：原单的网页表单等价载荷（`entry.post` 读的单头键 + 每行 `entry.LINE_FIELDS`）。原单行上的物料、分类、预扣税、
  仓库、折扣、单位原样带上，不按票面重建、不重问判定卡里原单已定的题。
- :func:`face`：复核卡上给人改的那几格（同识别票面：单号、对方、税号、分店、日期，明细的说明 / 数量 / 单价），明细每行记着它来自
  原单第几行（``src``）。
- :func:`payload`：:func:`form_payload` 只覆盖复核卡上改过的格；删掉的行不带，加的行按卡上那行的选择（物料 / 只记账 / 新建、仓库）
  补上，同识别票（`integrations.intake._chosen_lines`）。

只对还没写进账本的已提交单开放（同 CC 作废，判据在 `express.guide_pending.amendable`）。
"""
from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation

# 原单 → 网页表单交给 `entry.post` 的单头键（`entry.post` / `_post` 读的，附件与明细另算）
HEAD_KEYS = ("amount_override", "auto_create_product", "company", "currency", "department", "discount_total", "doc_date", "doc_kind", "doc_no",
             "due_date", "external_ref", "fx_rate", "has_vat", "image_sha256", "is_paid", "notes", "ocr_review", "override_subtotal",
             "override_discount", "override_vat", "override_grand", "payment_method", "price_mode", "printed_total", "requester",
             "requester_user", "rounding", "source", "supplier", "supplier_address", "supplier_branch_name", "supplier_branch_no",
             "supplier_branch_type", "supplier_name", "supplier_tax_id", "update_stock", "warehouse")
# 复核卡的票面格 ↔ 采购单字段（同 `express.guide_documents.FACE_KEYS["purchase"]`）
FACE = {"doc_no": "doc_no", "party_name": "supplier_name", "party_tax": "supplier_tax_id", "party_branch": "supplier_branch_no",
        "date": "doc_date"}
# 复核卡「到期日」一格在收单记录 ``result`` 里的键（同 `express.guide_documents.FACE_KEYS`）：票面写的 / 人填的到期日，不是表单带出的默认
DUE = "printed_due"
# 提交载荷里的记号：``due_date`` 是票面写的或人填的（网页表单在人改过默认值时带、收单在票面有到期日时带）；不落库
DUE_GIVEN = "due_given"
PARTY_KEYS = ("supplier_name", "supplier_tax_id", "supplier_branch_no")
LINE_COLUMNS = ("description", "qty", "unit_price")
CHOSEN = "item_chosen"   # = `products.line_memory.CHOSEN`
PICKED = "picked"    # = `integrations.line_items.PICKED`
ADDED = "added_here"  # 修改时加的那几行：拼载荷时用完即去（`integrations.intake.build_payload`）
UNIT_SHOWN = "unit_shown"  # 原单这一行的单位，只给复核卡看：不叫 ``unit``，不然判定会当成要问单位的行，答了又不作数（照原单写）
REPICKED = (ADDED, CHOSEN, "product", "code", "barcode", "item_type", "new_item")   # 改选物料只动这几栏，不动金额
SRC = "src"          # 明细这一行来自原单第几行（加的行没有）
RECOGNIZED = "recognized"   # 原单带识别标记（写账前核票面合计）
HEAD_OFFICE = "00000"
# 原单定死的合计（手工改的，``amount_override`` + ``override_*``）：明细改了就不再对得上，网页修改表单里人能看见并改这几格，CC 复核卡
# 上没有——明细一变就去掉，按行重算（同网页新录入）
FIXED_TOTALS = ("amount_override", "override_subtotal", "override_discount", "override_vat", "override_grand")


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _same(before, after, numeric=False) -> bool:
    """两个值算不算一样：数量 / 单价（``numeric``）按数比（``2`` = ``2.0`` = ``2.00``）；单号、税号、分店这些按字比（``0012`` 改成
    ``12`` 是改了）；日期只比前 10 位。"""
    left, right = _text(before), _text(after)
    if numeric:
        try:
            return Decimal(left.replace(",", "")) == Decimal(right.replace(",", ""))
        except (InvalidOperation, ValueError):
            return left == right
    return left[:10] == right[:10] if len(left) >= 10 and left[4:5] == "-" else left == right


def form_payload(name) -> dict:
    """原单的网页表单等价载荷（`records.get`：网页单据页同一个读法与权限）。``attachments`` 空：原单的凭据由 `_post` 带到新单。"""
    from pearnly_erp_portal.purchasing import entry, records

    data = records.get(name)
    payload = {key: data.get(key) for key in HEAD_KEYS if data.get(key) is not None}
    payload["lines"] = [{key: row.get(key) for key in entry.LINE_FIELDS if row.get(key) not in (None, "")}
                        for row in data.get("lines") or ()]
    payload["attachments"] = []
    return payload


def face(payload) -> dict:
    """复核卡的起点（收单记录的 ``result``，形状同识别结果）：原单的单头几格与每行说明 / 数量 / 单位（只看）/ 单价，每行带 ``src``。"""
    out = {key: _text(payload.get(key)) for key in FACE.values()}
    out["doc_date"] = out["doc_date"][:10]
    out[DUE] = due_of(payload)
    out["lines"] = [{**{column: _text(row.get(column)) for column in LINE_COLUMNS}, **({UNIT_SHOWN: _text(row["unit"])} if row.get("unit") else {}), SRC: index}
                    for index, row in enumerate(payload.get("lines") or ())]
    if not payload.get("ocr_review"):
        return out
    from pearnly_erp_portal.express import contracts, printed

    if printed.recognised(payload["ocr_review"]):
        # 原单是识别来的：写账前照样核票面合计（`express.contracts.printed_hold`），复核卡按它标、按它认人确认的合计（D-23）
        from pearnly_erp_portal.recognition import checks

        out[RECOGNIZED] = True
        out[checks.PRINTED_BY_USER] = payload.get("printed_total")
        confirmed = contracts.confirmed_total(payload["ocr_review"])
        if confirmed:
            out[checks.CONFIRMED_TOTAL] = confirmed
    return out


def _marks(ocr_review, result) -> dict:
    """新单的票面合计与识别标记：原单的标记照带，票面合计、人确认的合计按复核卡上此刻的。"""
    from pearnly_erp_portal.recognition import checks

    found = json.loads(ocr_review)
    found.pop("confirmed", None)
    if result.get(checks.CONFIRMED_TOTAL):
        found["confirmed"] = result[checks.CONFIRMED_TOTAL]
    return {"printed_total": result.get(checks.PRINTED_BY_USER),
            "ocr_review": json.dumps(found, ensure_ascii=False, separators=(",", ":"))}


def due_of(document) -> str:
    """采购单上票面写的 / 人填的到期日（口径见 `express.push.due_of`）；表单按设置带出的默认不算，回空。还没存的表单看
    :data:`DUE_GIVEN`，存下的单看识别标记里的 ``due``（:func:`with_due_mark`）。"""
    if str(document.get(DUE_GIVEN) or "") not in ("1", "True", "true"):
        try:
            found = json.loads(document.get("ocr_review") or "null")
        except (TypeError, ValueError):
            found = None
        if not (isinstance(found, dict) and found.get("due")):
            return ""
    return str(document.get("due_date") or "")[:10]


def with_due_mark(payload) -> dict:
    """提交的载荷里 :data:`DUE_GIVEN` 换成识别标记里的 ``due``（存下来的只有标记）；没有这一项的原样。"""
    if str(payload.pop(DUE_GIVEN, None) or "") in ("1", "True", "true"):
        payload["ocr_review"] = _marked(payload.get("ocr_review"), str(payload.get("due_date") or "")[:10])
    return payload


def _marked(review, due) -> str:
    """识别标记里换上人改过的到期日（没有标记的手工单只记这一项，写账核票面合计时不当识别来的单，`express.printed`）。"""
    try:
        found = json.loads(review or "null")
    except (TypeError, ValueError):
        found = None
    found = {key: value for key, value in (found if isinstance(found, dict) else {}).items() if key != "due"}
    if due:
        found["due"] = due
    return json.dumps(found, ensure_ascii=False, separators=(",", ":")) if found else ""


def payload(name, result, chosen, since="") -> dict:
    """提交的载荷：原单网页表单等价载荷，只覆盖复核卡上改过的格。``result`` 是收单记录上改过的票面（:func:`face` 起），``chosen``
    是每行的选择（`integrations.line_items.choices_of`；加的行要用）。改了对方（名称 / 税号 / 分店）的不再挂原来那个供应商档，
    按改后的税号 / 名称认或新建（同新录入的票，`entry._supplier`）。"""
    base = form_payload(name)
    out = {key: value for key, value in base.items() if key != "lines"}
    for key in FACE.values():
        if not _same(base.get(key), result.get(key)):
            out[key] = result.get(key)
    if DUE in result and not _same(due_of(base), result.get(DUE)):
        from pearnly_erp_portal.recognition import dates

        due = dates.due(result.get(DUE), out.get("doc_date")) or ""
        out.update(due_date=due or None, ocr_review=_marked(base.get("ocr_review"), due))
    if any(not _same(base.get(key), result.get(key)) for key in PARTY_KEYS):
        for key in ("supplier", "supplier_address", "supplier_branch_name"):
            out.pop(key, None)
        branch = _text(out.get("supplier_branch_no"))
        out["supplier_branch_type"] = "head_office" if branch == HEAD_OFFICE else "branch" if branch else "none"
    lines, choices = [], (chosen or {}).get("lines") or []
    originals = base.get("lines") or []
    for index, row in enumerate(result.get("lines") or ()):
        src = row.get(SRC)
        if isinstance(src, int) and 0 <= src < len(originals):
            line = dict(originals[src])
            for column in LINE_COLUMNS:
                if not _same(line.get(column), row.get(column), numeric=column != "description"):
                    line[column] = row.get(column)
            choice = choices[index] if index < len(choices) else None
            if choice and choice.get(PICKED):   # 人在卡上另选过的盖过原单挂的；原来那件的编码、条码、类别不带
                for key in ("product", "code", "barcode"):
                    line.pop(key, None)
                line.update(item_type=choice.get("item_type") or "goods", **{ADDED: 1})   # 单位同加的行一样照答过的换
                line.update({"product": choice["product"], CHOSEN: 1} if choice.get("product") else {"new_item": since or 1} if choice.get("new") else {})
            lines.append(line)
            continue
        line = {**{column: row.get(column) for column in LINE_COLUMNS}, ADDED: 1}
        choice = choices[index] if index < len(choices) else None
        if choice:
            line["item_type"] = choice.get("item_type") or "goods"
            if choice.get("product"):
                line["product"] = choice["product"]
            if choice.get("new") and not choice.get("product"):
                line["new_item"] = since or 1
            if line["item_type"] == "goods" and (chosen or {}).get("warehouse"):
                line["warehouse"] = chosen["warehouse"]
        lines.append(line)
    # 只换了挂哪件物料的行金额没动：人改过的合计照留
    changed = [{key: value for key, value in line.items() if key not in REPICKED} for line in lines] != [{key: value for key, value in line.items() if key not in REPICKED} for line in originals]
    if changed:
        for key in FIXED_TOTALS:
            out.pop(key, None)
    if result.get(RECOGNIZED):
        out.update(_marks(out["ocr_review"], result))
    elif changed:
        out.pop("printed_total", None)  # 手工单不核票面合计：明细变了就不留旧数
    out["lines"] = lines
    return out


__all__ = ["ADDED", "FIXED_TOTALS", "HEAD_KEYS", "SRC", "face", "form_payload", "payload"]
