"""识别结果出来之后的确定性规整（2026-12-14）：本方名称、分店号、全空明细行。Cowork 与 ERP 的 Claude 路线共用，
推送的明细闸（`express_rules.push.common.extract_line_items`）与复核提示（`express_rules.contracts.line_items`）
认同一个「全空行」判定。纯函数，只依赖标准库。

来由：12-14 线上一份 25 页、每页内容几乎相同的销售发票，分 4 批读，批与批之间模型写法不一：
同一卖方读成两种写法、买方分店一时 ``00000`` 一时写成文字，原件自带的一行全空明细让那页判「明细不完整」转人工。
这里不改读法，只把读出来的结果按票面能确定的口径规整。记录见 ``docs/work/2026-12-14-ocr-post-rules.md``。

- 本方名称（:func:`settle`）：本方税号与本公司税号一致时，本方名称用公司主档的名称（销售时卖方、采购时买方是本公司）。
  税号不一致或读不到时不动。
- 分店号（:func:`branch_number`、:func:`settle`）：只认数字，规范成 5 位；明确写总公司的是 ``00000``；读成文字的
  （「สาขา-…」）不放进分店号；名称里明确写总公司的按 ``00000``；都定不了留空（不猜）。票面分店原文
  原样另存在 ``seller_branch_text`` / ``buyer_branch_text``（不归一、不进备注）。
- 全空明细行（:func:`blank_line`）：无品名、数量 / 单价 / 金额都空或 0 的行去掉；有品名的 0 元行（赠品）不算。
"""
import re
from decimal import Decimal, InvalidOperation
from typing import Mapping

HEAD_OFFICE = "00000"
# 分店栏里写的「总公司」（与原 `field_clean.clean_branch_no` 同一份词表，2026-09-27 定）
HEAD_OFFICE_WORDS = ("สำนักงานใหญ่", "สนญ", "head office", "headoffice", "hq", "总公司", "總公司", "本社")
# 名称里认「总公司」只认明确的写法：「HQ」「本社」会出现在普通商号里，名称上不算
_NAME_HEAD_OFFICE_WORDS = ("สำนักงานใหญ่", "สนญ", "headoffice", "总公司", "總公司")

_NAME_KEYS = ("description", "name")
_NUMBER_KEYS = ("qty", "quantity", "unit_price", "price", "amount", "subtotal", "total", "discount", "discount_percent")
_CODE_KEYS = ("code", "barcode")


def _digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def branch_number(raw) -> str:
    """分店栏 → 5 位分店号（「18」「สาขาที่ 18」→ ``00018``；只写「สำนักงานใหญ่ / Head Office」→ ``00000``）。
    空、只有别的文字、数字超过 5 位 → 空串（= 没提供，不能当总店：连锁同税号多分店靠它区分）。"""
    text = str(raw or "").strip()
    lowered = text.casefold()
    if lowered and not re.search(r"\d", text) and any(word in lowered for word in HEAD_OFFICE_WORDS):
        return HEAD_OFFICE
    digits = _digits(text)
    if not digits or len(digits) > 5:
        return ""
    return digits.zfill(5)


def names_head_office(name) -> bool:
    """名称里明确写着总公司（「บมจ.… (สำนักงานใหญ่)」）。"""
    folded = str(name or "").casefold().replace(" ", "")
    return any(word in folded for word in _NAME_HEAD_OFFICE_WORDS)


_BRANCH_LABEL = re.compile(r"สาขาที่|สาขา|branch\s*no\.?|branch|no\.|#", re.IGNORECASE)


