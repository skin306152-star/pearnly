"""ERP 当前台、Express 当账本的纯规则（2026-10-22；10-23 起 CC 桌面版直连 ERP，ADR-025）：单据怎么变成 Express 写账规则读的
票面（`pages`）、Express 主档怎么落进 ERP 主档。不连库、不依赖 Frappe、不做 IO；金额一律 Decimal。

单据（:func:`document` 出、:func:`checked` 核）::

    {"version": 1, "ref": "PUR-2026-00012@<建单时刻>", "direction": "purchase" | "sales", "date": "YYYY-MM-DD",
     "number": "票面 / 本方单号", "company": {"tax_id": 13 位, "branch": "00000"},
     "party": {"code": Express 对方档码或空, "name", "tax_id", "branch"},
     "paid": true | false, "has_vat": true | false, "currency": "THB",
     "subtotal": 税前（扣折扣后）, "vat": 税额, "total": 含税总额（字符串化的十进制数）,
     "items": [{"name", "code": 存货码或空, "unit", "qty", "price", "amount": 行净额, "loccod": 仓库码或空,
                "stock": true | false}]}
"""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
import json
import re

from pearnly_core.express_rules.push import credit_days, pack_lines

VERSION = 1
CENT = Decimal("0.01")

# ERP 单据上的 Express 状态（只按电脑的回执定：HTTP 成功、交进队列都不算写入）
QUEUED, WRITTEN, MISMATCH, HELD, FAILED = "queued", "written", "mismatch", "held", "failed"
HANDLED = "handled"  # 人标记「已在 Express 手工处理」（收银日汇总 / 退货日汇总停住时的出口，主会话 10-26）
# 断开 Express 时还没写进去的单（排队中、停下的）：撤掉写账件、不再写，单据上照实标「未写入 Express（已断开）」（主会话 11-01）
DETACHED = "detached"
STATES = (QUEUED, WRITTEN, MISMATCH, HELD, FAILED, DETACHED)
# 单据上的账本栏是通用列（``ledger_state`` / ``ledger_docnum`` / …，评估 2026-11-02 §12 第 6 条）：一张单只会有一个账本，
# ``ledger_target`` 记是哪一个，排上时记。现在只有 Express；以后 ERP 接 MR.ERP 记 ``mrerp``
LEDGER_EXPRESS = "express"
# 还没写进 Express 的状态（每分钟再看一次停下的；断开时撤掉）
OPEN_STATES = (QUEUED, HELD)
# 接上之后开始、还没写成的单（库存对齐把这些单的变动加回去）：排队中、停下的、失败的
PENDING_STATES = (QUEUED, HELD, FAILED)
# 单据体（`push.document`）里单上记的本对话账套键（单据 ``ledger_book_from`` = 对话定的才带，`conversation.recorded`）：
# 对话外准备这张单时按它选账套（`conversation.wanted_for`），不按单据日期另挑（12-02 单上记账套兜底）
CONVERSATION_BOOK = "conversation_book"
# 停下的原因码（`ledger_reason`，页面按码出文案）
NO_TAX = "express.company_tax_missing"
NO_BOOK = "express.account_set_missing"
NO_STOCK_BOOK = "express.stock_book_missing"  # 账套 ISRUN 没有这个库存单别（OU / JU / TK）
SEVERAL_BOOKS = "express.account_set_several"
# 单据日期不在账套整个会计期间（本年起 ~ 次年止）里：Express 原生录单会拒（Message#70 วันที่ไม่อยู่ในงวด），不写、如实报。只在 CC
# 对话 / 代录里按本对话账套写时出现（按日期选的天然在期间内）；日期不会自己变，不每分钟重试（`target.pick`）
PERIOD_OUTSIDE = "express.account_period_mismatch"
NO_WRITER = "express.no_writer"
READING = "express.masters_reading"
# 主档还没读到、而且此刻没有电脑在读（12-03 B 下半截，原来都并进 READING 一直「正在读取」）：够得到的电脑都关着 / 没有登录 CC 的
# 电脑、够得到的都太旧、最近一次读失败（隔 `book_match.RETRY_AFTER_FAILURE` 再读）。每分钟照样再准备，电脑开了 / 更新了自己接着写；
# 要人处理，进 ERP「待处理」。没有一台够得到这份账套的报 :data:`NO_WRITER`
MASTERS_OFFLINE = "express.masters_offline"
MASTERS_UPDATE = "express.masters_update_needed"
MASTERS_FAILED = "express.masters_failed"
MASTERS_WAITS = (READING, MASTERS_OFFLINE, MASTERS_UPDATE, MASTERS_FAILED)
# 一本账套整套主档那件按需请求的请求号前缀（`masters._request_key`；LINE 等收款方式时按它叫醒，`collection.service.reading_topics`）
MASTERS_REQUEST = "erp_masters:"
MASTERS_KIND = "express_masters"  # 那件请求的种类（`masters.KIND`；判「此刻在等什么」时不必载入整个主档同步模块）
NOT_CONNECTED = "express.cc_desktop_not_connected"
OFFLINE = "express.cc_desktop_offline"
# 排队中的单钉在一台此刻不在线的电脑上（`cc_desktop.jobs.waiting_computer`：领走后那台失联、收回时钉回它；定时任务钉在读文件夹
# 的那台）：别的电脑不写，等那台。原因栏存「这个码:电脑名」，页面写「等待电脑 · 名称」（11-25 两台电脑实测）
WAITING_COMPUTER = "express.waiting_computer"


def waiting_computer(label) -> str:
    """原因栏的写法：``express.waiting_computer:<电脑名>``（名称去掉换行等空白、截到 140 字；名称里有冒号、竖线等照存，解析只认
    第一个冒号之前的前缀）；没有名称时只存码 ``express.waiting_computer``（页面只写「等待电脑」）。"""
    name = " ".join(str(label or "").split())[:140]
    return f"{WAITING_COMPUTER}:{name}" if name else WAITING_COMPUTER


def waiting_computer_of(reason):
    """原因栏是「等那台电脑」时回电脑名（没有名称回空串），不是回 ``None``。"""
    text = str(reason or "")
    if text == WAITING_COMPUTER:
        return ""
    return text[len(WAITING_COMPUTER) + 1:] if text.startswith(WAITING_COMPUTER + ":") else None
