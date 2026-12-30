"""这家公司这一天同期挂了几本账套时，先问写进哪本（用户 12-18：选完公司就问，识别后不再问）。

判据与识别后挑账套同一条：账本是 Express 时 `express.target.pick`，是 MR.ERP 时 `mrerp.catalog.pick`（都按
`account_match.for_day`：本年期间覆盖这一天的；没有就用次年段）。两本以上、这家这个会计年度没选过 → 要问；一本、没有、期间没报全
（`for_day` 回空）→ 不问，照旧到识别后按票面日期定。选了记进同一份「公司 × 会计年度」记忆（`choices.ACCOUNT_SET`，网页单据、
识别后那道题、CC 默认账套都读它），落在这个会计年度的单直接用这本；别的年度的单按那一年的日期照旧挑。

不带权限闸：调用方先按自己的入口核权限（LINE 采购 / 销售按方向的写权限）。
"""
import frappe
from frappe import _

from pearnly_erp_portal.express import choices, contracts, push, target


def _row(company):
    row = frappe.db.get_value("ERP Company", company, ["name", "company_name", "tax_id", "branch"], as_dict=True)
    if not row:
        frappe.throw(_("Invalid value"))
    return row


def _mrerp(company) -> bool:
    from pearnly_erp_portal.mrerp import push as mrerp_push

    return mrerp_push.handles(company)


def picked(company_row, day) -> dict:
    """``{book, reason, options, subject}``：这一天按日期挑的结论（不看 CC 对话账套：LINE / 网页入口）。"""
    if _mrerp(company_row["name"]):
        from pearnly_erp_portal.mrerp import catalog

        return catalog.pick(company_row["name"], day)
    return target.pick(company_row, day)


def question(company, day) -> dict | None:
    """这家这一天要不要先问账套：要问回 ``{"subject", "options": [{code, name, short}]}``，不用问回 None。
    没接 Express / MR.ERP 的公司不问（识别后也不写账）。"""
    if not company or not (push.linked(company) or _mrerp(company)):
        return None
    row = _row(company)
    found = picked(row, day)
    if found.get("reason") != contracts.SEVERAL_BOOKS or found.get("asks") == contracts.BOOK_GONE:
        return None  # 后者：选过的那本暂时不在（夜里服务器关着）：不在收票前问，票照收、存成单等它回来（D-213）
    return {"subject": found["subject"], "options": with_short(row, found["options"])}


def choose(company, key, day) -> dict:
    """选一本记住：这一天要问的那几本之一；或已经记住了一本、点名同期的另一本（LINE 选公司时打了那本的目录名，12-19 真机：
    照记住的写就是录错账套）——换成这本，同在账套题上点它一样记住。已经定下来的那一本再选一次照回。"""
    row = _row(company)
    found = picked(row, day)
    if found.get("reason") == contracts.SEVERAL_BOOKS:
        option = next((item for item in found["options"] if item["code"] == key), None)
        if option is None:
            frappe.throw(_("Invalid value"))
        choices.remember(company, choices.ACCOUNT_SET, found["subject"], key, option["name"])
        push.link_now(company)
        return {"chosen": key}
    if found.get("book") and found["book"]["key"] == key:
        return {"chosen": key}
    same = same_period(company, day)
    option = next((item for item in (same or {}).get("options") or () if item["code"] == key), None)
    if option is None:
        frappe.throw(_("Invalid value"))
    choices.remember(company, choices.ACCOUNT_SET, same["subject"], key, option["name"])
    push.link_now(company)
    return {"chosen": key}


def _day_books(row, day) -> list:
    """这一天按日期挑得出的几本 ``[(账套项, 名称)]``（记没记住都列；跨年的不算，同 :func:`picked` 的候选）。"""
    if _mrerp(row["name"]):
        from pearnly_erp_portal.mrerp import catalog

        return [(item, item["label"]) for item in catalog.day_books(row["name"], day)]
    return [(item, target.option_name(item)) for item in target.candidates(row, day)]


def _said(row, day, found) -> tuple:
    """这几本里记住的（`target.remembered`）：答案记在哪个年度名下、哪一本、要不要问，与写单同一份判断。"""
    from pearnly_core.express_rules.targets import account_match

    if _mrerp(row["name"]):
        from pearnly_erp_portal.mrerp import catalog

        every = catalog.books_of(row["name"])
    else:
        every = target.books_of(row)
    return target.remembered(row["name"], day, [item for item, _name in found], account_match.listed_keys(every))


def as_of_now(company, day, item) -> dict:
    """单据停下时存的「账套」那一题，选项与记法按此刻的名单重出：停下时只剩一本、选过的那本后来又连上了，照存的只能选剩下那本（D-213；
    连上后每分钟那一轮会自己写进它，这里是那之前人先打开的）。一本都没有时照存的。"""
    row = _row(company)
    found = _day_books(row, day) if row else []
    if not found:
        return item
    return {**item, "subject": _said(row, day, found)[0], "options": [{"code": book["key"], "name": name} for book, name in found]}


def same_period(company, day) -> dict | None:
    """这家这一天同期挂着不止一本时：``{"subject", "options": [{code, name, short}], "chosen"}``（``chosen`` 是记住的那本，
    没记住为空串）；同期只有一本、没有、没接账本回 None。LINE 选公司时认打的目录名、在公司名后写这次写进哪本都用它。"""
    if not company or not (push.linked(company) or _mrerp(company)):
        return None
    row = _row(company)
    found = _day_books(row, day)
    if len(found) < 2:
        return None
    subject, book, _asks = _said(row, day, found)
    options = with_short(row, [{"code": item["key"], "name": name} for item, name in found])
    return {"subject": subject, "options": options, "chosen": book["key"] if book else ""}


def short_of(company, day, key="") -> str:
    """同期挂不止一本时这次写进的那本的短名（``key`` 给了用它，否则用记住的）；同期只有一本、还没定下来回空串。"""
    same = same_period(company, day)
    wanted = key or (same or {}).get("chosen") or ""
    return next((option["short"] for option in (same or {}).get("options") or () if option["code"] == wanted), "")


def with_short(company_row, options) -> list:
    """可选的几本各带一个短名（按钮上用）：账套目录名（「TEST2」「TEST」）；目录名撞了再带会计年度；还撞用全名。"""
    from pearnly_core.cc_desktop import books

    tax = contracts.tax13(company_row.get("tax_id"))
    known = {item["key"]: item for item in (books.for_company(tax, company_row.get("branch")) if tax else [])}
    out = []
    for option in options:
        item = known.get(option["code"]) or {}
        path = str(item.get("path") or "").rstrip("\\/")
        out.append({**option, "short": path.replace("/", "\\").rsplit("\\", 1)[-1] or option["name"],
                    "year": str(item.get("period_start") or "")[:4]})
    dup = {row["short"] for row in out if [r["short"] for r in out].count(row["short"]) > 1}
    for row in out:
        if row["short"] in dup and row["year"]:
            row["short"] = f"{row['short']} {row['year']}"
    shorts = [row["short"] for row in out]
    for row in out:
        if shorts.count(row["short"]) > 1:
            row["short"] = row["name"]
    return [{key: value for key, value in row.items() if key != "year"} for row in out]
