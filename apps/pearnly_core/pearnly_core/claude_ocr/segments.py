"""长文件分段读（纯计算，2026-11-03）：一次调用最多 ``engine.PAGES_PER_CALL`` 页，超过的文件按段读完再合并成一份结果。

分段不用固定重叠：下一段从「本段读出的最后一张单的起始页」开始重读，这张单的续页（不超过一段的页数）就和它的开头落在同一段里，
由模型按读法规则（跨页算一张、记在第一页）读成一张；本段里从那页起的单丢弃，以下一段为准。本段没有单、或所有单都从本段第一页
开始（一张单本身超过一段，或一张单后面跟附件页）时，下一段从本段末页的下一页开始，下一段第一页上同单号的单当续页并入。
每段至少往后推进一页，必定读完；送出的页数到 ``PAGE_BUDGET`` 还没读完时，没读到的页记进 ``pages_unread``，由产品标出
（Cowork 标「读不出」、ERP 整份拒收），不静默丢页。
不超过一段、一次读完的文件只有一段，结果与原来一次调用的完全相同（:func:`merge` 原样返回）。

逐页着落（2026-12-14，70 页油票漏 109 张）：
- 一次读法输出被截断时（``engine`` 不再为截断升级 Opus），结果带 ``pages_read``：只算到被截断那张票所在页之前，下一段从那页接着读；
  一页都没写完（单独一页就超过一次输出量）的页没有着落。
- 一段读法看完了的页里，最后一张票之后的页（含「单都从本段第一页开始」）只有在「一页一张」的文件里才当成续页 / 附件 / 空白
  跳过；这份文件出现过多票页后，这些页没有着落，从最后一张票的下一页接着读（12-14 线上那次最后一级读法正常结束、却只回了
  第一页的 2 张），文件末段同理（:func:`attributed`）。
结果闸：合并时逐页对账，不在任何一段读法范围里的页一律进 ``pages_unread``。

页内少票（2026-12-22，70 页油票 173 / 176）：一页印着三张、一次读法只交两张时，页有着落、上面几道都看不出来。读完后张数少于
这份文件多数页的页单独再读一次（:func:`recount`），多读出来的票补进来；定向重读（:func:`reconcile`）多读出来的同样补，
不再因为「张数不同」整页丢掉。

漏读买方（2026-12-23，一页三联的油票单独读 20 遍，5 遍漏买方、4 遍是整页全漏；同级再读一次 5 遍都补回）：靠买方定抵扣 / 定客户的票，
印了税额而买方全空的，那一页也在 :func:`recount` 里单独再读一次，读到了才补（:func:`fill_buyers`）；仍没有的照实留空，由产品问人。

单号读成交易流水号（2026-12-24 D-58，同一张三联油票 20 遍里 1 遍三张全错，同级再读一次三张都对）：单号里嵌着完整的「年月日时分秒」
（收银机流水号的样子，``consensus.stamp``），那一页同样在 :func:`recount` 里单独再读一次，有凭据才换（:func:`fix_numbers`）。
"""
import collections
import copy
import re

from pearnly_core.claude_ocr import consensus, engine, spec
from pearnly_core.tax_documents import claude_kinds, codes
from pearnly_core.tax_documents.amounts import money

# 24 段：一页一票时每段净推进 7 页，读得完 `originals.rules.MAX_PDF_PAGES`（128 页，12-03 由 16 段放宽）
MAX_SEGMENTS = 24
# 一份文件最多送出多少页（接着读、重读都算在内）：同原来 24 段 × 8 页。
PAGE_BUDGET = MAX_SEGMENTS * engine.PAGES_PER_CALL
_INDEX = re.compile(r"documents\[(\d+)\]")
# 续页并入时一起取续页的金额（合计印在最后一页）：与 ``engine.AMOUNTS`` 同一组，明细另外接在后面。
_AMOUNTS = tuple(field for field in engine.AMOUNTS if field != "lines")


UNSETTLED = "unsettled"  # 票上定不下来的栏（见 :func:`unsettle`）


def last_page(first, total):
    return min(total, first + engine.PAGES_PER_CALL - 1)


def _starts(read, first, last):
    """这一段每张单在原文件里的起始页（模型给的页号超出本段的按本段第一页，同 Cowork 原来的口径）。"""
    out = []
    for doc in (read or {}).get("documents") or []:
        page = doc.get("page")
        out.append(first + page - 1 if type(page) is int and 1 <= page <= last - first + 1 else first)
    return out


