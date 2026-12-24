"""票面金额与税号的会计核对与修复（多产品共用，ADR-0012 / ADR-013）。

纯函数：只依赖标准库，不依赖 Frappe、HTTP 或任何产品 App。原在 ERP `recognition.checks`，2026-09-27 搬到共用层
给 Cowork 一起用（用户：「搬到共用层」）；数值与容差照抄旧线上 `pearnly-app@ec2e5c95` 的发票闸
（`services/ocr/direct_read.py`、`sanity.py`、`services/erp/invoice_amounts.py`）。

问题代码（`printed_issues` / `computed_issues` 返回）给人看的话由各产品自己写：
total_missing、printed_math、computed_total、computed_vat、negative、same_tax_id、tax_id_checksum、vat_ratio、
line_sum、total_below_line。
"""
import re
from decimal import Decimal, InvalidOperation

TOLERANCE = Decimal("0.5")
VAT_RATE = Decimal("0.07")
RELATIVE = Decimal("0.02")

# 折扣 / 优惠券印成一行（「ส่วนลด…」）：不是商品，并进整单折扣（采购、销售共用；语料实测：被记成正数商品多算，
# 或与整单折扣重复扣）。
DISCOUNT_LINE = re.compile(r"^\s*(ส่วนลด|ลดราคา|คูปอง|discount\b|disc\.|coupon\b)", re.IGNORECASE)


def is_discount_line(description, *amounts) -> bool:
    """这一行是折扣行：名称是折扣 / 优惠券，或金额 / 单价印成负数。"""
    if DISCOUNT_LINE.match(str(description or "")):
        return True
    return any((money(value) or 0) < 0 for value in amounts)


def money(value):
    """票面金额 → Decimal；会计写法的括号「(183.82)」是负数（贷项通知单常见，语料实测读不出合计）。"""
    if value in (None, ""):
        return None
    text = str(value).replace(",", "").replace("฿", "").strip()
    negative = text.startswith("(") and text.endswith(")")
    try:
        amount = Decimal(text.strip("()").strip())
    except (InvalidOperation, ValueError):
        return None
    return -amount if negative else amount


_BAHT = frozenset({"", "THB", "BAHT", "บาท", "฿"})


def with_missed_vat(doc) -> dict:
    """税额栏没读到、票面的税前（扣掉折扣后）与总额恰好差 7%（差不过 0.02）的：税额就是那个差额，补上（12-24 D-51：原来当成没有税，
    把 7 铢并进成本）。只认算得准的这一种：读到 0、差得不是 7%、税前就是总额、只有总额、外币的都原样回——票上没有税的正式税票很多（房租、
    会计费、境外票），不能按 7% 拆。哪些票种能补由调用方定（`recognition_job.outcome`）。回新的一份，不改传进来的。"""
    if str(doc.get("vat") if doc.get("vat") is not None else "").strip() or str(doc.get("currency") or "").strip().upper() not in _BAHT:
        return dict(doc)
    base, total = number(doc.get("subtotal")), number(doc.get("total"))
    if base is None or total is None:
        return dict(doc)
    for net in (base, base - (number(doc.get("discount")) or 0)):  # 小计印的可能是折扣前，也可能是折扣后
        if net > 0 and total > net and abs(total - net - net * VAT_RATE) <= Decimal("0.02"):
            return {**doc, "vat": f"{total - net:.2f}"}
    return dict(doc)


_DECIMALS = re.compile(r"-?[\d,]+\.\d+")


def quantity(value) -> str:
    """数量给人看的写法：去掉小数末尾的 0（「3.00」→「3」、「1.50」→「1.5」，千分位照旧）；不是这种写法的原样。"""
    text = str(value if value is not None else "").strip()
    return text.rstrip("0").rstrip(".") if _DECIMALS.fullmatch(text) else text


# 识别读出的数字的各种写法（主会话 11-19：各入口处理不一，有几处静默变 0 或丢掉）：千分位逗号、币种（฿ / THB / บาท / Baht）、
# 百分号、各种空格、全角与印刷体减号、会计括号。只认这些写法，别的字照旧读不懂。
_UNITS = re.compile(r"(฿|บาท|\bTHB\b|\bBaht\b|%)", re.IGNORECASE)
_SPACES = re.compile(r"[\s\u00a0\u2000-\u200b\u202f\u3000]+")
_MINUS = str.maketrans({"\u2212": "-", "\uff0d": "-", "\u2012": "-", "\u2013": "-", "\uff0e": ".", "\uff0c": ","})


