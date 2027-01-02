"""ERP 版 CC 的对话直写工具（评估 2026-11-02 §13 第 9 步）：对话里按公司列 ERP 单据、看一张单要人选的项、记下选择、交直写、
看推送结果、核对结果不明的单。照 Cowork 的同名工具（`pearnly_cowork.assistant.tools` 的 list_documents / push_choices /
save_push_choices / push_documents / push_results / resolve_push_result），两边真正相同的（时间、结果状态码与字段、按公司的范围与
翻页参数、结果不明的核对说法与结果、说话规矩的通用段）引用共用层 `pearnly_core.assistant.direct_push` 同一份。

- **只走 ERP 现有的写账路**：交直写 = 单据上「再写一次」（`api.retry`）或提交时排直写的同一个函数（`push.send`）；记选择 = 单据上
  「选一次」（`api.answer`，记在这家公司名下，选完当场再准备、交直写）；结果不明 = 单据上对这种情形的「再写一次」（钉回原来那台
  电脑，由它核对 Express 里有没有，有就报回单号、没有才写）。推送不查重、不拦。
- **按公司的账本目标自动走对应那条**：现在 ERP 公司的账本只有 Express（`ERP Company.express_enabled`）。MR.ERP 接进来后
  （评估第 6 步）只在 `_route` 加一个分支，工具形状与说法不变。
- **权限全在服务端**，与 ERP 单据页同一判据：公司在本人可见公司里（`masters.company.allowed_companies`）；看要这类单据的查看权、
  推 / 选 / 核对要开单权（`api.CAPABILITIES`，`access.guard`）；看本人可见公司里这类单据的全部（岗位勾了只看自己的才只看本人录入的，`guard.scope_filters`）。缺省的公司取本对话
  挂的那家（`masters.cc_tools.filed`）；写到别家的单要显式给 ``company``（同样过权限）。
- **已交给代录、还没录成的单直写不接**（`push.operator_owned`，同单据页），结果如实写 ``with_operator``。
- 单据种类：采购、销售（与代录的 sources 一致），以及同样写 Express 的出入库 / 调拨、收银日汇总、盘点。五种都列、都看结果；
  交直写也五种都开——单据页的「Express」弹窗（选一次、再写一次）这五种都有，同一组函数。
- 列单在服务端分页（每类按页取、合并后切这一页），总数单独计；不一次取全。

单据编号给模型的是 ``<类>:<单号>``（``P`` 采购、``S`` 销售、``M`` 出入库、``D`` 收银日汇总、``C`` 盘点），同代录的 ``doc_id``。
"""
import json
import time
from collections import namedtuple

import frappe
from frappe import _

from pearnly_core.assistant import direct_push
from pearnly_core.cc_desktop import jobs
from pearnly_core.cc_desktop.wire import ack_rules, unknown_rules
from pearnly_core.express_rules.push import address_cut, ref_numbers, written_notes
from pearnly_erp_portal.access import guard
from pearnly_erp_portal.express import api, contracts, pending, push, target
from pearnly_erp_portal import mrerp
from pearnly_erp_portal.masters import document_search, search_rules
from pearnly_erp_portal.mrerp import contracts as mrerp_contracts, push as mrerp_push

Kind = namedtuple("Kind", "code prefix doctype date number party amount by_warehouse")
Owner = namedtuple("Owner", "company")  # 只为过公司闸（`_other_company` 只看单据的公司）
KINDS = {
    "purchase": Kind("purchase", "P", push.PURCHASE, "doc_date", "system_no", "supplier_name", "grand_total", False),
    "sales": Kind("sales", "S", push.SALES, "doc_date", "system_no", "buyer_name", "grand_total", False),
    "stock": Kind("stock", "M", push.STOCK, "posting_date", "doc_no", "", "", True),
    "pos_day": Kind("pos_day", "D", push.POS_DAY, "day", "", "", "grand_total", False),
    "count": Kind("count", "C", push.COUNT, "posted_at", "title", "", "", True),
}
PREFIXES = {kind.prefix: kind for kind in KINDS.values()}
LIST_MAX = direct_push.LIST_MAX
PUSH_MAX = direct_push.PUSH_MAX
WITH_OPERATOR = "with_operator"  # 交给代录、还没录成：直写不接
NOT_PERMITTED = "not_permitted"
POS_OFF = "pos_disabled"  # 收银日汇总 / 退货单：这家公司没开收银（`guard` 收银入口那一关），照实说，不说成没找到
POS_OFF_WORDS = "The cashier is not enabled for this company"  # 同 `masters.company.require_pos` 那句（现有词条）
OTHER_COMPANY = "other_company"
NO_COMPANY = "no_company"
# 单据上的 Express 状态 → 推送状态（Cowork 的 last_push_status 同一组词）
LAST_STATUS = {contracts.QUEUED: "pending", contracts.WRITTEN: "success", contracts.MISMATCH: "success",
               contracts.HANDLED: "success", contracts.HELD: "manual", contracts.FAILED: "failed",
               contracts.DETACHED: "failed"}
# 列单 / 推送结果按推送状态筛：等着录入（没写进去、也不在路上）/ 在路上 / 已入账 / 没成
PUSH_STATES = {"waiting": (contracts.HELD, contracts.FAILED), "pending": (contracts.QUEUED,),
               "success": (contracts.WRITTEN, contracts.MISMATCH, contracts.HANDLED),
               "failed": (contracts.HELD, contracts.FAILED, contracts.DETACHED)}
# 电脑那头没人写：排着的单停在这些原因上时不等结论
OFFLINE = (contracts.OFFLINE, contracts.NOT_CONNECTED, contracts.NO_WRITER)


# ---------------- 公司与单据 ----------------


def _filed() -> str:
    from pearnly_erp_portal.masters import cc_tools

    return cc_tools.filed()


def _companies(tool_input) -> tuple:
    """这次看哪几家：(公司编号表, 范围说明, 认不出的原因)。给了 company 只看那家（本人可见的才认）；all_companies 看本人可见的
    全部；都没给看本对话挂的那家，没挂看全部。"""
    from pearnly_erp_portal.masters import cc_service, cc_tools

    visible = cc_service.visible()
    if tool_input.get("all_companies"):
        return visible, "all_companies", None
    wanted, reason = cc_tools.resolve(tool_input.get("company"), _filed())
    if reason:
        return [], "", reason
    if wanted:
        return ([wanted], wanted, None) if wanted in visible else ([], "", "unknown company: pass an id from erp_companies")
    return visible, "all_companies", None


def _parse(document):
    """``P:<单号>`` → (Kind, 单号)；认不出回 (None, None)。"""
    prefix, _sep, name = str(document or "").partition(":")
    kind = PREFIXES.get(prefix)
    return (kind, name) if kind and name else (None, None)


def _doc_id(kind, name) -> str:
    return f"{kind.prefix}:{name}"


def _row(kind, name, write=False):
    """单据页同一判据读一张（`api._document`：这类单据的查看权 / 开单权、公司在本人可见公司里）＋`guard.scope_filters`（岗位勾了只看自己的才只看本人录入的）。
    看不到回 None；看得到但没有开单权回 ``NOT_PERMITTED``；收银单在收银没开的公司（`guard` 收银入口那一关拒的）回 ``POS_OFF``
    （12-04 真机：CC 把它说成「没找到 / 明细不完整」）。"""
    try:
        row = api._document(kind.doctype, name)
    except (frappe.PermissionError, frappe.DoesNotExistError):
        frappe.clear_messages()
        return POS_OFF if _pos_off(kind, name) else None
    (field, person), = guard.scope_filters(kind.doctype).items() or ((None, None),)
    if field and frappe.db.get_value(kind.doctype, name, field) != person:
        return None
    if write and not guard.has(api.CAPABILITIES[kind.doctype][1]):
        return NOT_PERMITTED
    return row


def _pos_off(kind, name) -> bool:
    """被拒是因为收银没开：收银类单据、本人有这类单据的查看权、单据在且是本人可见的公司（单号写错的照旧没找到），判据同
    `guard.require` 收银入口那一关（`masters.company.pos_enabled`）。"""
    if kind.doctype != push.POS_DAY or not guard.has(api.CAPABILITIES[kind.doctype][0]):
        return False
    from pearnly_erp_portal.masters import company as companies

    company = push.company_of(kind.doctype, name) if frappe.db.exists(kind.doctype, name) else None
    return bool(company) and company in companies.allowed_companies() and not companies.pos_enabled()


def _pos_off_result(document) -> dict:
    return {"document": document, "status": direct_push.FAILED, "reason": _(POS_OFF_WORDS), "reason_code": POS_OFF}


def _other_company(row, tool_input) -> str:
    """CC 只写本对话公司的单（用户 11-10：「CC 或模型录进别的账套就是产品缺陷」，同 Cowork `assistant.write_scope`）：
    单据是别家的回 ``other_company``——点名别家也不写（旧口径「显式给 company 就放行」作废）；对话没挂公司回 ``no_company``；
    是本对话公司的回空串。写哪份账套在服务端定：CC 对话里就是本对话账套（`express.conversation`，A 线 11-12；模型给不了账套），
    未定时由 :func:`_ledger_refusal` 拦。"""
    filed = _filed()
    if not filed:
        return NO_COMPANY
    return OTHER_COMPANY if row.company != filed else ""


