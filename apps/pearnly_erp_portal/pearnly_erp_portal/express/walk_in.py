"""「选择客户」里直接点现金客户（用户 12-28，D-199）：账套里有几个散客档、程序定不了记哪个时，把名称明确的那几个列在「散客」的位置上，点一个
就选完。点了等于给这张票选了那个客户档（ERP 里还没有就按编码认领，`express.masters.claim`）：编码跟着单据走，编辑页看得到、改得了，与选别的
客户同一条路；这本账套还没定过散客记到哪个档的，同时按账套记住（同写账判定那一题，公司页「记住的选择」能看能删）。
只是名称带「เงินสด」这几个字的可能是一家真客户：不列在这里，照旧点「散客」再选。收单的「客户」题（CC 卡、LINE 出卡前）与 LINE 上传前的「选择客户」
共用。不用从几个里挑的（唯一一个、一个都没有、已记住、客户表还没读回、接的不是 Express）不列，照旧是「散客」；拿不准有没有的，点了「散客」
再问一次记到哪个客户档，按历史推荐（`choices._no_walk_in`、`choices.usual_walk_in`）。
"""
import contextlib
import contextvars

import frappe

from pearnly_core.express_rules.push import choices as choice_rules

FALLBACK = "@any"  # 「散客」这一项（= `line_flow.FALLBACK`）
PREFIX = FALLBACK + ":"  # 直接点的：后面接账套里的客户编码
SHOWN = 9  # 最多直接列几个（LINE 一条消息 13 个按钮）：再多的点「散客」进能搜的那一题
_ANSWERED = contextvars.ContextVar("erp_walk_in_answered", default=frozenset())


@contextlib.contextmanager
def answering(answers):
    """同一次交来的答案（``{doc_id: [答案]}``）里有人明确答了「散客记到哪个客户档」：以那个为准，这次不顺手记。"""
    prefix = choice_rules.walk_in_subject()
    told = {str(row.get("subject") or "") for rows in (answers or {}).values() for row in rows or () if isinstance(row, dict)}
    token = _ANSWERED.set(frozenset(subject for subject in told if subject.startswith(prefix)))
    try:
        yield
    finally:
        _ANSWERED.reset(token)


def _data(book) -> dict:
    from pearnly_erp_portal.express import facts

    return (facts.load(book["key"]) if book and book.get("key") else None) or {}


def _placeholder() -> str:
    """散客单上写的名字（站点语言，同提交时）：账套里正好有同名的一个档，散客本来就记到它，不用人选。"""
    from pearnly_erp_portal.integrations import intake

    return intake._fallback_name("sales")


def _candidates(book) -> tuple:
    """``(名称明确、要人点的那几行, 还有没有只是名称像的)``。同一请求里同一份资料只算一次：LINE 一条消息要问好几遍，大账套每遍都要解开整份主档。"""
    from pearnly_erp_portal.express import facts

    stamp = facts.saved_at(book["key"]) if book and book.get("key") else None
    if stamp is None:
        return _worked_out(book)
    seen = getattr(frappe.local, "erp_walk_in_seen", None)
    if seen is None:
        seen = frappe.local.erp_walk_in_seen = {}
    key = (book["key"], stamp, _placeholder())
    if key not in seen:
        seen[key] = _worked_out(book)
    return seen[key]


def _worked_out(book) -> tuple:
    from pearnly_erp_portal.express import facts

    data = _data(book)
    if not data:
        return [], False
    config, name = facts.reported(data), _placeholder()
    named = choice_rules.walk_in_choices(config, name)
    return named, bool(named) and len(named) < len(choice_rules.walk_in_records(config)[0])


def options(company, book, label) -> list:
    """「散客」那一段的选项 ``[{code, ref, name}]``：平常只有「散客」（名称 ``label``）；要人定的直接列那几个，另有只是名称像的、或列不下的
    后面仍带「散客」。"""
    from pearnly_erp_portal.express import choices

    walk_in = [{"code": FALLBACK, "ref": "", "name": label}]
    named, more = _candidates(book)
    if not named or choices.chosen(company, choices.PARTY, choice_rules.walk_in_subject(book["key"]), book["key"]):
        return walk_in
    return [{"code": PREFIX + row["code"], "ref": row["code"], "name": row.get("name") or row["code"]} for row in named[:SHOWN]] \
        + (walk_in if more or len(named) > SHOWN else [])


def picked(value, book) -> str:
    """答的是不是这本账套此刻的一个现金客户（名称明确的）：是就回它的编码。同一批里前一张刚记住的也认；出卡以后账套里又多了一个、不用再挑了的
    也认——人点的就是它。"""
    from pearnly_erp_portal.express import facts

    code = str(value or "")[len(PREFIX):] if str(value or "").startswith(PREFIX) else ""
    if not code or any(row["code"] == code for row in _candidates(book)[0]):
        return code
    data = _data(book)
    rows = facts.reported(data).get("reported_customers") if data else None
    return code if any(str(row.get("code") or "") == code and choice_rules.named_walk_in(row) for row in rows or ()) else ""


