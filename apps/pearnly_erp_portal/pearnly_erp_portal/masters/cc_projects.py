"""ERP 交给共用层的 provider（ADR-020，hooks `pearnly_assistant_projects`，2026-11-02）：ERP 版 CC 的对话按 ERP 公司归组。

共用层（`pearnly_core.assistant.projects`）只认这里的 `KIND / PERIOD / SCOPE / API / SECTIONS / allowed / view / context`：
- 公司就是 `ERP Company` 的一行（编号 = 文档名），不另建主档；`SCOPE = False`：ERP 一家公司已经是「税号 + 分店」，不再分店。
- `allowed`：能看公司（`company.read`），且这家在本人可见公司里（`company.allowed_companies`，只含启用的）。
- `view`：侧栏组头的名称与副标题（税号，不是总公司的带分店号）。
- `context`：给 CC 的公司说明（`cc_service.context_text`），出错记日志、回空串，不挡发话。
- `LEDGER` / `ledgers`：本对话账套（共用层 `pearnly_core.assistant.ledger`，A 线 11-12 D2，同 Cowork）：这家的 Express 账套（税号 +
  分店，`cc_desktop.books.for_company`）按月取覆盖的（`account_match.for_month`，同单据日期的次年段规则）在前；多本时按记过的
  「这家这一年用哪套」（`express.choices.ACCOUNT_SET`，同网页选一次），恰好一本即默认；一本都不覆盖用最新一本可写的。编号 = 账套键；
  名称 = 账套名 · 位置（`target.option_name`）。不接 Express 的公司（MR.ERP 账本、纯 ERP）回 None：不用本对话账套。写入见
  `express.conversation`。
- `API` / `SECTIONS`：给页面的声明（共用层 `projects.listing` 原样转交）：公司接口前缀与 ERP 有的分区——待处理、知识库、
  从账套添加公司（`create`，同 Cowork 的弹窗）、公司在 ERP 里改（`desk`：公司页「在浏览器中打开」）、记住的选择（`choices`：能看能删，
  欠账 B51）。Cowork 的月结台账、单据文件夹、定时任务、申报草稿、改名、删除、
  刷新账套 ERP 没有，页面就不出。
"""
import frappe

from pearnly_erp_portal.access import guard

KIND = "company"
PERIOD = True
SCOPE = False
LEDGER = True
LEDGER_OPTIONS_MAX = 50
API = "pearnly_erp_portal.masters.cc_companies."
SECTIONS = ("pending", "notes", "choices", "create", "desk")
REFS_MAX = 500


def sections() -> tuple:
    """本人看到的分区：「添加公司」（`create`）只给能建公司的人（`cc_service.can_build`，候选与建公司在服务端同样拦）。"""
    from pearnly_erp_portal.masters import cc_service

    return tuple(item for item in SECTIONS if item != "create" or cc_service.can_build())


def connect() -> dict:
    """设置 → 连接：电脑列表（`computers`，只读，欠账 B50）都声明；MR.ERP 一行只在 MR.ERP 账本开着时出（`MRERP_LEDGER_ENABLED`，
    主会话 11-07 定案 #13），开着也只给 ERP 管理员（这一行调的连接接口只限管理员，服务端判；别人不出这一行）。"""
    from pearnly_erp_portal import mrerp
    from pearnly_erp_portal.mrerp import connection

    # 浏览器里「连接」那一栏的电脑列表（只读，欠账 B50）：能看公司的人都有，按声明出、不按产品名写死
    from pearnly_core.remote import access as remote_access

    # 「···」移除一台不在线的电脑（云端 Express 第二阶段 4.10；能管公司的人，服务端判）
    found = {"computers": API + "computers", "remove_computer": API + "remove_computer",
             **remote_access.declared()}  # 远程控制（ADR-030）
    # 电脑那一行「···」→「取日志」（NLT #9）：只给管理员（接口在服务端同样核，`pearnly_core.cc_desktop.logs`）
    from pearnly_core.cc_desktop import log_access

    if log_access.is_admin():
        found["logs"] = "pearnly_core.cc_desktop.logs_api."
    if mrerp.enabled() and connection.is_admin():
        found["mrerp"] = "pearnly_erp_portal.mrerp.api."
    return found


