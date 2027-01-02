"""ERP 的单写进哪一份 Express 账套（ADR-025）：按本公司税号 + 分店 + 单据日期，在 CC 桌面版报来的账套里选。

账套名单是共用机器通道记的（`pearnly_core.cc_desktop.books`：各台电脑心跳报的整份名单，带公司、税号、分店、会计期间、能不能写）。
按日期挑与 Cowork 推送、定时任务同一条规则（`express_rules.targets.account_match.for_day`）：本年期间覆盖这一天的；没有就用期间
含这一天的旧账套（次年段，新年度账套还没建）。

- 一份都没有：停下（``express.account_set_missing``），每分钟再看（电脑报了新年度账套就接着写）；
- 同期两份：这家公司这个会计年度选过就用选的，没选过停下等人在 ERP 里选一次（``account_set``，记住复用）；选过的那份不在名单里、
  只剩一份时同样停下问，不用剩下的那份（:func:`remembered`，D-213）；没选过的，这一年一直写的那份不在了也一样（D-309）；
- 选出的那份没有一台电脑能写：停下（``express.no_writer``），每分钟再看。

CC 对话 / 代录任务里（A 线 11-12）：调用方经 `conversation.wanted` 传 ``wanted``（本对话账套的账套键）：就用这家名单里的那一本，
不按单据日期另判、不另选别的账套；不在这家名单里 → 没有账套；空串（本对话账套未定）→ ``ledger_needed``；
``conversation.NO_LEDGER``（这家这个月一本可选的都没有，12-05）→ 没有账套（不带 ``missing``：不是选定的那本没连上）。单据日期落在这本的整个
会计期间（本年起 ~ 次年止）之外 → 期间不符（``express.account_period_mismatch``，不写）：Express 原生录单同样拒（Message#70），
判据同 Cowork 推送（`account_match.conflict`）；账套没报期间的不拦。
"""
import re

import frappe
from frappe import _
from pearnly_core.cc_desktop import books
from pearnly_core.express_rules.push import reuse
from pearnly_core.express_rules.targets import account_match

from pearnly_erp_portal.express import choices, contracts, conversation


def year_subject(day, book) -> str:
    """「这个会计年度」的记法：账套本年期间的起始日（同一份账套整年同一个键；一段跨几年的按单据所在那一年，`account_match.year_of`）；
    没报期间按单据日期的年份。"""
    return f"year:{account_match.year_of(book, str(day)[:10]) or str(day)[:4]}"


def option_name(book) -> str:
    """同期几份账套让人选时每一份怎么写：账套名 + 所在位置（同名的副本与真账只有位置不同，如 C 盘副本与 S 盘的年度文件夹）。"""
    return " · ".join(part for part in (book.get("label"), book.get("path")) if part)


def _listed(company_row) -> set:
    return account_match.listed_keys(books_of(company_row))


def candidates(company_row, day) -> list:
    tax = contracts.tax13(company_row.get("tax_id"))
    if not tax:
        return []
    return books.for_day(books.for_company(tax, company_row.get("branch")), day)


def named(company_row, wanted) -> dict | None:
    """这家公司（税号 + 分店）名单里的那一本（``wanted`` 是账套键）；不在名单里回 None。"""
    tax = contracts.tax13(company_row.get("tax_id"))
    # 一批单一起判定时同一家的账套名单只取一次（只读）
    every = reuse.once(("erp_books", tax, company_row.get("branch")),
                       lambda: books.for_company(tax, company_row.get("branch"))) if tax and wanted else []
    return next((item for item in every if item["key"] == wanted), None)