LEDGER_NEEDED = "ledger_needed"  # 同 `express.conversation.LEDGER_NEEDED` 与 Cowork `write_scope.LEDGER_NEEDED`
LEDGER_SHOWN = 10
LEDGER_NEEDED_NOTE = ("ledger_needed: this conversation's account set is not decided yet, so nothing was written. Ask the "
                      "user once with ask_user which account set to write to (one question, each option label exactly "
                      "the label of one of allowed_account_sets), set it with pearnly_conversation_ledger (ledger = its "
                      "label), then make the write plan again; do not ask again after that.")


NO_ACCOUNT_SET = "no_account_set"  # 同 `express.precheck.NO_ACCOUNT_SET` 与写入计划的跳过原因
NO_ACCOUNT_SET_NOTE = ("no_account_set: this company has no account set this conversation can write to (none is connected for "
                       "this month), so nothing was written. Tell the user there is no account set; do not ask which account "
                       "set to write to and do not offer any. It is connected on the Connections page of Settings.")


def _ledger_refusal(document, row) -> dict | None:
    """本对话账套（A 线 11-12）：这家公司在本对话里写进哪本由服务端定（`express.conversation`，写账准备经 `target.pick(wanted)`
    只写它）；本对话账套未定（有可选的、没定）回 ``ledger_needed``（形状同 Cowork `write_scope.needed`：reason、note、可选的几本），
    一本可选的都没有回 ``no_account_set``（12-05），都不写。账本是 MR.ERP 的公司、不在对话里、对话挂的不是这家回 None。"""
    from pearnly_erp_portal.express import conversation

    if mrerp_push.handles(row.company):
        return None
    pin = conversation.pinned({"name": row.company})
    if not pin or (pin["key"] and _usable(pin, document, row)):
        return None
    if conversation.none(pin):
        # 这家这个月一本可选的都没有（12-05）：如实报没有账套，与给 CC 的公司说明（`ledger.NONE_NOTE`）同一口径——不回空名单叫它问
        return {"document": document, "status": direct_push.FAILED, "reason": NO_ACCOUNT_SET, "reason_code": NO_ACCOUNT_SET,
                "note": NO_ACCOUNT_SET_NOTE, "company": row.company, "allowed_account_sets": []}
    return {"document": document, "status": direct_push.FAILED, "reason": LEDGER_NEEDED, "reason_code": LEDGER_NEEDED,
            "note": LEDGER_NEEDED_NOTE, "company": row.company,
            "allowed_account_sets": [{"label": item.get("label") or "",
                                      "covers": bool(item.get("covers"))} for item in pin["options"][:LEDGER_SHOWN]]}


def _usable(pin, document, row) -> bool:
    """本对话账套能不能写这张：人选过的能；系统自动摆上的照写账准备同一个结论（`target.pick`，D-315）：它说「未定」才要问，期间不符之类照旧往下说。"""
    from pearnly_erp_portal.express import conversation

    kind, name = _parse(document)
    wanted = conversation.key_of(pin)
    if not kind or not isinstance(wanted, conversation.Placed):
        return True
    day = str(frappe.db.get_value(kind.doctype, name, kind.date) or "")[:10]
    return target.pick(push._company(row.company), day, wanted)["reason"] != LEDGER_NEEDED


def _refused(document, row, reason) -> dict:
    out = {"document": document, "status": direct_push.FAILED, "reason_code": reason}
    if reason == OTHER_COMPANY:
        out.update(company=row.company, company_title=_company_title(row.company))
    return out


def _company_title(company) -> str:
    return frappe.db.get_value("ERP Company", company, "company_name") or company or ""


# ---------------- 推送状态 ----------------


def _job(row):
    return jobs.find_by_name(row.ledger_job) if row.get("ledger_job") else None


def _unknown(job) -> bool:
    return bool(job) and job.get("status") == "manual" and job.get("reason") == jobs.LOST


def _unconfirmed(row, job) -> bool:
    """推送结论算「结果不明」：电脑那件收回后转人工、MR.ERP 导入结果不明（可能写进去了；核对后记下，`resolve_push_result`）。
    不再推。判据同列表（:func:`_list_row`，`contracts.result_unknown`；迟到写成不算）。"""
    return _unknown(job) or contracts.result_unknown(row.get("ledger_state"), row.get("ledger_reason"))


def _written_held(row) -> bool:
    """迟到写成转人工（`push.job_changed`）：确实写进了 Express、单号在单据上，交人在 Express 里处理。说已写进 + 单号 + 需人工
    处理，不再推、也没有「核对后记下」那一步（主会话 11-28）。"""
    return row.get("ledger_state") == contracts.HELD and row.get("ledger_reason") == contracts.MOVED_DURING_WRITE


CHOICE_WORDS, MRERP_CHOICE_WORDS = "express.reason.choiceNeeded", "mrerp.reason.choiceNeeded"


def reason_words(reason, state=contracts.HELD) -> str:
    """存的写账原因 → 给人看的一句（按当前语言；模型照它转述，不说码）：要人选一次的（``choice_needed:<几类>``）是「写入前要选」
    （测试机1 11-12：网页、待处理那句只写状态，模型转而把码 choice_needed:account_set 原样说给用户），其余同待处理与单据页
    （`pending.reason_label`）。代录任务的原因也经它给模型（hooks ``pearnly_express_operator.reason_text``）。"""
    reason = str(reason or "")
    if not reason:
        return ""
    if reason.startswith(contracts.CHOICE):
        return _(MRERP_CHOICE_WORDS if reason.startswith(mrerp_contracts.CHOICE) else CHOICE_WORDS)
    return pending.reason_label(state, reason)


def _model_code(reason) -> str:
    """给对话模型的原因码：代录回执去掉录单模型写的话（`express_operator.feed.model_reason`），其余原样。"""
    reason = str(reason or "")
    if not reason.startswith("[OPERATOR_"):
        return reason
    from pearnly_core.express_operator import feed

    return feed.model_reason(reason)


def _reason(state, reason) -> dict:
    """原因：给人看的一句（:func:`reason_words`）与原因码（给后面的调用用）；没有回空。"""
    if not reason:
        return {}
    return {"reason": reason_words(reason, state), "reason_code": _model_code(reason)[:300]}


def push_again(company, state, reason) -> bool:
    """MR.ERP 账本的一张停住的单，再推一次就会重试（连接没授权登录、账号被占、连不上之类，原因可能早已不在）：不是结果不明、不是要人选、
    不是作废后写进了。CC 见到它就照常建计划推送，不按单据上存的旧原因说推不了（11-16 testerp T11：登录已补回，CC 照旧原因三轮才推）。"""
    if state != contracts.HELD or not reason or not mrerp_push.handles(company):
        return False
    reason = str(reason)
    return not (reason.startswith(mrerp_contracts.UNKNOWN) or reason.startswith(contracts.CHOICE)
                or reason in mrerp_contracts.VOIDED)


def _waiting(names) -> dict:
    """这几件写账此刻在等 Express 关闭的（有人开着这本账套，`jobs.express_wait_many`：读的时候算、一次查完）→
    ``{任务名: 给人看的那一句}``（现成的 ``express.error.ACCOUNT_BUSY_LOCKED``，按用户语言，同单据页）。单据的原因栏不动。"""
    names = [name for name in names if name]
    found = jobs.express_wait_many(names) if names else {}
    if not found:
        return {}
    label = pending.reason_label(contracts.QUEUED, f"[{ack_rules.EXPRESS_OPEN}]")
    return {name: label for name in found}


def _written_notes(state, row) -> dict:
    """写成了、随结果要说一声的：``{"ref_written" / "address_cut" / "cost_recalculated" / "cost_not_recalculated": 给人看的那句}``
    （票号缩过、新建的对方档地址没写全、跟着重算了成本的旧单、没能重算的存货；`express_rules.push.written_notes` 同几类）；没有回空。"""
    job = jobs.find_by_name(row.ledger_job) if state == contracts.WRITTEN and row.get("ledger_job") else None
    said = {rule.META: rule.text(rule.of(job), _) for rule in written_notes.RULES} if job else {}
    return {key: text for key, text in said.items() if text}