# 写账判定 / 代录预检里编号种类本产品不认（契约缺口，11-16 H3）：回这个原因、记错误日志（标题 UNKNOWN_DOCUMENT_LOG），
# 与「不是本人的单」（不回、不报存在与否）分开；只给模型与日志，不是界面文案
UNKNOWN_DOCUMENT = "unknown_document"
UNKNOWN_DOCUMENT_LOG = "Write precheck: unknown document kind"
REFUND_WAITING = "express.pos_refund_waiting"  # 收银退货单的原 HS 还没写进 Express（`pos_day`）
REFUND_CROSS_YEAR = "express.pos_refund_cross_year"  # 原 HS 与退货在不同年度账套：Express 原生跨年退货写法实录前停人工
# ERP 仓库没有对应的 Express 仓库（没有仓库码）：以前不带码、CC 桌面版静默写进 Express 主仓；改为停下交人（多仓闭环 P0，G15）
WAREHOUSE_UNMAPPED = "express.warehouse_unmapped"
# 盘点调整里有还没有 Express 编码的商品（盘点当场新建的）：本批写 TK 前停下交人，CC 在 TK 里建档另排（用户 10-29 批复 #7）
ITEM_UNMAPPED = "express.item_unmapped"
# 识别来的单（单上有识别标记 ``ocr_review``）：票面印的合计（``printed_total``，人可以改）没有、或与单据合计对不上 → 不写账，
# 停下进待处理（2026-11-03「CC 通用疑难处理」，管钱的底线：缺页的单明细不全，单据合计自洽却不完整）。人把票面合计填对，
# 或「修改」补齐明细两边对上，新单照常写。手工录的单、上线前的老单没有识别标记，照旧
PRINTED_TOTAL_MISSING = "express.printed_total_missing"
PRINTED_TOTAL_MISMATCH = "express.printed_total_mismatch"
# 正式税票只读到总额、单据上也没有税额（D-51，同 Cowork 的 `tax_documents.ledger_guard`）：停下，不按没有税写进账本
PRINTED_VAT_MISSING = "express.printed_vat_missing"
# 交给代录、还没录成的单（最近一件写账是代录交的）：直写、「再写一次」都不接，由代录去录（主会话 10-27）
OPERATOR_OWNED = "express.operator_owned"
REFUND_ORIGINAL_MANUAL = "express.pos_refund_original_manual"  # 原 HS 是人手工处理的：Express 单号不知道，退货单也要手工处理
WITHDRAWN = "express.withdrawn"  # 人撤回了还在等电脑的直写（`withdraw.pull_back`，12-22）：停下，点【重试】才从头再写
DISCONNECTED = "express.disconnected"  # 断开 Express 时还没写进去（`push.detach`）
# 采购单 / 销售单在 ERP 作废时电脑已在写，写完才回来：Express 里有这张、ERP 已作废——转人工，人去 Express 里处理（11-13）
VOIDED_AFTER_WRITE = "express.voided_after_write"  # MR.ERP 的是 `mrerp.contracts.VOIDED_AFTER_WRITE`
# 写成了、单据却已不在等这件的结果（被换掉的旧件迟到写成、现在那件写成时单据已被改成别的状态）：转人工、单号留着，同一张单不再
# 自动写（`push.job_changed`，11-28 ④；同 MR.ERP 记结论遇到意外状态的 `mrerp.contracts.MOVED_DURING_IMPORT`）。以共用通道的
# 「结果不明」码（:data:`LOST`）开头、后缀只有小写码（不原样露码），但不算结果不明（:func:`result_unknown` 排除它）。单号在单据上、确实写进去了：原因说「已写进
# Express，需人工处理」（`pending.REASONS`），CC 说已写进 + 单号 + 需人工处理，不引向「核对后记下」那个出口（主会话 11-28）
MOVED_DURING_WRITE = "cc_desktop.result_unknown:moved_during_write"
# 共用通道收回后转人工的原因码（``cc_desktop.jobs.LOST``，可能写进去了）：状态词「结果不明」（:func:`result_unknown`）
LOST = "cc_desktop.result_unknown"
# 转人工时单据时间线里记的一条（原生评论，同「已在 Express 手工处理」）：只有一张单号时按它是旧件 / 现在那件写的；两张都在
COMMENT_EARLIER = "express.comment.writtenEarlier"
COMMENT_CHANGED = "express.comment.writtenAfterChange"
COMMENT_TWICE = "express.comment.writtenTwice"


CHOICE = "choice_needed"
# 过一会儿自己会好的（电脑开机、主档读完、有人在电脑上登录 CC、退货单的原 HS 写成了）：每分钟再试，判定 / 计划报「等电脑」；
# 要人选的、单据本身不对的不自动重试
# 会自己好的（电脑在读、退货原单还没写成）与要人处理的（开电脑、更新 CC 桌面版、读失败、没有能写的电脑）分开（12-03 B 下半截）：
# 判定都报「等待」并带 :data:`WAIT_CODES` 的状态码；只有要人处理的进「待处理」（:func:`needs_person`）
# 这家选过的那本账套不在名单里（账套服务器关了、那台电脑没报上来），停下等它（D-213）：题照样出（``choice_needed`` 开头，进「待处理」），人可以改写
# 别的一本；那本回来了，每分钟那一轮自己写进它。绝不自动写剩下的那本（`choices.returned`）
BOOK_AWAY = CHOICE + ":account_set:away"
BOOK_GONE = "away"  # 选账套的结论（`target.pick`、`mrerp.catalog.pick` 的 ``asks``）里同一件事
SELF_HEALING = (READING, REFUND_WAITING)
NEEDS_PERSON_WAIT = (NO_WRITER, MASTERS_OFFLINE, MASTERS_UPDATE, MASTERS_FAILED)
RETRY_REASONS = (*SELF_HEALING, *NEEDS_PERSON_WAIT)
# 停下原因码 → 共用写账判定等待事实的 ``wait``（`pearnly_core.write_precheck.contracts.SELF_HEALING_WAITS`）
WAIT_CODES = {READING: "reading", REFUND_WAITING: "refund_waiting", NO_WRITER: "no_writer", MASTERS_OFFLINE: "offline",
              MASTERS_UPDATE: "update_needed", MASTERS_FAILED: "failed"}
