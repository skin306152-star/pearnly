"""「选择客户」里直接点现金客户（用户 12-28，D-199）：账套里有几个散客档、程序定不了记哪个时，把名称明确的那几个列在「散客」的位置上，点一个
就选完。点了等于给这张票选了那个客户档（ERP 里还没有就按编码认领，`express.masters.claim`）：编码跟着单据走，编辑页看得到、改得了，与选别的
客户同一条路；这本账套还没定过散客记到哪个档的，同时按账套记住（同写账判定那一题，公司页「记住的选择」能看能删）。
只是名称带「เงินสด」这几个字的可能是一家真客户：不列在这里，照旧点「散客」再选。收单的「客户」题（CC 卡、LINE 出卡前）与 LINE 上传前的「选择客户」
共用。定得下来的（唯一一个、一个都没有、已记住、客户表还没读回、接的不是 Express）不列，点「散客」也不会再问。
"""
import contextlib
import contextvars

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
    """``(名称明确、要人点的那几行, 还有没有只是名称像的)``。"""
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
    if not named or choices.chosen(company, choices.PARTY, choice_rules.walk_in_subject(book["key"])):
        return walk_in
    return [{"code": PREFIX + row["code"], "ref": row["code"], "name": row.get("name") or row["code"]} for row in named[:SHOWN]] \
        + (walk_in if more or len(named) > SHOWN else [])


def picked(value, book) -> str:
    """答的是不是这本账套此刻的一个现金客户：是就回它的编码。同一批里前一张刚记住的也认（所以不看记没记过）。"""
    code = str(value or "")[len(PREFIX):] if str(value or "").startswith(PREFIX) else ""
    return code if code and any(row["code"] == code for row in _candidates(book)[0]) else ""


def _values(company, book, code) -> dict | None:
    from pearnly_erp_portal.express import contracts, masters

    raw = next((row for row in contracts.rows(_data(book).get("customers")) if str(row.get("code") or "").strip() == code), None)
    return masters.party_values(masters.CUSTOMER, company, contracts.party(raw)) if raw else None


def assumed(company, code, book) -> tuple:
    """还没交的暂答（不写库）→ ``(收单的「对方」栏, 另要当作答过的那几项)``：ERP 里已有这个客户档就是它，没有的先按散客判、当作答了记到它。"""
    from pearnly_erp_portal.express import masters

    values = _values(company, book, code)
    found = masters._claimed(masters.CUSTOMER, company, code, values) if values else None
    return (found, []) if found else (FALLBACK, [{"kind": "party", "subject": choice_rules.walk_in_subject(book["key"]), "value": code}])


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
    if whole not in _ANSWERED.get() and not choices.chosen(company, choices.PARTY, whole):
        choices.remember(company, choices.PARTY, whole, code)
    return customer


__all__ = ["FALLBACK", "PREFIX", "answering", "assumed", "options", "picked", "settle"]