def _outcome(kind, name) -> dict:
    """一张单此刻的推送结论（同 Cowork 推送结果的词）：entered / queued / needs_choice / waiting_for_cc / unconfirmed /
    with_operator / failed。"""
    row = api._document(kind.doctype, name)
    state, reason = row.ledger_state or "", row.ledger_reason or ""
    if state in (contracts.WRITTEN, contracts.MISMATCH, contracts.HANDLED):
        out = {"status": direct_push.ENTERED, "docnum": row.ledger_docnum or ""}
        if state == contracts.MISMATCH:
            out["mismatch"] = True  # 写进去了，但电脑读回核对不上
        if state == contracts.HANDLED:
            out["handled"] = True  # 人在 Express 里手工处理的
        out.update(_written_notes(state, row))
        return out
    if state == contracts.QUEUED:
        out = {"status": direct_push.QUEUED}
        if reason in OFFLINE:
            out["cc_desktop_online"] = False
        computer = contracts.waiting_computer_of(reason)
        if computer is not None:
            # 钉在一台此刻不在线的电脑上（领走后失联）：别的电脑不写，等那台开机；给模型那台的名称与单据页同一句
            out.update(cc_desktop_online=False, waiting_computer=computer, note=pending.reason_label(state, reason))
        if contracts.waiting_on_person(state, reason) and "note" not in out:
            # 能写的电脑都关着 / 没连 CC / 够不到账套（交进队列时记下的，`push.idle_note`）：说出原因（12-04 真机：复核卡写入后
            # 只转圈「录入中」、不说电脑离线）
            out.update(cc_desktop_online=False, note=pending.reason_label(state, reason))
        if "note" in out:
            out["person"] = True  # 要人处理才会写（开电脑…）：复核卡这一行不转圈、页面不为它重取
        waiting = _waiting([row.ledger_job]).get(row.ledger_job)
        if waiting:
            out["waiting"] = waiting  # 有人开着这本账套的 Express：关了自动写（11-12）
        return out
    if state == contracts.HELD and reason.startswith(mrerp_contracts.UNKNOWN):
        return {"status": direct_push.UNCONFIRMED, **_reason(state, reason)}  # MR.ERP 那边结果不明：公司后来改接 Express、断开了也一样（D-182）
    if state == contracts.HELD and mrerp_push.handles(row.company):
        # 账本是 MR.ERP（功能开着才有）：要人选先选，其余如实写原因
        if reason == mrerp_contracts.CHOICE:
            return {"status": direct_push.NEEDS_CHOICE, **_reason(state, reason)}
        missing = target.mrerp_no_book(row.company, row.get("day")) if reason == contracts.NO_BOOK else ""
        return {"status": direct_push.FAILED, **_reason(state, reason), **({"reason": missing} if missing else {}),
                **({"push_again": True} if push_again(row.company, state, reason) else {})}
    if _written_held(row):
        return {"status": direct_push.ENTERED, "docnum": row.ledger_docnum or "", "needs_person": True,
                **_reason(state, reason)}
    job = _job(row)
    if state == contracts.HELD:
        if _unconfirmed(row, job):  # 先于「归代录」：代录的件结果不明（可能已写进）也照实说不明，不说成没录成
            return {"status": direct_push.UNCONFIRMED, **_reason(state, reason)}
        if push.operator_owned(kind.doctype, name):
            return {"status": WITH_OPERATOR, **_reason(state, contracts.OPERATOR_OWNED)}
        if api._view(kind.doctype, row).get("needed"):
            return {"status": direct_push.NEEDS_CHOICE, **_reason(state, reason)}
        if reason in contracts.SELF_HEALING:
            return {"status": direct_push.WAITING_FOR_CC, **_reason(state, reason)}
        # 要人处理的等待（电脑没开 / 要更新 CC 桌面版 / 读失败 / 没有能写的电脑）：不说「稍后再推」，回原因让 CC 说出要做什么
        # （12-03 B 下半截，同 Cowork `assistant.tools._push_one`）；单据照样每分钟自己再试
    if not state:
        return {"status": direct_push.FAILED, "reason_code": "not_for_express"}
    return {"status": direct_push.FAILED, **_reason(state, reason)}


def prepared_elsewhere(row) -> bool:
    """单据上记着的「要人选」是不是按另一本准备时留下的（网页按单据日期准备：同期两本选哪本时没选出账套，或选的是另一本；
    ``ledger_book`` 不是本对话账套、没交进写账件），而此刻在 CC 对话 / 代录里、本对话账套已定：那一问对这段对话不算数——
    推的时候按本对话账套重新准备（`push.send`），列单、详情、待处理也不拿它给模型看（测试机1 11-12 ERP 代录：模型照网页那一问
    说原因码、建议改投 TEST2）。在本对话账套里准备过、真要人选的（``ledger_book`` 就是这本）照实问；电脑转人工拦下要选的
    （有写账件）不算。"""
    from pearnly_erp_portal.express import conversation

    if row.get("ledger_job") or not str(row.get("ledger_reason") or "").startswith(contracts.CHOICE):
        return False
    company = row.get("company") if hasattr(row, "get") else getattr(row, "company", "")
    pin = conversation.pinned({"name": company}) if company else None
    return bool(pin and pin["key"] and str(row.get("ledger_book") or "") != pin["key"])


def _route(kind, name, row) -> str:
    """按这家公司的账本目标交直写：MR.ERP（`mrerp.push`，功能开着、公司选了 MR.ERP 账套）走导入直写，其余 Express。
    回 ``sent`` 或交不了的结论码。

    停在「要人选」、还没交写账件的（准备时停下）：照对话外 `push.send` 同一条路按此刻记住的选择重新准备——卡片上答过的
    （记进公司的选择）这次就用上，还没答的准备时照旧停下、结论仍是要人选。不按单据上存的那份旧问题拦（12-04 真机：对话里答过
    退货科目，重推仍回 choice_needed:refund，对话外 push.send 同一张直接写成）。电脑转人工拦下要选的（有写账件）照旧按
    `api._view` 的未答项判（`api._unanswered`）。"""
    if mrerp_push.handles(row.company):
        # 停在要人选的：先按此刻记住的选择准备一次（只读，`mrerp_push.prepare`），仍要选就照实回要人选——交了 send 会先标成排队中、
        # 后台才再停下，对话里就成了「录入中」；答齐了才交
        if row.ledger_state == contracts.HELD and row.ledger_reason == mrerp_contracts.CHOICE \
                and mrerp_push.prepare(kind.doctype, name, push.document).get("hold") == mrerp_contracts.CHOICE:
            return ""
        # 用户在对话里叫推的（人点的入口）：MR.ERP 账号被踢过的标记这次清掉、照常登录（11-09 风险 7）
        return "sent" if mrerp_push.send(kind.doctype, name, manual=True).get("status") == "sent" else ""
    view = api._view(kind.doctype, row)
    if view.get("needed") and row.ledger_job:
        return ""  # 电脑拦下、还要人选的那一项：先选（pearnly_precheck_answer 选完再交）
    if view.get("can_retry"):
        api.retry(kind.doctype, name)  # 单据上的「再写一次」
        return "sent"
    if row.ledger_state in contracts.OPEN_STATES and not row.ledger_job:
        if push.taken_back(row) and not push.release_stopped(kind.doctype, name):
            return ""  # 锁里一看已不是代录停止了的那张：照实回此刻的结论
        # 提交时排直写的同一个函数（停在会自己好的原因上时每分钟也是它）；重新准备后仍停下（还要人选…）的不算发出，直接给结论
        result = push.send(kind.doctype, name) or {}
        return "" if result.get("status") == "held" else "sent"
    return ""


def _later(kind, name) -> dict:
    """交直写时撞上等锁超时 / 冲突（12-02 取号等锁）：这次什么都没写（整笔回滚）。还停在可交的状态就标回排队中（`push.requeue`），
    每分钟巡检自己再交——对话里照「录入中」（用户认可的闭环：系统下一轮自己再交）；别的状态（再写一次、作废再排…）照实回
    「请稍后重试」，由人再叫一次。同一刻被别人撤回 / 停止代录了的照实回那个原因：说「稍后重试」会让人不知情地又推出去（D-172）。"""
    if push.requeue(kind.doctype, name):
        return {"status": direct_push.QUEUED}
    if push.taken_back(frappe.db.get_value(kind.doctype, name, ["ledger_state", "ledger_reason"], as_dict=True) or {}):
        return _outcome(kind, name)
    return {"status": direct_push.FAILED, "reason": str(_("Please try again later"))}


COLLECTION_NOTE = "This is a collection: it is recorded only on the collection card (erp_collection_guide)."


def _push_one(document, tool_input) -> dict:
    if str(document or "").startswith("R:"):  # 写入计划里的收款（`collection.plan`）由收款工具放行
        return {**direct_push.not_found(document), "note": COLLECTION_NOTE}
    kind, name = _parse(document)
    row = _row(kind, name, write=True) if kind else None
    if row is None:
        return direct_push.not_found(document)
    if row == POS_OFF:
        return _pos_off_result(document)
    if row == NOT_PERMITTED:
        return {"document": document, "status": direct_push.FAILED, "reason_code": NOT_PERMITTED}
    refused = _other_company(row, tool_input)
    if refused:
        return _refused(document, row, refused)
    needed = _ledger_refusal(document, row)
    if needed:
        return needed
    state, job = row.ledger_state or "", _job(row)
    if state in (contracts.WRITTEN, contracts.MISMATCH, contracts.HANDLED):
        return {"document": document, "status": direct_push.ALREADY_SUCCESS, "docnum": row.ledger_docnum or ""}
    outlet = job.get("outlet") if job and jobs.unknown(job) else ""
    elsewhere = outlet == unknown_rules.CHECKING and push.other_book(row.company, job)  # 正等着那台核，可这次要写的是另一本
    if state == contracts.QUEUED and row.ledger_job and not elsewhere:
        waiting = _waiting([row.ledger_job]).get(row.ledger_job)
        return {"document": document, "status": direct_push.ALREADY_PENDING, **({"waiting": waiting} if waiting else {})}
    if not push.enabled(row.company) and not mrerp_push.handles(row.company):
        return {"document": document, "status": direct_push.FAILED, **_reason(contracts.HELD, contracts.DISCONNECTED)}
    if push.operator_owned(kind.doctype, name):
        return {"document": document, "status": WITH_OPERATOR, **_reason(contracts.HELD, contracts.OPERATOR_OWNED)}
    rechecks = outlet == unknown_rules.RECHECK or elsewhere
    if not rechecks and (_unconfirmed(row, job) or _written_held(row)):
        # 结果不明：不再推，核对后记下（erp_resolve_push_result）；迟到写成转人工：已写进，不再推
        return {"document": document, **_outcome(kind, name)}
    from pearnly_core.transaction import conflicts

    try:
        sent = _recheck(kind, name, row, job) if rechecks else _route(kind, name, row)
    except Exception as error:  # noqa: BLE001 — 只接等锁 / 冲突与业务错，别的原样抛
        if not (conflicts.is_busy(error) or conflicts.is_conflict(error)
                or isinstance(error, (frappe.ValidationError, frappe.PermissionError))):
            raise
        frappe.db.rollback()
        frappe.clear_messages()
        if conflicts.is_busy(error) or conflicts.is_conflict(error):
            return {"document": document, **_later(kind, name)}
        return {"document": document, "status": direct_push.FAILED, "reason": str(error)[:300]}
    if not sent:
        return {"document": document, **_outcome(kind, name)}
    return {"document": document, "status": "sent"}


