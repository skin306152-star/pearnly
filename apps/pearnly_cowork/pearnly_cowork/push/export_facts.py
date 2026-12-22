"""Read-only, actor-scoped receipt facts from the native push ledger.

The roundtrip service supplies already authorized History documents. This reader
also checks current connection/log access, including revocation. No raw response,
target, credential or request payload leaves this adapter.
"""
import json
import re

import frappe
from frappe import _

from pearnly_cowork.connections import service as connections
from pearnly_cowork.push.export_actions import parse_actions


_REASON_CODES = (re.compile(r"^\[([A-Z0-9_]+)\]"), re.compile(r"^EXPRESS_MANUAL:\s*([a-z_]+)"),
                 re.compile(r"^([A-Za-z][A-Za-z0-9_]*)(?=$|[:;])"))  # 「码」「码:细节」「码; 原文」（MR.ERP 导入回报存成「码; 原文」）
# 代录任务、卡片上「结果不明」的两个码（问人的、能重试的，共用 `cc_desktop.wire.unknown_rules`）→ 票上同一句（`push.lifecycle.UNKNOWN_RESULT` 的词条）
SHOWN_UNKNOWN, UNKNOWN_CODE = ("push.result_unknown", "cc_desktop.result_unknown"), "ERP_CONFIRMED_PUSH_RESULT_UNKNOWN"
_REASON_KEY = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+")


def reason_code(reason):
    """推送账本记的原因 → 稳定的码（小写），同 `reason_text` 认码的三种写法：小助手回报 `[码] 原文`、
    `EXPRESS_MANUAL: 码`、服务端预检 `码` 或 `码:细节`；存的是词条键（`push.xxx`）的回词条键；存的是词条原文（整句）的
    认不出，回空串。纯函数。"""
    text = str(reason or "").strip()
    for pattern in _REASON_CODES:
        match = pattern.match(text)
        if match:
            return match.group(1).lower()
    return text if _REASON_KEY.fullmatch(text) else ""


def _shortages(text):
    """库存不足逐件的说法（「物料 · 仓 01：需要 1，现有 0」，同 ERP；解析共用 `express_rules.push.common.shortages_in_text`）。"""
    from pearnly_core.express_rules.push import common as push_common

    return [_("intake.error.stockShort").format(row["item"], _("All") if row["loccod"] == "all" else row["loccod"],
                                                 row["need"], row["have"])
            for row in push_common.shortages_in_text(text)]


def _unfit(text):
    """换算后放不下的是哪一行、哪个数（同 ERP `express.pending.unfit_lines`；解析共用 `book_questions.unfit_line`）。"""
    from pearnly_core.express_rules.push import book_questions

    found = book_questions.unfit_line(text)
    return [_("intake.error.unfitLine").format(found[0], found[5], *found[1:5])] if found else []


def reason_text(reason):
    """推送账本记的原因 → 给人看的话，与网页列表 `p.intake_push_reason` 同一套词条 `intake.error.<码>`：
    小助手回报 `[码] 原文`、服务端预检 `码` 或 `码:细节`；其余是存的词条原文（`push_state.source_text`），
    按当前语言再翻一次（结果表格按负责人的语言出）；翻不了的原样返回。"""
    from pearnly_core.express_rules.push.account_refusal import account_refusal

    text = str(reason or "").strip()
    said = account_refusal(text, _)   # 科目不能记账：说清是哪个科目、自己选的还是账套设置的
    if said:
        return said
    text = UNKNOWN_CODE if text in SHOWN_UNKNOWN else text
    from pearnly_core.express_rules.push import missing

    lacking = missing.items(text)  # 票上缺了哪几项：写出来（用户 12-26）；分不出的旧码照下面那句
    if lacking:
        # 英文项名「Document no.」排在最后时后面紧跟句点：只留一个
        return _("intake.error.missing").format(missing.words(lacking, _, getattr(frappe.local, "lang", ""))).replace("..", ".")
    for pattern in _REASON_CODES:
        match = pattern.match(text)
        if match:
            # 小助手回报的码是大写，词条有的是小写：两种都认（与网页 `p.intake_push_reason` 同一做法）。
            for key in dict.fromkeys(("intake.error." + match.group(1), "intake.error." + match.group(1).lower())):
                translated = _(key)
                if translated != key:
                    return "\n".join([translated, *(_shortages(text) if match.group(1) == "STOCK_INSUFFICIENT" else _unfit(text))])
            if pattern is _REASON_CODES[0]:
                if match.group(1).startswith("OPERATOR_"):  # 代录停下的：同代录报告的原因句
                    from pearnly_core.express_operator import feed

                    return feed.reason_line(text, _)
                return _("Failed")  # 小助手回报的「[码] 原文」没有词条：不露原文（12-03 NLT），`scripts/check-express-error-copy.py` 拦漏词条
            return _(text)
    return _(text) if text else text


def for_histories(histories):
    if not histories:
        return {}
    docs = {doc.name: doc for doc in histories}
    # Select the newest successful receipt independently of History's latest
    # selected push state. An unauthorized latest success must not reveal an
    # older receipt instead. 不分谁推的（主会话 12-04，功能内看全部）：单据本身全部导出，回执也全部填；
    # 看不看得到这条连接的推送记录仍按下面的 `connections.read_for_log`（连接使用名单 + 推送记录权限）。
    candidates = frappe.db.sql('''SELECT name, history, connection, workspace, client FROM (
        SELECT name, history, connection, workspace, client,
            ROW_NUMBER() OVER (PARTITION BY history ORDER BY created_at DESC, name DESC) AS position
        FROM `tabCowork Push Record` WHERE history IN %s AND status='success'
        ) ranked WHERE position=1 ORDER BY connection, history''',
        (tuple(docs),), as_dict=True)
    successes = {row.name for row in candidates}
    selected = tuple(doc.last_push_record for doc in histories if doc.last_push_record)
    if selected:
        candidates += frappe.db.sql('''SELECT name, history, connection, workspace, client
            FROM `tabCowork Push Record` WHERE history IN %s AND name IN %s''',
            (tuple(docs), selected), as_dict=True)
    candidates = sorted({row.name: row for row in candidates}.values(),
                        key=lambda row: (row.connection, row.history, row.name))
    result = {}
    for candidate in candidates:
        doc = docs[candidate.history]
        if (candidate.workspace, candidate.client or '') != (doc.workspace, doc.client or ''):
            continue
        try:
            connections.read_for_log(candidate.connection, doc.workspace, doc.client)
        except frappe.PermissionError:
            # History export remains available without push-log access; only
            # the additional ERP facts are omitted, never the invoice itself.
            continue
        row = frappe.get_doc('Cowork Push Record', candidate.name, for_update=True)
        if ((row.history, row.connection, row.workspace, row.client or '') !=
                (doc.name, candidate.connection, doc.workspace, doc.client or '')):
            continue
        if row.name == doc.last_push_record and doc.last_push_status:
            result.setdefault(doc.name, {})['state'] = {'status': doc.last_push_status, 'reason': reason_text(row.reason)}
        if row.name not in successes or row.status != 'success':
            continue
        target = json.loads(row.target_json)
        if target.get('adapter') != 'express':
            continue
        groups = connections.stock_groups_for_log(candidate.connection, target)
        actions = parse_actions(row.response_json, row.payload_json, groups)
        if row.history_version != doc.record_version:
            # The reference remains a fact, but edits can reorder/replace lines
            # or change direction/party. Do not attach old creation flags to it.
            actions.update(items=[], item_codes=[], customer=None, created_party=False, direction='')
        result.setdefault(doc.name, {})['actions'] = actions
    return result
