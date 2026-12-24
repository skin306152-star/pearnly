"""一致性定向重读（纯计算，2026-12-14）：一份文件读完后，按「同一卖方多数票的共性」找出偏离的票，所在页单独重读。

来由：70 页油票（每页 1–3 张，同一油站开给同一公司）实测，Haiku 一次读几页时会整次调用漏掉买方税号（判成简易税票、进项不抵），
票号把字母读成数字或取成交易流水号；缩小每段页数、首读改 Opus 都不能稳定解决（记录 ``docs/work/2026-12-14-fix-ocr-segments.md``）。
同一文件里同一卖方的票，买方与票号版式通常一致，偏离多数的就是读错的嫌疑：

- 同一卖方（卖方税号数字相同）至少 ``MIN_GROUP`` 张；
- 多数（≥ ``MAJORITY``）票读出了同一个买方税号 → 买方空着的票可疑；
- 多数票号是同一版式（数字记作 9、字母记作 A）→ 版式不同的票可疑；
- 同一卖方开给同一买方税号的票够 ``MIN_GROUP`` 张、多数印着同一个客户编号（``buyer_customer_no``）→ 客户编号空着或不同的票可疑
  （对方档记号字段约定 12-14：同文件前后一致由识别负责；重读后仍不同就照实留着，不拿别的票的值补）。

可疑的票所在页单独重读，提示里说明同文件其他票的共性并给一个同卖方的票号样例；重读结果张数相同、合计相同、偏离消失才替换，
否则交 Opus 再读一次，仍不过就保留原读法、把可疑的栏记进 ``uncertain``（复核时标出，不当成读对了）。
不认得具体票种、不写死前缀或税号；不够 ``MIN_GROUP`` 张、没有多数共性的文件不触发（一页一张的普通文件不受影响）。

号段顺序（:func:`out_of_order`，2026-12-14 第三车实测加）：同一卖方、同一号段（票号去掉末尾那串数字后相同）至少 ``MIN_GROUP`` 张，
按（日期, 页, 读出次序）排好后多数（≥ ``MAJORITY``）的末尾序号递增 → 逆序的（最长递增子序列之外）与重号的票可疑，同样单独重读；
重读后顺序理顺才替换，不然把票号记为定不下来。70 页油票 4 遍：每遍改对 1–3 张、改错 0。
"""
import bisect
import collections
import datetime
import re

MIN_GROUP = 5
MAJORITY = 0.6


def _digits(value):
    return re.sub(r"\D", "", str(value or ""))


_STAMP = re.compile(r"(?=((?:20|25)\d{12}))")


def stamp(number):
    """单号里嵌着的「年月日时分秒」14 位（公历 20xx 或佛历 25xx）；没有回空。正常的税票号不会精确到秒，收银机的交易流水号才会。
    「日期 + 6 位流水」（``RC20261031000123``）的流水多半以 00 开头，看着像零点几分：零点的不算。"""
    for text in _STAMP.findall(re.sub(r"\s", "", str(number or ""))):
        year = int(text[:4]) - (543 if text.startswith("25") else 0)
        try:
            moment = datetime.datetime(year, *(int(text[at:at + 2]) for at in range(4, 14, 2)))
        except ValueError:
            continue
        if moment.hour:
            return text
    return ""


def shape(number):
    """票号版式：一串数字记作 9、每个字母记作 A，其余照原样（``TI52F-2611-000154`` → ``AA9A-9-9``）。数字串不看位数
    （``N9`` 与 ``N10`` 同版式），字母读成数字（``TI`` → ``T1``）或换成别的号码（交易流水号）才算偏离。"""
    return re.sub(r"[^\W\d_]", "A", re.sub(r"\d+", "9", str(number or "").strip()))


def _customer_no(value):
    return re.sub(r"\s+", "", str(value or ""))


def _customers(docs):
    """同一卖方的票里，每个买方税号（够 ``MIN_GROUP`` 张）多数印着的客户编号：``{买方税号: 客户编号}``。"""
    by_buyer = collections.defaultdict(list)
    for doc in docs:
        if _digits(doc.get("buyer_tax")):
            by_buyer[_digits(doc.get("buyer_tax"))].append(_customer_no(doc.get("buyer_customer_no")))
    out = {}
    for buyer, numbers in by_buyer.items():
        if len(numbers) < MIN_GROUP:
            continue
        number, count = collections.Counter(n for n in numbers if n).most_common(1)[0] if any(numbers) else (None, 0)
        if number and count >= MAJORITY * len(numbers):
            out[buyer] = number
    return out


def norms(documents):
    """每个卖方（够 ``MIN_GROUP`` 张的）的共性：``{卖方税号: {"buyer": 多数买方税号或 None, "shape": 多数票号版式或 None,
    "example": 一个符合多数版式的票号, "customers": {买方税号: 多数客户编号}}}``。"""
    groups = collections.defaultdict(list)
    for doc in documents or []:
        seller = _digits(doc.get("seller_tax"))
        if seller:
            groups[seller].append(doc)
    out = {}
    for seller, docs in groups.items():
        if len(docs) < MIN_GROUP:
            continue
        buyers = collections.Counter(_digits(d.get("buyer_tax")) for d in docs if _digits(d.get("buyer_tax")))
        # 像交易流水号的（:func:`stamp`）不当共性：一叠票多数读成流水号时，读对的那几张才不会被当成偏离、改回去
        shapes = collections.Counter(shape(d.get("invoice_number")) for d in docs
                                     if d.get("invoice_number") and not stamp(d.get("invoice_number")))
        buyer, buyer_n = buyers.most_common(1)[0] if buyers else (None, 0)
        form, form_n = shapes.most_common(1)[0] if shapes else (None, 0)
        form = form if form_n >= MAJORITY * len(docs) else None
        out[seller] = {"buyer": buyer if buyer_n >= MAJORITY * len(docs) else None, "shape": form,
                       "example": next((d.get("invoice_number") for d in docs if form and shape(d.get("invoice_number")) == form), None),
                       "customers": _customers(docs)}
    return out