def cash_customer(party) -> dict | None:
    """这个 ERP 客户档就是账套的一个现金客户（名称明确的）→ ``{customer_name, party_type}``；是具体一家的回 None。"""
    row = frappe.db.get_value("ERP Customer", party, ["customer_name", "party_type", "express_code"], as_dict=True) if party else None
    if not row or not row.express_code or not choice_rules.named_walk_in({"code": row.express_code, "name": row.customer_name}):
        return None
    return {"customer_name": row.customer_name, "party_type": row.party_type or "person"}


def _values(company, book, code) -> dict | None:
    from pearnly_erp_portal.express import contracts, facts, masters

    data = _data(book)
    # 刚由回执带回、还没重读的行只在 ``reported`` 里
    raw = next((row for rows in (data.get("customers"), facts.reported(data).get("reported_customers")) for row in contracts.rows(rows)
                if str(row.get("code") or "").strip() == code), None)
    return masters.party_values(masters.CUSTOMER, company, contracts.party(raw)) if raw else None


def assumed(company, code, book) -> tuple:
    """还没交的暂答（不写库）→ ``(收单的「对方」栏, 将要认领的那份字段)``：ERP 里已有这个客户档就是它；没有的带上字段，判定按交了以后会挂上的
    那个档算（`integrations.intake.build_payload` 的 ``assumed_customer``、`sales.entry.submitted_customer`）——按散客判的话，按对方记的
    那几题键对不上，交上来整批被拒（三审 12-28）。"""
    from pearnly_erp_portal.express import masters

    values = _values(company, book, code)
    found = masters._claimed(masters.CUSTOMER, company, code, values) if values else None
    return (found, None) if found else (FALLBACK, values)


def claim_ahead(doc, results) -> None:
    """识别完、记结果之前：LINE 上传前点了现金客户的，先把要用的客户档认领好并提交。几张照片同时识别时，记结果那段一个事务里要做很多事，认领了
    迟迟不提交，别的几张看不到，会各建一条同编码的客户（代码审查 12-28）。锁到提交以后才放，取锁后重开读视图。撞冲突、等锁超时在这里重来；
    仍记不成的不报——识别已经扣了费，不能因为这一步作废，照旧由记结果那段的 :func:`settle_intake` 再认一次。
    回滚本身失败的照抛：这条连接已经坏了，由收单那边稍后再来。"""
    if not str(getattr(doc, "party", "") or "").startswith(PREFIX):
        return
    from redis.exceptions import LockError

    from pearnly_core.execution import state as pearnly_state
    from pearnly_core.transaction import conflicts

    store = pearnly_state.store()
    try:
        with store.lock(store.make_key(f"erp_walk_in_claim:{doc.company}:{doc.party}"), timeout=60, blocking_timeout=30):
            conflicts.retried(_claim_and_commit, doc, results, busy=True)
    except (LockError, conflicts.Exhausted):
        pass


def _claim_and_commit(doc, results) -> None:
    from pearnly_erp_portal.express import masters
    from pearnly_erp_portal.integrations import line_items

    frappe.db.commit()
    for result in results:
        book = line_items._book(doc, result)  # loop-query: 一个文件里几张票，一般同一本账套
        code = picked(doc.party, book)  # loop-query: 同上
        values = _values(doc.company, book, code) if code else None
        if values:
            masters.claim(masters.CUSTOMER, doc.company, book, values)  # loop-query: 同上
    frappe.db.commit()


def settle_intake(doc, result) -> None:
    """识别完：LINE 上传前点的现金客户（收单的「对方」栏存着 ``@any:编码``）按这张票实际写进的那本账套落成客户档；票面日期落在另一本、那本里
    没有这个现金客户的，照「散客」（要选就在出卡前按那一本再问）。上传前按今天的账套认领，会把同一个编码拿到另一年度的账套里用（三审 12-28）。"""
    if not str(getattr(doc, "party", "") or "").startswith(PREFIX):
        return
    from pearnly_erp_portal.integrations import line_items

    doc.party = settle(doc.company, doc.party, line_items._book(doc, result)) or FALLBACK
    frappe.db.set_value(doc.doctype, doc.name, "party", doc.party, update_modified=False)


def settle(company, value, book) -> str:
    """点的那一个 → 这张票的 ERP 客户档（没有就按编码认领）；这本账套还没定过、这次也没人明确答的，按账套记住。不是现金客户的值、认领不成的回空串、
    什么都不记。调用方已核过开单权限。"""
    from pearnly_erp_portal.express import choices, masters

    code = picked(value, book)
    values = _values(company, book, code) if code else None
    customer = masters.claim(masters.CUSTOMER, company, book, values) if values else None
    if not customer:
        return ""
    whole = choice_rules.walk_in_subject(book["key"])
    if whole not in _ANSWERED.get() and any(row["code"] == code for row in _candidates(book)[0]) \
            and not choices.chosen(company, choices.PARTY, whole, book["key"]):
        choices.remember(company, choices.PARTY, whole, code, str(values.get("customer_name") or ""), book=book["key"])
    return customer


__all__ = ["FALLBACK", "PREFIX", "answering", "assumed", "cash_customer", "claim_ahead", "options", "picked", "settle", "settle_intake"]
