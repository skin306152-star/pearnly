"""定时任务跟随公司当年账套（T1，2026-10-15）：推一张票前，按这张票的单据日期选这次推往哪份账套。

任务存下时记了公司主档（`company`）与分店（`company_branch`，可空；见 `rules.save`），这里按单据日期在这家公司、这条连接
上取该推往的账套（有分店按分店筛）：先找本年期间覆盖那天的；没有，就用期间里含那天的旧账套（次年段，到 ``next_end``，
`companies.identity.for_day`）。用户 2026-10-16 定：新年度账套还没建时，下一年的单记进旧账套的下一年期间（照会计实际做法），
新年度账套一建好就推往新账套（原先「没有覆盖这一天的账套就停下」，有意变化）。
- 正好一份、读这个文件夹的那台电脑够得到（写账分派同一判据 `push.native.service.has_writer`，ADR-021 第 51 条；云端 Express 的
  账看云端那台，12-22）→ 推往它；
- 多于一份同期（如 Express 测试数据 T8 / T9、SINCERE 68SINCER / 69SINCER 都是 2025 年，本年或次年段同期）：这家公司对这一组
  选过现用的那份就推往它（`companies.current_book`，用户 2026-10-17「按公司问一次」；原先一律停下，有意变化），没选过停下等人
  选（待处理 / 复核页当场选一份即记住，组合变了再问；回答之后没被选中的那份有了更新的录入也再问，用户 2026-10-18），
  不按名称、新旧或最近有录入去猜；
- 人为这一年选过的那份不在了、只剩另一份 → 停下等人，不推剩下的那份；它回来了自动接着推（D-222，同 ERP 的 D-213）；
- 一份都没有（含票上没有日期、旧账套没报次年段）、或那台电脑够不到这份账套 → 停下等人，不猜；原因码见下，四种语言在本 App 术语表。
任务没记公司（旧任务对不上公司）、主档已删、MR.ERP 年度库还没读到会计期间 → 不跟随，照旧推往任务的固定账套
`account_set_key`。MR.ERP 任务 2026-10-19 起同样跟随（按连接 + 公司代码认公司，服务器直接写、不看电脑）。

公司与账套由 companies 现算，本域不导入它（companies 依赖 folder_intake）：经 hooks ``cowork_task_company`` /
``cowork_task_books``（`companies.tasks`）。推送照旧过 `account_match` 的期间硬闸。
"""
import frappe

from pearnly_cowork.connections import preparation
from pearnly_cowork.folder_intake import contracts
from pearnly_cowork.push.native import service as ledger
from pearnly_core.express_rules.push import choices as choice_rules
from pearnly_core.express_rules.targets.identity import normalize_express_account_key

HISTORY = "Cowork OCR History"
CONNECTION = "Cowork ERP Connection"
NONE, AMBIGUOUS, UNREACHABLE, AWAY = contracts.ACCOUNT_SET_STOPS
# 默认值里是账套主档代码的几类：跟到别的年度账套时，只在那份账套的主档里有才用
MASTER_KINDS = {"account": "reported_accounts", "department": "reported_departments"}


def _first(hook, *args):
    """第一个回了值（不是 None）的提供者；没有提供者回 None。"""
    for path in frappe.get_hooks(hook) or []:
        found = frappe.get_attr(path)(*args)
        if found is not None:
            return found
    return None


def company_of(connection, account_set_key):
    """保存任务时：所选账套属于唯一一家公司主档 → ``{"company", "branch"}``；对不上、多于一家回空的两项。"""
    found = _first("cowork_task_company", connection, account_set_key) or {}
    return {"company": str(found.get("company") or "")[:140], "branch": str(found.get("branch") or "")[:10]}


def books(rule, day=None):
    """这条任务所跟公司在任务连接上的账套（``day`` 给了只留覆盖那天的）；任务没记公司、主档已删回 None。"""
    company = getattr(rule, "company", None) or ""
    if not company:
        return None
    return _first("cowork_task_books", company, rule.connection, day, getattr(rule, "company_branch", None) or "")


