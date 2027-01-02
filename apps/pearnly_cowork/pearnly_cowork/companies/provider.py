"""Cowork 交给共用层的 provider（ADR-020，hooks `pearnly_assistant_projects`）：CC 的对话按公司主档归组。

共用层（`pearnly_core.assistant.projects`）只认这里的 `KIND / PERIOD / SCOPE / allowed / view / context`：
- `allowed`：主档在，且这个人能录入（`scope.allowed("intake")`）。
- `view`：侧栏组头显示的名称与副标题（税号）。
- `context`：给 CC 的公司说明（`service.context_text`），出错记日志、回空串，不挡发话。
- `SCOPE = False`：对话不再指定分店（12-16 取消分店选择器：正式租户没人用，要哪个分店的账套直接选本对话账套）；存量会话
  记着的分店号不再起作用（共用层照旧传进来，这里一律不看）。
- `LEDGER` / `ledgers`：本对话账套（共用层 `pearnly_core.assistant.ledger`，A 线 11-12）：这家的账套（各分店），
  覆盖本月的按 `identity.covering`，多本时按记住的现用账套 / 可写优先（`current_book.pick`，同定时任务与自动推），恰好一本即默认；
  一本都不覆盖用最新一本可写的（同原右栏兜底）。编号 = 账套与电脑无关的编号（`identity.book_id`，同 ERP 的 ``book_key``，
  A 线 11-12）；以前存下的写法（:func:`is_book`）读时经 :func:`canonical_ledger` 映射。
- `API` / `SECTIONS`：给页面的声明（共用层 `projects.listing` 原样转交）：公司接口的方法前缀，与 Cowork 有的全部分区
  （页面只出声明了的；`sections()` 按本人收窄：改名、删除只给管理员；ERP 声明自己的一份，见 `pearnly_erp_portal.masters.cc_projects`）。
"""
from datetime import date, timedelta
from itertools import islice

import frappe

from pearnly_cowork.access import scope
from pearnly_cowork.companies import identity
from pearnly_cowork.companies.access import COMPANY

KIND = "company"
PERIOD = True
SCOPE = False
LEDGER = True
LEDGER_SEP = "|"
LEDGER_OPTIONS_MAX = 50
API = "pearnly_cowork.companies.api."
# 待处理、月结台账、知识库、单据文件夹、定时任务、记住的选择、申报草稿；从账套目录添加公司、改名、删除、刷新账套
SECTIONS = ("pending", "month", "notes", "folders", "tasks", "choices", "drafts", "create", "rename", "delete", "catalog")
MANAGE = ("rename", "delete")  # 改名、删除公司只给 Cowork 管理员（11-07 定案 #2）


def connect() -> dict:
    """设置 → 连接最上面的 MR.ERP 一行（11-07）：Cowork 的 MR.ERP 主连接接口（`connections.api`，谁能改网址、授权由它判）；
    下面的电脑列表（`computers`，页面按声明出，欠账 B50）。"""
    from pearnly_core.cc_desktop import log_access
    from pearnly_core.remote import access as remote_access

    found = {"mrerp": "pearnly_cowork.connections.api.", "computers": "pearnly_cowork.folder_intake.api.computers",
             **remote_access.declared()}  # 远程控制（ADR-030）
    # 电脑那一行「···」→「取日志」（NLT #9）：只给管理员（接口在服务端同样核）
    if log_access.is_admin():
        found["logs"] = "pearnly_cowork.folder_intake.logs_api."
    return found


def sections() -> tuple:
    """本人看到的分区：改名、删除只给 Cowork 管理员（`service.require_manage` 在服务端同样拦）。"""
    admin = scope.administrator()
    return tuple(item for item in SECTIONS if admin or item not in MANAGE)


def allowed(ref, user) -> bool:
    if not scope.allowed("intake", user):
        return False
    return bool(isinstance(ref, str) and ref and len(ref) <= 140 and frappe.db.exists(COMPANY, ref))


def only(user, mode="chat") -> str:
    """本人能用的公司主档恰好一家时回它（共用层新对话自动选上，`assistant.projects.only`）；没有录入功能、零家、多家回空。
    ``mode="operator"``：不能代录的（账本是 MR.ERP、账套全在云端 Express，12-22）不算在内，同选公司弹窗的名单。"""
    if not scope.allowed("intake", user):
        return ""
    if mode == "operator":
        from pearnly_cowork.companies import service

        rows = frappe.get_all(COMPANY, fields=service.FIELDS, order_by="creation asc", limit_page_length=0)  # bounded: 本租户的公司主档，几十到几百家
        # 数到第二家能代录的就停；账套目录与云端名单都有请求内缓存，只查一次
        names = list(islice((row.name for row in rows if not service.operator_refusal(row)), 2))  # loop-query: 同上，请求内缓存
        return names[0] if len(names) == 1 else ""
    names = frappe.get_all(COMPANY, pluck="name", order_by="creation asc", limit_page_length=2)
    return names[0] if len(names) == 1 else ""