def _visible(user) -> set:
    from pearnly_erp_portal.masters import cc_service

    if not user or user == "Guest" or not guard.has("company.read", user=user):
        return set()
    return set(cc_service.visible(user))


def only(user, mode="chat") -> str:
    """本人可见、启用的公司恰好一家时回它（共用层新对话自动选上，`assistant.projects.only`）；否则回空。``mode="operator"``：不能代录的
    （账本是 MR.ERP、账套全在云端 Express，12-22）不算在内，同选公司弹窗的名单。"""
    visible = _visible(user)
    if mode == "operator" and visible:
        from pearnly_erp_portal.masters import cc_service

        rows = frappe.get_all(cc_service.COMPANY, filters={"name": ["in", sorted(visible)]},  # bounded: 本人可见的公司（上一句已取的那份编号）
                              fields=["name", "express_enabled", "mrerp_connection", "tax_id", "branch"], limit_page_length=0)
        visible = visible - cc_service.not_operable(rows)
    return next(iter(visible)) if len(visible) == 1 else ""


def allowed(ref, user) -> bool:
    return isinstance(ref, str) and bool(ref) and len(ref) <= 140 and ref in _visible(user)


def view(refs, user) -> dict:
    """`{编号: {title, subtitle}}`；不存在的、停用的、这个人看不到的不给（那些对话显示在「最近」）。"""
    from pearnly_erp_portal.masters import cc_service

    seen = _visible(user)
    names = [ref for ref in dict.fromkeys(refs or ()) if isinstance(ref, str) and ref in seen][:REFS_MAX]
    if not names:
        return {}
    rows = frappe.get_all(cc_service.COMPANY, filters={"name": ["in", names], "is_active": 1},
                          fields=["name", "company_name", "tax_id", "branch", "express_enabled", "mrerp_connection"],
                          limit_page_length=REFS_MAX)
    # operator: False = 不能代录（账本是 MR.ERP、账套全在云端 Express）：代录模式里选不到它（12-22）；能代录的不带
    off = cc_service.not_operable(rows)
    return {row.name: {"title": row.company_name or row.name, "subtitle": cc_service.subtitle(row),
                       **({"operator": False} if row.name in off else {})} for row in rows}


def _this_month() -> str:
    from frappe.utils import nowdate

    return str(nowdate())[:7]


def _span(item):
    return item.get("period_start"), item.get("period_end"), item.get("next_end")


# 这个月没有哪本账套覆盖时（如 Express 演示账 Z1 账期在 2021），人在选择器里选过的那本记在这一项下（问一次记住）
FALLBACK_SUBJECT = "uncovered"


def _blank_template(book) -> bool:
    """Express 安装自带的空白模板账套：不能当默认去写（判据只在共用 `account_match.blank_template` 一处）。"""
    from pearnly_core.express_rules.targets import account_match

    return account_match.blank_template(book.get("path"))


def _covering(ref, period, mode=""):
    import calendar

    from pearnly_core.cc_desktop import books
    from pearnly_core.express_rules.targets import account_match
    from pearnly_erp_portal.express import contracts
    from pearnly_erp_portal.masters import cc_service

    row = frappe.db.get_value(cc_service.COMPANY, ref, ["name", "tax_id", "branch", "express_enabled"], as_dict=True) \
        if isinstance(ref, str) and ref else None
    if not row or not row.get("express_enabled"):
        return None, [], [], ""
    tax = contracts.tax13(row.get("tax_id"))
    every = books.for_company(tax, row.get("branch")) if tax else []
    if mode == "operator":
        every = cc_service.operable_books(every)
    month = str(period or "")[:7] or _this_month()
    year, number = int(month[:4]), int(month[5:7])
    first, last = f"{month}-01", f"{month}-{calendar.monthrange(year, number)[1]:02d}"
    return row, every, account_match.for_month(every, first, last, _span), first