def next_first(first, last, read, span=None):
    """下一段从哪一页开始（一定大于 ``first``）。``last`` 是这段有着落的最后一页（见 :func:`attributed`），``span`` 是这次读法
    实际看到的末页（默认同 ``last``）：着落之后的页上读出的单不算，下一段重读。"""
    starts = [start for start in _starts(read, first, span or last) if start <= last]
    begin = max(starts, default=first)
    return begin if begin > first else last + 1


def attributed(first, last, read, dense):
    """这段读法看完了 ``first``–``last`` 每一页时，有着落到哪一页（小于 ``first`` = 连第一页都没有着落）。
    「一页一张」的文件（到目前没出现过多票页、``dense`` 为假）：最后一张票之后的页当成续页 / 附件 / 空白，与原来一样。
    多票页的文件里读法会整页漏读（12-14 线上 Opus 只回第一页；回放金标 6701664 实测 Haiku 整页漏掉第 1 页三张小票）：
    只认从 ``first`` 起连续有票开始的页，第一张没有票的页及之后的页没有着落，由下一次读法（必要时单独读这一页）确认。
    一张都没读出的读法看完了的页都有着落（空白页、封面、非票据）。"""
    starts = set(_starts(read, first, last))
    if not dense or not starts:  # 看完了几页、一张都没有（空白页、非票据）：漏读的样子是交了前面几张就停，不会一张都不交
        return last
    page = first
    while page <= last and page in starts:
        page += 1
    return page - 1


def _dense(read, first, last):
    starts = _starts(read, first, last)
    return any(starts.count(page) >= 2 for page in set(starts))


def _number(doc):
    return re.sub(r"\s", "", str(doc.get("invoice_number") or "")).upper()


def _line_key(line):
    return tuple(re.sub(r"\s", "", str(line.get(field) or "")) for field in ("description", "qty", "unit_price", "amount"))


def _new_lines(have, more):
    """续页的行里前一次读法已经读过的开头那几行（与已有明细末尾逐行相同的最长一段）去掉，只留之后的。"""
    keys, extra = [_line_key(line) for line in have], [_line_key(line) for line in more]
    for size in range(min(len(keys), len(extra)), 0, -1):
        if keys[-size:] == extra[:size]:
            return list(more[size:])
    return list(more)


def _continue(target, more, seen=0, first=0):
    """一张单的续页（下一段第一页上读出的同单号的单）并入：明细接在后面；续页印了合计就用续页的金额；其余空着的字段补上。
    ``seen``：这张单的明细已经读到第几页（读它的那次读法实际看到的末页）；``first``：续页从第几页起。
    多票页的文件里一段读法只认到前几页，看过的后几页下一段会重读（``attributed``），那几页的行前一次多半已经读进这张单
    （12-14 核查：10 页长单的第 10 页读了两遍）。续页从看过的页起时，开头与已有明细末尾逐行相同的那一段不再接；对不上就照接
    ——那几页不被信任正是因为读法可能整页漏读，不能整段跳过。"""
    lines = list(more.get("lines") or [])
    if seen >= first:
        lines = _new_lines(target.get("lines") or [], lines)
    target["lines"] = list(target.get("lines") or []) + lines
    if more.get("total") not in (None, ""):
        for field in _AMOUNTS:
            target[field] = copy.deepcopy(more.get(field))
    for field, value in more.items():
        if field not in ("page", "lines", *_AMOUNTS) and target.get(field) in (None, "") and value not in (None, ""):
            target[field] = copy.deepcopy(value)
    if more.get(spec.CANCELLED) is True:
        target[spec.CANCELLED] = True  # 哪一页印着作废，整张都算（只让自动推送停下，不丢票）


def _renumber(texts, mapping):
    """``documents[i]`` 按合并后的序号改写；指向丢掉的单的那条去掉。"""
    out = []
    for text in texts or []:
        found = [int(i) for i in _INDEX.findall(str(text))]
        if any(mapping.get(i) is None for i in found):
            continue
        out.append(_INDEX.sub(lambda m: f"documents[{mapping[int(m.group(1))]}]", str(text)))
    return out


def uncovered(parts, total):
    """结果闸：不在任何一段读法范围里的页（每段管到下一段的首页之前，最后一段管到末页）。"""
    covered = set()
    for index, (first, last, _outcome) in enumerate(parts):
        cut = parts[index + 1][0] if index + 1 < len(parts) else last + 1
        covered.update(range(first, min(last + 1, cut)))
    return [page for page in range(1, total + 1) if page not in covered]


