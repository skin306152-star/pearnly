"""「选择客户」里直接点现金客户（用户 12-28，D-199）：账套里有几个散客档、程序定不了记哪个时，把这几个列在「散客」的位置上，点一个就选完——
这张按散客记，同时按这本账套记住是哪一个（同写账判定那道「散客记到哪个客户档」，`choices.WALK_IN` 那一键，公司页「记住的选择」能看能删）。
收单的「客户」题（CC 卡、LINE 出卡前）与 LINE 上传前的「选择客户」共用。定得下来的（唯一一个、一个都没有、已记住、客户表还没读回、接的不是
Express）不列，照旧只有「散客」一项，点了也不会再问。
"""
from pearnly_core.express_rules.push import choices as choice_rules

PREFIX = "@any:"  # 选项的值：「散客」（`line_flow.FALLBACK`）+ 账套里的客户编码


def _candidates(book) -> list:
    from pearnly_erp_portal.express import facts

    data = facts.load(book["key"]) if book and book.get("key") else None
    return choice_rules.walk_in_choices(facts.reported(data)) if data else []


def options(company, book) -> list:
    """要人点的那几个散客档 ``[{code, ref, name}]``；不用人点回空表。"""
    from pearnly_erp_portal.express import choices

    found = _candidates(book)
    if not found or choices.chosen(company, choices.PARTY, choice_rules.walk_in_subject(book["key"])):
        return []
    return [{"code": PREFIX + row["code"], "ref": row["code"], "name": row.get("name") or row["code"]} for row in found]


def picked(value, book) -> str:
    """答的是不是这本账套此刻的一个散客档：是就回它的编码。同一批里前一张刚记住的也认（所以不看记没记过）。"""
    code = str(value or "")[len(PREFIX):] if str(value or "").startswith(PREFIX) else ""
    return code if code and any(row["code"] == code for row in _candidates(book)) else ""


def answer(code, book) -> dict:
    """这一点等于答了写账判定的哪一题。"""
    return {"kind": "party", "subject": choice_rules.walk_in_subject(book["key"]), "value": code}


def settle(company, value, book) -> bool:
    """记住点的那一个；不是散客档的值回 False、什么都不记。调用方已核过开单权限。"""
    from pearnly_erp_portal.express import choices

    code = picked(value, book)
    if not code:
        return False
    told = answer(code, book)
    choices.remember(company, told["kind"], told["subject"], code)
    return True


__all__ = ["PREFIX", "answer", "options", "picked", "settle"]