# 每分钟那一轮（`push.poll`）再准备的：上面几种，加「没有账套」——网页 / LINE 按单据日期选账套的单，电脑报了新年度账套就接着写。
# 「没有账套」不算等电脑（A 线 11-12 A9：判定、计划、待处理、代录如实报「没有账套」，不再永远等电脑）
POLL_REASONS = (NO_BOOK, *RETRY_REASONS, BOOK_AWAY)
# 要人处理的单（ERP 版 CC 的「待处理」，2026-11-02）：停下等人（要人选一次、单据本身不对、电脑转了人工、电脑没开 / 要更新 /
# 读失败 / 没有能写的电脑…；不含会自己好的 `SELF_HEALING`，12-03 起与 Cowork 一致）、失败、写进去了但核对不上。只看单据上的状态与原因（`needs_person`）
ATTENTION_STATES = (HELD, FAILED, MISMATCH)


def confirmed_total(ocr_review):
    """识别标记（单据 ``ocr_review`` 栏的 JSON）里人确认的合计（`recognition.checks.marks`）；没有、读不懂回 ``None``。"""
    try:
        found = json.loads(ocr_review) if ocr_review else {}
    except (TypeError, ValueError):
        return None
    return found.get("confirmed") if isinstance(found, dict) else None


def printed_hold(recognized, printed_total, grand_total, net_payable=None, confirmed=None, vat_unread=False, vat_amount=None):
    """识别来的单能不能写账（纯判断）：回停下的原因码，``None`` = 照常写。``recognized``：单上有识别标记；
    ``net_payable``：采购单扣了预扣税后的实付额（票面合计印的可能是它，同识别时的核对 `amounts.computed_issues`，容差同）。
    ``confirmed``：人在复核卡上改过数、确认的合计（`confirmed_total`，D-23）：单据合计还是它（容差同上），照写；单据合计又变了的照旧核票面合计。
    ``vat_unread``：正式税票只读到总额（`recognition.checks.marks`）；单据有税额 ``vat_amount`` 的（人补了，或票面写明含税算出来的）照写。
    确认合计不等于确认没有税：确认过合计的照样看这一条。"""
    if not recognized:
        return None
    from pearnly_core.tax_documents import amounts

    agreed, total = amounts.money(confirmed), amounts.money(grand_total)
    if agreed is None or agreed <= 0 or total is None or abs(agreed - total) > amounts.TOLERANCE:
        printed = amounts.money(printed_total)
        if printed is None or printed <= 0:  # 金额栏空着存成 0
            return PRINTED_TOTAL_MISSING
        if amounts.computed_issues({"total": printed}, grand_total, None, net_payable):
            return PRINTED_TOTAL_MISMATCH
    if vat_unread and not amounts.money(vat_amount):
        return PRINTED_VAT_MISSING
    return None


# 给人看的状态词（用户 11-22 统一成 录入中 / 成功 / 失败）：网页列表、详情、Express 弹窗与 LINE 回执同一张表（单据页
# `public/desk/transactions.js` 的 ``LEDGER_WORDS`` / ``AUTO_RETRY`` 契约测试比对）。录入中 = 交出去还在路上：排队中，以及停在
# 每分钟会自己再试的原因上（:data:`AUTO_RETRY_REASONS`，主会话 11-22 审定）；失败只给要人处理的（停下待选、核对不一致、被拒、写入失败、
# 已断开）。写进去了但回读核对不一致（mismatch）原因 :data:`MISMATCH_REASON`；人标记「已在 Express 手工处理」（handled）算成功。
# 原因照旧在原因栏 / 悬浮里
ENTERING, SUCCEEDED, NOT_DONE = "Entering", "Succeeded", "Failed"
LEDGER_WORDS = {QUEUED: ENTERING, WRITTEN: SUCCEEDED, HANDLED: SUCCEEDED, HELD: NOT_DONE, FAILED: NOT_DONE,
                MISMATCH: NOT_DONE, DETACHED: NOT_DONE}
# 结果不明（写没写进去不知道）单列「结果不明」，不并进失败（主会话 11-25：写成失败会让人重录、重复入账）：停下的原因是
# CC 桌面版写到一半断了（`cc_desktop.jobs.LOST`）或 MR.ERP 导入发出后查不到 / 出错（`mrerp.contracts.UNKNOWN` 前缀）
RESULT_UNKNOWN = "Result unknown"
UNKNOWN_REASONS = ("cc_desktop.result_unknown", "mrerp.result_unknown")
MISMATCH_REASON = "express.reason.mismatch"
# 每分钟自己再试的停下原因（= :data:`POLL_REASONS`：没有账套、没有能写的电脑、主档在读、退货单的原 HS 还没写成、等选过的那本账套回来）：算录入中
AUTO_RETRY_REASONS = POLL_REASONS


def result_unknown(state, reason="") -> bool:
    """停下的原因是真正的结果不明（:data:`UNKNOWN_REASONS`，MR.ERP 的带 ``: <码>`` 后缀；纯判断）：写没写进去不知道，出口是
    「核对后记下」（CC 核对工具、MR.ERP「已在 MR.ERP 核对」）。迟到写成（:data:`MOVED_DURING_WRITE`）不算：它确实写进去了、
    单号在单据上，没有要核对的。显示用 :func:`shown_unknown`。"""
    reason = str(reason or "")
    return state == HELD and reason.startswith(UNKNOWN_REASONS) and reason != MOVED_DURING_WRITE


def shown_unknown(state, reason="") -> bool:
    """状态词与筛选档落「结果不明」（用户 11-28 单列成状态）：真正的结果不明（:func:`result_unknown`），加迟到写成——它已经写进
    Express，说「失败」会让人重录、变两张（主会话 11-28）；它保留自己那句原因与单号，判据仍分开。网页列表 / 详情 / Express 弹窗、
    筛选、LINE 回执、导出都按它；``transactions.js`` 的 ``p.ledger_word`` 同口径（契约测试比对）。"""
    return state == HELD and str(reason or "").startswith(UNKNOWN_REASONS)


def ledger_word(state, reason="") -> str:
    """单据账本状态（与停下的原因）→ 状态词词条（没在表里的原样）。"""
    if state == HELD and str(reason or "") in AUTO_RETRY_REASONS:
        return ENTERING
    if shown_unknown(state, reason):
        return RESULT_UNKNOWN
    return LEDGER_WORDS.get(state or "", state or "")