def merge(parts, total, unread=(), spent=()):
    """``parts``：按顺序的 ``[(首页, 末页, 这段的结果)]``（结果同 ``engine.run``）→ 整份的结果，形状同 ``engine.run``，
    另加 ``page_total``，没读到的页在 ``pages_unread``（含逐页对账没有着落的页）。只有一段且读完了的原样返回。
    有一段读不出（read 为 None）整份读不出。``spent``：没进合并的调用（一页都没写完的段），只算费用、耗时与调用明细。"""
    unread = sorted(set(unread) | set(uncovered(parts, total)))
    if len(parts) == 1 and not unread and not spent:
        return parts[0][2]
    outcomes = [outcome for _first, _last, outcome in parts]
    stages = []
    for first, last, outcome in [*parts, *spent]:
        stages += [dict(stage, pages=[first, last]) for stage in outcome.get("stages") or []]
    spent = outcomes + [outcome for _first, _last, outcome in spent]
    result = {"stages": stages, "escalated": any(o.get("escalated") for o in outcomes),
              "usd": round(sum(o.get("usd") or 0 for o in spent), 6),
              "seconds": round(sum(o.get("seconds") or 0 for o in spent), 2), "page_total": total,
              "where": "+".join(dict.fromkeys(str(o.get("where")) for o in outcomes if o.get("where")))}
    reads = [outcome.get("read") for outcome in outcomes]
    if any(read is None for read in reads):
        return {**result, "read": None, "why": ["no_result"], "pages_unread": list(unread)}
    lead = next((read for read in reads if read.get("entry") == "enter"), reads[0])
    merged = {"doc_kind": lead.get("doc_kind"), "entry": lead.get("entry"), "copy_marking": lead.get("copy_marking"),
              "documents": [], "uncertain": []}
    why, why_after, settled = [], [], []
    carry = []  # 上一段从第一页开始的单（可能延续到这一段）：(合并后的序号, 单号)
    seen = {}  # 合并后的序号 → 这张单的明细已经读到第几页（读它的那次读法实际看到的末页）
    for index, (first, last, outcome) in enumerate(parts):
        read = outcome["read"]
        span = outcome.get("call_last") or last
        starts = _starts(read, first, span)  # 按这次读法实际看到的页算起始页
        cut = parts[index + 1][0] if index + 1 < len(parts) else last + 1  # 着落之后的页上的单不算（下一段重读或标出）
        top = max((start for start in starts if start < cut), default=first)  # 本段最后一张留下的单的起始页：可能延续到下一段
        mapping, opened = {}, []
        for local, (doc, start) in enumerate(zip(read.get("documents") or [], starts)):
            if start >= cut:
                mapping[local] = None  # 下一段从这页起重读，以下一段的为准
                continue
            joined = next((at for at, number in carry if start == first and _number(doc) and number == _number(doc)), None)
            if joined is not None:
                _continue(merged["documents"][joined], doc, seen.get(joined, 0), first)
                seen[joined] = max(seen.get(joined, 0), span)
                mapping[local] = joined
                if start == top:
                    opened.append((joined, _number(doc)))  # 还可能接着延续到再下一段
                continue
            doc = copy.deepcopy(doc)
            doc["page"] = start
            mapping[local] = len(merged["documents"])
            seen[mapping[local]] = span
            merged["documents"].append(doc)
            if start == top:
                opened.append((mapping[local], _number(doc)))
        carry = opened if cut == last + 1 else []
        merged["uncertain"] += _renumber(read.get("uncertain"), mapping)
        why += _renumber(outcome.get("why"), mapping)
        why_after += _renumber(outcome.get("why_after"), mapping)
        settled += _renumber(outcome.get("settled"), mapping)
    if unread:
        why.append(f"pages {unread[0]}-{unread[-1]} were not read (segment limit)" if unread == list(range(unread[0], unread[-1] + 1))
                   else f"pages {', '.join(map(str, unread))} were not read")
    result.update(read=merged, why=why, pages_unread=list(unread))
    if any("settled" in o for o in outcomes):
        result.update(settled=settled, why_after=why_after)
    return result