def view(refs, user) -> dict:
    """`{编号: {title, subtitle}}`；不存在的、这个人不能用的不给（那些对话显示在「最近」）。"""
    names = [ref for ref in dict.fromkeys(refs or ()) if isinstance(ref, str) and ref][:500]
    if not names or not scope.allowed("intake", user):
        return {}
    from pearnly_cowork.companies import service

    rows = frappe.get_all(COMPANY, filters={"name": ["in", names]}, fields=service.FIELDS, limit_page_length=0)
    # operator: False = 不能代录（账本是 MR.ERP、账套全在云端 Express）：代录模式里选不到它（12-22）；能代录的不带
    return {row.name: {"title": row.title or "", "subtitle": row.tax_id or "",
                       **({"operator": False} if service.operator_refusal(row) else {})} for row in rows}  # loop-query: 账套目录与云端名单都有请求内缓存，只查一次


def ledger_id(connection, key) -> str:
    return f"{connection or ''}{LEDGER_SEP}{key or ''}"


def ledger_parts(value) -> tuple[str, str]:
    """本对话账套编号 → (连接, 账套键)；认不出回两个空串。"""
    connection, sep, key = str(value or "").partition(LEDGER_SEP)
    return (connection, key) if sep and connection and key else ("", "")


def _month(period) -> str:
    if period:
        return str(period)
    from frappe.utils import nowdate

    return str(nowdate())[:7]


def ledgers(ref, period, work_scope, user, mode="") -> dict:
    """这家这个月可选的账套与默认（见文件头；``work_scope`` 不看，12-16）。只读：读接口也调（`listed_books`，不补存主档税号）。
    ``mode="operator"``：代录里的，不含云端 Express（`service.operable_sets`，12-22）。"""
    from pearnly_cowork.companies import service

    if not service.exists(ref):
        return {"options": [], "default": ""}
    row = service.get(ref)
    sets = service.listed_books(row, None)
    if mode == "operator":
        sets = service.operable_sets(sets)
    month = _month(period)
    covering, left = identity.covering(sets, month), ()
    if len(covering) > 1:
        workspace = frappe.db.get_value(COMPANY, ref, "workspace")
        chosen = _current(workspace, row.get("identity"), f"{month}-01", covering)
    elif covering:
        # 选过的那本不见了、只剩这一本：不拿它当默认，请人选（D-222，同 ERP）
        # 没选过、但这家一直写的那本不见了的也一样（12-31，`left_over.settled`）
        left = covering if _left_over(ref, row, month, covering[0], mode) or _elsewhere(ref, month, covering[0], mode) else ()
        chosen = None if left else covering[0]   # 名字带上位置，看得出是另一处的（D-297）
    else:
        usable = identity.writable_first(sets)
        chosen = (usable or [None])[0]  # 一本都不覆盖：最新一本可写的
        if len(usable) > 1 and not chosen.get("period_end"):
            chosen = None   # 几本都没报会计期间：分不出哪本最新，也不随便摆一本（同 ERP）
        # 最新那一年该用哪本就是哪本（选过的、一直写的）；说不出（一直写的那本不见了、同期几本没选过）就空着请人选，不随便摆一本（D-315）
        # 先看它次年段的最后一个月（今年的账套还没建、记在去年那本次年段里的，选过哪本记在今年名下），再看本年段的（同 ERP）
        for own in dict.fromkeys(str((chosen or {}).get(name) or "")[:7] for name in ("next_end", "period_end")):
            there = ledgers(ref, own, work_scope, user, mode) if own and own != month else None
            if there and any(item["covers"] for item in there["options"]):
                chosen = next((item for item in usable if item["identity"] == there["default"]), None)
                break
    marked = {id(item) for item in covering}
    ordered = covering + [item for item in sets if id(item) not in marked and item.get("writable") is not False]
    shown = ordered[:LEDGER_OPTIONS_MAX]
    options = [{"id": item["identity"], "label": label, "covers": id(item) in marked}
               for item, label in zip(shown, identity.ledger_labels(shown, left))]
    return {"options": options, "default": chosen["identity"] if chosen else ""}