# 单据列表「Express 状态」筛选（11-28：结果不明单列成状态）：选项是状态词（虚字段 ``ledger_word``，不落库，DocType 里只给筛选
# 下拉用），服务端按 :func:`ledger_word` 同一口径换成 Frappe 原生的嵌套条件（``[条件, "or", 条件]``，16.33 查询引擎执行、参数化）。
# 没接 Express 的单（账本状态空着）不属于任何一档；「不等于 / 不在…之中」把它算进去（同原生对空值的口径）
LEDGER_WORD_FIELD = "ledger_word"
FILTER_WORDS = (ENTERING, SUCCEEDED, NOT_DONE, RESULT_UNKNOWN)
_BLANK = ""
_UNKNOWN_LIKE = tuple(prefix.replace("_", "\\_") + "%" for prefix in UNKNOWN_REASONS)  # LIKE 里 ``_`` 是通配，按字面比


def _joined(word, conditions):
    conditions = [item for item in conditions if item]
    if len(conditions) == 1:
        return conditions[0]
    out = []
    for index, item in enumerate(conditions):
        out += [word, item] if index else [item]
    return out


def _all(*conditions):
    return _joined("and", conditions)


def _any(*conditions):
    return _joined("or", conditions)


def _word_condition(word):
    held = ["ledger_state", "=", HELD]
    retry = list(AUTO_RETRY_REASONS)
    if word == ENTERING:
        return _any(["ledger_state", "=", QUEUED], _all(held, ["ledger_reason", "in", retry]))
    if word == SUCCEEDED:
        return ["ledger_state", "in", [WRITTEN, HANDLED]]
    if word == RESULT_UNKNOWN:  # 同 :func:`shown_unknown`（含迟到写成）
        return _all(held, _any(*[["ledger_reason", "like", like] for like in _UNKNOWN_LIKE]))
    if word == NOT_DONE:
        return _any(["ledger_state", "in", [FAILED, MISMATCH, DETACHED]],
                    _all(held, ["ledger_reason", "not in", retry],
                         *[["ledger_reason", "not like", like] for like in _UNKNOWN_LIKE]))
    if word == _BLANK:
        return ["ledger_state", "is", "not set"]
    return None


def _words(words):
    return _any(*[_word_condition(word) for word in dict.fromkeys(words)])


def ledger_word_filter(value=None, conditions=None):
    """页面交上来的「Express 状态」（``value``：等于那一档的值或几档；``conditions``：原生条件 ``[字段, 运算符, 值]`` 里
    ``ledger_word`` 那几条，其余字段不看）→ ``(嵌套条件或 None, 没接 Express 的单算不算在内)``。认不得的档、运算符丢掉（同
    `pearnly_core.desk.list_filters`）。纯判断：单据列表、合计、导出共用一份（`with_ledger_words`）。"""
    import json

    if isinstance(conditions, str):
        try:
            conditions = json.loads(conditions or "[]")
        except ValueError:
            conditions = []
    picked = []  # [(这一条认的档, 空白算不算)]
    if value:
        values = value if isinstance(value, (list, tuple)) else [value]
        picked.append([str(item) for item in values])
    for row in conditions if isinstance(conditions, list) else []:
        if not isinstance(row, (list, tuple)) or len(row) < 3 or row[-3] != LEDGER_WORD_FIELD:
            continue
        operator, wanted = str(row[-2] or "").strip().lower(), row[-1]
        values = [str(item) for item in wanted] if isinstance(wanted, (list, tuple)) else [
            item.strip() for item in str(wanted or "").split(",") if item.strip()]
        if operator in ("=", "in"):
            picked.append(values)
        elif operator in ("!=", "not in"):
            picked.append([word for word in (*FILTER_WORDS, _BLANK) if word not in values])
        elif operator == "is":
            picked.append(list(FILTER_WORDS) if str(wanted) == "set" else [_BLANK])
    picked = [[word for word in words if word in (*FILTER_WORDS, _BLANK)] for words in picked]
    picked = [words for words in picked if words]
    if not picked:
        return None, True
    return _all(*[_words(words) for words in picked]), all(_BLANK in words for words in picked)


def with_ledger_words(filters, group):
    """``filters``（原生 ``[字段, 运算符, 值]`` 的表，隐含「且」）再且上 :func:`ledger_word_filter` 的嵌套条件。"""
    if not group:
        return filters
    return _all(*filters, group) if filters else [group]


def ledger_settled(state, reason) -> bool:
    """LINE 上等结果的这一单有没有结论：状态词是「录入中」的（排队中、停在自己会再试的原因上）还没有，等到超时回兜底。"""
    return bool(state) and ledger_word(state, reason) != ENTERING


QUEUED_PERSON_WAITS = (OFFLINE, NOT_CONNECTED, NO_WRITER)  # 排队中、此刻没人能写（`push._queued_note`）


def waiting_on_person(state, reason) -> bool:
    """停在要人处理的等待上（电脑没开 / 要更新 / 读失败 / 没有能写的电脑，:data:`NEEDS_PERSON_WAIT`；等选过的那本账套回来的；或排队中而能写的电脑都关着、
    没连 CC、够不到账套、钉着的那台不在线）：状态词仍是「录入中」（好了自己接着写），但 LINE 上等结果的人当场就该知道要做什么，
    不干等到兜底（12-03 B 下半截）。"""
    reason = str(reason or "")
    if state == QUEUED:
        return reason in QUEUED_PERSON_WAITS or waiting_computer_of(reason) is not None
    return state == HELD and reason in (*NEEDS_PERSON_WAIT, BOOK_AWAY)


def needs_person(state, reason) -> bool:
    """这张单此刻要不要人处理（纯判断，`pending` 与页面同一口径）。"""
    if state in (FAILED, MISMATCH):
        return True
    return state == HELD and str(reason or "") not in SELF_HEALING


# 这几种采购单是真进货 / 费用，推进 Express（采购订单 10-28 已删，见 `purchasing.contracts.RETIRED_KINDS`）
PURCHASE_KINDS = ("purchase_invoice", "expense", "goods", "service")
SALES_KINDS = ("receipt",)


# 停下、但单上有写成过的记录：迟到写成（单据已改过、或写的时候 ERP 已作废）。MR.ERP 的「导入期间已改过」只有带着单号才是写进去了
LANDED_REASONS = (MOVED_DURING_WRITE, VOIDED_AFTER_WRITE, "mrerp.voided_after_write")
LANDED_WITH_NUMBER = "mrerp.result_unknown: ERR_MOVED_DURING_IMPORT"


def landed(state, reason="", docnum="") -> bool:
    """单上有写成过的记录：账本里此刻有没有它都由账本说了算，ERP 不再把它当成没写进去（12-30）。"""
    if state == HELD:
        return reason in LANDED_REASONS or reason == LANDED_WITH_NUMBER and bool(docnum)
    return state in (WRITTEN, MISMATCH, HANDLED)