def branch_name(text) -> str:
    """分店原文里的名称部分（「02161 คลองสาม(ธัญบุรี)」→「คลองสาม(ธัญบุรี)」、「สาขา-ซอยประชุม」→「ซอยประชุม」）：去掉分店字样与号码；
    总公司、只有号码的给空。ERP 采购单「分支机构名称」用（主会话 12-14 定）。"""
    raw = str(text or "").strip()
    if not raw or any(word in raw.casefold().replace(" ", "") for word in _NAME_HEAD_OFFICE_WORDS):
        return ""
    rest = re.sub(r"^[\s\-:.,/]*\d+", " ", _BRANCH_LABEL.sub(" ", raw))  # 只去打头的分店号；地名里的数字（พระราม 2）留着
    return " ".join(rest.strip(" -:.,/").split()).strip(" -:.,/")


_NOISE = re.compile(r"[\s,%฿]")  # 千分位、百分号、泰铢符号（模型会把空行的折扣率写成「0.00%」，12-14 实测）


def _zero_or_blank(value) -> bool:
    if value in (None, ""):
        return True
    try:
        return Decimal(_NOISE.sub("", str(value)) or "0") == 0
    except (InvalidOperation, ValueError):
        return False


def blank_line(item) -> bool:
    """全空的明细行：没有品名，数量、单价、金额（与折扣）都空或 0，品码空或全 0。有品名的 0 元行（赠品）不算。
    认识别标准格式（description / unit_price / amount）与 Cowork 明细（name / price / subtotal）两种键。"""
    if not isinstance(item, Mapping):
        return False
    if any(str(item.get(key) or "").strip() for key in _NAME_KEYS):
        return False
    if not all(_zero_or_blank(item.get(key)) for key in _NUMBER_KEYS):
        return False
    return not any(str(item.get(key) or "").strip().strip("0") for key in _CODE_KEYS)


def without_blank_lines(items):
    """去掉全空行后的明细（不是列表原样回）。"""
    if not isinstance(items, list):
        return items
    return [item for item in items if not blank_line(item)]


def fields_without_blank_lines(fields):
    """票面字段（Cowork 的 ``items``）去掉全空行后的副本；没有全空行原样回。推送入口用它，让明细闸、过账类型、要人选的项
    看到同一份明细（旧记录与其他识别路线里还带着全空行）。"""
    items = fields.get("items") if isinstance(fields, Mapping) else None
    kept = without_blank_lines(items)
    if not isinstance(items, list) or len(kept) == len(items):
        return fields
    return {**fields, "items": kept}


def _own(own_tax) -> str:
    own = _digits(own_tax)
    return own if len(own) == 13 and own != "0" * 13 else ""


def settle(doc, own_tax=None, own_name=None):
    """识别标准格式的一张单（``documents`` 里的一项）→ 规整后的副本（不改原件）。``own_tax`` / ``own_name``：本公司税号与
    主档名称（没有就不换本方名称）。见模块说明。"""
    if not isinstance(doc, Mapping):
        return doc
    out = dict(doc)
    own, name = _own(own_tax), " ".join(str(own_name or "").split())
    for side in ("seller", "buyer"):
        if own and name and _digits(out.get(f"{side}_tax")) == own:
            out[f"{side}_name"] = name
        raw = out.get(f"{side}_branch")
        # 票面分店原文另存、不归一（对方档按「税号 + 分店文字」区分同税号多档用，见对方档记号字段约定 12-14）；
        # 识别已给出原文时不覆盖。分店号字段语义不变（5 位或空）。
        if not str(out.get(f"{side}_branch_text") or "").strip():
            out[f"{side}_branch_text"] = str(raw or "").strip()
        number = branch_number(raw)
        if not number:
            if names_head_office(out.get(f"{side}_name")) or names_head_office(doc.get(f"{side}_name")):
                number = HEAD_OFFICE
        out[f"{side}_branch"] = number or None
    if isinstance(out.get("lines"), list):
        out["lines"] = without_blank_lines(out["lines"])
    return out


__all__ = ["HEAD_OFFICE", "HEAD_OFFICE_WORDS", "blank_line", "branch_name", "branch_number", "fields_without_blank_lines", "names_head_office",
           "settle", "without_blank_lines"]