def read_all(total, read_part, on_pages=None, own_tax=None):
    """按段读完一份 ``total`` 页的文件：``read_part(首页, 末页)`` → 这一段的结果（同 ``engine.run``）。
    ``own_tax``：本公司税号，给了才查漏读的买方（:func:`buyer_pages`）。
    第一段的末页由 ``total`` 定；``total`` 事先不知道时（原件在甲骨文）传 ``None``，第一段的结果里带 ``page_total``。
    ``on_pages(已读完几页, 共几页)``：每段读完报一次真实进度（下一段从第 N 页重读时前 N−1 页已读完；读完 = 共几页），
    只作展示，出错不影响读（2026-11-06：代录卡片识别期间一直「0 / 12 页」）。只有一段的文件读完才报。
    各页都读完以后的逐页重读（:func:`recount`、:func:`reconcile`，连着数）另带 ``checking=(已重读几页, 共几页)`` 报（12-20 线上：70 页油票最后一段
    读完没报、之后重读约 9 分钟也没报，页面一直停在 63/70）。"""
    parts, spent, first, unread, sent, dense, alone = [], [], 1, [], 0, False, False
    while True:
        last = first if alone else last_page(first, total) if total else engine.PAGES_PER_CALL
        alone = False
        if sent + last - first + 1 > PAGE_BUDGET:
            # 读到的单都留下，之后没着落的页标出
            unread = list(range(max(first, parts[-1][1] + 1 if parts else 1), total + 1))
            break
        outcome = read_part(first, last)
        sent += last - first + 1
        if total is None:
            total = int(outcome.get("page_total") or 0) or last
            last = last_page(first, total)
        read, done = outcome.get("read"), outcome.get("pages_read")
        short = read is not None and type(done) is int and done < last - first + 1
        if short:
            if done <= 0:  # 单独这一页就超过一次输出量：这页没有着落（前一段读到过它的除外），往下读
                spent.append((first, last, outcome))
                first += 1
                if first > total:
                    break
                continue
            last = first + done - 1  # 截断：只算到被截断那页之前，下一段从那页接着读（之前的票都写完了，不重读）
        span = last
        if read is not None:
            dense = dense or _dense(read, first, last)
            upto = attributed(first, last, read, dense)
            if upto < first and last > first:  # 连第一页都没有着落：单独读这一页确认（这次的票由之后的段重读）
                spent.append((first, last, outcome))
                alone = True
                continue
            last = max(upto, first)  # 单独读一页还是没有票：这页是空白 / 续页，有着落
            if last < span:
                outcome = dict(outcome, call_last=span)
        parts.append((first, last, outcome))
        if read is None:
            break
        if last >= total:
            _report(on_pages, total, total)
            break
        first = last + 1 if short and last == span else next_first(first, last, read, outcome.get("call_last"))
        _report(on_pages, first - 1, total)
    checking = _Checking(on_pages, total)
    return reconcile(recount(merge(parts, total, unread, spent), read_part, checking, own_tax), read_part, checking)


def short_pages(documents):
    """张数少于这份文件多数页的页（升序）：``[(页, 读出几张)]``。多数页不到两张（一页一张的普通文件）不算。并列取大的。"""
    counts = collections.Counter(doc.get("page") for doc in documents or [] if type(doc.get("page")) is int)
    if len(counts) < 2:
        return []
    sizes = collections.Counter(counts.values())
    usual = max(sizes, key=lambda size: (sizes[size], size))
    return sorted((page, n) for page, n in counts.items() if n < usual) if usual >= 2 else []


def missed(old, new, others):
    """单独读一页比原来多读出的票：``[(插在原来第几张之后, 票)]``；认不准时回空（原读法不动）。
    原来的每一张都要在新读法里找得到（先按票号，再按合计），剩下的才是漏掉的；漏掉的要有票号与合计，票号在整份文件里没出现过
    （``others`` = 别的页的票号）、卖方与这一页的一致，免得把同一张票的另一联、流水号当成新的一张。"""
    left = list(enumerate(new))
    where = {}  # 新读法的次序 → 原来第几张
    for same in (_number, lambda doc: consensus._digits(doc.get("total"))):
        for i, doc in enumerate(old):
            if i in where.values() or not same(doc):
                continue
            hit = next((k for k, other in left if same(other) == same(doc)), None)
            if hit is not None:
                where[hit] = i
                left = [(k, other) for k, other in left if k != hit]
    if len(where) < len(old) or not left:
        return []
    known = {_number(doc) for doc in old} | set(others)
    sellers = {consensus._digits(doc.get("seller_tax")) for doc in old} - {""}
    out = []
    for k, doc in left:
        number, seller = _number(doc), consensus._digits(doc.get("seller_tax"))
        if not number or number in known or not consensus._digits(doc.get("total")) or (sellers and seller not in sellers):
            return []
        known.add(number)
        out.append((max((i for at, i in where.items() if at < k), default=-1), doc))
    return out


# 采购：买方定抵不抵进项的种类（按完整税票记的，加上靠买方分完整 / 简易的油票）；普通收据、转账、订单、减项单不靠买方
BUYER_KINDS = frozenset(kind for kind, code in claude_kinds.TYPES.items() if code == codes.TAX_INVOICE) | {"fuel_receipt"}
# 销售：只有完整税票必须写明客户；收据兼税票开给散客、不印客户很常见（12-23 语料：一家店 57 张），再读是白读
CUSTOMER_KINDS = frozenset({"tax_invoice"})
BUYER_MISSES = 3  # 同一卖方连着几页再读都没读到买方，就当这家的票本来没印，后面的页不再读（一大叠小票逐页再读要几分钟）
_BUYER = ("buyer_tax", "buyer_name", "buyer_branch", "buyer_branch_text", "buyer_address", "buyer_customer_no")