def in_express(state) -> bool:
    """单据按自己的 Express 状态算不算「写进 Express 的单」（排上了、停下、写成了…）：没排上过的、断开时撤下的不算。"""
    return bool(state) and state != DETACHED


def d(value) -> Decimal:
    try:
        amount = Decimal(str(value if value not in (None, "") else 0).replace(",", ""))
    except (InvalidOperation, ValueError):
        return Decimal(0)
    return amount if amount.is_finite() else Decimal(0)


def unmapped(codes) -> list:
    """``{ERP 仓库: Express 仓库码}`` 里没有码的那些仓（排好序；空仓名不算）。"""
    return sorted(name for name, code in (codes or {}).items() if name and not str(code or "").strip())


def money(value: Decimal) -> str:
    return format(d(value).quantize(CENT, rounding=ROUND_HALF_UP), "f")


def branch5(value) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    return (digits[-5:] if digits else "0").zfill(5)


def tax13(value) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    return digits if len(digits) == 13 else ""


def spread(amounts: list, base: Decimal) -> list:
    """逐行金额按比例摊成合计正好等于 ``base``（含税单价、整单折扣、四舍五入都在这里收平），余数落末行。"""
    total = sum(amounts, Decimal(0))
    if not amounts:
        return []
    if total <= 0:
        share = (base / len(amounts)).quantize(CENT, rounding=ROUND_HALF_UP)
        out = [share] * len(amounts)
    else:
        out = [(amount * base / total).quantize(CENT, rounding=ROUND_HALF_UP) for amount in amounts]
    out[-1] = (out[-1] + base.quantize(CENT, rounding=ROUND_HALF_UP) - sum(out, Decimal(0))).quantize(CENT)
    return out


# 按台号码写进 Express 单据行的附加说明（ARTRNRM.REMARK C(50)，cp874 一字一字节；一行最多 10 条；评估
# docs/work/2026-11-02-vehicle-artrnrm-评估.md）。标签同 ERP 打印行下印号（`printing/_labels.html` 宏 ``vehicle``），手机电器照 S 盘原生习惯「S/N」
REMARK_WIDTH = 50
VEHICLE = "vehicle"
CHASSIS_LABEL, ENGINE_LABEL, COLOR_LABEL, SERIAL_LABEL = "เลขตัวถัง", "เลขเครื่อง", "สี", "S/N"


def _wrapped(text: str) -> list:
    """一条超过 REMARK_WIDTH 的说明折成几条（号码再长也不截断）。"""
    text = str(text or "").strip()
    return [text[start:start + REMARK_WIDTH] for start in range(0, len(text), REMARK_WIDTH)] if text else []


def unit_remarks(units: list, kind: str) -> list:
    """一行上的台（``[{serial_no, secondary_no, color}]``）→ 这一行的附加说明。

    汽车一台两条：「เลขตัวถัง 车架号」「เลขเครื่อง 发动机号 สี 颜色」（标签照的三项连同标签放一条超过 50 字节）；手机电器一台一个号段
    「S/N[/第二个号][ 颜色]」，两个空格隔开、一条装满再换下一条（S 盘原生「S/N.NPB201850664S  NPB201850665S …」）。空的项不写。"""
    clean = [{key: " ".join(str(unit.get(key) or "").split()) for key in ("serial_no", "secondary_no", "color")}
             for unit in units or []]
    clean = [unit for unit in clean if any(unit.values())]
    out = []
    if kind == VEHICLE:
        for unit in clean:
            out += _wrapped(f"{CHASSIS_LABEL} {unit['serial_no']}" if unit["serial_no"] else "")
            rest = " ".join(part for part in (f"{ENGINE_LABEL} {unit['secondary_no']}" if unit["secondary_no"] else "",
                                              f"{COLOR_LABEL} {unit['color']}" if unit["color"] else "") if part)
            out += _wrapped(rest)
        return out
    note = ""
    for unit in clean:
        token = "/".join(part for part in (unit["serial_no"], unit["secondary_no"]) if part)
        token = " ".join(part for part in (token, unit["color"]) if part)
        joined = f"{note}  {token}" if note else f"{SERIAL_LABEL} {token}"
        if note and len(joined) > REMARK_WIDTH:
            out += _wrapped(note)
            joined = f"{SERIAL_LABEL} {token}"
        note = joined
    return out + _wrapped(note)


# 单据的付款方式 → 写账规则认的几种（`express_rules.push.pay_method.METHODS`）；现金、「其他」、没选不在内，照旧记现金
PAID_BY = {"transfer": "transfer", "bank": "transfer", "promptpay": "promptpay", "cheque": "cheque"}


def _printed_tax(party) -> str:
    """对方档没有税号时要保留的票面税号（`choices.kept_tax`）；散客、档上有税号的回空。"""
    from pearnly_core.express_rules.push.choices import kept_tax

    return "" if party.get("walk_in") or tax13(party.get("tax_id")) else kept_tax("", party.get("printed_tax"), party.get("name"), party.get("code"))


CODE_KEYS = ("code_name", "code_barcode", "code_base", "code_qty", "code_unit")   # 同 `book_codes.KEYS`
CODE_DOUBT = "code_doubt"   # = `book_codes.DOUBT`
PRODUCT_KEYS = ("code_product", "code_local")   # 明细行上的 ERP 物料名、它还没有过任何账本的编码（`item_codes`、`mrerp.items`）


def item_key(product) -> str:
    """「选择物料」的答案记在 ERP 物料名下的归类键（出入库单、采购 / 销售、MR.ERP 同一个）。"""
    return f"stock|{product}"


