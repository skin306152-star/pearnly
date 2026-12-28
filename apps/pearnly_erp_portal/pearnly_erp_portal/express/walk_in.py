"""「选择客户」里直接点现金客户（用户 12-28，D-199）：账套里有几个散客档、程序定不了记哪个时，把这几个列在「散客」的位置上，点一个就选完。
这张按散客记，点的是哪一个记在这张票自己身上（几张票各点各的，互不影响）；名称明确是现金客户的、这本账套还没定过的，同时按账套记住（同写账判定
那道「散客记到哪个客户档」，公司页「记住的选择」能看能删）。只是名称带「เงินสด」这几个字的可能是一家真客户：只管这一张，旁边仍留着「散客」。
收单的「客户」题（CC 卡、LINE 出卡前）与 LINE 上传前的「选择客户」共用。定得下来的（唯一一个、一个都没有、已记住、客户表还没读回、接的不是
Express）不列，照旧只有「散客」一项，点了也不会再问。
"""
from pearnly_core.express_rules.push import choices as choice_rules

FALLBACK = "@any"  # 「散客」这一项（= `line_flow.FALLBACK`）
PREFIX = FALLBACK + ":"  # 直接点的：后面接账套里的客户编码
SHOWN = 9  # 最多直接列几个（LINE 一条消息 13 个按钮）：再多的点「散客」进能搜的那一题


def _candidates(book) -> list:
    from pearnly_erp_portal.express import facts

    data = facts.load(book["key"]) if book and book.get("key") else None
    return choice_rules.walk_in_first(choice_rules.walk_in_choices(facts.reported(data))) if data else []


def options(company, book, label, named=False) -> list:
    """「散客」那一段的选项 ``[{code, ref, name}]``：平常只有「散客」（名称 ``label``）；要人定的直接列那几个，有只是名称像的、列不下的
    后面仍带「散客」。``named``：还没有票（上传前），只列名称明确的。"""
    from pearnly_erp_portal.express import choices

    walk_in = [{"code": FALLBACK, "ref": "", "name": label}]
    found = _candidates(book)
    if not found or choices.chosen(company, choices.PARTY, choice_rules.walk_in_subject(book["key"])):
        return walk_in
    sure = [row for row in found if choice_rules.named_walk_in(row)]
    shown = (sure if named else found)[:SHOWN]
    return [{"code": PREFIX + row["code"], "ref": row["code"], "name": row.get("name") or row["code"]} for row in shown] \
        + (walk_in if len(shown) < len(found) or len(sure) < len(found) else [])


def picked(value, book) -> dict | None:
    """答的是不是这本账套此刻的一个散客档：是就回它那一行。同一批里前一张刚记住的也认（所以不看记没记过）。"""
    code = str(value or "")[len(PREFIX):] if str(value or "").startswith(PREFIX) else ""
    return next((row for row in _candidates(book) if row["code"] == code), None) if code else None


def answer(row, ticket) -> dict:
    """这一点等于这张票答了「散客记到哪个客户档」。"""
    return {"kind": "party", "subject": choice_rules.walk_in_ticket_subject(ticket), "value": row["code"]}


def settle(company, value, book, ticket="") -> bool:
    """记下点的那一个：``ticket``（收单记录名）给了就记在这张票上；名称明确、这本账套还没定过的同时按账套记住。不是散客档的值回 False、
    什么都不记。调用方已核过开单权限。"""
    from pearnly_erp_portal.express import choices

    row = picked(value, book)
    if row is None:
        return False
    if ticket:
        told = answer(row, ticket)
        choices.remember(company, told["kind"], told["subject"], told["value"])
    whole = choice_rules.walk_in_subject(book["key"])
    if choice_rules.named_walk_in(row) and not choices.chosen(company, choices.PARTY, whole):
        choices.remember(company, choices.PARTY, whole, row["code"])
    return True


def carry(company, intake, ticket) -> None:
    """收单提交成单据：这张票上点的那一个从收单的键转记到单据自己的键上（同 `push.carry_party_answer`）。"""
    from pearnly_erp_portal.express import choices

    code = choices.chosen(company, choices.PARTY, choice_rules.walk_in_ticket_subject(intake))
    if code and ticket:
        choices.remember(company, choices.PARTY, choice_rules.walk_in_ticket_subject(ticket), code)


__all__ = ["FALLBACK", "PREFIX", "answer", "carry", "options", "picked", "settle"]