def remembered(company, day, found, listed) -> tuple:
    """同期的几本（``found``，不空）里这家这一年记住的那本：``(记法, 那本或 None, 要不要问)``；要问的是 :data:`AWAY`（选过的那本不在名单里，它回来了就用它）
    或 :data:`UNCHOSEN`（没选过），不用问的回空串。``记法``：答案、改选都记在它名下。只剩别的、而选过的那本不在名单里（``listed``：这家此刻的全部账套键；
    位置去掉、电脑没报上来）：要问，不拿剩下的顶替（D-213）。Express 与 MR.ERP 同一条。

    先看这一天所在年度选过的，再看剩下那本自己年度的：夜里只剩去年那本（次年段含这一天）时，去年选过它不等于今年也用它。只剩去年那几本、今年从没选过的，
    照去年选的；去年选的那本不在了要问，答案记在今年名下，不改去年的。

    从没选过、只剩一本的，再看这一年最近写成的是哪本（:func:`wrote` 记的，D-309）：就是它照写；是另一本、那本不在名单里了，同「选过的那本不见了」。
    只连着一本时就开始写的公司从来没被问过，光看选没选过认不出剩下的那本。没写过的照旧直接用。"""
    day, here = str(day)[:10], {item["key"]: item for item in found}
    following = not str(found[0].get("period_start") or "")[:10] <= day <= (str(found[0].get("period_end") or "")[:10] or "9999")
    subject = year_subject(day, found[0])
    year, key, away = account_match.chosen_for(account_match.carried(choices.years_chosen(company), day, found[0]), day, here, listed, following)
    if year:
        return "year:" + year, here.get(key), AWAY if away else ""
    book = here.get(choices.chosen(company, choices.ACCOUNT_SET, subject))
    if book is None and len(found) == 1:
        year, _key, away = account_match.chosen_for(account_match.carried(choices.years_written(company), day, found[0]), day, here, listed, following)
        if away:
            return "year:" + year, None, AWAY
    return subject, book, UNCHOSEN if book is None and len(found) > 1 else ""


def away_key(company, day, found, listed) -> str:
    """选过（没选过的，一直写的）、此刻不在名单里的那本的键（:func:`remembered` 要问 :data:`AWAY` 的那本；``found`` 空着——这一天一本都选不出——时同样认）；没有回空串。
    Express 与 MR.ERP 同一条。"""
    day = str(day)[:10]
    following = not found or not str(found[0].get("period_start") or "")[:10] <= day <= (str(found[0].get("period_end") or "")[:10] or "9999")
    chosen = account_match.carried(choices.years_chosen(company), day, found[0]) if found else choices.years_chosen(company)
    here = {item["key"] for item in found}
    year, key, away = account_match.chosen_for(chosen, day, here, listed, following)
    if not year and len(found) < 2:   # 从没选过的：一直写的那本（同 :func:`remembered`，D-322）
        written = account_match.carried(choices.years_written(company), day, found[0]) if found else choices.years_written(company)
        _year, key, away = account_match.chosen_for(written, day, here, listed, following)
    return key if away else ""


AWAY, UNCHOSEN = contracts.BOOK_GONE, "unchosen"


EXPRESS_KEY = re.compile(r"[0-9a-f]{40}")   # Express 账套键（`cc_desktop.contracts.book_key`）；MR.ERP 的是它自己的账套编号


def of_ledger(company, key) -> bool:
    """这个账套键是不是公司此刻接的那种账本的。换过账本（Express 改接 MR.ERP 或反过来）的，以前那种账本的账套不算「一直写的那本」：它永远不会
    在现在的名单里，记了会把公司的单全拦下。两种都没接（断开着）的照收，接过 MR.ERP 的除外（分不出再接的是哪种）。"""
    row = choices.company_ledger(company) or {}
    now = choices.ledger_kind(row)
    if not now:
        return not row.get("mrerp_connection")
    return (now == contracts.LEDGER_EXPRESS) == bool(EXPRESS_KEY.fullmatch(str(key)))


def wrote(company, key, day, book=None) -> None:
    """这家公司的一张单 / 一笔收款（日期 ``day``）写成在 ``key`` 这本：记成这个会计年度最近写的那本（给 :func:`remembered` 认剩下的那本）。已经是它的不再写。
    ``book``：账套项（MR.ERP 的调用方自己带；Express 的按键查）。此刻已查不到这本的（刚写完就撤了），记在那天所在年度原有的那一行名下。"""
    day = str(day or "")[:10]
    if not company or not key or not day or not of_ledger(company, key):
        return
    found = book or books.find(key) or {}
    own = None if found.get("period_start") else account_match.years_around(choices.years_written(company), day)[0]
    subject = "year:" + own[0] if own else year_subject(day, found)
    if choices.chosen(company, choices.WRITTEN_BOOK, subject) != key:
        choices.remember(company, choices.WRITTEN_BOOK, subject, key, option_name(found))


def usual(company, day, book) -> bool:
    """没选过账套的，``book`` 就是这家这一天所在年度一直写的那本（:func:`wrote`）：停着等它的单，它回来了照写（`choices.returned`）。"""
    day = str(day)[:10]
    own = account_match.years_around(account_match.carried(choices.years_written(company), day, book), day)[0]
    return bool(own) and own[1] == book["key"]


def hold_of(picked) -> str:
    """要人选账套的停下原因：选过的（或一直写的）那本不见了的另记（:data:`contracts.BOOK_AWAY`，它回来了自己接着写）。"""
    return contracts.BOOK_AWAY if picked.get("asks") == AWAY else f"{contracts.CHOICE}:{choices.ACCOUNT_SET}"


