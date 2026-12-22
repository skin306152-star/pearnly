"""Haiku→Opus 分级（ADR-022）。``client`` 是 ``anthropic.Anthropic``（甲骨文服务或生产本机兜底各自建）。"""
import base64
import json
import re
import time

from pearnly_core.claude_ocr import consistency, lines, rules, spec

HAIKU, OPUS = "claude-haiku-5-5", "claude-opus-5-6"
# 美元 / 百万 token：输入、输出、写缓存、读缓存（只用于估算我们自己的成本，不参与扣费）。
PRICE = {HAIKU: (0.10, 0.50, 0.125, 0.01), OPUS: (4.0, 20.0, 5.0, 0.20)}
# 一次调用最多交几页（10-17 评测口径）：更长的文件由 ``segments`` 按段读完再合并，不截掉后面的页。
PAGES_PER_CALL = 8
# 一次调用最多输出多少 token（2026-12-14 由 16000 调高）：每页几张小票 × 8 页约 22 张票就超过 16000，被截断后整段当成读不出。
# 两个模型都能输出 128K；只是上限，按实际输出计费。超过 SDK 非流式的上限（约 21K），所以按流式发请求。
MAX_OUTPUT = 64000
# Opus 5.6 起，结构化输出可能以这个停止原因结束（HTTP 200、内容不合 schema，要丢弃，照样计费）。
# 同一请求只再试 1 次：官方说明是偶发才值得重试，票面缺值造成的重试也没用；再多试只是多付费。仍不行按读不出处理（发票类保留 Haiku 的读法交复核）。
SCHEMA_FAILED, SCHEMA_RETRIES = "schema_enforcement_failed", 1


# 甲骨文读一段的总时限（主读 + 升级 + 明细补读，秒；2026-12-22 H14）：到点就停，正在读的那次按没读出处理（``overtime``），已经读完的
# 留着用。只防卡死，不是正常会碰到的：密文件实测 904 段，中位 25 秒、99% 在 202 秒内、最长 427 秒。站点这边等不及会再来要
# （``held``），不必比它长。
LIMIT_SECONDS = 900


def cost(model, usage):
    pin, pout, pw, pr = PRICE[model]
    return (usage.input_tokens * pin + usage.output_tokens * pout + (usage.cache_creation_input_tokens or 0) * pw
            + (usage.cache_read_input_tokens or 0) * pr) / 1e6