def _recheck(kind, name, row, job) -> bool:
    """结果不明、原来那台电脑能核：再推就是交回它去核那一件（同单据页【重试】），不另交。对话里现在选的是另一本账套的不交回去（会照原来
    那本写），改成问人，回假。"""
    if push.other_book(row.company, job):
        jobs.ask_person(job["job"])
        frappe.db.commit()
        return False
    api.retry(kind.doctype, name)
    return True


def _settle(results) -> None:
    """发出去的几张（``sent``）等写账结论（同 Cowork `_settle`）：入账（带 Express 单号）、要人选、结果不明…，或到点仍在排队
    （``queued``）。电脑那头没人写的不等；所有张共用一个时限，只在推送线程里等（`direct_push.may_wait`）。"""
    waiting = {}
    for index, item in enumerate(results):
        if item.get("status") == "sent":
            item["status"] = direct_push.QUEUED
            waiting[index] = _parse(item["document"])
    sent = dict(waiting)
    _note_origin(sent)
    deadline = time.monotonic() + direct_push.PUSH_WAIT_SECONDS
    first = True
    if waiting:
        frappe.db.commit()
    while waiting and (first or (direct_push.may_wait() and time.monotonic() < deadline)):
        if not first:
            time.sleep(max(0.0, min(direct_push.PUSH_WAIT_STEP, deadline - time.monotonic())))
        first = False
        frappe.db.rollback()  # 结论是电脑回报时在别的请求里提交的：换一份新快照再读
        for index, (kind, name) in list(waiting.items()):
            outcome = _outcome(kind, name)
            results[index] = {"document": results[index]["document"], **outcome}
            if outcome["status"] != direct_push.QUEUED or outcome.get("cc_desktop_online") is False:
                waiting.pop(index)
    _follow_up(results, sent)


def _note_origin(sent) -> None:
    """发出去的几张记下是本人在这段对话里推的（电脑领单时带回，一批没录成的通知点开回到这段对话，CC 桌面版 1.12.23 ⑨）。"""
    from pearnly_core.assistant import push_followup

    for kind, name in sent.values():
        push_followup.note_origin("erp", f"{kind.doctype}:{name}")


def _follow_up(results, sent) -> None:
    """到点仍在排队、或结果不明的几张：记下是在这段对话里推的，电脑回报了在对话里补一句（同 Cowork，11-08 生产第 9 条，
    ``push_followup``；回报那头见 `push.job_changed`）。"""
    from pearnly_core.assistant import push_followup

    for index, (kind, name) in sent.items():
        if results[index].get("status") in (direct_push.QUEUED, direct_push.UNCONFIRMED):
            try:  # 只是补一句：记不上只记日志，不影响推送结果
                label = frappe.db.get_value(kind.doctype, name, kind.number) or name
                push_followup.remember("erp", f"{kind.doctype}:{name}", label)
            except Exception:
                frappe.log_error(title="Push follow-up remember failed")


# ---------------- 工具 ----------------


def _list_row(kind, row, waiting=None) -> dict:
    """``waiting``：这一页里此刻在等 Express 关闭的写账件（`_waiting`）；排队中的单在里面就另带 ``waiting``。"""
    # 按另一本准备时留下的那一问（`prepared_elsewhere`）：这段对话里不算停下，照还没写的单给（不带原因）
    state = "" if prepared_elsewhere(row) else (row.ledger_state or "")
    date = row.get(kind.date)
    out = {"name": _doc_id(kind, row.name), "kind": kind.code, "company": row.get("company") or "",
           "invoice_no": (row.get(kind.number) if kind.number else "") or row.name,
           "invoice_date": str(date)[:10] if date else "",
           "total_amount": contracts.money(row.get(kind.amount)) if kind.amount and row.get(kind.amount) not in (None, "")
           else "",
           "last_push_status": LAST_STATUS.get(state, ""),
           "last_pushed_at": row.get("ledger_sent_at")}
    if kind.party:
        out["seller_name" if kind.code == "purchase" else "buyer_name"] = row.get(kind.party) or ""
    out.update(_reason(state, row.ledger_reason) if state else {})
    if state == contracts.QUEUED and row.ledger_job and row.ledger_job in (waiting or {}):
        out["waiting"] = waiting[row.ledger_job]
    # 结果不明（同网页状态词的判据 `contracts.result_unknown`：Express 收回后转人工、MR.ERP 导入结果不明；迟到写成不算），
    # 或单据上的原因还没跟上、电脑那件已收回转人工
    if contracts.result_unknown(state, row.ledger_reason) or (
            state == contracts.HELD and row.ledger_job and _unknown(jobs.find_by_name(row.ledger_job))):
        out["result_unknown"] = True
    if _written_held(row):
        out.update(needs_person=True, written=direct_push.filled({"docnum": row.ledger_docnum or ""}))
    if push_again(row.get("company"), state, row.ledger_reason):
        out["push_again"] = True
    if LAST_STATUS.get(state) == "success":
        out["written"] = direct_push.filled({"docnum": row.ledger_docnum or "", "mismatch": state == contracts.MISMATCH or None,
                                             "handled": state == contracts.HANDLED or None,
                                             **_written_notes(state, row)})
    return {**direct_push.filled(out), "last_push_status": out["last_push_status"]}


INTAKE_DOC = "I"  # 识别好、还没提交的收单记录的单号前缀（= `express.operator.INTAKE`，代录用 ``I:<记录>``）


def _conversation_documents() -> dict:
    """本对话附件识别出的单（``erp_list_documents`` 的 ``this_conversation``，同 Cowork，11-10 线上压测 S1）：本人在这段对话里
    上传、识别成的采购单与销售单（`integrations.intake.receive_chat` 记的 ``session_id``）。``{单据类型: [单号]}``。"""
    from pearnly_erp_portal.integrations import intake

    session = str((getattr(frappe.local, "pearnly_assistant", None) or {}).get("session_id") or "")
    if not session:
        return {}
    rows = frappe.get_all(intake.DOCTYPE, filters={"source": intake.SOURCE_CC, "session_id": session,  # bounded: 一段对话里交的票
                                                   "sent_by": frappe.session.user},
                          fields=["purchase", "sales_document"], order_by="creation desc",
                          limit_page_length=0)
    return {push.PURCHASE: sorted({row.purchase for row in rows if row.get("purchase")}),
            push.SALES: sorted({row.sales_document for row in rows if row.get("sales_document")})}


def _conversation_unsubmitted(companies) -> list:
    """本对话附件识别出、还没提交成单据的收单记录（``erp_list_documents`` 的 ``recognized_not_submitted``）：11-20 线上代录 H3，
    开始前卡片已列出这张票，CC 只查已提交的单据，两次说「还没识别成单据」。``doc_id`` 是代录用的 ``I:<记录>``。"""
    from pearnly_erp_portal.integrations import intake

    session = str((getattr(frappe.local, "pearnly_assistant", None) or {}).get("session_id") or "")
    if not session:
        return []
    names = frappe.get_all(intake.DOCTYPE, filters={"source": intake.SOURCE_CC, "session_id": session,  # bounded: 一段对话里交的票
                                                    "sent_by": frappe.session.user, "status": intake.READY,
                                                    "company": ["in", list(companies) or [""]]},
                           pluck="name", order_by="creation desc", limit_page_length=0)
    return _unsubmitted_rows(names)


def _unsubmitted_rows(names, search="") -> list:
    """收单记录 → ``recognized_not_submitted`` 的行（还等着提交、没写进 Express）；``search`` 按票号、对方或对方税号筛。"""
    from pearnly_erp_portal.integrations import intake

    wanted = str(search or "").strip().casefold()
    out = []
    for row in intake.chat_records(names) if names else []:
        if row["status"] != intake.READY or row["record"] not in names:
            continue
        if wanted and not (any(wanted in str(row.get(key) or "").casefold() for key in ("doc_no", "party"))
                           or search_rules.tax_matches(row.get("party_tax_id"), wanted)):
            continue
        out.append({"doc_id": f"{INTAKE_DOC}:{row['record']}", "kind": row.get("direction") or "purchase",
                    "company": row.get("company") or "", "invoice_no": row.get("doc_no") or "",
                    "date": str(row.get("doc_date") or ""), "party": row.get("party") or "",
                    "total": str((row.get("totals") or {}).get("grand_total") or "")})
    return out