def pick(company_row, day, wanted=None) -> dict:
    """``{book, reason, options}``：选出的账套（`books.for_company` 那一项），或停下的原因与可选的几份。``wanted``：本对话账套
    （见文件头；None = 按日期选）。定下的那本此刻不在名单里的另带 ``away``（它的键）：单在等它回来。"""
    if not contracts.tax13(company_row.get("tax_id")):
        return {"book": None, "reason": contracts.NO_TAX, "options": []}
    if wanted is not None:
        if not wanted:
            return {"book": None, "reason": conversation.LEDGER_NEEDED, "options": []}
        if wanted == conversation.NO_LEDGER:
            return {"book": None, "reason": contracts.NO_BOOK, "options": []}
        book = named(company_row, wanted)
        if book is None:
            # 本对话账套不在名单里（没连接）：停下不另挑；``missing`` 让写账判定照实说那本没连接（`recorded_missing_text`）
            return {"book": None, "reason": contracts.NO_BOOK, "options": [], "missing": True, "away": wanted}
        if account_match.conflict("express", {"attributes": book}, fields={"date": day}):
            return {"book": book, "reason": contracts.PERIOD_OUTSIDE, "options": []}
        if isinstance(wanted, conversation.Placed) and not wanted.fits(day):
            return {"book": None, "reason": conversation.LEDGER_NEEDED, "options": []}   # 没人选过、按这张的日期该用的不是它：停下问（D-315）
        return {"book": book, "reason": "" if book["writers"] else contracts.NO_WRITER, "options": []}
    found = candidates(company_row, day)
    listed = _listed(company_row)
    if not found:
        return {"book": None, "reason": contracts.NO_BOOK, "options": [], "away": away_key(company_row["name"], day, found, listed)}
    subject, book, asks = remembered(company_row["name"], day, found, listed)
    if book is None:
        if asks:
            return {"book": None, "reason": contracts.SEVERAL_BOOKS, "asks": asks, "subject": subject,
                    "away": away_key(company_row["name"], day, found, listed) if asks == AWAY else "",
                    "options": [{"code": item["key"], "name": option_name(item)} for item in found]}
        before = account_match.years_around(choices.years_chosen(company_row["name"]), str(day)[:10])[1]
        return {"book": found[0], "reason": "" if found[0]["writers"] else contracts.NO_WRITER, "options": [],
                "last_year": bool(before) and before[1] == found[0]["key"],   # 上一年度选过的就是它（`choices.returned`）
                "usual": usual(company_row["name"], day, found[0])}
    return {"book": book, "reason": "" if book["writers"] else contracts.NO_WRITER, "options": [], "recalled": True}


def _latest(company_row) -> list:
    """没有账套覆盖今天时（只剩往年的、或期间读不到）主档按公司读期间最晚的那份：回期间最晚的那几本（并列的都回，按名单顺序）。"""
    every = books_of(company_row)
    if not every:
        return []
    end = max(str(item.get("period_end") or "") for item in every)
    return [item for item in every if str(item.get("period_end") or "") == end]


def _subject_options(company_row, day, found) -> dict | None:
    subject, _book, asks = remembered(company_row["name"], day, found, _listed(company_row))
    return {"subject": subject, "options": [{"code": item["key"], "name": option_name(item)} for item in found]} if asks else None


def masters_choice(company_row, day) -> dict | None:
    """主档同步要人选一次的那种情况（11-15：同期几份账套没选过时不再默认读第一份——可能读到 C 盘副本）：
    ``{subject, options}``，与写单同一份记忆（`choices.ACCOUNT_SET`，按公司 × 会计年度）；不用选回 None。
    没有账套覆盖今天、期间最晚的有两本及以上并列时同样问一次、记住（11-30 云端：空模板 DAT 与 TEST 同为 2021，静默按名单取了 DAT）。"""
    found = candidates(company_row, day)
    found = found or _latest(company_row)
    return _subject_options(company_row, day, found) if found else None