def _buyerless(doc):
    """买方一栏都没读到（读到名称、没有税号的是票面就这么印的，不算漏）。"""
    return not any(str(doc.get(field) or "").strip() for field in ("buyer_tax", "buyer_name"))


def buyer_pages(read, own_tax):
    """漏读买方的嫌疑页：``{页: 这页缺买方的卖方税号}``，按页升序。要同时成立：种类靠买方（采购 :data:`BUYER_KINDS`、本公司开出的
    :data:`CUSTOMER_KINDS`）、印了税额、卖方税号齐全、买方税号与名称都空、本公司税号也没出现在这张票别的栏里。
    没给本公司税号的不查（分不清采购还是销售）。"""
    own, kind, out = consensus._digits(own_tax), (read or {}).get("doc_kind"), {}
    if len(own) != 13 or own == "0" * 13 or kind not in BUYER_KINDS:
        return out
    for doc in read.get("documents") or []:
        seller = consensus._digits(doc.get("seller_tax"))
        if (type(doc.get("page")) is int and len(seller) == 13 and (seller != own or kind in CUSTOMER_KINDS) and _buyerless(doc)
                and (money(doc.get("vat")) or 0) > 0 and not claude_kinds.own_buyer(doc, own)):
            out.setdefault(doc["page"], set()).add(seller)
    return dict(sorted(out.items()))


def fill_buyers(old, new, own_tax):
    """单独再读一次的 ``new`` 里同一张票读到了买方的，把买方几栏补给 ``old``；别的栏、已经有买方的票都不动。→ 新的一份 ``old``。
    采购的买方必须就是本公司税号；本公司开出的票，买方是别家（有名称，或有 13 位税号）才算。
    同一张 = 两次的合计按次序逐张相同，或票号 / 合计在两边都只有一张；对不准的不补。"""
    own, total = consensus._digits(own_tax), lambda doc: consensus._digits(doc.get("total"))
    in_order = len(old) == len(new) and all(total(a) and total(a) == total(b) for a, b in zip(old, new))

    def same(at, doc):
        if in_order:
            return new[at]
        for key in (_number, total):
            if key(doc) and sum(key(d) == key(doc) for d in old) == 1:
                hits = [d for d in new if key(d) == key(doc)]
                if len(hits) == 1:
                    return hits[0]
        return {}

    def usable(found, seller):
        buyer = consensus._digits(found.get("buyer_tax"))
        if seller != own:
            return buyer == own
        return buyer != own and (len(buyer) == 13 or bool(not buyer and str(found.get("buyer_name") or "").strip()))

    out = []
    for at, doc in enumerate(old):
        found = same(at, doc) if _buyerless(doc) else {}
        seller = consensus._digits(doc.get("seller_tax"))
        if found and usable(found, seller) and consensus._digits(found.get("seller_tax")) in ("", seller):
            doc = dict(doc, **{field: found[field] for field in _BUYER if found.get(field) and not doc.get(field)})
        out.append(doc)
    return out


NUMBER_KEPT = 3  # 同一卖方连着几页再读都读回原来那个单号，就当这家的单号本来就长这样，后面的页不再读（同 :data:`BUYER_MISSES`）
# 备注里紧挨着号码的字：交易流水号的说法，与「不是票号」的说法（订单、参考、合同……）
_TILL = re.compile(r"(?:TRAN(?:S(?:ACTION)?)?|TXN|TRACE|SEQ|POS|เลขที่รายการ|เลขรายการ|หมายเลขรายการ)[A-Z]{0,4}[.:#\-]*(?:NO|NUMBER)?[.:#\-]*$")
_NOT_NUMBER = re.compile(r"(?:P\.?O|REF(?:ERENCE)?|ORDER|CONTRACT|ACCOUNT|CUSTOMER|MEMBER|TID|MID|RD|POS|สัญญา|อ้างอิง|สั่งซื้อ|สมาชิก|ลูกค้า)"
                         r"[A-Z]{0,4}[.:#\-]*(?:NO|NUMBER|ID)?[.:#\-]*$")


def _seller(doc):
    """这张票是哪家的：卖方税号，没读到用名称。"""
    return consensus._digits(doc.get("seller_tax")) or re.sub(r"\s", "", str(doc.get("seller_name") or ""))