def remember_picked(company, connection, key) -> None:
    """人在任务表单里给任务选了这本：是「剩下的那本」就记成它管的那一年（与次年段）的选择，到点不再停；不是的不记（D-222）。按这本自己的
    分店与期间看，不看今天是哪个月。"""
    from pearnly_cowork.companies import current_book, left_over, service

    if not service.exists(company) or not scope.allowed("intake", frappe.session.user):
        return
    row, workspace = service.get(company), frappe.db.get_value(COMPANY, company, "workspace")
    every = [item for item in service.listed_books(row, None, each_place=True) if item["connection"] == connection]
    book = next((item for item in every if _same_key(item["key"], key)), None)
    if book is None or not book.get("period_start"):
        return
    listed, mine = current_book.listed_of(every), identity.for_branch(every, book.get("branch"))
    days = [book["period_start"], *([(date.fromisoformat(book["period_end"]) + timedelta(days=1)).isoformat()] if book.get("next_end") else [])]
    for day in days:
        found = identity.for_day(mine, day)
        if len(found) != 1 or found[0] is not book:
            continue
        picked = left_over.checked(current_book.pick(workspace, row.get("identity"), day, found, listed), row.get("identity"), day, every)  # loop-query: 至多两段
        if picked and picked[0].get("away"):
            _record(current_book.answer(workspace, row.get("identity"), day, found, next(iter(current_book.keys_of(found))), listed, asked=True))  # loop-query: 同上


def _record(found) -> None:
    for path in (frappe.get_hooks("cowork_remember_policy") or ()) if found else ():
        frappe.get_attr(path)(found["workspace"], found["key"], found["stored"], drop=found["drop"])


def _elsewhere(ref, month, book, mode) -> bool:
    from pearnly_cowork.companies import left_over

    used = left_over.settled(ref, month, mode)
    return bool(used) and not any(_same_key(used[1], key) for _connection, key in book.get("places") or [("", book.get("key"))])


def _left_over(ref, row, month, book, mode="") -> list:
    """这个月只有 ``book`` 一本，而这家选过的是另一本、那本不见了（`current_book.answer`）：要记下的 ``[{...}]``，每条连接一条；
    不是这种情形回空表。"""
    from pearnly_cowork.companies import current_book, service

    workspace = frappe.db.get_value(COMPANY, ref, "workspace")
    every = service.listed_books(row, None, each_place=True)
    if mode == "operator":
        every = service.operable_sets(every)  # 选过的那本在云端、代录写不了：同样不拿剩下的当默认
    found = []
    for connection, key in book.get("places") or [(book.get("connection"), book.get("key"))]:
        mine = [{**book, "connection": connection, "key": key}]
        listed = current_book.listed_of(item for item in every if item["connection"] == connection)
        if current_book.chosen_for(workspace, row.get("identity"), f"{month}-01", mine, listed)[2]:  # loop-query: 一本账所在的几条连接
            found.append(current_book.answer(workspace, row.get("identity"), f"{month}-01", mine,  # loop-query: 同上
                                             next(iter(current_book.keys_of(mine))), listed))
    return [item for item in found if item]


def remember_ledger(ref, period, ledger_id, user=None) -> None:
    """人在对话的账套选择器里选了一本（共用层 `assistant.ledger._remember` 调）：选过的那本不见了、只剩这一本时记下这一年用它，
    不再问（D-222，同 ERP `cc_projects.remember_ledger`）。别的情形照旧不记。写经钩子交给历史域（companies 不导入 history）。"""
    from pearnly_cowork.companies import current_book, service

    if not service.exists(ref) or not scope.allowed("intake", user or frappe.session.user):
        return
    row, month = service.get(ref), _month(period)
    covering = identity.covering(service.listed_books(row, None), month)
    if len(covering) != 1 or not is_book(covering[0], ledger_id):
        return
    book, answers = covering[0], _left_over(ref, row, month, covering[0])
    if not answers and _elsewhere(ref, month, book, ""):   # 没选过、一直写的那本不见了：选了剩下的同样记住
        workspace, every = frappe.db.get_value(COMPANY, ref, "workspace"), service.listed_books(row, None, each_place=True)
        answers = [current_book.answer(workspace, row.get("identity"), f"{month}-01", [{**book, "connection": connection, "key": key}], next(iter(current_book.keys_of([{"key": key}]))),  # loop-query: 一本账所在的几条连接
                                       current_book.listed_of(item for item in every if item["connection"] == connection), asked=True)
                   for connection, key in book.get("places") or [(book.get("connection"), book.get("key"))]]
    for found in filter(None, answers):
        _record(found)


