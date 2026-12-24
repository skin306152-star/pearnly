"""Express 账套里的收款 / 付款方式（ISRUN 的 ZR 收款、ZP 付款行）哪几种是真的进出银行的。纯规则，不依赖 Frappe、不做 IO。

收款（ERP `collection`）与「不是付现金的现购 / 现销用哪种付款方式」（`express_rules.push.pay_method`，12-24 D-56）同一份判法。

**收款类型只列「收钱」类**（主会话 11-11：靠 Express 自带属性判断，判不出的默认不列；11-12 按类放宽：以类型关联的科目是不是
银行存款为准，名称只作辅助）。一种 ZR 类型按下面的顺序判一次：

1. 名称（泰文 POSDES）含「ส่วนลดเงินสด」或英文名含 cash discount → **折扣**（不当收款方式列，只在「折扣」那一步用）；
2. 名称含「เช็ค」或英文名含 cheque → 支票，不列（本批不做支票；支票记进存款科目的也不列）；
3. 名称含「ภาษีถูกหัก」「หัก ณ ที่จ่าย」或英文名含 withholding → 预扣税，不列（预扣填 0）；
4. **转账**，列给收款员：
   - 新版 CC 报了科目类别（``account_class``，CC 按账套自身的科目表结构判，见 ``companion.payment_methods.account_classes``）：
     科目是银行存款类（``bank``）；或科目在现金与存款那一组里、不是现金科目也判不出存款（``cash_group``）而名称含「โอนเข้าบัญชี」。
     名称说转账、科目却在组外（例 GISP 的「เงินโอนเข้าบัญชี GIZE」记关联公司借款）→ 不列；
   - 老版 CC 没报类别（或这一种没有可用科目）：名称含「โอนเข้าบัญชี」，或关联了银行（SHORTNAM 指向 BKMAS）；
5. 名称含「เงินสด」且科目就是账套的现金科目（ISINFO.ACCNUM00）→ 现金，不另列（现金走「现金」那一格，写进抬头 CSHRCV）；
6. 其余（费用、坏账、借款、预收、礼券、信用卡、零用金、暂记……）→ 不列。

列给收款员的（转账、折扣）还要有科目（CC 按 ISRUN.ACCNUM01 / 关联银行 BKMAS.ACCNUM 解出，``account_issue`` 为空）；
没有科目或两处不一致 → 不列；前缀（PREFIX）重复的几种都不列（Express 里每种方式一行 ``CHQNUM = 前缀 + RE 号``，前缀就是
这种方式的身份；DOCCOD 不唯一，只作参考）；折扣类型多于一种 → 不给折扣。
"""
from __future__ import annotations

# 收款类型的结论
TRANSFER, DISCOUNT = "transfer", "discount"
CHEQUE, WITHHOLDING, CASH_BOX, NOT_MONEY = "cheque", "withholding", "cash_box", "not_money"
NO_ACCOUNT, ACCOUNT_CONFLICT, DUPLICATE_PREFIX, DISCOUNT_SEVERAL = (
    "no_account", "account_conflict", "duplicate_prefix", "discount_several")

DISCOUNT_WORDS = ("ส่วนลดเงินสด",)
DISCOUNT_WORDS_EN = ("cash discount",)
CHEQUE_WORDS = ("เช็ค",)
CHEQUE_WORDS_EN = ("cheque",)
WITHHOLDING_WORDS = ("ภาษีถูกหัก", "หัก ณ ที่จ่าย")
WITHHOLDING_WORDS_EN = ("withholding",)
TRANSFER_WORDS = ("โอนเข้าบัญชี",)
CASH_WORDS = ("เงินสด",)
# 新版 CC 报的科目类别（与 ``companion.payment_methods.ACCOUNT_CLASSES`` 同值，契约测试守住）：银行存款、现金与存款那一组里的其他科目、
# 现金科目、组外
ACCOUNT_BANK = "bank"
ACCOUNT_CASH_GROUP = "cash_group"
ACCOUNT_CASH = "cash"
ACCOUNT_OTHER = "other"
ACCOUNT_CLASSES = (ACCOUNT_BANK, ACCOUNT_CASH_GROUP, ACCOUNT_CASH, ACCOUNT_OTHER)


def _has(value, words) -> bool:
    value = str(value or "")
    return any(word in value for word in words)


def _has_en(value, words) -> bool:
    value = str(value or "").lower()
    return any(word in value for word in words)


def _transfer(row, name) -> bool:
    """是不是转账（规则第 4 条）：报了科目类别按类别（名称只作辅助），没报照名称与关联银行。"""
    klass = str(row.get("account_class") or "").strip()
    if klass in ACCOUNT_CLASSES:
        return klass == ACCOUNT_BANK or (klass == ACCOUNT_CASH_GROUP and _has(name, TRANSFER_WORDS))
    return _has(name, TRANSFER_WORDS) or bool(str(row.get("bank") or "").strip())