def number_pages(documents):
    """单号像交易流水号（``consensus.stamp``）的页：``{页: 这页这样的票的卖方}``，按页升序。"""
    out = {}
    for doc in documents or []:
        if type(doc.get("page")) is int and consensus.stamp(doc.get("invoice_number")):
            out.setdefault(doc["page"], set()).add(_seller(doc))
    return dict(sorted(out.items()))


def _backed(mark, number, doc, found):
    """首读的是交易流水号、再读的才是票号，有没有凭据：再读把那个流水号抄在「Tran No」之类的后面；或再读的票号首读也看见了
    （整个号码抄在备注里、够长、前面不是订单 / 参考 / 合同之类）。"""
    said, saw = (str(one.get("notes") or "").upper() for one in (found, doc))

    def before(text, end):
        """号码前面紧挨着的字（去掉空白）。"""
        return re.sub(r"\s", "", text[:end])

    at = said.find(mark)
    if at >= 0 and _TILL.search(before(said, re.search(r"[A-Z0-9]*$", said[:at]).start())):
        return True
    hits = re.finditer(rf"(?<![A-Z0-9/\-]){re.escape(number)}(?![/\-]?[A-Z0-9])", saw) if len(number) >= 8 else ()
    return any(not _NOT_NUMBER.search(before(saw, hit.start())) for hit in hits)


def fix_numbers(old, new, others=()):
    """单独再读一次的 ``new`` 里同一张票读出了正常单号的，换掉 ``old`` 里像流水号的那个 → ``(新的一份 old, 定不下来的次序, 读回原号的次序)``。
    同一张 = 两次的合计按次序逐张相同，或这个合计在两边都只有一张，或两边都只有一张。有凭据（:func:`_backed`）才换；读得不同又换不了的
    （没有凭据、撞上别的票号 ``others``、卖方不同、对不准）记为定不下来，两次相同的原样。"""
    def total(doc):
        return consensus._digits(doc.get("total"))

    in_order = len(old) == len(new) and (len(old) == 1 or all(total(a) and total(a) == total(b) for a, b in zip(old, new)))

    def same(at, doc):
        if in_order:
            return new[at]
        hits = [other for other in new if total(other) and total(other) == total(doc)]
        return hits[0] if len(hits) == 1 and sum(total(other) == total(doc) for other in old) == 1 else {}

    out, unsure, again, taken = [], [], [], {_number(doc) for doc in old} | set(others)
    read_again = {_number(doc) for doc in new} - {""}
    for at, doc in enumerate(old):
        mark, mine = consensus.stamp(doc.get("invoice_number")), _number(doc)
        if mark and mine in read_again:
            again.append(at)
        elif mark and read_again:
            found = same(at, doc)
            number = _number(found)
            if number and not consensus.stamp(number) and number not in taken and _backed(mark, number, doc, found) \
                    and consensus._digits(found.get("seller_tax")) in ("", consensus._digits(doc.get("seller_tax"))):
                doc = dict(doc, invoice_number=found["invoice_number"])
                taken.add(number)
            elif not (number and consensus.stamp(number) == mark):  # 流水号两次抄得差一两位：仍是同一个号，不算读得不同
                unsure.append(at)
            else:
                again.append(at)
        out.append(doc)
    return out, unsure, again


def _insert(result, page, extras):
    """把漏掉的票按票面次序插进这一页（原地改 ``result``，``result["read"]["documents"]`` 换成新列表）；各处的 ``documents[i]``
    跟着改序号。→ 旧序号到新序号的对应。"""
    read = result["read"]
    docs = read["documents"]
    here = [i for i, doc in enumerate(docs) if doc.get("page") == page]
    out, mapping = [], {}
    before = [dict(doc, page=page) for after, doc in extras if after < 0]
    for i, doc in enumerate(docs):
        if i == here[0]:
            out += before
        mapping[i] = len(out)
        out.append(doc)
        if i in here:
            out += [dict(extra, page=page) for after, extra in extras if after == here.index(i)]
    read["documents"] = out
    read["uncertain"] = _renumber(read.get("uncertain"), mapping)
    for name in ("why", "why_after", "settled"):
        if name in result:
            result[name] = _renumber(result[name], mapping)
    return mapping


def _spend(result, outcome, page):
    """单独读一页的调用记进整份的调用明细、费用、耗时。"""
    result["stages"] += [dict(stage, pages=[page, page], reread=True) for stage in outcome.get("stages") or []]
    result["usd"] = round((result.get("usd") or 0) + (outcome.get("usd") or 0), 6)
    result["seconds"] = round((result.get("seconds") or 0) + (outcome.get("seconds") or 0), 2)
    read = outcome.get("read") or {}
    return (read.get("documents") or []) if read.get("entry") == "enter" else []  # 单独读判为不录：里面列的不拿来补票、替换