def _unsubmitted_search(companies, search) -> list:
    """按票号 / 对方查：本人放进这几家公司、还等着提交的收单记录（代录待录清单里的那种，`express.operator._intake_rows`）。
    识别好还没确认的是本人草稿，一律只查本人的（管理员也一样；同代录 ``I:`` 只认本人，主会话 12-04 定 A）；确认后成了单据
    （``P:`` / ``S:``）才按单据的范围看全公司。12-04 真机：单子在代录待录清单里，CC 按单号只查已提交的单据，回「没有找到」——
    查单这一步自己带上它们，第一次就答对。"""
    from pearnly_erp_portal.integrations import intake

    filters = {"source": intake.SOURCE_CC, "status": intake.READY, "company": ["in", list(companies) or [""]],
               "sent_by": frappe.session.user}
    names = frappe.get_all(intake.DOCTYPE, filters=filters, pluck="name", order_by="creation desc",  # bounded: 本人还等着提交的
                           limit_page_length=0)
    return _unsubmitted_rows(names, search)


def _filters(kind, companies, tool_input, only=None) -> tuple:
    """一类单据这次的库内条件：(filters, or_filters)；这家公司没有这类单据（没有仓库）回 (None, None)。``only``：只看这几张
    （本对话识别的单，`_conversation_documents`；不按日期以外的默认条件筛、没推过的也列），没有这一类回 (None, None)。"""
    if only is not None and not only.get(kind.doctype):
        return None, None
    if kind.by_warehouse:
        from pearnly_erp_portal.inventory import warehouses

        places = [place for company in companies for place in warehouses.names_of(company)]
        if not places:
            return None, None
        filters = {"warehouse": ["in", places]}
    else:
        filters = {"company": ["in", list(companies)]}
    filters["status"] = push.ready(kind.doctype)
    state = tool_input.get("push_state")
    if state in PUSH_STATES:
        filters["ledger_state"] = ["in", list(PUSH_STATES[state])]
    elif only is None:
        filters["ledger_state"] = ["is", "set"]
    if only is not None:
        filters["name"] = ["in", only[kind.doctype]]
    filters.update(guard.scope_filters(kind.doctype))
    since, until = tool_input.get("date_from"), tool_input.get("date_to")
    if since or until:
        filters[kind.date] = ["between", [since or "1900-01-01", (until or "2999-12-31")
                                          + (" 23:59:59" if kind.date == "posted_at" else "")]]
    return document_search.documents(kind.doctype, filters, tool_input.get("search"))


def list_documents(tool_input) -> str:
    companies, scope, reason = _companies(tool_input)
    if reason:
        return direct_push.dumps({"status": direct_push.FAILED, "reason": reason})
    limit = max(1, min(int(tool_input.get("limit") or 20), LIST_MAX))
    offset = max(0, int(tool_input.get("offset") or 0))
    wanted = [KINDS[tool_input["kind"]]] if tool_input.get("kind") in KINDS else list(KINDS.values())
    only = _conversation_documents() if tool_input.get("this_conversation") else None
    if only is not None:
        scope = {"this_conversation": True, "company": scope}
    rows, total = [], 0
    for kind in wanted:
        if not companies or not guard.has(api.CAPABILITIES[kind.doctype][0]):
            continue
        filters, or_filters = _filters(kind, companies, tool_input, only)
        if filters is None:
            continue
        fields = ["name", kind.date, "ledger_state", "ledger_reason", "ledger_docnum", "ledger_job", "ledger_book",
                  "ledger_sent_at", *(f for f in (kind.number, kind.party, kind.amount) if f),
                  *(["company"] if not kind.by_warehouse else [])]
        # 每类按页取到「这一页的最后一张」为止，合并后再切（各类都按日期新 → 旧）
        found = frappe.get_all(kind.doctype, filters=filters, or_filters=or_filters, fields=fields,
                               order_by=f"{kind.date} desc, name desc", limit_start=0,
                               limit_page_length=offset + limit)
        counted = frappe.get_all(kind.doctype, filters=filters, or_filters=or_filters,
                                 fields=[{"COUNT": "name", "as": "total"}], order_by="", limit_page_length=1)
        total += int((counted[0].get("total") if counted else 0) or 0)
        rows += [(kind, row) for row in found]
    rows.sort(key=lambda pair: (str(pair[1].get(pair[0].date) or ""), pair[1].name), reverse=True)
    page = rows[offset:offset + limit]
    places = {}
    documents = []
    # 这一页里排队中的单：此刻在等 Express 关闭的一次查完
    waiting = _waiting(sorted({row.ledger_job for _kind, row in page
                               if row.ledger_state == contracts.QUEUED and row.ledger_job}))
    for kind, row in page:
        if kind.by_warehouse:
            places.setdefault(row.name, push.company_of(kind.doctype, row.name))
            row["company"] = places[row.name]
        documents.append(_list_row(kind, row, waiting))
    total = max(total, offset + len(page))
    next_offset = offset + len(page)
    unsubmitted = _conversation_unsubmitted(companies) if only is not None and not offset else []
    search = str(tool_input.get("search") or "").strip()
    if search and only is None and not offset:
        unsubmitted = _unsubmitted_search(companies, search)  # 按单号查也带上还没提交的收单记录（12-04 真机：回「没找到」）
    return direct_push.dumps({"documents": documents, "count": len(documents), "total": total, "offset": offset,
                              "next_offset": next_offset if next_offset < total else None, "scope": scope,
                              **({"recognized_not_submitted": unsubmitted} if unsubmitted else {})})


def push_results(tool_input) -> str:
    return list_documents(tool_input)


PENDING_MAX = 50  # 一次给模型几张（每张另读识别核对）；后面的带 offset 再取
BY_DOCTYPE = {kind.doctype: kind for kind in KINDS.values()}
LINES_SHOWN = 40
ORIGINAL_PAGES_MAX = 3
FILES_NOTE = ("Added to this conversation: the user opens them in the chat. They were not saved to any folder on the "
              "user's computer.")


def _review(raw) -> dict:
    try:
        found = json.loads(raw) if raw else {}
    except ValueError:
        found = {}
    return found if isinstance(found, dict) else {}


def _readable(tool_input, write=False, load=True):
    """CC 查 / 改的这张采购或销售单：(Kind, 单号, 文档；``load`` 为假时不取文档) 或 (None, None, 失败结果)。"""
    kind, name = _parse(tool_input.get("document"))
    if not kind or kind.doctype not in (push.PURCHASE, push.SALES):
        return None, None, {"status": direct_push.FAILED, "reason": "not_found: pass a P: or S: document from erp_pending "
                                                                    "or erp_list_documents"}
    row = _row(kind, name, write=write)
    if row is None or row in (NOT_PERMITTED, POS_OFF):
        return None, None, {"document": tool_input.get("document"), "status": direct_push.FAILED,
                            "reason": NOT_PERMITTED if row == NOT_PERMITTED else "not_found"}
    return kind, name, frappe.get_doc(kind.doctype, name) if load else None


def document_detail(tool_input) -> str:
    """ERP 单据详情（2026-11-03「CC 通用疑难处理」）：表头、金额、票面合计、明细、写账状态与原因；``checks`` 给识别复核码、
    识别读到的合计、写账前核对的结论（`contracts.printed_hold`）；``edits`` 改动依据。CC 据此去看原件、问人。"""
    kind, name, doc = _readable(tool_input)
    if not kind:
        return direct_push.dumps(doc)
    review = _review(doc.get("ocr_review"))
    party = doc.get("supplier_name") if kind.doctype == push.PURCHASE else doc.get("buyer_name")
    elsewhere = prepared_elsewhere(doc)  # 按另一本准备时留下的那一问：这段对话里不算停下（同列单）
    state, reason = ("", "") if elsewhere else (doc.get("ledger_state") or "", doc.get("ledger_reason") or "")
    out = {"document": _doc_id(kind, name), "status": doc.status, "kind": doc.get("doc_kind"),
           "number": doc.get(kind.number) or name, "document_number": doc.get("doc_no") or "",
           "date": str(doc.get("doc_date") or ""), "counterparty": party or "",
           "subtotal": doc.get("subtotal"), "discount": doc.get("discount_total"), "vat": doc.get("vat_amount"),
           "total": doc.get("grand_total"), "printed_total": doc.get("printed_total") if doc.get("ocr_review") else None,
           "lines": [{"description": line.description, "qty": line.qty, "unit_price": line.unit_price,
                      "amount": line.get("line_total") if line.get("line_total") is not None else line.get("amount")}
                     for line in (doc.get("lines") or [])[:LINES_SHOWN]],
           "lines_total": len(doc.get("lines") or []), "pages": len(_originals(doc)),
           "push_state": state, "push_reason": reason_words(reason, state), "docnum": doc.get("ledger_docnum") or "",
           "url": pending._url({"doctype": kind.doctype, "name": name, "direction": ""})}
    if reason:
        reason = _model_code(reason)  # 下面 checks 里的 push 同一份
        out["push_reason_code"] = reason[:300]
        out["push_reason"] = (target.mrerp_no_book(doc.get("company"), out["date"][:10]) if reason == contracts.NO_BOOK else "") \
            or out["push_reason"]
    if push_again(doc.get("company"), state, reason):
        out["push_again"] = True
    from pearnly_erp_portal.express import printed

    if printed.recognised(doc.get("ocr_review")):
        hold = contracts.printed_hold(True, doc.get("printed_total"), doc.get("grand_total"), doc.get("net_payable"),
                                      contracts.confirmed_total(doc.get("ocr_review")), vat_unread=printed.vat_unread(doc.get("ocr_review")),
                                      vat_amount=doc.get("vat_amount"))
        out["checks"] = {key: value for key, value in {
            "recognition": review.get("codes") or [], "read_total": review.get("total"), "printed_hold": hold or "",
            "push": reason}.items() if value not in (None, "", [])}
    edits = printed.edits(kind.doctype, name)
    if edits:
        out["edits"] = edits
    return direct_push.dumps(out)