def current(company_row, day, wanted=None) -> dict:
    """今天该写的那份（同期两份时按选过的，没选过取写得进的第一份；主档同步先看 :func:`masters_choice`，没选过就停下不读）。还没有今年的账套
    （只有往年的）就读会计期间最近的那份：主档按公司认，不因为没开今年的账套就读不到（10-24 测试机：按账套自动建的公司里
    有只剩往年账套的）。``wanted`` 给了（本对话账套）就是名单里那一本（不在名单里、未定回 None）。"""
    if wanted is not None:
        return named(company_row, wanted)
    found = candidates(company_row, day)
    if not found:
        latest = _latest(company_row)
        # 期间最晚的那本（并列几本时按选过的）；要问的回 None（:func:`masters_choice`：主档同步停着等人选，不落库、不停用任何档）
        _subject, book, asks = remembered(company_row["name"], day, latest, _listed(company_row)) if latest else ("", None, True)
        return None if asks else book or latest[0]
    _subject, book, asks = remembered(company_row["name"], day, found, _listed(company_row))
    if book:
        return book
    if asks and len(found) == 1:
        return None  # 记住的那本不在名单里、只剩这一本：等人选，不当现用的
    if len(found) > 1:
        found = [item for item in found if item["writable"]] or found
        # 没选过、同期几本：默认绝不落在 Express 自带的空白模板 DAT 上（12-16 云端真机：代录预检把 DAT 标了推荐）
        found = [item for item in found if not account_match.blank_template(item.get("path"))] or found
    return found[0]


NO_BOOK_LISTED = 5  # 说出几本已连接账套的期间（再多的不列）


def no_book_text(company_row, day, every=None) -> str:
    """「没有账套」给人看的一句（收款与 ERP 单据共用，用户 11-14 定）：已连接的几本都不覆盖这天 → 说出日期与各本的期间；
    一本都没连 → 这家公司没有已连接的账套。期间写到次年段末（选账套也认次年段，`for_day`）。"""
    if every is None:
        every = books_of(company_row)
    if not every:
        return _("This company has no connected Express account set")
    every = sorted(every, key=lambda item: str(item.get("period_start") or ""), reverse=True)[:NO_BOOK_LISTED]
    joiner = "、" if str(getattr(frappe.local, "lang", "") or "")[:2] in ("zh", "ja") else ", "
    listed = joiner.join(
        " ".join(part for part in (item.get("label") or item.get("key") or "", "–".join(
            str(value)[:10] for value in (item.get("period_start"), item.get("next_end") or item.get("period_end"))
            if value)) if part) for item in every)
    return _("{0} is outside the periods of the connected account sets: {1}").format(str(day or "")[:10], listed)


def recorded_missing_text() -> str:
    """单上记的本对话账套（建单时，`conversation.recorded`）此刻没连接（不在这家公司的名单里）：停下不另挑（12-02），每分钟再看。"""
    return _("The account set selected in the conversation is not connected")


def books_of(company_row) -> list:
    """这家公司（税号 + 分店）已连接的全部账套，不按日期挑。"""
    tax = contracts.tax13((company_row or {}).get("tax_id"))
    return books.for_company(tax, (company_row or {}).get("branch")) if tax else []


def company_no_book_text(company, day) -> str:
    """同 :func:`no_book_text`，按 ERP 公司名取税号与分店。"""
    row = frappe.db.get_value("ERP Company", company, ["tax_id", "branch"], as_dict=True) if company else None
    return no_book_text(row or {}, day)


def no_book_texts(companies) -> dict:
    """列表用（待处理）；账本是 MR.ERP 的公司说 MR.ERP 的账套：几家公司各查一次账套名单，回 ``{公司: 按日期出那句的函数}``，不逐行查。"""
    if not companies:
        return {}
    rows = frappe.get_all("ERP Company", filters={"name": ["in", sorted(companies)]}, fields=["name", "tax_id", "branch"],
                          limit_page_length=len(companies))
    from pearnly_erp_portal.mrerp import catalog, push as mrerp_push

    out = {}
    for row in rows:  # loop-query: 待处理里出现的几家公司，各查一次账套名单；一家几百张单共用
        if mrerp_push.handles(row.name):  # loop-query: 同上
            books = catalog.books_of(row.name)  # loop-query: 同上
            out[row.name] = lambda day, name=row.name, books=books: catalog.no_book_text(name, day, books)
        else:
            books = books_of(row)  # loop-query: 同上
            out[row.name] = lambda day, row=row, books=books: no_book_text(row, day, every=books)
    return out


def mrerp_no_book(company, day) -> str:
    """账本是 MR.ERP 的公司「没有账套」那一句（`mrerp.catalog.no_book_text`）；不是的回空。"""
    from pearnly_erp_portal.mrerp import catalog, push as mrerp_push

    return catalog.no_book_text(company, day) if day and mrerp_push.handles(company) else ""


__all__ = ["books_of", "candidates", "company_no_book_text", "current", "mrerp_no_book", "named", "no_book_text", "no_book_texts",
           "of_ledger", "option_name", "pick", "recorded_missing_text", "wrote", "year_subject"]