def document(*, ref: str, direction: str, doc_date: str, number: str, company: dict, party: dict, paid: bool,
             has_vat: bool, total, vat, lines: list, currency: str = "THB", slip=None, ticket="", due="", paid_by="", unnumbered=False,
             department: str = "", term_days: int = 0) -> dict:
    """一张已提交的 ERP 单 → 交给网关的单据。``ticket``：还没提交的收单给收单记录名（只管这一张的答案按它记，:func:`pages`）。
    ``unnumbered``：采购单没填供应商发票号（``number`` 是我方单号）：Express 的发票号栏留空，同 Cowork（:func:`pages`，用户 12-22）；
    MR.ERP 的发票号是必填，照旧用我方单号（`mrerp.contracts`）。

    ``lines``：``[{name, code, unit, qty, amount（行金额，ERP 原样）, loccod, stock}]``。税前额 = 含税总额 − 税额，
    逐行金额摊成合计等于税前额（ERP 的行金额可能含税、可能没扣整单折扣），单价 = 行金额 / 数量。
    ``department``：单头部门在账本里的码，或「不记部门」（`masters.document_department.wire`）；空的不放这一键，照旧由账本默认定。
    ``term_days``：票面写明的账期天数，赊账单带到期日时才带，写账新建对方档用；没有不放这一键。"""
    total, vat = d(total), d(vat) if has_vat else Decimal(0)
    base = total - vat
    rows = [line for line in lines if d(line.get("qty")) > 0]
    amounts = spread([d(line.get("amount")) for line in rows], base)
    items = []
    for line, amount in zip(rows, amounts):
        qty = d(line["qty"])
        code = str(line.get("code") or "").strip()
        items.append({"name": str(line.get("name") or code or "-").strip()[:200], "code": code[:20],
                      # 挂的那件 ERP 物料自己的名称、条码、单位，与换算前的数量：这个编码在要写的那本里还是不是它，按它核（`book_codes`，D-257）
                      **({key: str(line[key]).strip()[:140] for key in (*CODE_KEYS, CODE_DOUBT, *PRODUCT_KEYS) if str(line.get(key) or "").strip()}),
                      "unit": str(line.get("unit") or "").strip()[:20], "qty": format(qty.normalize(), "f"),
                      "price": format((amount / qty).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP), "f"),
                      "amount": money(amount),
                      # 库存行一律带仓库码（出入库第一期，10-25）：随单新建的物料也按这一行的仓写、建 STLOC 行，不再落主仓
                      "loccod": str(line.get("loccod") or "").strip()[:4] if line.get("stock") else "",
                      **({"converted": True} if line.get("converted") else {}),
                      # 包装单位：ERP 商品单位表的换算率（CC 桌面版认不出 Express 主档的包装单位时按它换成库存单位）
                      **({"factor": str(line["factor"])} if line.get("stock") and d(line.get("factor")) not in (0, 1) else {}),
                      **({pack_lines.KEY: dict(line[pack_lines.KEY])} if line.get("stock") and pack_lines.of(line) else {}),
                      # ERP 物料的单位表，只给账本是 MR.ERP 的（`mrerp.contracts`）
                      **({pack_lines.TABLE: [list(row) for row in line[pack_lines.TABLE]]} if line.get(pack_lines.TABLE) else {}),
                      # 免税行（收银日汇总 / 退货单在增值税登记户的单里标）：CC 桌面版不摊税给它、明细记 VATCOD '0'
                      **({"vat_exempt": True} if line.get("vat_exempt") else {}),
                      # 按台号码（:func:`unit_remarks` 拼好）：CC 桌面版写进 Express 这一行的附加说明（载荷 17）
                      **({"remarks": list(line["remarks"])} if line.get("remarks") else {}),
                      "stock": bool(line.get("stock"))})
    return {"version": VERSION, "ref": ref, "direction": direction, "date": str(doc_date)[:10],
            "number": str(number or "").strip()[:40],
            **({"ticket": str(ticket)[:60]} if ticket else {}),
            **({"unnumbered": True} if unnumbered else {}),
            "company": {"tax_id": tax13(company.get("tax_id")), "branch": branch5(company.get("branch"))},
            "party": {"code": str(party.get("code") or "").strip()[:20],
                      # 挂的那份档自己的税号（票面税号可以被人改过）：账套里同一个编码是不是还是这一家，按它核（D-139）
                      **({"code_tax": tax13(party.get("code_tax"))} if party.get("code") and tax13(party.get("code_tax")) else {}),
                      # 挂的那份档自己的名称（单上的名称可以被人改过）：同上，没有税号可比的按它核（`book_codes`，D-257）
                      **({"code_name": str(party["code_name"]).strip()[:140]} if party.get("code") and str(party.get("code_name") or "").strip() else {}),
                      "name": str(party.get("name") or "").strip()[:200],
                      "tax_id": tax13(party.get("tax_id")), "branch": branch5(party.get("branch")),
                      # 所选的档没有税号、票面读到了的（12-27）：只在写账件里补上，不参与认对方、不改答案的键
                      **({"printed_tax": kept} if (kept := _printed_tax(party)) else {}),
                      # 票面对方记号（客户编号 / 分店原文，12-14）：同税号几个 Express 档时按它问、记
                      **{key: str(party[key]).strip()[:80] for key in ("customer_no", "branch_text")
                         if str(party.get(key) or "").strip()},
                      # 对方的地址、电话、邮箱：随单新建档时带上（D-112，原来不交，新档地址全空）。地址原样整段交，放不下账本栏位的由写入那一端截断并说明
                      **{key: str(party[key]).strip()[:limit] for key, limit in (("address", 1000), ("phone", 60), ("email", 140))
                         if str(party.get(key) or "").strip()},
                      # 提交前的表单里人在客户 / 供应商栏选的档（`push.form_document`）：同税号几个档时它就是这张票的答案
                      **({"picked": True} if party.get("picked") is True else {}),
                      # 散客（没有客户档，单上是「散客」「未知买方」这类占位名）：记到这本账套自己的散客档（`choices._walk_in_customer`）
                      **({"walk_in": party["walk_in"]} if party.get("walk_in") else {})},
            # 不是付现金的（转账、支票……）：写账时用账套里的哪种付款方式按它问（`express_rules.push.pay_method`，12-24 D-56）
            **({"paid_by": str(paid_by)} if paid and paid_by else {}),
            "paid": bool(paid), "has_vat": bool(has_vat) and vat > 0,
            # 票面的到期日 / 账期（赊账单才带）：写账按它写到期日；不带沿用对方档的账期
            **({"due_date": str(due)[:10], **({"credit_days": term_days} if term_days else {})} if due and not paid else {}),
            "currency": (str(currency or "THB").strip().upper() or "THB")[:3],
            "subtotal": money(base), "vat": money(vat), "total": money(total), "items": items,
            **({"department": str(department).strip()[:20]} if str(department or "").strip() else {}),
            # 还没答「抵不抵」的小票 / 简易税票（提交前的写账判定，用户 12-03）：票种与票面税额交给 :func:`pages` 出那道题
            **({"slip": {"document_type": str(slip.get("document_type") or ""), "vat": money(d(slip.get("vat"))),
                         **({"undecided": str(slip["undecided"])} if slip.get("undecided") else {})}}
               if isinstance(slip, dict) and not has_vat and d(slip.get("vat")) > 0 else {})}