def _originals(doc) -> list:
    """单据附的原件（票据在前，付款凭证在后；系统生成的不算）：File 名单。"""
    rows = [row for row in doc.get("attachments") or [] if row.get("file") and not row.get("generated")]
    return [row.file for row in sorted(rows, key=lambda row: 0 if (row.get("kind") or "bill") == "bill" else 1)]


def document_original(tool_input) -> str:
    """原件页图放进对话（同 Cowork `cowork_document_original`）：几份附件按顺序连起来编页码，默认前 3 页。"""
    from pearnly_core.assistant import files as chat_files
    from pearnly_core.originals import checks as originals, registered

    kind, name, doc = _readable(tool_input)
    if not kind:
        return direct_push.dumps(doc)
    pages = []  # (File, 类型, 这份里的第几页)
    for file in _originals(doc):
        content = registered.content(file)
        filename = frappe.db.get_value("File", file, "file_name") or file
        try:
            facts = originals.inspect(filename, content)
        except originals.Rejected:
            continue
        pages += [(file, facts["kind"], number, content) for number in range(1, (facts["page_count"] or 1) + 1)]
    wanted = [int(tool_input["page"])] if tool_input.get("page") else list(range(1, min(len(pages), ORIGINAL_PAGES_MAX) + 1))
    shown = []
    for number in wanted:
        if not 1 <= number <= len(pages):
            continue
        _file, file_kind, index, content = pages[number - 1]
        picture = originals.render_page(file_kind, content, index)
        mime = originals.preview_type(picture)
        shown.append(chat_files.add_to_conversation(f"{name}-p{number}.{'jpg' if mime == 'image/jpeg' else 'png'}",
                                                    picture, mime))
    frappe.db.commit()
    out = {"document": _doc_id(kind, name), "pages_total": len(pages), "files": shown}
    return direct_push.dumps({**out, "files_added_to_chat": True, "files_note": FILES_NOTE} if shown else out)


def party_account_save(tool_input) -> str:
    """按公司记住「这家供应商的采购单记到某费用科目」（欠账 B52，同 Cowork 的 cowork_company_choice_save）：从一张采购单取
    对方，按单据页的写权限与公司闸取单，核科目、记下交 `api.remember_party_account`（与单据上「选一次」同一张选择表）。"""
    if not str(tool_input.get("value") or "").strip():
        return direct_push.dumps({"status": "not_saved", "reason": "Pass value: the account code to remember."})
    kind, name, failed = _readable(tool_input, write=True)
    if not kind:
        return direct_push.dumps(failed)
    doc = failed
    refused = _other_company(Owner(doc.company), tool_input)
    if refused:
        out = direct_push.not_saved(_doc_id(kind, name), refused)
        if refused == OTHER_COMPANY:
            out.update(company=doc.company, company_title=_company_title(doc.company))
        return direct_push.dumps(out)
    out = api.remember_party_account(kind.doctype, doc, tool_input.get("value"))
    out.pop("subject", None)
    return direct_push.dumps({"document": _doc_id(kind, name), **out})


def set_printed_total(tool_input) -> str:
    """补 / 改票面合计（已提交的单也能改，只这一栏）：必须带依据；只改数（`printed.set_total(release=False)`，B3：写入只走计划，
    推送由写入计划来），不过公司闸的别家单照拒。"""
    from pearnly_erp_portal.express import printed

    basis = str(tool_input.get("basis") or "").strip()
    if not basis:
        return direct_push.dumps({"status": "not_saved", "reason": "Pass basis: what the printed total is based on (the "
                                                                   "original's page, the user's words)."})
    kind, name, failed = _readable(tool_input, write=True, load=False)
    if not kind:
        return direct_push.dumps(failed)
    company = frappe.db.get_value(kind.doctype, name, "company")
    refused = _other_company(Owner(company), tool_input)
    if refused:
        out = direct_push.not_saved(_doc_id(kind, name), refused)
        if refused == OTHER_COMPANY:
            out.update(company=company, company_title=_company_title(company))
        return direct_push.dumps(out)
    try:
        result = printed.set_total(kind.doctype, name, tool_input.get("value"), basis=basis, by="cc", release=False)
    except (frappe.ValidationError, frappe.PermissionError) as error:
        frappe.db.rollback()
        frappe.clear_messages()
        return direct_push.dumps({"document": _doc_id(kind, name), "status": "not_saved", "reason": str(error)[:300]})
    return direct_push.dumps({"document": _doc_id(kind, name), "status": "saved", **result, "note": PRINTED_NOTE})


PRINTED_NOTE = ("Only the printed total was saved; nothing was written into Express. To write the document, make the "
                "write plan with it (pearnly_write_plan), say it back and wait for the user's reply.")


def pending_items(tool_input) -> str:
    """ERP 版 CC 的「待处理」（同侧栏待处理一个后端 `express.pending`）：要人处理的单与原因。识别来的采购 / 销售单另带 ``checks``：
    识别时的复核码、票面合计与单据合计（写账前核对，`contracts.printed_hold`），CC 据此去看单据、问人。"""
    companies, scope, reason = _companies(tool_input)
    if reason:
        return direct_push.dumps({"status": direct_push.FAILED, "reason": reason})
    offset = max(0, int(tool_input.get("offset") or 0))
    found = pending.listed(companies, tool_input.get("search"))
    items, elsewhere = [], 0
    for item in found[offset:offset + PENDING_MAX]:
        kind = BY_DOCTYPE.get(item["doctype"])
        stored = frappe.db.get_value(item["doctype"], item["document"], ["ledger_reason", "ledger_job", "ledger_book"],
                                     as_dict=True) or {}
        if prepared_elsewhere({**stored, "company": item["company"]}):
            elsewhere += 1  # 按另一本准备时留下的那一问：这段对话里不要人处理（写的时候按本对话账套重新准备）
            continue
        reason = str(stored.get("ledger_reason") or "")
        row = {"document": _doc_id(kind, item["document"]) if kind else item["document"], "company": item["company"],
               "reason": reason_words(reason) if reason.startswith(contracts.CHOICE) else item["reason_label"],
               "number": item["invoice_no"], "counterparty": item["counterparty"],
               "amount": item["amount"], "date": item["date"], "url": item["url"]}
        if item["doctype"] in (push.PURCHASE, push.SALES):
            saved = frappe.db.get_value(item["doctype"], item["document"],
                                        ["ocr_review", "printed_total", "grand_total", "ledger_reason"], as_dict=True) or {}
            row["reason_code"] = _model_code(saved.get("ledger_reason"))
            if saved.get("ocr_review"):
                try:
                    review = json.loads(saved["ocr_review"])
                except ValueError:
                    review = {}
                row["checks"] = {"recognition": review.get("codes") or [], "printed_total": saved.get("printed_total"),
                                 "read_total": review.get("total"), "document_total": saved.get("grand_total")}
        items.append(row)
    following = offset + PENDING_MAX
    return direct_push.dumps({"scope": scope, "count": len(found) - elsewhere, "offset": offset,
                              "next_offset": following if following < len(found) else None, "items": items})


def push_documents(tool_input) -> str:
    names, over = direct_push.at_most(tool_input.get("documents") or [])  # 多于一次能推的：照实回不推，不悄悄丢
    if not names:
        frappe.throw(_("Invalid request"))
    names, refused = direct_push.permitted(names)  # 只推用户同意了的写入计划里的单（一句话下令，A 线 11-11）
    refused += over
    results = [_push_one(name, tool_input) for name in names]
    _settle(results)
    out = {"results": results + refused}
    if any(item.get("status") == direct_push.QUEUED for item in results):
        out["note"] = QUEUED_NOTE
    return direct_push.dumps(out)


