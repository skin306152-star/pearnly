"""推送前核对「用户选的账套」与票面有没有确定对不上（用户 2026-09-27），纯函数，不做 IO。

账套由用户在上传前选（网页下拉 / LINE 打字找），按用户的选择推；系统不自动挑。这里只拦 Express 自己也会拒的：单据日期落在
这份账套整个会计期间（本年起 ~ 次年止，即 Express 的 CY + NY 两段，`companion.fiscal_period`）之外 —— Express 录单报
「วันที่ไม่อยู่ในงวด」（Message#. 70）。读不出、账套没报期间的不拦（判断不了就按用户的选择）。

Express 不拦的我们也不拦（用户 2026-11-04，直写、代录、自动推同步）：票面本方税号、本方分店与所选账套不同；单据在旧账套的
次年段、而新年度账套已建（Express 的期间窗含次年段，照收）。本方税号仍用来判进 / 销项（`contracts.push.resolve_account_direction`）、
判单据归哪家公司；按日期选账套（:func:`for_day`，T1 定时任务、自动推的「推往的须是按日期选出的那份」）照旧先选新年度账套。
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any, Mapping

PERIOD_MISMATCH = "account_period_mismatch"
# 推送拦下时给人看的话（词条原文；推送按当前语言翻、记原因时还原成原文，`history.push_state.source_text`）。
# 月结台账按这句把记下的原因认回原因码（`companies.exceptions`），所以只在这里写一份。
CONFLICT_MESSAGES = {
    PERIOD_MISMATCH: "The document date is outside the fiscal period of the chosen account set. "
                     "Check the year and send it again.",
}
# 票面「สำนักงานใหญ่ / Head office」写的是总公司，没有分店号
HEAD_OFFICE = "00000"
_HEAD_WORDS = ("สำนักงานใหญ่", "สนญ", "head office", "headoffice")


# Express 安装自带的空白模板账套的数据文件夹名（每份数据根里都有一个，名「Z.ข้อมูลเปล่า…」）：服务商开新公司用，没人往里录
BLANK_TEMPLATE_FOLDER = "DAT"


def blank_template(path: object) -> bool:
    """这个账套目录是不是 Express 自带的空白模板（路径最后一段是 ``DAT``，不分大小写）。只按 Express 的通用事实判、不看显示名称
    （名称客户可改、语言不同）。ERP / Cowork 的「默认 / 推荐哪本」都按它排除（11-28 云端 Z1 与 DAT 同税号同期，默认落到 DAT；
    12-16 代录预检把 DAT 标了推荐）。"""
    text = str(path or "").replace("/", "\\").rstrip("\\")
    return bool(text) and text.rsplit("\\", 1)[-1].upper() == BLANK_TEMPLATE_FOLDER


def _digits(value: object) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _day(value: object) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _branch5(value: object) -> str:
    number = _digits(value)
    return (number[-5:] if number else "0").zfill(5)


def printed_branch(value: object) -> str:
    """票面上的分店：有数字取 5 位，写「总公司」的是 00000，没写回空串。"""
    text = str(value or "").strip()
    if _digits(text):
        return _branch5(text)
    folded = text.casefold().replace(" ", "")
    return HEAD_OFFICE if any(word.replace(" ", "") in folded for word in _HEAD_WORDS) else ""


def _attributes(row: Any) -> Mapping[str, Any]:
    found = row.get("attributes") if isinstance(row, Mapping) else None
    return found if isinstance(found, Mapping) else {}


def _period(attributes: Mapping[str, Any]) -> tuple[dt.date | None, dt.date | None]:
    return _day(attributes.get("period_start")), _day(attributes.get("next_end")) or _day(attributes.get("period_end"))


CURRENT, NEXT = "current", "next"


def fiscal_part(start: Any, end: Any, next_end: Any, day: Any) -> str:
    """这一天落在账套会计期间的哪一段：本年（``period_start``～``period_end``）回 `CURRENT`；本年之后、次年止（``next_end``）
    之内回 `NEXT`；都不在（或期间没报全、日期认不出）回空串。参数是 `YYYY-MM-DD` 字符串或日期。"""
    start, end, next_end, day = (_day(value) for value in (start, end, next_end, day))
    if not (start and end and day):
        return ""
    if start <= day <= end:
        return CURRENT
    return NEXT if next_end and end < day <= next_end else ""


def _newer_unknown(items: list, chosen: list, span) -> bool:
    """「新年度账套还没建」核不了：同一组里（调用方给的同一家公司同一个分店的账套）有会计期间没报全的账套（CC 桌面版读
    ISPRD 失败、文件缺失时目录里没有起止，可能正是新年度那份），或有本年起始晚于所选旧账套本年止的账套（新年度账套已在）。"""
    ends = [_day(span(item)[1]) for item in chosen]
    for item in items:
        if item in chosen:
            continue
        start, end, _next_end = span(item)
        start, end = _day(start), _day(end)
        if not (start and end):
            return True
        if any(last and start > last for last in ends):
            return True
    return False


def for_day(items: Any, day: Any, span) -> list:
    """按单据日期选账套（T1 定时任务跟随公司当年账套、自动推的「推往的须是按日期选出的那份」、上面的期间硬闸共用）：
    先找本年期间覆盖这一天的；没有，就用期间里含这一天的旧账套（次年段，新年度账套还没建）。``span(item)`` 回
    ``(period_start, period_end, next_end)``。两份同期照样都回（调用方按「多于一份」停下）。退到次年段前要确认新年度账套
    确实还没建（`_newer_unknown`）：同组里有期间没报全的、或本年起始更晚的账套就回空表（调用方停下、交人，审查处理 10-16）。"""
    items = [item for item in items or ()]
    current = [item for item in items if fiscal_part(*span(item), day) == CURRENT]
    if current:
        return current
    following = [item for item in items if fiscal_part(*span(item), day) == NEXT]
    return [] if following and _newer_unknown(items, following, span) else following


def for_month(items: Any, first: Any, last: Any, span) -> list:
    """按月取账套（月结台账、主档页、档位统计按期间取单）：本年期间与这个月（``first``～``last``）有重叠的；没有，就用次年段与
    这个月有重叠的旧账套（同 :func:`for_day` 的次年段规则与「新年度账套确实还没建」的核对）。"""
    items = [item for item in items or ()]
    first, last = _day(first), _day(last)
    if not (first and last):
        return []

    def overlaps(item, part):
        start, end, next_end = (_day(value) for value in span(item))
        if not (start and end):
            return False
        if part == CURRENT:
            return start <= last and end >= first
        return bool(next_end) and end < last and next_end >= first and next_end > end

    current = [item for item in items if overlaps(item, CURRENT)]
    if current:
        return current
    following = [item for item in items if overlaps(item, NEXT)]
    return [] if following and _newer_unknown(items, following, span) else following


def next_year(start: str) -> str:
    """会计年度起始日的下一年（只换年份）。"""
    return f"{int(start[:4]) + 1}{start[4:]}"


def year_of(book: Mapping[str, Any], day: str) -> str:
    """单据日期 ``day`` 记在账套 ``book`` 的哪个年度（起始日）：本年期间一段只有一年的就是期间起始日；一段跨几年的（MR.ERP 有 2023 到 2026 一段的，
    01-02 真写）是 ``day`` 所在的那一年，否则第二年起的单认不出自己那一年用的是哪本。不在本年期间里的照旧是期间起始日。"""
    start, end, day = (str(value or "")[:10] for value in (book.get("period_start"), book.get("period_end"), day))
    if not start or not end or not next_year(start) <= day <= end:
        return start
    year = f"{day[:4]}{start[4:]}"
    return year if year <= day else f"{int(day[:4]) - 1}{start[4:]}"


def carried(chosen: Any, day: str, book: Mapping[str, Any]) -> list:
    """``chosen``（见 :func:`years_around`）交给 :func:`chosen_for` 之前：``book`` 本年期间一段跨几年、``day`` 这一年还没记过的，接着用之前
    最近那一年记的（新一年的第一张单、以前只记在期间起始日名下的；不看是不是早于 ``book`` 的起始日：不见了的那本可能起得更早）。只有一年的、这一年记过的原样回。"""
    chosen, year = list(chosen or ()), year_of(book, day)
    if year == str(book.get("period_start") or "")[:10] or years_around(chosen, day)[0]:
        return chosen
    earlier = [(at if len(at) == 10 else f"{at[:4]}-01-01", key) for at, key in chosen if len(at) >= 4]
    last = max((at for at, _key in earlier if at < year), default="")
    return chosen + [(year, key) for at, key in earlier if at == last]


def years_around(chosen: Any, day: str) -> tuple:
    """各年度选过的账套（``chosen``：``[(年度起始日或年份, 账套键)]``）里，这一天所在年度的与上一年度的 ``((年度, 键) 或 None, 同前)``；
    几条都管着的取起始最晚的。"""
    own, before = [], []
    for start, key in chosen or ():
        if len(start) < 4:
            continue
        begins = start if len(start) == 10 else f"{start[:4]}-01-01"
        if begins <= day < next_year(begins):
            own.append((start, key))
        elif next_year(begins) <= day < next_year(next_year(begins)):
            before.append((start, key))
    return max(own, default=None), max(before, default=None)


def listed_keys(books: Any, key=lambda item: item.get("key")) -> set:
    """这家此刻的账套键，给 :func:`chosen_for` 判「选过的那本还在不在」：会计期间没读到的（这次读失败，目录里只剩名字）不算在内——说不出它管
    不管这一天，不能当成「在，只是不管」而去用剩下的那本。"""
    return {key(item) for item in books or () if item.get("period_start") and item.get("period_end")}


def chosen_for(chosen: Any, day: str, here: Any, listed: Any, following: bool) -> tuple:
    """人为这一天选过的那本（ERP、Cowork 同一句，D-213、D-222）：``(年度, 账套键, 不见了没有)``，没选过、选过的已不管这一天回
    ``("", "", False)``。``chosen`` 见 :func:`years_around`；``here``：按日期选出的几本的键；``listed``：这家此刻的全部账套键
    （:func:`listed_keys`，期间没读到的不算在内）；``following``：选出的是往年账套的次年段（今年的还没建）。

    选过的那本不在 ``listed`` 里（位置去掉了、电脑没报上来）= 不见了：不拿剩下的顶替，要问人，它回来了就用它。先看这一天所在年度
    选过的；没有、又落在次年段的，看上一年度选过的——那本不见了，答案记在今年名下（回的年度是今年），不改去年的。"""
    own, before = years_around(chosen, day)
    if own and (own[1] in here or own[1] not in listed):
        return own[0], own[1], own[1] not in here
    if following and before:
        if before[1] in here:
            return before[0], before[1], False
        if before[1] not in listed:
            return next_year(before[0]), before[1], True
    return "", "", False


def conflict(adapter: object, account: Mapping[str, Any] | None, *, fields: Mapping[str, Any] | None) -> str:
    """→ 对不上的原因码（`PERIOD_MISMATCH`：单据日期不在账套整个会计期间里），没有确定的冲突返回 ''。只核 Express。"""
    if str(adapter or "").strip().lower() != "express" or not isinstance(account, Mapping):
        return ""
    attributes = account.get("attributes") if isinstance(account.get("attributes"), Mapping) else {}
    fields = fields if isinstance(fields, Mapping) else {}
    day = _day(fields.get("date"))
    start, end = _period(attributes)
    if day and start and end and not start <= day <= end:
        return PERIOD_MISMATCH
    return ""


__all__ = ["CONFLICT_MESSAGES", "CURRENT", "NEXT", "PERIOD_MISMATCH", "chosen_for", "conflict", "fiscal_part", "for_day",
           "carried", "listed_keys", "next_year", "printed_branch", "year_of", "years_around"]