def _current(workspace, company, day, covering) -> dict | None:
    """覆盖这个月的有几本时默认哪本：这家记住的现用账套，没记过就是唯一写得进的那本（同 `current_book.pick`），都不是回 None（问一次）。
    现用账套按连接上的账套键记（定时任务、自动推在各自连接上问、记）：同一组账套经几条连接报上来时逐条看，只有一条记过、或几条
    记的是同一本才用；记的不是同一本就不替人定。"""
    from pearnly_cowork.companies import current_book

    picked = {}
    for connection in dict.fromkeys(place[0] for item in covering for place in item["places"]):
        mine = [{**item, "connection": connection, "key": key} for item in covering for owner, key in item["places"] if owner == connection]
        found = current_book.remembered(workspace, company, day, mine) if len(mine) == len(covering) else []  # loop-query: 这几本账所在的几条连接
        if len(found) == 1:
            picked[found[0]["identity"]] = True
    if picked:
        return next((item for item in covering if item["identity"] in picked), None) if len(picked) == 1 else None
    writable = identity.writable_first(covering)
    if len(writable) != 1:
        return None
    for connection, key in writable[0]["places"]:  # 只有一本写得进、这一年选过的却是别的那本：不替人换（D-222）
        mine = [{**item, "connection": connection, "key": place[1]} for item in covering for place in item["places"] if place[0] == connection]
        _year, chosen, _gone = current_book.chosen_for(workspace, company, day, mine, current_book.listed_of(mine))  # loop-query: 同上
        if chosen and chosen not in current_book.keys_of([{"key": key}]):
            return None
    return writable[0]


def book_of(ref, value, work_scope="") -> dict | None:
    """本对话账套编号（此刻的，或以前存下的写法，:func:`is_book`）→ 这家的那本账套（`service` 的样子，带 ``places``）；
    不是这家的、认不出回 None。只读。"""
    from pearnly_cowork.companies import service

    text = str(value or "")
    if not text or not service.exists(ref):
        return None
    return next((item for item in service.listed_books(service.get(ref), None) if is_book(item, text)), None)


def is_book(item, value) -> bool:
    """``value`` 是不是这本账套的编号：此刻的编号，或以前给它的写法——11-12 以前的「连接|键」、没认出文件号时按（连接，账套键）
    算的编号（11-12 至 12-23 存下的都是它；电脑后来才报文件号的也是）。在它的每一处上比。"""
    value = str(value or "")
    if not value:
        return False
    if item.get("identity") == value:
        return True
    connection, key = ledger_parts(value)
    return any((place[0] == connection and _same_key(place[1], key)) if key else identity.book_id(*place) == value
               for place in item.get("places") or [(item.get("connection"), item.get("key"))])


def canonical_ledger(ref, value) -> str:
    """共用层读本对话账套 / 写入计划时的映射（``canonical_ledger`` 钩子）：旧编号（:func:`is_book`）换成这本现在的编号，
    认不出照原样（按失效处理，同账套从目录消失）。"""
    found = book_of(ref, value)
    return found["identity"] if found else str(value or "")


def _same_key(left, right) -> bool:
    from pearnly_core.express_rules.targets.identity import normalize_express_account_key as norm

    return norm(left).casefold() == norm(right).casefold()


def context(ref, period, work_scope, user) -> str:
    from pearnly_cowork.companies import service

    try:
        return service.context_text(ref, period or "", ledger=True)
    except Exception:
        frappe.log_error(title="Cowork company context failed")
        return ""


def guide_ledger(session_id, project=None) -> str:
    """业务菜单按账本过滤（共用 `assistant.guide.registry.ledger_of` 调，hooks ``pearnly_guide_ledger``，同 ERP `express.conversation.guide_ledger`）：
    这段对话挂的公司（新对话页给 ``project`` = 选的公司）主档接的是哪种账本。本地 / 云端 Express 现在分不出，一律按本地；没挂公司回
    ``"no_company"``，主档不在回 ``"none"``。只对 Express 的业务在 MR.ERP 公司上因此不出（以前出了也只能卡在没有选项的账套题）。"""
    from pearnly_core.assistant import projects

    company = projects.of_session(session_id)[0] if session_id else str(project or "")
    if not company:
        return "no_company"
    adapter = frappe.db.get_value(COMPANY, company, "adapter")
    if adapter is None:
        return "none"
    return "mrerp" if adapter == "mrerp" else "express_local"