def resolve_push_result(tool_input) -> str:
    """结果不明的单（同单据页）：用户说了账本里有没有的照他说的记下，不再交给电脑（他撤回过、或自己补录了的，交回去会又写一张）；正等着原来那台
    电脑核的等它；没说有没有的，能核的交回它去核。"""
    document = str(tool_input.get("document") or "")
    kind, name = _parse(document)
    row = _row(kind, name, write=True) if kind else None
    if row is None:
        return direct_push.dumps(direct_push.not_found(document))
    if row == POS_OFF:
        return direct_push.dumps(direct_push.not_saved(document, _(POS_OFF_WORDS)))
    if row == NOT_PERMITTED:
        return direct_push.dumps(direct_push.not_saved(document, NOT_PERMITTED))
    refused = _other_company(row, tool_input)
    if refused:
        out = direct_push.not_saved(document, refused)
        if refused == OTHER_COMPANY:
            out.update(company=row.company, company_title=_company_title(row.company))
        return direct_push.dumps(out)
    # 账本是 MR.ERP、停在结果不明（同 :func:`_outcome` 的判法；单据弹窗 `api._mrerp_unknown` 同一判据）
    mrerp_unknown = row.ledger_state == contracts.HELD \
        and str(row.ledger_reason or "").startswith(mrerp_contracts.UNKNOWN)
    job = _job(row)
    if not mrerp_unknown and not (job and jobs.unknown(job)):
        return direct_push.dumps(direct_push.not_saved(document, direct_push.NO_PUSH_TO_CONFIRM))
    _allowed, held = direct_push.permitted([document])  # B4：「核了没有就写」也是写入，只在用户同意了的计划里
    if held:
        return direct_push.dumps(held[0])
    outlet = "" if mrerp_unknown else job.get("outlet")
    if mrerp_unknown or outlet == unknown_rules.ASK or (outlet == unknown_rules.RECHECK and type(tool_input.get("entered")) is bool):
        # 账本是 MR.ERP（不能按号查重），或写 Express 的那台电脑核不了（用户 12-24）：照用户在账本里看到的记下（同单据弹窗「已在 …
        # 核对」）：已入账记单号，没有入账回到可再推
        entered = tool_input.get("entered")
        if type(entered) is not bool:
            return direct_push.dumps(direct_push.not_saved(document, "entered_required: pass entered true or false from the user"))
        try:
            api.resolve_unknown(kind.doctype, name, "1" if entered else "0", tool_input.get("docnum"))
        except (frappe.ValidationError, frappe.PermissionError) as error:
            frappe.db.rollback()
            frappe.clear_messages()
            return direct_push.dumps(direct_push.not_saved(document, str(error)[:300] or NOT_PERMITTED))
        outcome = _outcome(kind, name)
        return direct_push.dumps(direct_push.resolved(document, {key: outcome.get(key) for key in ("status", "docnum", "reason")}))
    if job["status"] != "manual":  # 已经交回去、正等着原来那台电脑核
        return direct_push.dumps(direct_push.resolved(document, {"status": direct_push.QUEUED}))
    try:
        api.retry(kind.doctype, name)
    except (frappe.ValidationError, frappe.PermissionError) as error:
        frappe.db.rollback()
        frappe.clear_messages()
        return direct_push.dumps(direct_push.not_saved(document, str(error)[:300] or NOT_PERMITTED))
    results = [{"document": document, "status": "sent"}]
    _settle(results)
    outcome = results[0]
    return direct_push.dumps(direct_push.resolved(document, {key: outcome.get(key) for key in ("status", "docnum", "reason")}))


# ---------------- 声明 ----------------

# 账本程序的叫法：MR.ERP 账本开着时 "Express or MR.ERP"（同 Cowork），关着时照旧
PROGRAM = "Express or MR.ERP" if mrerp.MRERP_LEDGER_ENABLED else "Express"
QUEUED_NOTE = ("queued: sent, but Express has not reported a result yet (CC Desktop on the computer that writes it may "
               "be offline: it is entered once CC Desktop is back). Tell the user it is queued; check later with "
               "erp_push_results when they ask. Do not wait or sleep. A queued document is not entered yet: never say "
               "it was entered or recorded into Express, not even at the start of the reply.")
# 给模型的一句（不是界面文案，与 Cowork `assistant.tools.EXPRESS_WAIT_NOTE` 同一句）：排队中的单带 `waiting` 时是在等 Express 关闭
EXPRESS_WAIT_NOTE = ("waiting on a document that is queued or pending is why it has not been entered yet (someone has "
                     "that account set open in Express): it is entered by itself once Express is closed there, so it "
                     "is not a failure and the user has nothing else to do.")
ROW_NOTE = ("name is the document id for the other tools (P purchase, S sales, M stock movement, transfer or adjustment, D POS day "
            "summary, C stock count); invoice_no is its number in ERP. last_push_status is pending (on its way to "
            "Express), success (entered: written.docnum is its number in Express; address_cut is part of a new supplier's or customer's address that did not fit and ref_written is a document number Express holds in a shorter form, tell the user; mismatch means the computer's check "
            "after writing did not match; handled means a person handled it in Express), manual (stopped: reason says "
            "why; result_unknown means Express may or may not have it; needs_person means it is in Express as "
            "written.docnum and a person handles it there, do not push it again) or failed. A document of a company whose books "
            "are kept in Express is sent to Express by itself when it is submitted in ERP: one listed as pending needs "
            "nothing from the user. push_again means the stop clears when the document is pushed again (for "
            "example the MR.ERP sign-in was set up afterwards): when the user wants it entered, make the plan and push "
            "it without asking again or refusing because of the old reason; the push says whether it still stops. "
            + EXPRESS_WAIT_NOTE)
SCOPE_PROPS = direct_push.scope_props("erp_companies", "documents", "documents")
KIND_PROP = {"type": "string", "enum": list(KINDS)}
COMPANY_PROP = {"type": "string", "description": "Only when the document belongs to another company than the one this "
                                                 "conversation is filed under: that company's id, after checking with "
                                                 "the user."}

GUIDANCE = [
    direct_push.GUIDANCE_TIMES,
    direct_push.GUIDANCE_THIS_MONTH,
    direct_push.GUIDANCE_BAHT,
    direct_push.GUIDANCE_TABLE_ROWS,
    direct_push.GUIDANCE_ENTERED_ONLY_BY_RECEIPT,
    # 用户按单号、对方、金额、日期说是哪几张（与 Cowork 同一句，盘点 2026-11-08 P1-3）：ERP 列单的搜索认单号、对方、税号、Express 单号
    direct_push.guidance_find_documents("erp_list_documents"),
    direct_push.cc_desktop("writes ERP documents into Express"),
    # 11-23 testerp：账本是 MR.ERP 的公司，这里写死「叫它 Express」，CC 开场白说「录入 Express」。按 <company> 说明的 Books 一行叫
    ("Call the accounting program by the name in the Books line of the <company> note (" + PROGRAM + "); never call "
     "one by the other's name, and never name a program for a company whose books are not connected. A document already "
     "entered into it is done: CC cannot change it (its account, cash or credit, amounts or anything else); say so "
     "plainly with its number there (docnum), and never suggest changing or checking it there or anywhere else, not "
     "even as a condition or a closing sentence, in any language."),
    direct_push.guidance_troubleshooting("erp_pending"),
]