def remember_ledger(ref, period, ledger_id, user=None) -> None:
    """人在对话的账套选择器里选了一本：记下来，下次同一家同样情况默认就是它（问一次记住）。同月几本都覆盖时记在该年度下
    （同 ``ledgers`` 里 ``choices.chosen`` 的那一项），没有哪本覆盖时记在 :data:`FALLBACK_SUBJECT` 下。"""
    from pearnly_core.express_rules.targets import account_match
    from pearnly_erp_portal.express import choices, push, target

    row, every, covering, first = _covering(ref, period)
    if row is None:
        return
    book = next((item for item in every if item["key"] == ledger_id), None)
    if book is None:
        return
    said = target.remembered(row.name, first, covering, account_match.listed_keys(every)) if covering else None
    subject = FALLBACK_SUBJECT if said is None else said[0] if len(covering) > 1 or said[2] else ""
    if subject:
        choices.remember(row.name, choices.ACCOUNT_SET, subject, ledger_id, target.option_name(book))
        push.link_now(row.name)


def ledgers(ref, period, work_scope, user, mode="") -> dict | None:
    """这家这个月可选的账套与默认（见文件头）；不接 Express 的公司回 None。只读。``mode="operator"``：代录里的，不含云端 Express
    （`cc_service.operable_books`，12-22）。"""
    from pearnly_core.express_rules.targets import account_match
    from pearnly_erp_portal.express import choices, target

    row, every, covering, first = _covering(ref, period, mode)
    if row is None:
        return None  # 账本是 MR.ERP（`mrerp.push.handles` 要求没勾 Express）或纯 ERP 公司
    if covering:
        # 选过的那本不在名单里、只剩一本：不拿剩下的当默认，请人选（同写单 `target.pick`，D-213）
        real, listed = covering, account_match.listed_keys(every)
        _subject, chosen, asks = target.remembered(row.name, first, covering, listed)
        if asks:
            # Express 自带的空白模板没人往里录：没选过它、旁边另有一本时不算「同期几本」，不为它问人（同下面不当默认）；人选过它的照它
            real = [item for item in covering if not _blank_template(item)] or covering
            _subject, chosen, asks = target.remembered(row.name, first, real, listed)
        chosen = None if asks else chosen or real[0]
    else:
        writable = [item for item in every if item.get("writable")]
        wanted = choices.chosen(row.name, choices.ACCOUNT_SET, FALLBACK_SUBJECT)
        chosen = next((item for item in writable if item["key"] == wanted), None)
        if chosen is None:
            real = [item for item in writable if not _blank_template(item)]
            chosen = max(real, key=lambda item: str(item.get("period_end") or ""), default=None)
            # 最新那一年该用哪本就是哪本（选过的、一直写的）；说不出（一直写的那本不见了、同期几本没选过）就空着请人选，不随便摆一本
            # （D-315，同 Cowork `companies.provider.ledgers`）
            # 先看它次年段的最后一个月（今年的账套还没建、记在去年那本次年段里的，选过哪本记在今年名下），再看本年段的
            for own in dict.fromkeys(str((chosen or {}).get(name) or "")[:7] for name in ("next_end", "period_end")):
                if own and _covering(ref, own, mode)[2]:   # loop-query: 一家公司一本账套的两个月末，至多两次。那个月真有账套覆盖才去问；期间没报全的哪个月都不算覆盖，不来回问
                    used = ledgers(ref, own, work_scope, user, mode)["default"]   # loop-query: 同上，查到就停
                    chosen = next((item for item in real if item["key"] == used), None)
                    break
            else:
                chosen = chosen if len(real) == 1 else None   # 哪个月都说不出：只有一本才用它
    keys = {item["key"] for item in covering}
    rest = sorted((item for item in every if item["key"] not in keys and item.get("writable")),
                  key=lambda item: str(item.get("period_start") or ""), reverse=True)
    options = [{"id": item["key"], "label": target.option_name(item), "covers": item["key"] in keys}
               for item in [*covering, *rest][:LEDGER_OPTIONS_MAX]]
    return {"options": options, "default": chosen["key"] if chosen else ""}


def context(ref, period, work_scope, user) -> str:
    from pearnly_erp_portal.masters import cc_service

    try:
        return cc_service.context_text(ref, period or "", user)
    except Exception:
        frappe.log_error(title="ERP company context failed")
        return ""