def picked(company, connection, account_set) -> None:
    """人给任务选了这份账套：交给公司域记（选的是「剩下的那本」才记，D-222；companies 反过来依赖本域，经钩子）。"""
    for path in frappe.get_hooks("cowork_task_book_picked") or ():
        frappe.get_attr(path)(company, connection, account_set)


def member(rule, account_set):
    """这份账套是不是这条任务跟的公司的（分店筛过）：人在复核页 / CC 重推停下的票时，任务默认处理照样套用。"""
    key = normalize_express_account_key(account_set)
    return bool(key) and any(normalize_express_account_key(item.get("key")) == key for item in books(rule) or ())


def choose(rule, history, device=None):
    """这张票这次推往哪份账套：``None`` = 不跟随（用任务的固定账套）；``{"key", "label"}`` = 选到的；
    ``{"stop": 原因码, "key"?}`` = 停下等人（够不到时带上选到的那份）；``recalled`` 真 = 选到的是人为这一年选过的那份。``device``：读这张票所在文件夹的电脑（`push._reader`：
    文件行记的优先，与推送冻结的 ``route_device`` 同一台，10-16 审查）；不给按任务上的。只读。"""
    if not getattr(rule, "company", None):
        return None
    day = frappe.db.get_value(HISTORY, history, "invoice_date")
    day = str(day or "")[:10]
    found = books(rule, day or None)
    if found is None:
        return None
    if not day or not found:
        return {"stop": NONE}
    if any(item.get("away") for item in found):
        return {"stop": AWAY}
    if len(found) > 1:
        # 写不进的不算候选（`identity.for_day` 已去掉）：剩下的几份都写不进 = 没有电脑能访问，不是「要选哪份」
        return {"stop": UNREACHABLE if all(item.get("writable") is False for item in found) else AMBIGUOUS}
    book = found[0]
    recalled = {"recalled": True} if book.get("recalled") else {}
    if frappe.db.get_value(CONNECTION, rule.connection, "adapter") != "express":
        # MR.ERP 由服务器直接写，不看电脑（电脑只读文件夹）
        return {"key": book["key"], "label": book.get("label") or book["key"], **recalled}
    # 够不够得到按读这张票所在文件夹的那台电脑判（只有它写，ADR-021 第 51 条；旧任务没记电脑时按负责人自己的电脑）
    # 云端 Express 的账由云端那台写，读文件夹的那台够不到也照推（`push.native.service.route_device`，12-22）
    reader = device if device is not None else (getattr(rule, "reader_device", None) or "")
    reader = ledger.route_device(rule.connection, book["key"], reader)
    if book.get("writable") is False or not ledger.has_writer(
            rule.connection, book["key"], actor=frappe.session.user, route_device=reader or ""):
        return {"stop": AWAY if recalled else UNREACHABLE, "key": book["key"], "label": book.get("label") or book["key"]}
    return {"key": book["key"], "label": book.get("label") or book["key"], **recalled}


def fixed_in(rule, account_set, fixed):
    """任务默认值放到跟到的这份账套里：就是任务存下的那份账套原样用；别的年度账套，科目、部门代码只在那份账套读到的
    主档里有才用（没读到也先不用，推送照现有规则请电脑读、读到后再推）；其余各类原样。"""
    key = normalize_express_account_key(account_set)
    if key == normalize_express_account_key(rule.account_set_key) or not any(kind in fixed for kind in MASTER_KINDS):
        return fixed
    doc = frappe.get_doc(CONNECTION, rule.connection)
    masters = preparation.reported_masters(doc, key) or {}
    kept = dict(fixed)
    for kind, field in MASTER_KINDS.items():
        if kind not in kept:
            continue
        codes = {str(row.get("code")) for row in masters.get(field) or [] if isinstance(row, dict) and row.get("code")}
        if kept[kind] not in codes and not choice_rules.incomplete(masters, field):  # 没报全：找不到不等于没有
            kept.pop(kind)
    return kept