def _blank_to_none(value):
    """结构化输出里没印的字段是空串，转回 None（与谷歌路线、打分口径一致）。"""
    if isinstance(value, dict):
        return {k: _blank_to_none(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_blank_to_none(v) for v in value]
    return None if isinstance(value, str) and not value.strip() else value


def _final(stream, deadline):
    """等这次回答写完；给了 ``deadline``（``time.monotonic`` 的时刻）就边收边看，过点回 ``None``（断开，不再等）。"""
    if deadline is not None:
        for _event in stream:
            if time.monotonic() > deadline:
                return None
    return stream.get_final_message()


def _call(client, model, kind, images, hint, text=None, parts=None, deadline=None):
    system, schema, ask = parts or spec.SPECS[kind]
    content = [{"type": "text", "text": spec.TEXT_INTRO + text}] if text else []
    for number, (media_type, data) in enumerate(images, 1):
        content.append({"type": "text", "text": f"Page {number}"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": media_type,
                                                    "data": base64.standard_b64encode(data).decode()}})
    content.append({"type": "text", "text": ask + (("\n\n" + hint) if hint else "")})
    started, spent, responses, response = time.monotonic(), 0, [], None
    while deadline is None or time.monotonic() < deadline:
        with client.messages.stream(
                model=model, max_tokens=MAX_OUTPUT, messages=[{"role": "user", "content": content}],
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}}) as stream:
            response = _final(stream, deadline)
        if response is None:
            break
        responses.append(response)
        spent += cost(model, response.usage)
        if response.stop_reason != SCHEMA_FAILED or len(responses) > SCHEMA_RETRIES:
            break
    stage = {"model": model, "seconds": round(time.monotonic() - started, 2), "usd": round(spent, 6),
             "stop_reason": response.stop_reason if response is not None else None,
             "usage": {k: sum(getattr(r.usage, k) or 0 for r in responses)
                       for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")}}
    if len(responses) > 1:
        stage["schema_retries"] = len(responses) - 1
    read = None
    if response is None:
        stage["error"] = "overtime"
        return None, stage
    text = next((b.text for b in reversed(response.content) if b.type == "text"), "")  # 前面的文字块可能是没写完的 JSON（5.6 迁移指南）
    if response.stop_reason == "end_turn":
        try:
            read = _blank_to_none(json.loads(text))
        except ValueError:
            stage["error"] = "json_invalid"
    else:
        stage["error"] = f"stop_{response.stop_reason}"
        if response.stop_reason == "max_tokens" and schema is spec.VOUCHER_SCHEMA:
            read, stage["cut_page"] = salvage(text)
            read = _blank_to_none(read) if read is not None else None
    return read, stage


_DOCUMENTS = re.compile(r'"documents"\s*:\s*\[')
_PAGE = re.compile(r'\s*\{\s*"page"\s*:\s*(\d+)')


def salvage(text):
    """发票类输出被 ``max_tokens`` 截断时，取出已经完整写出的部分（2026-12-14，不改提示词）：结构化输出按 schema 的键顺序写，
    表头（doc_kind / entry / copy_marking）在前、每张票 ``page`` 在前，所以表头与写完的票都是完整的 JSON。
    → ``(读法, 被截断那张票的页号)``：读法里只有写完的票、``uncertain`` 为空；页号从被截断那张票的开头读出，截在票与票之间读不出
    为 ``None``；票都写完了（截在 ``uncertain``）为 ``0``。表头都没写完回 ``(None, None)``。"""
    found = _DOCUMENTS.search(text or "")
    if not found:
        return None, None
    try:
        head = json.loads(text[:found.start()].rstrip().rstrip(",") + "}")
    except ValueError:
        return None, None
    decoder, docs, at = json.JSONDecoder(), [], found.end()
    while True:
        while at < len(text) and text[at] in " \t\r\n,":
            at += 1
        if at < len(text) and text[at] == "]":
            return dict(head, documents=docs, uncertain=[]), 0
        if at >= len(text):
            return dict(head, documents=docs, uncertain=[]), None
        try:
            doc, at = decoder.raw_decode(text, at)
        except ValueError:
            page = _PAGE.match(text, at)
            return dict(head, documents=docs, uncertain=[]), int(page.group(1)) if page else None
        if isinstance(doc, dict):
            docs.append(doc)


def _trim(read, stage, pages):
    """截断的读法只算到被截断那张票所在页之前（那页由下一次从头接着读）→ 读完了几页。没截断 = 全部 ``pages`` 页。"""
    if stage.get("stop_reason") != "max_tokens" or read is None:
        return pages
    cut = stage.get("cut_page")
    if cut == 0:
        return pages
    if not (type(cut) is int and 1 <= cut <= pages):
        starts = [doc.get("page") for doc in read.get("documents") or [] if type(doc.get("page")) is int]
        cut = max(starts, default=1) if starts else 1  # 截在票之间：最后一张票所在页可能还有没写的，从那页接着读
    read["documents"] = [doc for doc in read.get("documents") or [] if type(doc.get("page")) is int and doc["page"] < cut]
    return cut - 1


def run(client, kind, images, own_tax=None, text=None, hint="", strong=False, deadline=None):
    """images：[(media_type, bytes), ...]，按页序；``text``：表格文件（Excel / Word）导出的文字，代替图片。
    返回 {"read", "stages", "escalated", "why", "usd", "seconds"}；发票类另有 ``why_after``（Opus 重读后自检还剩的问题，交产品复核）
    与 ``settled``（由票面数字定下的字段，见 ``consistency.settle``）。
    Haiku 读 → 硬性自检 + 票面自洽表 → 不过交 Opus（告诉它哪一行、差多少）→ 按字段合并两次读法（:func:`combine`）
    → 本公司税号更正 → 数字能定的字段由数字定。
    读不出（两次都没结果）时 read 为 None。
    ``hint``：附在读法后面的提示（一致性定向重读用，见 ``consensus``）；``strong``：首读就用 Opus（定向重读 Haiku 仍不过时），不再升级。
    ``deadline``：到这个时刻（``time.monotonic``）就不再读（甲骨文服务给，见 ``LIMIT_SECONDS``）。"""
    if kind not in spec.SPECS:
        raise ValueError(f"unknown kind {kind}")
    images = list(images)[:PAGES_PER_CALL]
    stages = []
    read, stage = _call(client, OPUS if strong else HAIKU, kind, images, hint or "", text, deadline=deadline)
    stages.append(stage)
    # 输出被截断不是读不懂：只用写完的票、只算到被截断那页之前（``pages_read``），由 ``segments`` 从那页接着读；不为截断升级 Opus
    done = _trim(read, stage, len(images)) if kind == "voucher" else len(images)
    if kind == "voucher":
        stage["own_tax_fixed"] = rules.fix_own_tax(read, own_tax)
        why = rules.voucher_problems(read, done) if done else []
    else:
        why = rules.PROBLEMS[kind](read)
    if why and not strong:
        checks = ("An automated first reading of this document failed these checks: " + "; ".join(why[:12])
                  + ". Re-read those fields on the document with extra care; keep exactly what is printed.")
        second, stage = _call(client, OPUS, kind, images[:done] if kind == "voucher" else images,
                              checks + ("\n\n" + hint if hint else ""), text, deadline=deadline)
        stages.append(stage)
        if second is not None:
            if kind == "voucher":
                cut = _trim(second, stage, done)
                stage["own_tax_fixed"] = rules.fix_own_tax(second, own_tax)
                # Opus 也没写完这几页：以它写完的为准（票序两次不同，不按字段合并）
                read, done = (second, cut) if cut < done else (combine(read, second, why), done)
            else:
                read = second
    result = {"read": read, "stages": stages, "escalated": len(stages) > 1, "why": why,
              "usd": round(sum(s["usd"] for s in stages), 6), "seconds": round(sum(s["seconds"] for s in stages), 2)}
    if kind == "voucher":
        if done < len(images):
            result["pages_read"] = done
        result.update(finish(read, done, escalated=len(stages) > 1))
        if not text and done:
            fill_lines(client, result, images[:done], deadline)
    return result


def fill_lines(client, result, images, deadline=None):
    """收尾之后的明细补读（``lines``）：明细为空的票交 Haiku 只读明细（读出了却对不上再交 Opus），对得上才写回。补读的调用记进 ``stages``，费用、耗时照计；
    ``escalated`` 不变（补读不算升级）。生产与回放基准同一份。"""
    def call(model, pages, ask):
        return _call(client, model, "voucher", pages, "", parts=(spec.VOUCHER_SYSTEM, lines.SCHEMA, ask), deadline=deadline)

    added = lines.fill(call, result.get("read"), list(images), (HAIKU, OPUS))
    if added:
        result["stages"] = list(result.get("stages") or []) + added
        result["usd"] = round((result.get("usd") or 0) + sum(s["usd"] for s in added), 6)
        result["seconds"] = round((result.get("seconds") or 0) + sum(s["seconds"] for s in added), 2)
    return added


def finish(read, pages, *, escalated):
    """发票类的收尾（生产与回放基准同一份）：数字能定的字段由数字定；升级过的再查一遍自检，剩下的交产品复核。"""
    settled = consistency.settle(read)
    return {"settled": settled, "why_after": rules.voucher_problems(read, pages) if escalated and read is not None else []}


# 金额这一组字段一起取舍：明细与合计是一套账，混用两次读法会自相矛盾。
AMOUNTS = ("subtotal", "discount", "vat", "total", "price_mode", "wht_rate", "wht_amount", "lines")
_FIELD = re.compile(r"documents\[(\d+)\]\.([a-z_]+)")
_DOC = re.compile(r"documents\[(\d+)\]")


def _named(why):
    """自检点名了哪些字段：{票序号: {字段}}；``None`` = 点名的是整份（漏页、读不出），整份用 Opus 的。"""
    named = {}
    for reason in why:
        field, doc = _FIELD.match(reason), _DOC.match(reason)
        if doc is None:
            return None
        index = int(doc.group(1))
        if field and field.group(2) not in ("lines",):
            named.setdefault(index, set()).add(field.group(2))
        else:  # 明细与合计的检查（line_math、lines_vs_document、subtotal + vat != total …）
            named.setdefault(index, set()).update(AMOUNTS)
    return named


def _weak(value, field):
    if value in (None, "", []):
        return True
    return field in ("seller_tax", "buyer_tax") and not rules.thai_id_ok(value)


def combine(first, second, why):
    """升级后两次读法按字段合并（2026-10-27 回放基准：整份换成 Opus 的会把 Haiku 读对、没被怀疑的单号改错）。

    Opus 的值用于：自检点名的字段（金额相关的一整组）、Haiku 没读出或税号校验位不对的字段。其余没被怀疑的字段保留 Haiku 的。
    只合并「两次都只读出一张票」的：一份文件几张票时两次的票序常不同，按序号合并会把别的票的字段拼进来（回放实测：金标 6700869、
    6701664 合并后反而多错）。几张票、录不录（entry）两次不一致、或点名的是整份（漏页），整份用 Opus 的。"""
    import copy

    named = _named(why)
    docs_a, docs_b = (first or {}).get("documents") or [], (second or {}).get("documents") or []
    if (first is None or named is None or first.get("entry") != second.get("entry") or len(docs_a) != 1 or len(docs_b) != 1):
        return second
    merged = copy.deepcopy(first)
    merged["uncertain"] = second.get("uncertain")
    for index, (doc_a, doc_b) in enumerate(zip(docs_a, docs_b)):
        target = merged["documents"][index]
        for field, value in doc_b.items():
            if field in named.get(index, ()) or (_weak(doc_a.get(field), field) and not _weak(value, field)):
                target[field] = copy.deepcopy(value)
        if doc_a.get(spec.CANCELLED) is True or doc_b.get(spec.CANCELLED) is True:
            target[spec.CANCELLED] = True  # 两次有一次认出作废就算：标记只让自动推送停下，认多了不丢票
    return merged