def _numbers(docs, page):
    return {_number(doc) for doc in docs if doc.get("page") != page} - {""}


def _own(result):
    """要改动的几样换成自己的一份（不动传进来的结果与检查点）。"""
    read = result["read"]
    return dict(result, read=dict(read, documents=list(read.get("documents") or []), uncertain=list(read.get("uncertain") or [])),
                stages=list(result.get("stages") or []))


def recount(result, read_part, checking=None, own_tax=None):
    """单独再读一次的页（同级、不带提示），原来读出的不动、只补缺的，一页只再读一次：
    - 页内少票：张数少于多数页的，多出来的票补进来（:func:`missed`）。同样张数 = 两次独立读法一致，就是这么多；
    - 漏读买方（:func:`buyer_pages`）：读到了才补（:func:`fill_buyers`）；同一卖方连着 :data:`BUYER_MISSES` 页都没读到就不再为它读。这一页
      可能就是首读的那一次（单页文件），要另读一次、不拿回同一个检查点（``fresh``）；
    - 单号像交易流水号（:func:`number_pages`）：另读一次，有凭据才换（:func:`fix_numbers`），本来就要定向重读的页也查；和漏读买方同一页的只读一次。
    普通文件（多数页一张、买方都读到、单号正常）不触发，原样返回。"""
    read = result.get("read")
    if not read or read.get("entry") != "enter":
        return result
    # 本来就要定向重读的页不在这里再读：:func:`reconcile` 读它时一样会补漏掉的票
    suspects = suspected(read.get("documents"))[2]
    short = dict(short_pages(read.get("documents")))
    checking = checking or _Checking(None, 0)
    # 只有一段的文件，票上的页号是模型写的原样：超出这份文件的不拿去读
    buyers = {page: sellers for page, sellers in buyer_pages(read, own_tax).items() if 1 <= page <= (checking.total or page)}
    numbers = {page: sellers for page, sellers in number_pages(read.get("documents")).items() if 1 <= page <= (checking.total or page)}
    pages = sorted((short.keys() | buyers.keys()) - set(suspects) | numbers.keys())
    if not pages:
        return result
    checking.plan(len(pages) + len(suspects))
    result, missing, kept = _own(result), collections.Counter(), collections.Counter()
    for page in pages:
        if page not in short and all(missing[seller] >= BUYER_MISSES for seller in buyers.get(page, ())) \
                and all(kept[seller] >= NUMBER_KEPT for seller in numbers.get(page, ())):
            checking.step()
            continue
        found = _spend(result, read_part(page, page, fresh=True) if page in buyers or page in numbers else read_part(page, page), page)
        docs = result["read"]["documents"]
        if page in numbers:
            where = [i for i, doc in enumerate(docs) if doc.get("page") == page]
            fixed, unsure, again = fix_numbers([docs[i] for i in where], found, _numbers(docs, page))
            for at, (i, doc) in enumerate(zip(where, fixed)):
                if at in unsure:
                    result["read"]["uncertain"].append(f"documents[{i}].invoice_number")
                    doc = unsettle(doc, ["invoice_number"])
                docs[i] = doc
            sure = {_seller(fixed[at]) for at in again}
            for seller in numbers[page]:
                kept[seller] = kept[seller] + 1 if seller in sure else 0
        if page in buyers:
            where = [i for i, doc in enumerate(docs) if doc.get("page") == page]
            got = set()
            for i, doc in zip(where, fill_buyers([docs[i] for i in where], found, own_tax)):
                if _buyerless(docs[i]) and not _buyerless(doc):
                    got.add(consensus._digits(doc.get("seller_tax")))
                docs[i] = doc
            for seller in buyers[page]:
                missing[seller] = 0 if seller in got else missing[seller] + 1
        extras = missed([doc for doc in docs if doc.get("page") == page], found, _numbers(docs, page)) if len(found) > short.get(page, len(found)) else []
        if extras:
            _insert(result, page, extras)
        checking.step()
    return result


def suspected(documents):
    """要定向重读的：``(同卖方共性, 号段顺序不对的票序号, 要重读的页（升序）)``。"""
    rules, disorder = consensus.norms(documents), consensus.out_of_order(documents)
    pages = set(consensus.suspect_pages(documents, rules)) | {documents[i].get("page") for i in disorder
                                                               if type(documents[i].get("page")) is int}
    return rules, disorder, sorted(pages)