TOOLS = [
    {"name": "erp_list_documents", "label": "Listed documents",
     "description": "List ERP documents that are written into Express (purchases, sales, stock movements, transfers and adjustments, "
                    "POS day summaries, stock counts) for the company this conversation is filed under, newest first: "
                    "number, date, counterparty, total and the push status. Filter by push_state (waiting = not in "
                    "Express yet and not on its way: stopped or failed; pending; success; failed = stopped, failed or "
                    "disconnected), kind, document date or search (number, counterparty, tax ID or Express number). Up "
                    f"to {LIST_MAX} per call: total is how many match; pass next_offset as offset for the next page. "
                    "To answer where the documents recognized in this conversation are (entered or not, what happened "
                    "to them), pass this_conversation true: they are listed whatever their date and even before any "
                    "push, so never filter them by the work month; when some are dated outside the month this "
                    "conversation is about, say so in one sentence (which months) and ask the user how to handle them. "
                    "recognized_not_submitted lists the files of this conversation that are recognized but not "
                    "submitted as ERP documents yet (doc_id I:…; in operator mode they are the ones on the before-start "
                    "card): they are recognized, so never say they are not. A search also returns there the recognized "
                    "files matching it that wait to be submitted and entered (not in Express yet): never say such a "
                    "document was not found. "
                    + ROW_NOTE,
     "input_schema": {"type": "object", "properties": {
         "search": {"type": "string"}, "push_state": {"type": "string", "enum": list(PUSH_STATES)},
         "kind": KIND_PROP, "date_from": {"type": "string", "description": "YYYY-MM-DD"},
         "date_to": {"type": "string", "description": "YYYY-MM-DD"},
         "this_conversation": {"type": "boolean", "description": "Only the documents recognized from this "
                                                                 "conversation's files, whatever their date."},
         **direct_push.page_props(LIST_MAX), **SCOPE_PROPS}},
     "handler": "pearnly_erp_portal.express.cc_tools.list_documents"},
    {"name": "erp_push_documents", "label": "Pushed documents", "modes": ["chat"],
     "description": "Send ERP documents to Express again, the same as Retry in the document's Express window: only "
                    "documents of the write plan the user agreed to (pearnly_write_plan, said back, then "
                    "pearnly_write_start after the user's reply); any other comes back not_pushed with what to do. "
                    f"Up to {PUSH_MAX} at a time. After sending it waits up to about "
                    f"{direct_push.PUSH_WAIT_SECONDS} seconds for the result from Express, so do not wait or check "
                    "again yourself. Each result says entered (written into Express; docnum is its document number "
                    "there, tell it to the user; with needs_person it was written after the document changed and a "
                    "person handles it in Express: say so with the reason, do not push it again), queued (no result yet, or CC Desktop is offline: it is entered "
                    "later; check with erp_push_results when the user asks; " + EXPRESS_WAIT_NOTE + "), failed with a reason, "
                    + direct_push.unconfirmed_rule(PROGRAM, "erp_resolve_push_result")
                    + ", needs_choice (call pearnly_precheck for those documents, ask the user with ask_user and "
                    "save the answers with pearnly_precheck_answer, then make the write plan for them again and say "
                    "it back; for an MR.ERP company the items are its import menus and default values, chosen "
                    "once for the company), waiting_for_cc (CC Desktop is still reading this company's account set, "
                    "or no computer can write it now; ERP tries again every minute by itself), with_operator (handed "
                    "to operator entry and not entered yet: operator "
                    "entry enters it, a push from here does not), or already_success / already_pending (already "
                    "entered or on its way; it is not sent again and CC cannot change it). CC writes only the "
                    "documents of the company this conversation is filed under: a document of another company comes "
                    "back failed with reason_code other_company and is not written even when company names it (say "
                    "so in one sentence; the user writes it from that company's own conversation); in a conversation "
                    "not filed under a company it comes back failed with reason_code no_company (ask the user with "
                    "ask_user which company, options from erp_companies labelled with the company name, file the "
                    "conversation under the one they chose with pearnly_file_conversation, then push again). Every "
                    "document goes into this conversation's account set, whatever its date; when that account set is "
                    "not decided yet it comes back failed with reason ledger_needed (ask once, set it with "
                    "pearnly_conversation_ledger, make the plan again).",
     "input_schema": {"type": "object", "properties": {
         "documents": direct_push.documents_prop(PUSH_MAX), "company": COMPANY_PROP}, "required": ["documents"]},
     "handler": "pearnly_erp_portal.express.cc_tools.push_documents"},
    {"name": "erp_resolve_push_result", "label": "Confirmed a push result",
     "description": direct_push.resolve_description(
         PROGRAM, "so it can be pushed again. When the computer that was writing it into Express is online, ERP lets that "
                 "computer check first and reports what it found; what the user said is recorded only when that computer "
                 "cannot check, or when the books are MR.ERP."),
     "input_schema": {**direct_push.RESOLVE_SCHEMA, "properties": {**direct_push.RESOLVE_SCHEMA["properties"],
                                                                   "company": COMPANY_PROP}},
     "handler": "pearnly_erp_portal.express.cc_tools.resolve_push_result"},
    {"name": "erp_withdraw_push", "label": "Withdrew pushes",
     "description": "Withdraw documents that still wait in the queue for the computer (queued in a push result, shown "
                    "as entering), the same as Withdraw in the document's Express dialog: each stops as cancelled and "
                    "can be pushed again. The user sees the documents with Allow / Deny first, so do not ask again "
                    "before calling it. One the computer is already writing comes back withdrawing: it is taken back "
                    "unless that write succeeds, and then its number is recorded. One with a result cannot be "
                    "withdrawn (the reason says so). Only this conversation's company's documents. Up to 20 at a time; "
                    "results lists each one.",
     "input_schema": {"type": "object", "properties": {
         "documents": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 20},
         "company": COMPANY_PROP}, "required": ["documents"]},
     "approval": True,
     "ask": "Withdraw these pushes?",
     "note": "pearnly_erp_portal.express.withdraw.note",
     "preview": "pearnly_erp_portal.express.withdraw.preview",
     "handler": "pearnly_erp_portal.express.withdraw.withdraw_push"},
    {"name": "erp_pending", "label": "Checked pending items",
     "description": "The pending items (the same list as Pending in the sidebar): ERP documents that need a person "
                    "before they can be written into Express, with the reason. For a recognized purchase or sales "
                    "document, checks has the recognition review codes, the printed total on the document (a field the "
                    "user can edit; read_total is what recognition read) and the document total; a document is held "
                    "when the printed total is missing or differs from the document total: look at it with "
                    "erp_document_detail and erp_document_original, and set the printed total with "
                    "erp_set_printed_total when the original shows it. Items are corrected with Amend on the "
                    "document's page (url), which makes a corrected copy. Up to 50 per call: count is how many there are; pass "
                    "next_offset as offset for the next page. In a conversation filed under a company it covers only that company "
                    "unless all_companies is true.",
     "input_schema": {"type": "object", "properties": {"search": {"type": "string"},
                                                       "offset": {"type": "integer", "minimum": 0}, **SCOPE_PROPS}},
     "handler": "pearnly_erp_portal.express.cc_tools.pending_items"},
    {"name": "erp_document_detail", "label": "Viewed a document",
     "description": "One purchase or sales document (P: or S: from erp_pending or erp_list_documents): header, amounts, "
                    "items, how many original pages it has, its push state and reason, and url (its page). For a "
                    "recognized document, printed_total is the total printed on the original (a field the user and you "
                    "can set) and checks has the recognition review codes, read_total (what recognition read) and "
                    "printed_hold (why it is held before Express: the printed total is missing or differs from the "
                    "document total, or it is a tax invoice on which only the total was read). edits lists the changes made with their basis. Look at the original with "
                    "erp_document_original to find the cause.",
     "input_schema": {"type": "object", "properties": {"document": {"type": "string"}}, "required": ["document"]},
     "handler": "pearnly_erp_portal.express.cc_tools.document_detail"},
    {"name": "erp_document_original", "label": "Opened the original",
     "description": "Put the original page image(s) of a purchase or sales document into this conversation: its "
                    "attached originals in order, pages numbered across them. The first 3 pages unless page is given. "
                    "Look at them to find why a document is held (a missing page, a misread number).",
     "input_schema": {"type": "object", "properties": {"document": {"type": "string"},
                                                        "page": {"type": "integer", "minimum": 1}},
                      "required": ["document"]},
     "handler": "pearnly_erp_portal.express.cc_tools.document_original"},
    {"name": "erp_set_printed_total", "label": "Set the printed total",
     "description": "Set the printed total of a recognized purchase or sales document, also when it is submitted (only "
                    "this field; it is kept in the document's history). Only with a basis: the total as printed on the "
                    "original page you looked at, or the user's words. It only saves the number: a document held for "
                    "its printed total is written into Express through the write plan (pearnly_write_plan, said back, "
                    "then pearnly_write_start after the user's reply). It does not change items or amounts: "
                    "when the items are wrong or missing, the user corrects them with Amend on the document's page (url), "
                    "which makes a corrected copy; give them the link.",
     "input_schema": {"type": "object", "properties": {
         "document": {"type": "string"}, "value": {"type": ["string", "number"]},
         "basis": {"type": "string", "description": "What the value is based on, in a few words."}},
         "required": ["document", "value", "basis"]},
     "handler": "pearnly_erp_portal.express.cc_tools.set_printed_total"},
    {"name": "erp_party_account_save", "label": "Saved a supplier's expense account", "approval": True,
     "description": "Remember for this company which expense account a supplier's purchase documents are posted to, "
                    "when the user says so (for example \"post this supplier's bills to 5310\"). Pass a purchase "
                    "document of that supplier (P: from erp_list_documents or erp_pending) and value, an account code "
                    "of that document's account set; the code is checked against the account set. Later purchase "
                    "documents of the same supplier use it when they are written into Express. Only what the user "
                    "asked for.",
     "input_schema": {"type": "object", "properties": {
         "document": {"type": "string"}, "value": {"type": "string", "description": "The account code."}},
         "required": ["document", "value"]},
     "handler": "pearnly_erp_portal.express.cc_tools.party_account_save"},
    {"name": "erp_push_results", "label": "Checked push results",
     "description": "Show recent push results of ERP documents: those that failed or stopped (with the reason), are "
                    "pending (on their way to Express), or succeeded (entered, with the Express number). In a "
                    "conversation filed under a company it covers only that company unless all_companies is true. "
                    + ROW_NOTE,
     "input_schema": {"type": "object", "properties": {
         "push_state": {"type": "string", "enum": list(direct_push.RESULT_STATES)}, "kind": KIND_PROP,
         **direct_push.page_props(LIST_MAX), **SCOPE_PROPS}, "required": ["push_state"]},
     "handler": "pearnly_erp_portal.express.cc_tools.push_results"},
]

# 进行中的说法（同 Cowork 的用词；译文在本 App 术语表）
STEP_NAMES = {
    "erp_list_documents": "Listing documents",
    "erp_pending": "Checking pending items",
    "erp_document_detail": "Viewing a document",
    "erp_document_original": "Opening the original",
    "erp_set_printed_total": "Setting the printed total",
    "erp_party_account_save": "Saving a supplier's expense account",
    "erp_push_documents": "Pushing documents",
    "erp_resolve_push_result": "Confirming a push result",
    "erp_withdraw_push": "Withdrawing pushes",
    "erp_push_results": "Checking push results",
}