# ── Express 主档 → ERP 主档 ──────────────────────────────────────────────────────


def rows(value) -> list:
    """有编码的那几行（Express 主档每类的行）。"""
    return [row for row in value or [] if isinstance(row, dict) and str(row.get("code") or "").strip()]


def unit_names(data: dict) -> dict:
    """单位码 → 名称（Express ISTAB 20），连同写成回执带回、还没重读的新单位（`facts.WRITTEN`）。"""
    written = data.get("written_masters") if isinstance(data.get("written_masters"), dict) else {}
    return {str(row["code"]).strip(): str(row.get("name") or row["code"]).strip() for row in (*rows(written.get("units")), *rows(data.get("units")))}


PRENAME_JOIN = " "  # 前缀与核心名之间（Express 打印口径，真机冒烟核；改它不会引起整批改名，见 masters.same_name）


def display_name(prename, core) -> str:
    """Express 的 PRENAM（称谓 / 法人前缀）+ CUSNAM / SUPNAM（核心名）→ 显示名。没有前缀、或核心名本来就带着它时只用核心名。"""
    prename, core = str(prename or "").strip(), str(core or "").strip()
    if not prename or core.startswith(prename):
        return core
    return f"{prename}{PRENAME_JOIN}{core}"


def party(row: dict) -> dict:
    """客户 / 供应商一行 → ERP 字段的共同部分。``name`` 是显示名（CC 桌面版 1.12.22 起另报 ``prename``，旧版不带时就是核心名），
    ``core`` 是 Express 里的核心名（按名称认领本地档时也认它）。"""
    branch = branch5(row.get("branch"))
    core = str(row.get("name") or row["code"]).strip()
    return {"code": str(row["code"]).strip()[:20], "name": display_name(row.get("prename"), core)[:140], "core": core[:140],
            "tax_id": tax13(row.get("tax_id")), "branch": branch, "head": branch == "00000",
            "address": str(row.get("address") or "").strip()[:500], "phone": str(row.get("phone") or "").strip()[:60]}


def product(row: dict, units: dict) -> dict:
    """商品一行 → ERP 商品字段：库存单位是 Express 的基本单位，售卖单位与进货单位不同于它时进单位表（换算到基本单位）。"""
    base = units.get(str(row.get("unit") or "").strip()) or str(row.get("unit") or "").strip()
    extra = {}
    for unit_key, factor_key in (("sale_unit", "sale_factor"), ("purchase_unit", "purchase_factor")):
        name = units.get(str(row.get(unit_key) or "").strip()) or str(row.get(unit_key) or "").strip()
        factor = d(row.get(factor_key))
        if name and name != base and factor > 0:
            extra.setdefault(name, factor)
    sale = units.get(str(row.get("sale_unit") or "").strip()) or base
    prices = [d(price) for price in row.get("prices") or []]
    return {"code": str(row["code"]).strip()[:20], "name": str(row.get("name") or row["code"]).strip()[:140],
            "base_unit": base[:20], "unit": (sale or base)[:20], "units": [{"unit_name": name[:20], "factor": str(factor)}
                                                                           for name, factor in extra.items()],
            "price": money(prices[0]) if prices and prices[0] > 0 else "", "stock": row.get("kind") == "stock",
            "barcode": str(row.get("barcode") or "").strip()[:60]}


def stock_targets(stock_rows, pending) -> dict:
    """各 (存货码, 仓库码) 在 ERP 里应有的结存（基本单位）：Express 的结存 + 还没写进 Express 的 ERP 单的变动。

    ``pending``：``{(code, loccod): 带符号数量}``（进货为正、卖出为负），ERP 自己已经按这些单过了库存，Express 还没有。"""
    targets = {}
    for row in stock_rows or []:
        if not isinstance(row, dict):
            continue
        key = (str(row.get("code") or "").strip(), str(row.get("loccod") or "").strip())
        if key[0] and key[1]:
            targets[key] = targets.get(key, Decimal(0)) + d(row.get("qty"))
    for key, qty in (pending or {}).items():
        targets[key] = targets.get(key, Decimal(0)) + d(qty)
    return targets


def state(value) -> str:
    return value if value in STATES else ""


# ── 单据 → 写账规则读的票面 ─────────────────────────────────────────────────────

ITEMS_MAX = 200
_TOL = Decimal("0.05")


class DocumentError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _amount(value, *, positive=False, code="express.amount_invalid") -> Decimal:
    try:
        number = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        raise DocumentError(code) from None
    if not number.is_finite() or number < 0 or (positive and number <= 0):
        raise DocumentError(code)
    return number.quantize(Decimal("0.0001")).normalize()


def checked(doc: dict) -> dict:
    """:func:`document` 出的单再核一遍（金额对得上、行合计等于税前、日期合法），不合规抛 ``DocumentError``（码给页面显示）。"""
    if not tax13((doc.get("company") or {}).get("tax_id")):
        raise DocumentError(NO_TAX)
    try:
        date.fromisoformat(str(doc.get("date") or ""))
    except ValueError:
        raise DocumentError("express.date_invalid") from None
    items = doc.get("items") or []
    if not items or len(items) > ITEMS_MAX:
        raise DocumentError("express.items_invalid")
    party = doc.get("party") or {}
    if not party.get("code") and not party.get("name"):
        raise DocumentError("express.party_invalid")
    subtotal, vat = _amount(doc.get("subtotal"), positive=True), _amount(doc.get("vat"))
    total = _amount(doc.get("total"), positive=True)
    if abs(subtotal + vat - total) > _TOL or (not doc.get("has_vat") and vat != 0):
        raise DocumentError("express.amount_invalid")
    for item in items:
        _amount(item.get("qty"), positive=True, code="express.items_invalid")
    if abs(sum((_amount(item.get("amount"), code="express.items_invalid") for item in items), Decimal(0))
           - subtotal) > _TOL:
        raise DocumentError("express.items_mismatch")
    return doc