def reconcile(result, read_part, checking=None):
    """一致性定向重读（``consensus``）：读完整份后，偏离同卖方共性的票所在页单独重读——先同级带提示，不过再 Opus；
    多读出漏掉的票先补进来（:func:`missed`），张数、合计都对得上、偏离消失才替换这一页的票；仍不过就保留原读法，把偏离的栏记进 ``uncertain``（不当成读对了）。
    ``read_part(首页, 末页, hint=…, strong=…)``。没有可疑的票时原样返回。每重读完一页按 ``checking`` 报一次。"""
    checking = checking or _Checking(None, 0)
    read = result.get("read")
    if not read or read.get("entry") != "enter":
        return result
    rules, disorder, pages = suspected(read.get("documents"))
    if not pages:
        checking.finish()
        return result
    checking.plan(len(pages))
    result = _own(result)
    docs = result["read"]["documents"]
    for page in pages:
        text = consensus.hint(rules, [doc for doc in docs if doc.get("page") == page], page)
        new = None
        for strong in (False, True):
            found = _spend(result, read_part(page, page, hint=text, strong=strong), page)
            where = [i for i, doc in enumerate(docs) if doc.get("page") == page]
            old = [docs[i] for i in where]
            extras = missed(old, found, _numbers(docs, page)) if len(found) > len(old) else []
            if extras:  # 重读多读出了漏掉的票：先补进来，再按补齐后的张数判断这次重读能不能用
                mapping = _insert(result, page, extras)
                disorder = {mapping[i] for i in disorder}
                docs = result["read"]["documents"]
                where = [i for i, doc in enumerate(docs) if doc.get("page") == page]
                old = [docs[i] for i in where]
            if consensus.accept(old, found, rules) and not set(where) & consensus.out_of_order(_put(docs, where, found, page)):
                new = found
                break
        if new is None:
            for i in where:
                fields = consensus.deviations(docs[i], rules)
                result["read"]["uncertain"] += [f"documents[{i}].{field}" for field in fields]
                docs[i] = unsettle(docs[i], fields)
        else:
            docs[:] = _put(docs, where, new, page)
        checking.step()
    checking.finish()
    # 号段顺序等所有页都重读完再按最终结果算一次：别的页读错的号（重号）改对后，这一页读对的号就不该再标
    for i in sorted(disorder & consensus.out_of_order(docs)):
        if "invoice_number" not in (docs[i].get(UNSETTLED) or {}):
            result["read"]["uncertain"].append(f"documents[{i}].invoice_number")
            docs[i] = unsettle(docs[i], ["invoice_number"])
    return result


def _put(docs, where, new, page):
    """这一页的票换成重读的（张数、合计已对上）：按合计一一对回原来的位置，同额的按读出次序。"""
    out = list(docs)
    left = sorted(new, key=lambda doc: consensus._digits(doc.get("total")))
    for i in sorted(where, key=lambda i: consensus._digits(docs[i].get("total"))):
        out[i] = dict(left.pop(0), page=page)
        if docs[i].get(spec.CANCELLED) is True:
            out[i][spec.CANCELLED] = True  # 重读只为对齐号段 / 金额，先前认出的作废不丢
    return out


def unsettle(doc, fields):
    """把定不下来的栏记在票上：``unsettled = {栏: 读出的值}``（模型自己写的 ``uncertain`` 太多、不用来标）。各产品的复核按它标出那一格，
    人改过那一格（值不再是读出的值）标记自然消失；不拦写入。"""
    if not fields:
        return doc
    marked = dict(doc.get(UNSETTLED) or {})
    marked.update({field: "" if doc.get(field) is None else str(doc.get(field)) for field in fields})
    return dict(doc, **{UNSETTLED: marked})


class _Checking:
    """各页都读完以后的逐页重读读到第几页：补漏（:func:`recount`）与定向重读（:func:`reconcile`）连着数，不从头再来。"""

    def __init__(self, on_pages, total):
        self.on_pages, self.total, self.done, self.planned, self.said = on_pages, total, 0, 0, None

    def plan(self, pages):
        """接下来还要重读几页（补漏以后要定向重读的页可能变多）。"""
        self.planned = max(self.planned, self.done + pages)
        self._say()

    def step(self):
        self.done += 1
        self._say()

    def finish(self):
        """都重读完了（补漏以后不用再定向重读的页也算过了）。"""
        self.done = self.planned
        self._say()

    def _say(self):
        now = (self.done, self.planned)
        if self.planned and now != self.said:
            self.said = now
            _report(self.on_pages, self.total, self.total, checking=now)


def _report(on_pages, done, total, **extra):
    if on_pages is None:
        return
    try:
        on_pages(max(0, done), total, **extra)
    except Exception:  # noqa: BLE001 - 进度只作展示
        pass