def deviations(doc, rules):
    """这张票偏离同卖方共性的栏：``buyer_tax``（多数有买方、这张空着）、``invoice_number``（版式不同）、
    ``buyer_customer_no``（同买方多数印着的客户编号、这张空着或不同）。"""
    rule = rules.get(_digits(doc.get("seller_tax")))
    if not rule:
        return []
    out = []
    if rule["buyer"] and not _digits(doc.get("buyer_tax")):
        out.append("buyer_tax")
    if rule["shape"] and shape(doc.get("invoice_number")) != rule["shape"]:
        out.append("invoice_number")
    customer = (rule.get("customers") or {}).get(_digits(doc.get("buyer_tax")))
    if customer and _customer_no(doc.get("buyer_customer_no")) != customer:
        out.append("buyer_customer_no")
    return out

_SERIAL = re.compile(r"^(.*?)(\d+)\s*$")


def _serial(number):
    match = _SERIAL.match(str(number or ""))
    return (match.group(1), int(match.group(2))) if match else (None, None)


def _rising(values):
    """最长非降子序列的下标集合。"""
    tails, ends, back = [], [], [-1] * len(values)
    for i, value in enumerate(values):
        k = bisect.bisect_right(tails, value)
        if k == len(tails):
            tails.append(value)
            ends.append(i)
        else:
            tails[k], ends[k] = value, i
        back[i] = ends[k - 1] if k else -1
    keep, i = set(), ends[-1] if ends else -1
    while i >= 0:
        keep.add(i)
        i = back[i]
    return keep


def out_of_order(documents):
    """号段顺序不对的票（下标集合）：同卖方同号段够 ``MIN_GROUP`` 张、多数按日期递增时，逆序与重号的票。"""
    groups = collections.defaultdict(list)
    for i, doc in enumerate(documents or []):
        prefix, _number = _serial(doc.get("invoice_number"))
        seller = _digits(doc.get("seller_tax"))
        if prefix is not None and seller and str(doc.get("date") or "").strip():  # 没读到日期的排不进先后，不参加
            groups[(seller, prefix)].append(i)
    out = set()
    for idx in groups.values():
        if len(idx) < MIN_GROUP:
            continue
        idx.sort(key=lambda i: (str(documents[i].get("date") or ""), documents[i].get("page") or 0, i))
        values = [_serial(documents[i].get("invoice_number"))[1] for i in idx]
        keep = _rising(values)
        if len(keep) < MAJORITY * len(idx):
            continue  # 这一组本来就不按顺序：不校验
        repeated = {v for v, n in collections.Counter(values).items() if n > 1}
        out |= {i for k, i in enumerate(idx) if k not in keep or values[k] in repeated}
    return out


def suspect_pages(documents, rules):
    """有偏离的票所在的页（升序）。"""
    return sorted({doc["page"] for doc in documents or [] if type(doc.get("page")) is int and deviations(doc, rules)})


def hint(rules, documents, page):
    """单独重读这一页时附在读法后面的提示（只说同文件其他票的共性，不替模型填值）。"""
    sellers = {_digits(d.get("seller_tax")) for d in documents if d.get("page") == page}
    example = next((rules[s]["example"] for s in sellers if s in rules and rules[s]["example"]), None)
    parts = ["Other documents from the same seller in this file print the buyer's name and tax ID"]
    if example:
        parts.append(f"and their tax invoice number looks like {example}")
    customer = any((rules.get(s) or {}).get("customers") for s in sellers)
    if customer:
        parts.append("and a customer number")
    return (" ".join(parts) + ". On this page read, for every document, the buyer name and buyer tax ID exactly as printed, "
            + ("the buyer's customer number (รหัสลูกค้า / Customer Code) exactly as printed or empty when this document does not "
               "print one, " if customer else "")
            + "and take the tax invoice number (เลขที่ใบกำกับภาษี / TAX INV No.) character by character, not a POS, transaction or "
            "receipt sequence number.")


def accept(old, new, rules):
    """重读结果能不能替换这一页原来的票：张数相同、合计（数字）相同、没有偏离，也没有多出像交易流水号的单号。"""
    if not new or len(new) != len(old):
        return False
    if sum(bool(stamp(d.get("invoice_number"))) for d in new) > sum(bool(stamp(d.get("invoice_number"))) for d in old):
        return False
    if sorted(_digits(d.get("total")) for d in new) != sorted(_digits(d.get("total")) for d in old):
        return False
    seller = next((d.get("seller_tax") for d in old if d.get("seller_tax")), None)
    return not any(deviations(dict(d, seller_tax=d.get("seller_tax") or seller), rules) for d in new)