def number(value):
    """识别读出的一个数（金额、数量、税率、折扣）→ ``Decimal``；读不懂、空、不是有限数回 None（**不当 0**，调用方决定怎么报）。
    在 :func:`money` 之上多认 ``%``、``THB``、``บาท``、各种空格、全角 / 印刷体减号：「1,234.50」「฿100」「(183.82)」「3%」
    「1 234.50 บาท」「－50」都读得出。数字本身（int / float / Decimal）原样转。纯函数。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            found = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None
        return found if found.is_finite() else None
    text = _SPACES.sub("", _UNITS.sub("", str(value).translate(_MINUS)))
    if not text:
        return None
    found = money(text)
    return found if found is not None and found.is_finite() else None


# 票面上明写「没有」的记号（折扣格印「-」「n/a」等）：读得懂，就是 0，不是读不懂（09-26 口径：折扣印 n/a 当 0）
NOTHING = frozenset(("-", "--", "–", "—", "n/a", "na", "none", "nil", "ไม่มี"))


def nothing(value) -> bool:
    return isinstance(value, str) and value.strip().lower() in NOTHING


def tidy(row, amounts=(), rates=()):
    """识别结果一行（单头或明细）的数字规整成纯数字：``amounts`` 里的键读得懂就换成数，**读不懂原样留着**（让入账时的严格校验
    报错，不静默当 0）；``rates`` 里的键（税率等可以按默认算的）读得懂换成数，读不懂去掉这个键（入账按默认算）。百分比折扣
    「20%」这类带 ``%`` 的金额字段原样留给调用方按行金额折算；明写「没有」的记号（:data:`NOTHING`）是 0。回新的 dict，
    不改原来的。纯函数。"""
    out = dict(row or {})
    for key in amounts:
        raw = out.get(key)
        if raw in (None, "") or (isinstance(raw, str) and raw.strip().endswith("%")):
            continue
        if nothing(raw):
            out[key] = 0.0
            continue
        found = number(raw)
        if found is not None:
            out[key] = float(found)
    for key in rates:
        raw = out.get(key)
        if raw in (None, ""):
            continue
        found = number(raw)
        if found is None:
            out.pop(key)
        else:
            out[key] = float(found)
    return out


def blank(row, keys=()):
    """给网页表单的那一份（主会话 11-19）：``keys`` 里读不懂的数（不是空、不是「没有」记号、:func:`number` 读不出）换成 None——
    网页那一格空着、入账前必须填（原生必填），不让 Frappe 数字控件把它显示成 0 被不知不觉提交。百分比写法留给调用方。回新的 dict。"""
    out = dict(row or {})
    for key in keys:
        raw = out.get(key)
        if isinstance(raw, str) and raw.strip() and not raw.strip().endswith("%") and not nothing(raw) and number(raw) is None:
            out[key] = None
    return out


# 泰国预扣税常用税率（%）：票面只印了扣税后的实付额时，按这几档反推（`withholding_rate`）。
WHT_RATES = (Decimal(1), Decimal("1.5"), Decimal(2), Decimal(3), Decimal(5), Decimal(10), Decimal(15))


def withholding_rate(base, vat, total, wht_amount=None):
    """票面「合计」是扣了预扣税后的实付额：基数 + VAT − 基数 × 税率 = 合计。印了预扣税额就按它算，
    否则只在某一档常用税率使等式正好成立时才认（语料实测：3% 服务费票没读出预扣税，合计对不上）。"""
    base, vat, total = money(base), money(vat) or Decimal(0), money(total)
    if base is None or total is None or base <= 0:
        return None
    if abs(base + vat - total) <= Decimal("0.01"):
        # 不扣预扣税就已经平了：不猜（语料 v2_006：5% 折扣与 5% 预扣算式凑巧相同）。
        return None
    printed = money(wht_amount)
    if printed and printed > 0:
        candidates = [rate for rate in WHT_RATES if abs(base * rate / 100 - printed) <= Decimal("0.01")]
    else:
        candidates = [rate for rate in WHT_RATES if abs(base + vat - base * rate / 100 - total) <= Decimal("0.01")]
    return candidates[0] if len(candidates) == 1 else None


def digits(value) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def repaired_tax_id(value):
    """读出 12 位数字的税号：开头的 0 丢了（票面 0105546015062 → 读成 105546015062，识别里很常见）。
    只在"前面补一个 0 后恰好通过 MOD-11 校验位"时补回，否则原样返回 —— 校验位把关，不会补出别人的号。
    全平台共用（Cowork 录入、推送，ERP 识别）；以前只在对账中心单独补过一次，录入这条路没有（2026-09-30）。"""
    if value is None:
        return value
    text = str(value).strip()
    raw = digits(text)
    if len(raw) != 12 or len(raw) != len(text):
        return value
    padded = "0" + raw
    total = sum(int(padded[i]) * (13 - i) for i in range(12))
    return padded if (11 - total % 11) % 10 == int(padded[12]) else value


def valid_tax_id(value) -> bool:
    """泰国 13 位税号的 MOD-11 校验位。"""
    raw = digits(value)
    if len(raw) != 13:
        return True  # 残缺/空由别的规则管，这里只判 13 位读错一位
    total = sum(int(raw[i]) * (13 - i) for i in range(12))
    return (11 - total % 11) % 10 == int(raw[12])


def _vat_ratio_ok(sub, vat, discount) -> bool:
    if vat is None or vat <= 0 or sub is None or sub <= 0:
        return True
    gross = sub * VAT_RATE
    net_sub = sub - (discount or 0)
    net = net_sub * VAT_RATE if net_sub > 0 else gross
    return min(abs(vat - gross), abs(vat - net)) <= max(TOLERANCE, min(gross, net) * RELATIVE)


def _vat_inclusive_lines(line_sum, sub, vat, total, discount) -> bool:
    if vat is None or vat <= 0 or total is None or total <= 0:
        return False
    tol = max(TOLERANCE, total * RELATIVE)
    return (abs(line_sum - total) <= tol and abs(sub - (discount or 0) + vat - total) <= tol
            and _vat_ratio_ok(sub, vat, discount))


def printed_issues(printed: dict, line_amounts: list, *, seller_tax=None, buyer_tax=None) -> list:
    """票面自身是否自洽（旧线上的硬闸）。`printed` 是票面印的 subtotal/discount/vat/total。"""
    sub, vat, total = money(printed.get("subtotal")), money(printed.get("vat")), money(printed.get("total"))
    discount = money(printed.get("discount")) or Decimal(0)
    issues = []
    if total is None:
        issues.append("total_missing")
    if any(value is not None and value < 0 for value in (sub, vat, total)):
        issues.append("negative")
    seller, buyer = digits(seller_tax), digits(buyer_tax)
    if seller and buyer and len(seller) >= 10 and seller == buyer:
        issues.append("same_tax_id")
    lines = [amount for amount in line_amounts if amount is not None]
    if total is not None and total > 0 and lines and not discount and total < max(lines) - TOLERANCE:
        issues.append("total_below_line")
    # 模型有时把票面的含税金额（如「รวมเป็นเงิน」）当成小计：小计 ≈ 合计、VAT ≈ 合计 × 7/107
    # 就是含税票面，本身是平的（09-26 实测两张采购票都这样误报过）。
    inclusive = (sub is not None and total is not None and vat is not None and total > 0
                 and abs(sub - discount - total) <= TOLERANCE
                 and abs(vat - total * VAT_RATE / (1 + VAT_RATE)) <= max(TOLERANCE, total * VAT_RATE * RELATIVE))
    if sub is not None and total is not None and sub > 0 and not inclusive:
        if vat is None:
            net = sub - discount
            expected = net * VAT_RATE
            if abs(total - net) > TOLERANCE and abs(total - net - expected) > max(TOLERANCE, expected * RELATIVE):
                issues.append("printed_math")
        elif min(abs(sub + vat - total), abs(sub - discount + vat - total)) > TOLERANCE \
                and withholding_rate(sub - discount, vat, total) is None:
            # 合计是扣了预扣税后的实付额（基数 + VAT − 基数 × 常用税率）也是平的，不算票面错。
            issues.append("printed_math")
    if not inclusive and not _vat_ratio_ok(sub, vat, discount):
        issues.append("vat_ratio")
    if any(not valid_tax_id(value) for value in (seller, buyer) if value):
        issues.append("tax_id_checksum")
    if sub is not None and sub > 0 and len(lines) >= 2 and not inclusive:
        line_sum, tol = sum(lines), max(TOLERANCE, sub * RELATIVE)
        after = line_sum - discount
        discounted_ok = discount and (abs(after - sub) <= tol or (total is not None and abs(after - total) <= max(tol, total * RELATIVE)))
        if line_sum > sub + tol and not discounted_ok and not _vat_inclusive_lines(line_sum, sub, vat, total, discount):
            issues.append("line_sum")
    return issues


def computed_issues(printed: dict, computed_total, computed_vat=None, net_payable=None) -> list:
    """按识别出的明细算出的合计 / VAT ≠ 票面（旧线上入账时的 422，这里提前）。

    VAT 也要比：09-26 实测一张含税票被读成「无 VAT」，合计照样对得上，入账却会少记 490.65 的税。"""
    issues = []
    total, computed, payable = money(printed.get("total")), money(computed_total), money(net_payable)
    # 票面「合计」可能印的是扣了预扣税后的实付额：和实付额对上也算对（语料实测：预扣税票每张都误报并白升级一次）。
    if total is not None and computed is not None and abs(total - computed) > TOLERANCE \
            and (payable is None or abs(total - payable) > TOLERANCE):
        issues.append("computed_total")
    vat, worked = money(printed.get("vat")), money(computed_vat)
    if vat is not None and worked is not None and abs(vat - worked) > max(TOLERANCE, vat * RELATIVE):
        issues.append("computed_vat")
    return issues


def vat_mode(printed: dict, line_sum, discount=0):
    """票面是含税价还是不含税价：旧线上入账时的判法（`services/erp/invoice_amounts.py:28-58`）——
    明细合计 − 折扣 等于票面合计就是含税，等于税前金额（合计 − VAT）就是不含税；都不等返回 None。

    09-26 实测：一张含税采购票两个模型都读成「无 VAT」，合计照样对，税却会少记。模型给的
    has_vat / price_mode 不可靠时，用票面自己的数字定。"""
    total, vat, lines = money(printed.get("total")), money(printed.get("vat")), money(line_sum)
    if total is None or lines is None or vat is None or vat <= 0:
        return None
    net = lines - (money(discount) or 0)
    if abs(net - total) <= TOLERANCE:
        return "inclusive"
    if abs(net - (total - vat)) <= TOLERANCE or withholding_rate(net, vat, total) is not None:
        return "exclusive"
    return None


def inferred_bill_discount(total, vat, subtotal, gross):
    """明细加起来（`gross`）比票面合计多出一截、又没读到整单折扣时，多出的就是整单折扣 —— 但只在票面 VAT
    能独立印证折后金额时才认（含税：VAT = 合计 × 7/107；不含税：VAT = 小计 × 7% 且小计 + VAT = 合计），
    不是硬凑合计。返回折扣额或 None。语料实测：Giffarine 税票把折扣 3,162 读成 0。"""
    total, vat, sub, gross = money(total), money(vat), money(subtotal), money(gross)
    if total is None or not vat or vat <= 0 or gross is None or gross <= total + TOLERANCE:
        return None
    if abs(vat - total * VAT_RATE / (1 + VAT_RATE)) <= TOLERANCE:
        return (gross - total).quantize(Decimal("0.01"))
    if sub is not None and gross > sub + TOLERANCE and abs(sub + vat - total) <= TOLERANCE \
            and abs(vat - sub * VAT_RATE) <= TOLERANCE:
        return (gross - sub).quantize(Decimal("0.01"))
    return None


# ── OCR 原文里的税号与金额：用来核对模型读数（ADR-013 第 4 条，每一处改动都要让检查问题变少才采用）──────────

TAX_IN_TEXT = re.compile(r"(?<!\d)(?:\d[\s-]?){12}\d(?!\d)")
AMOUNT_IN_TEXT = re.compile(r"(?<![\d.])\d{1,3}(?:,\d{3})*\.\d{2}(?!\d)|(?<![\d.,])\d+\.\d{2}(?!\d)")


def tax_ids_in_text(text) -> set:
    """原文里校验位合法的 13 位税号。"""
    return {t for t in (digits(m) for m in TAX_IN_TEXT.findall(str(text or ""))) if valid_tax_id(t)}


def amounts_in_text(text) -> set:
    """原文里带两位小数的金额。"""
    return {money(a) for a in AMOUNT_IN_TEXT.findall(str(text or ""))} - {None}


def differing_digits(a, b) -> int:
    """两个等长号码 / 金额有几位不同（长度不同视为很多位）。"""
    a, b = str(a), str(b)
    return sum(x != y for x, y in zip(a, b)) if len(a) == len(b) else max(len(a), len(b))


def nearest_tax_id(read, candidates, *, exclude=(), max_diff=2):
    """读到的税号校验位不过时，原文里只差 `max_diff` 位以内、且唯一的那个合法税号；找不到或不唯一返回 None。"""
    read = digits(read)
    near = [t for t in candidates if t not in exclude and differing_digits(t, read) <= max_diff]
    return near[0] if len(near) == 1 else None


def one_digit_amounts(value, amounts) -> list:
    """原文里与读数只差一位数字的金额（读错一位的候选）。"""
    value = money(value)
    if value is None:
        return []
    return [amount for amount in amounts if differing_digits(f"{amount:.2f}", f"{value:.2f}") == 1]