def classify(row, cash_account="") -> dict:
    """一种 ZR 收款类型 → ``{"role": "transfer" | "discount" | "", "reason": 不列的原因码}``（规则见模块说明）。"""
    name, name_en = row.get("name"), row.get("name_en")
    if _has(name, DISCOUNT_WORDS) or _has_en(name_en, DISCOUNT_WORDS_EN):
        role = DISCOUNT
    elif _has(name, CHEQUE_WORDS) or _has_en(name_en, CHEQUE_WORDS_EN):
        return {"role": "", "reason": CHEQUE}
    elif _has(name, WITHHOLDING_WORDS) or _has_en(name_en, WITHHOLDING_WORDS_EN):
        return {"role": "", "reason": WITHHOLDING}
    elif _transfer(row, name):
        role = TRANSFER
    elif _has(name, CASH_WORDS) and str(row.get("account") or "").strip() and \
            str(row.get("account") or "").strip() == str(cash_account or "").strip():
        return {"role": "", "reason": CASH_BOX}
    else:
        return {"role": "", "reason": NOT_MONEY}
    issue = str(row.get("account_issue") or "").strip()
    if issue == "conflict":
        return {"role": "", "reason": ACCOUNT_CONFLICT}
    if issue or not str(row.get("account") or "").strip():
        return {"role": "", "reason": NO_ACCOUNT}
    return {"role": role, "reason": ""}


def catalog(receipt_types, cash_account="") -> dict:
    """这本账套给收款员的收款方式：``{"cash": 能不能收现金, "transfers": [...], "discount": 折扣那种或 None,
    "excluded": [{prefix, code, name, reason}]}``。每种 ``{code, prefix, name, name_en, account}``。"""
    rows = [row for row in receipt_types or [] if isinstance(row, dict) and str(row.get("prefix") or "").strip()]
    judged = []
    for row in rows:
        verdict = classify(row, cash_account)
        judged.append(({"code": str(row.get("code") or "").strip(), "prefix": str(row.get("prefix") or "").strip(),
                        "name": str(row.get("name") or "").strip(), "name_en": str(row.get("name_en") or "").strip(),
                        "account": str(row.get("account") or "").strip(),
                        "bank_account": row.get("bank_account") if isinstance(row.get("bank_account"), dict) else None,
                        "uses": _uses(row.get("uses"))}, verdict))
    counts = {}
    for item, _verdict in judged:
        counts[item["prefix"]] = counts.get(item["prefix"], 0) + 1
    transfers, discounts, excluded = [], [], []
    for item, verdict in judged:
        reason = verdict["reason"] or (DUPLICATE_PREFIX if counts[item["prefix"]] > 1 else "")
        if reason:
            excluded.append({**item, "reason": reason})
        elif verdict["role"] == TRANSFER:
            transfers.append(item)
        else:
            discounts.append(item)
    if len(discounts) > 1:
        excluded.extend({**item, "reason": DISCOUNT_SEVERAL} for item in discounts)
        discounts = []
    return {"cash": bool(str(cash_account or "").strip()), "transfers": transfers,
            "discount": discounts[0] if discounts else None, "excluded": excluded}


def _uses(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def account_label(item) -> str:
    """收款员选方式时看到的名字：方式进的银行户头「简称（没有用户头名称）·账号末 4 位数字」，例「กรุงศรี ·3016」；CC 桌面版没报户头
    （旧版、方式没指户头）的照旧用方式名。户头字段见 `tests/test_companion_contract.py`（receipt_types[].bank_account，11-13）。"""
    found = item.get("bank_account") if isinstance(item.get("bank_account"), dict) else None
    if not found:
        return item.get("name") or item.get("prefix") or ""
    bank = " ".join(str(found.get("short") or "").split()) or " ".join(str(found.get("bank") or "").split())
    digits = "".join(ch for ch in str(found.get("number") or "") if ch.isdigit())[-4:]
    if not bank:
        return item.get("name") or item.get("prefix") or ""
    return f"{bank} ·{digits}" if digits else bank


def listed(transfers) -> list:
    """列给收款员选的转账方式（每种带 ``label``，:func:`account_label`）：两种以上方式进同一个户头的只列一种——这本账套原生收款单用得多的
    那种（``uses``），平了取编号小的。没报户头的照列。只影响列表；草稿里用了被收起的那种照样能写（规则按 :func:`catalog` 判）。"""
    keep = {}
    for item in transfers or []:
        code = str((item.get("bank_account") or {}).get("code") or "") if isinstance(item.get("bank_account"), dict) else ""
        if not code:
            continue
        best = keep.get(code)
        if best is None or (item.get("uses") or 0, _code_key(best["code"])) > (best.get("uses") or 0, _code_key(item["code"])):
            keep[code] = item
    out = []
    for item in transfers or []:
        code = str((item.get("bank_account") or {}).get("code") or "") if isinstance(item.get("bank_account"), dict) else ""
        if code and keep[code] is not item:
            continue
        out.append({**item, "label": account_label(item)})
    return out


def _code_key(code):
    text = str(code or "")
    return (0, int(text), text) if text.isdigit() else (1, 0, text)


__all__ = ["ACCOUNT_BANK", "ACCOUNT_CASH", "ACCOUNT_CASH_GROUP", "ACCOUNT_CLASSES", "ACCOUNT_CONFLICT", "ACCOUNT_OTHER", "CASH_BOX", "CHEQUE",
           "DISCOUNT", "DISCOUNT_SEVERAL", "DUPLICATE_PREFIX", "NOT_MONEY", "NO_ACCOUNT", "TRANSFER", "WITHHOLDING", "account_label", "catalog",
           "classify", "listed"]