def pages(doc: dict) -> list:
    """核过的单 → 写账规则读的票面（主页面的 ``fields``）。本方是买方（进项）或卖方（销项）。票面写明的值（现 / 赊、对方编码、
    行编码与仓库、货 / 服务）只管这一张，由写账规则照写（`express_rules.push.choices` / `common` 的按码直落）。"""
    party, own = doc["party"], doc["company"]
    them, us = ("seller", "buyer") if doc["direction"] == "purchase" else ("buyer", "seller")
    own_number = doc["number"] or doc["ref"].split("@")[0][:40]
    fields = {
        "direction": doc["direction"],
        "date": doc["date"],
        # 没填发票号的采购单不拿我方单号冒充票面号（写进 Express 就是一个票上没有的号）；只管这一张的答案照旧按我方单号记
        "invoice_number": "" if doc.get("unnumbered") else own_number,
        **({"ticket_key": doc.get("ticket") or own_number} if doc.get("ticket") or doc.get("unnumbered") else {}),
        "document_type": "tax_invoice" if doc["has_vat"] else "receipt",
        # 币种照 ERP 单据写明（不让写账规则按品名 / 单号里的外币记号去猜）
        "currency": doc["currency"],
        "subtotal": doc["subtotal"], "vat": doc["vat"], "total_amount": doc["total"],
        "payment_status": "paid" if doc["paid"] else "unpaid",
        "paid_by": doc.get("paid_by") or "",
        **({"due_date": doc["due_date"]} if doc.get("due_date") else {}),
        **({credit_days.KEY: doc["credit_days"]} if doc.get("credit_days") else {}),  # 票面写明的账期天数
        # 进项按可抵进项的货票车道（有明细、按行声明库存 / 服务）
        "posting_item_type_manual": "goods",
        f"{them}_name": party["name"], f"{them}_tax": party["tax_id"], f"{them}_branch": party["branch"],
        f"{us}_tax": own["tax_id"], f"{us}_branch": own["branch"],
        "party_code": party["code"],
        **({"party_code_tax": party["code_tax"]} if party.get("code_tax") else {}),
        **({"party_code_name": party["code_name"]} if party.get("code_name") else {}),
        **({"party_picked": True} if party.get("picked") is True else {}),
        **({"walk_in": party["walk_in"]} if party.get("walk_in") else {}),
        f"{them}_branch_text": party.get("branch_text") or "",
        **({f"{them}_addr": party["address"]} if party.get("address") else {}),  # 随单新建档的地址（同 Cowork 票面的键，D-112）
        **({"buyer_customer_no": party.get("customer_no") or ""} if doc["direction"] != "purchase" else {}),
        "items": [{"name": item["name"], "qty": item["qty"], "price": item["price"], "subtotal": item["amount"],
                   "unit": item["unit"], "code": item["code"], "loccod": item["loccod"],
                   **{key: item[key] for key in (*CODE_KEYS, CODE_DOUBT, *PRODUCT_KEYS) if item.get(key)},
                   **({"converted": True} if item.get("converted") else {}),
                   **({"factor": item["factor"]} if item.get("factor") else {}),
                   **({pack_lines.KEY: item[pack_lines.KEY]} if pack_lines.of(item) else {}),
                   **({"vat_exempt": True} if item.get("vat_exempt") else {}),
                   **({"remarks": list(item["remarks"])} if item.get("remarks") else {}),
                   "posting_kind": "stock" if item["stock"] else "service"}
                  for item in doc["items"]],
    }
    slip = doc.get("slip")
    if isinstance(slip, dict) and not doc["has_vat"]:
        # 还没答「抵不抵」的小票 / 简易税票：按票面的票种与税额出共用那道题（`choices.slip_vat_question`），税前 = 合计 − 税额
        # （选抵按它记，选记费用写账规则按合计记），明细是含税合计，两种答案写账规则都对得上
        vat = d(slip.get("vat"))
        fields.update(document_type=slip.get("document_type") or "receipt", vat=money(vat),
                      **({"vat_undecided": slip["undecided"]} if slip.get("undecided") else {}),
                      subtotal=money(d(doc["total"]) - vat))
    page = {"page_index": 1, "fields": fields}
    pos = doc.get("pos")
    if isinstance(pos, dict):
        # 收银日汇总（B3a）：当天票号起止、张数、各付款方式金额照共用约定写进主页面（`express_rules.contracts.pos`）
        from decimal import Decimal as _Decimal

        from pearnly_core.express_rules.contracts import pos as pos_contract

        page["_extraction_audit"] = pos_contract.audit(pos["first"], pos["last"], pos["count"],
                                                       [(label, _Decimal(str(amount))) for label, amount in pos["payments"]])
        refund = doc.get("refund")
        if isinstance(refund, dict):
            # 收银退货单（B3b）：挂原 HS 的 Express 单号与原单含税合计，写账规则据此出退货单 SR
            page["_extraction_audit"].update(pos_contract.refund_audit(refund["against"], refund["against_total"],
                                                                       refund.get("cross_year") is True,
                                                                       refund.get("against_book") or ""))
    return [page]


__all__ = ["ATTENTION_STATES", "CONVERSATION_BOOK", "AUTO_RETRY_REASONS", "BOOK_AWAY", "BOOK_GONE", "LOST", "MOVED_DURING_WRITE", "CHOICE", "ENTERING", "LEDGER_WORDS", "MISMATCH_REASON", "NOT_DONE", "RESULT_UNKNOWN", "SUCCEEDED", "UNKNOWN_REASONS", "FILTER_WORDS", "LEDGER_WORD_FIELD", "ledger_settled", "waiting_on_person", "ledger_word", "ledger_word_filter", "with_ledger_words", "result_unknown", "shown_unknown", "DocumentError", "FAILED", "HELD", "MISMATCH", "NOT_CONNECTED", "NO_BOOK", "NO_TAX", "NO_WRITER", "PERIOD_OUTSIDE",
           "OFFLINE", "WAITING_COMPUTER", "waiting_computer", "waiting_computer_of", "OPEN_STATES", "VOIDED_AFTER_WRITE", "PRINTED_TOTAL_MISMATCH", "PRINTED_TOTAL_MISSING", "PRINTED_VAT_MISSING", "printed_hold", "WAREHOUSE_UNMAPPED", "ITEM_UNMAPPED", "unmapped", "POLL_REASONS", "PURCHASE_KINDS", "QUEUED", "READING", "MASTERS_OFFLINE", "MASTERS_UPDATE", "MASTERS_FAILED", "MASTERS_WAITS",
           "SELF_HEALING", "NEEDS_PERSON_WAIT", "WAIT_CODES", "RETRY_REASONS", "SALES_KINDS", "needs_person",
           "SEVERAL_BOOKS", "STATES", "VERSION", "WRITTEN", "branch5", "checked", "d", "document", "money", "pages",
           "party", "product", "spread", "state", "stock_targets", "rows", "tax13", "unit_names", "unit_remarks"]
