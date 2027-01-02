"""代录 Express 的 ERP 这一侧（共用层 ``pearnly_core.express_operator``，``hooks.pearnly_express_operator`` 声明）。

ERP 的单在提交时就排进直写（机器产生的单固定走直写，主会话 10-26 定）；这里只列这家公司这个月**还没交进写账队列**的
采购 / 销售单（排着还没准备、停下等人的），会计可以改用代录录。

- 谁能发起：这家公司在本人可见公司里，且有这类单据的开单权（与 ERP 推送、单据上「再写一次」同一判据）；
- 放文件（A 批 1，ADR-027 代录完整）：代录对话里放进的文件走 ERP 对话收单（`integrations.intake.receive_chat`，同 LINE 收单的识别），
  每张票一条待提交记录，以 ``I:<记录>`` 出现在资料区；开录时先用网页同一个入账函数提交成 ERP 单据（`intake.submit_chat`），再交代录。
  识别中的状态照共用识别队列现读（``uploads``）。目标只有 Express（MR.ERP 执行层两产品一起等岳父账号）。
- 交单：逐张走 ERP 推送同一条路（``push.send``：要人选的照旧停在单据上），载荷加代录标记；回执照直写同一条回到单据上
  （ledger_state / ledger_docnum / ledger_reason）。写账电脑照 ERP 原来的口径（开单的人登录过 CC 的电脑）。
"""
import calendar
import copy

import frappe
from frappe import _

from pearnly_core import site_time
from pearnly_erp_portal.access import guard
from pearnly_core.cc_desktop import jobs
from pearnly_core.cc_desktop.wire import unknown_rules
from pearnly_core.express_operator import contracts as operator_contracts, in_turn, isolate, limits
from pearnly_core.express_rules.push import book_questions, choices as choice_rules
from pearnly_erp_portal.express import contracts, push, walk_in
from pearnly_erp_portal.masters import company as companies

KINDS = {"P": (push.PURCHASE, "purchase.write"), "S": (push.SALES, "sales.write")}
INTAKE = "I"  # 代录放文件识别出、还没提交的收单记录（``I:<记录>``）
PARTY_FIELD = {push.PURCHASE: "supplier_name", push.SALES: "customer"}  # 资料区、恢复任务时写的对方


def _company_ok(user, company) -> bool:
    return bool(company) and any(row.get("name") == company if isinstance(row, dict) else row == company
                                 for row in companies.allowed_companies(user))


def allowed(user, company) -> bool:
    return _company_ok(user, company) and any(guard.has(capability, user) for _doctype, capability in KINDS.values())


def _month(period: str):
    year, month = (int(part) for part in str(period).split("-")[:2])
    return f"{year:04d}-{month:02d}-01", f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"


# 一家公司一个月还没交进写账队列的单整月一次取齐再分页：写账件状态在取出后才筛，按页取会让张数与「显示更多」对不上。
# 这里不设张数上限（12-22；原来单据每类截到 500、收单记录截到 200 再截到 50，后面的不进待录清单、也不说）：总量由共用层
# `express_operator.api.SOURCES_MAX` 管，超过照实拒


def _ready_rows(company, dates) -> list:
    """这家公司单据日期落在 ``dates``（Frappe 筛选条件）里、还没交进写账队列的采购 / 销售单（资料区一行的样子）。"""
    rows = []
    for prefix, (doctype, capability) in KINDS.items():
        if not guard.has(capability):
            continue
        party = PARTY_FIELD[doctype]
        # 还没交进写账队列的；加上代录交过、停在要人处理的（上一件是代录的、转人工了：代录可以再录，`push.release_operator`）
        found = frappe.get_all(doctype, filters={"company": company, "doc_date": dates,  # bounded: 一家公司还没写进账本的单
                                                 "status": push.ready(doctype),
                                                 "ledger_state": ["in", [*contracts.OPEN_STATES, contracts.FAILED]],
                                                 **guard.scope_filters(doctype)},
                               fields=["name", "doc_date", "grand_total", "system_no", party, "ledger_reason",
                                       "ledger_job"],
                               order_by="doc_date asc, name asc", limit_start=0, limit_page_length=0)
        # 带按台号码的单代录录不了（代录还不会在 Express 里点 Note 录行说明，主会话 11-02）：照样列出，开始前说明原因（:func:`_limit`），
        # 不悄悄漏掉（12-22 代录对照直写 G-07）；单子留在原处走直写
        rows += [{"doc_id": f"{prefix}:{row.name}", "kind": "sales" if prefix == "S" else "purchase",
                  "group": "sales" if prefix == "S" else "purchase",
                  "date": str(row.doc_date or ""), "party": row.get(party) or "", "ref": row.system_no or row.name,
                  "total": str(row.grand_total or ""), "stopped": row.ledger_reason or ""} for row in found
                 if not row.ledger_job or _operator_held(row.ledger_job)]
    return rows


def with_units(doctype, names) -> set:
    """这几张采购 / 销售单里哪几张登记了按台号码（车架号、序列号）。只读。"""
    names = tuple(name for name in names if name)
    return set(frappe.db.sql_list("""SELECT DISTINCT parent FROM `tabERP Line Serial`
        WHERE parenttype = %s AND parent IN %s""", (doctype, names))) if names else set()


def _limit(doctype, name) -> str:
    """这张单代录录不了的原因码（`express_operator.limits`）；能录回空串。"""
    return limits.SERIAL_UNITS if with_units(doctype, [name]) else ""


def elsewhere(company, period) -> list:
    """这家公司**这个月以外**还没交进写账队列的单，按单据月份计数 ``[{"month": "YYYY-MM", "count": n}]``（新到旧）。代录计划这个月
    没有可录的单时交给 CC 说清、再问要不要改这次代录的月份（11-13 测试机1：6 月的单放在 10 月的代录对话里，只回「0 张」不说原因）。
    与 :func:`sources` 同一套判据（公司可见、开单权、`guard.scope_filters`），月份外的放文件记录已经在资料区里（带 ``other_month``），不再计。"""
    if not _company_ok(frappe.session.user, company):
        return []
    first, last = _month(period)
    counts = {}
    for row in [*_ready_rows(company, ["<", first]), *_ready_rows(company, [">", last])]:
        month = str(row.get("date") or "")[:7]
        if month:
            counts[month] = counts.get(month, 0) + 1
    return [{"month": month, "count": counts[month]} for month in sorted(counts, reverse=True)]


def sources(company, period, offset, limit) -> dict:
    """任务选的这家公司这个月的单。按任务给的公司取，不走单据列表的权限条件：那条只认本人「当前公司」，任务选的公司不是当前公司时
    一张都取不到（10-29 测试机）。同一套判据在这里自己守：公司在本人可见公司里、有开单权，看得到的单与单据页同一范围（``guard.scope_filters``）。"""
    if not _company_ok(frappe.session.user, company):
        return {"documents": [], "next_offset": None, "total": 0}
    first, last = _month(period)
    rows = _ready_rows(company, ["between", [first, last]])
    rows += _intake_rows(company, first, last)
    rows.sort(key=lambda r: (r["date"], r["doc_id"]))
    page = rows[offset:offset + limit]
    return {"documents": page, "next_offset": offset + limit if len(rows) > offset + limit else None, "total": len(rows)}


# ---------------- 放文件：收单记录（``I:``）----------------

def intake(company, filename, content, request_key) -> dict:
    """资料区 / 输入框放进一份：交 ERP 对话收单识别（方向没说，先按采购读，`intake.receive_chat`）。回包 ``name`` 就是共用识别队列的
    reference（共用层记成这一份的 batch，页面收 ``pearnly_ocr_work`` 推送再读 ``uploads``）。"""
    from pearnly_erp_portal.integrations import intake as chat_intake

    if not _company_ok(frappe.session.user, company):
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    found = chat_intake.receive_chat(company=company, direction="", filename=filename, content=content,
                                     request_key=request_key)
    return {"accepted": found.get("status") != chat_intake.FAILED, **found}


def uploads(company, period, batches) -> dict:
    """这几份此刻识别到哪了（只读）：收单记录 + 共用识别队列 → 上传卡片的状态（`express_operator.shapes.work_state`，两产品同一套）；
    识别完的带出这个文件里的每张票（``I:<记录>``：单号、日期、对方、还在不在等着录入）。别人的、不是对话来的不回。"""
    from pearnly_core.execution import reading
    from pearnly_core.express_operator import shapes
    from pearnly_erp_portal.integrations import intake as chat_intake

    out = {}
    rows = chat_intake.chat_records(list(batches or ()))
    by_file = {}
    for row in rows:
        by_file.setdefault(row.get("file_hash") or row["record"], []).append(row)
    for batch in dict.fromkeys(str(item) for item in batches or () if item):
        mine = next((row for row in rows if row["record"] == batch), None)
        if not mine or mine.get("company") != company:
            continue
        work = frappe.db.get_value("Pearnly OCR Work", {"kind": chat_intake.CC_OCR_KIND, "reference": batch},
                                   ["status", "last_code"], as_dict=True, order_by="creation desc") or {}
        out[batch] = shapes.work_state(mine["status"], work.get("status"), work.get("last_code") or mine.get("reason") or "",
                                       pages=reading.read(chat_intake.CC_OCR_KIND, batch))
        if out[batch]["state"] == "failed" and mine.get("reason"):
            # 收单记录上没识别成的那句（已按收单时的语言写好，例如「该文件不是采购或销售单据」）：卡上照它说，原因码翻不出字时也不只剩「失败」
            out[batch]["message"] = str(mine["reason"])[:300]
        if out[batch]["state"] == "done":
            out[batch]["documents"] = [_intake_row(row)["document"]
                                       for row in by_file.get(mine.get("file_hash") or batch, [])
                                       if row["status"] in (chat_intake.READY, chat_intake.CONFIRMED, chat_intake.REJECTED)]
    return out


def waiting_on(company, user, computer="") -> str:
    """代录任务排着等电脑时在等的本人电脑名称（共用层 ``products.waiting_on``，与 Cowork 同一钩子）：这家公司的账套里，``user``
    自己够得到、此刻不在线的电脑（`cc_desktop.jobs.waiting_on`）；没有回空串。``computer``：任务钉的那台（12-22），只看它。"""
    if computer:
        return jobs.offline_label(computer) or ""
    from pearnly_core.cc_desktop import books

    row = frappe.db.get_value("ERP Company", company, ["tax_id", "branch"], as_dict=True) if company else None
    if not row:
        return ""
    keys = [book["key"] for book in books.for_company(row.tax_id, row.branch)]
    return ", ".join(jobs.waiting_on(user, keys))


# 本人电脑此刻的状态（`cc_desktop.jobs.writers` 的 state）→ 单据页同一个原因码（`push._queued_note`，词条见 `pending.REASONS`）
COMPUTER_REASONS = {"missing": "NOT_CONNECTED", "unreachable": "NO_WRITER", "offline": "OFFLINE"}  # 契约里的常量名（调用时取值）
COMPUTER_ORDER = ("offline", "unreachable", "missing")  # 几本账套结论不同时报最接近能写的那个


def computer_state(company, user) -> str:
    """代录排着等电脑时，``user`` 交的单此刻有没有电脑写这家公司的账本（共用层 ``products.computer_state``；写账件归谁同 `push.actor_of`）：
    任一本账套有在线的回空串；
    否则回单据页同一个原因码——电脑关着 ``express.cc_desktop_offline``、有电脑却都够不到账套
    ``express.no_writer``、一台登录过 CC 的电脑都没有 ``express.cc_desktop_not_connected``（11-16 H 组：只写「等待电脑」）。
    这家公司没有账套的回空串（另有原因）。"""
    from pearnly_core.cc_desktop import books

    row = frappe.db.get_value("ERP Company", company, ["tax_id", "branch"], as_dict=True) if company else None
    keys = [book["key"] for book in books.for_company(row.tax_id, row.branch)] if row else []
    from pearnly_erp_portal.express import push as express_push

    # 他登记过电脑的只看他自己的（代录不落到同事的电脑上，12-22 `jobs.pin`）；没登记过的才算能替他写的（`push.writers_of`，11-17）
    own = jobs.has_computer(user)
    states = {(jobs.writers(user, key) if own else express_push.writers_of(user, company, key))["state"] for key in keys}  # loop-query: 这家公司的几本账套
    if not states or "ok" in states:
        return ""
    return getattr(contracts, COMPUTER_REASONS[next(state for state in COMPUTER_ORDER if state in states)])


def target(company) -> str:
    return "express"


def unavailable(company, user) -> str:
    """这家公司的账本不能代录的原因码（共用层 ``products.unavailable``）：账本是 MR.ERP、账套全在云端 Express 的
    （``contracts.refusal``，12-22 用户定不做）；与选公司弹窗同一处判（`masters.cc_service.operator_refusal`）。"""
    from pearnly_erp_portal.masters import cc_service

    return cc_service.operator_refusal(company)


def _intake_row(row) -> dict:
    document = {"doc_id": f"{INTAKE}:{row['record']}", "ref": row.get("doc_no") or "", "date": str(row.get("doc_date") or ""),
                "party": row.get("party") or "", "waiting": row["status"] == "ready",
                # 引导卡上拒绝了的：不在等着录，照实标已拒绝（同 Cowork 的 guide_rejected，12-04 拼车）
                **({"rejected": True} if row["status"] == "rejected" else {})}
    return {"document": document, "kind": row.get("direction") or "purchase"}


INTAKE_DOCTYPE = "ERP LINE Intake"  # 同 `integrations.intake.DOCTYPE`；先查有没有，有才导入收单模块
SOURCE_CC, SOURCE_LINE = "cc", "line"  # = `integrations.intake.SOURCE_CC / SOURCE_LINE`（对话放进来的 / LINE 收单的）


def _intake_rows(company, first, last) -> list:
    """资料区里还等着提交的收单记录（本人、这家公司放进来的）。单据日期不在这个月的照样列出，带 ``other_month``（票的年月）：
    11-10 线上压测 S5b，11 月的代录放了 25 页 8 月的票，只列本月的那版一张都不出现，CC 让用户「放进系统再说」；
    不是本月的由 CC 在对话里说清、再问怎么处理（主会话 11-10），不悄悄丢掉。"""
    names = frappe.get_all(INTAKE_DOCTYPE, filters={"source": "cc", "sent_by": frappe.session.user, "company": company,  # bounded: 本人这家公司还等着提交的
                                                    "status": "ready"},
                           pluck="name", order_by="creation desc", limit_page_length=0)
    if not names:
        return []
    from pearnly_erp_portal.integrations import intake as chat_intake

    out = []
    for row in chat_intake.chat_records(names):
        if row["status"] != chat_intake.READY:
            continue
        kind, day = row.get("direction") or "purchase", str(row.get("doc_date") or "")
        item = {"doc_id": f"{INTAKE}:{row['record']}", "kind": kind, "group": kind, "date": day,
                "party": row.get("party") or "", "ref": row.get("doc_no") or "",
                "total": str((row.get("totals") or {}).get("grand_total") or ""), "stopped": ""}
        if day and not (first <= day <= last):
            item["other_month"] = day[:7]
        out.append(item)
    return out


def _intake(company, doc_id):
    """``I:<记录>`` → 收单记录（本人、对话来的、这家公司的）；别的回 None。"""
    return _own_intake(company, doc_id, SOURCE_CC)


def judged_intake(company, doc_id):
    """写账前置判定认的收单记录（`precheck.target_of`）：CC 对话放进来的（:func:`_intake`），加上 LINE 收单识别完、还在出卡前
    提问的（用户 11-19：LINE 里出卡前把要人定的题问完，与 CC 开始前卡片同一份判定、同一套记答，`integrations.line_questions`）。
    同样只认本人发的、这家公司的、有这类单据开单权的。代录（预检、交单、恢复）仍只认对话来的。"""
    return _intake(company, doc_id) or _own_intake(company, doc_id, SOURCE_LINE)


def _own_intake(company, doc_id, source):
    prefix, _sep, name = str(doc_id).partition(":")
    if prefix != INTAKE or not name:
        return None
    row = frappe.db.get_value(INTAKE_DOCTYPE, name, ["name", "source", "sent_by", "company", "direction", "status",
                                                     "purchase", "sales_document"], as_dict=True)
    if not row or row.source != source or row.sent_by != frappe.session.user or row.company != company:
        return None
    from pearnly_erp_portal.integrations import intake as chat_intake

    if not guard.has(chat_intake.DIRECTION_CAPABILITY[row.direction]):
        return None
    return row


def intake_ids(doctype, name) -> list:
    """这张单是 CC 代录放票（收单记录）提交出来的：回那条记录的代录编号 ``[I:<记录>]``（代录任务条目按它记）；不是回空。"""
    field = {push.PURCHASE: "purchase", push.SALES: "sales_document"}.get(doctype)
    if not field or not name:
        return []
    found = frappe.get_all(INTAKE_DOCTYPE, filters={field: name, "source": "cc"}, pluck="name", limit_page_length=5)
    return [f"{INTAKE}:{record}" for record in found]


def _submitted(row):
    """收单记录提交出的 ERP 单据 ``(doctype, 名)``；还没提交回 None。"""
    name = row.purchase if row.direction == "purchase" else row.sales_document
    return ((push.PURCHASE if row.direction == "purchase" else push.SALES), name) if name else None


def pending_documents() -> list:
    """本人此刻在 ERP 版 CC「待处理」里列着的采购 / 销售单（``P:<名>`` / ``S:<名>``，与 ``express.pending`` 同一口径）：共用层
    「待处理」的代录一组按单据去重用。"""
    from pearnly_erp_portal.express import pending

    prefix = {doctype: key for key, (doctype, _capability) in KINDS.items()}
    return [f"{prefix[item['doctype']]}:{item['document']}" for item in pending._items(pending.visible())
            if item["doctype"] in prefix]


def _target(company, doc_id):
    """``P:<名>`` / ``S:<名>`` → ``(doctype, 名)``；不是这家公司的、本人没有这类单据开单权的回 None。"""
    prefix, _sep, name = str(doc_id).partition(":")
    if prefix not in KINDS or not name:
        return None
    doctype, capability = KINDS[prefix]
    if not guard.has(capability) or push.company_of(doctype, name) != company:
        return None
    (field, person), = guard.scope_filters(doctype).items() or ((None, None),)
    if field and frappe.db.get_value(doctype, name, field) != person:
        return None  # 岗位勾了只看自己的：只动本人的单（同单据页的记录范围，列按 `guard.SCOPE_FIELDS`）
    return doctype, name


def log_unknown(company, doc_id) -> None:
    """编号种类本产品不认（`contracts.UNKNOWN_DOCUMENT`）：记一条错误日志（写账判定与代录预检同一条）。"""
    frappe.log_error(title=contracts.UNKNOWN_DOCUMENT_LOG, message=f"company={company} doc_id={str(doc_id)[:200]}")


def precheck(company, doc_ids, again=(), mates=None) -> dict:
    """代录开录前逐张判一遍（写账前置判定 `express.precheck.collect_document`：与直写同一条准备，不写单据、不排写账件）：要人选的项
    （新商品、费用科目、对方档、账套、存货科目组、收银三项……连同可选值，商品与对方可选「新建」）一次收齐列出；准备不了的写明原因。
    回包形状不变（U1 / U2 调用方不用改），每张另带 ``precheck``（开始前确认卡片这一张的判定，共用层合成 ``card``）。"""
    from pearnly_erp_portal.express import precheck as write_precheck

    documents = []
    for doc_id in doc_ids:
        if str(doc_id).startswith(INTAKE + ":"):
            documents.append(_intake_precheck(company, doc_id, twins=doc_id not in again, mates=(mates or {}).get(doc_id) or ()))
            continue
        if str(doc_id).partition(":")[0] not in KINDS:
            # 代录只收采购、销售与收单记录：别的种类是契约缺口（同写账判定 `precheck.UNKNOWN_DOCUMENT`），记日志，不当成没有权限
            log_unknown(company, doc_id)
            documents.append({"doc_id": doc_id, "state": "blocked", "reason": contracts.UNKNOWN_DOCUMENT})
            continue
        target = _target(company, doc_id)
        if target is None:
            documents.append({"doc_id": doc_id, "state": "blocked", "reason": "not_permitted", "message": _("Not Permitted")})
            continue
        doctype, name = target
        current = frappe.db.get_value(doctype, name, "ledger_job")
        if current and not _operator_held(current):
            documents.append({"doc_id": doc_id, "state": "blocked", "reason": "already_queued"})
            continue
        job = jobs.find_by_name(current) if current else None  # loop-query: 代录预检逐张判，一批有上限
        if job and jobs.unknown(job):
            documents.append(_unknown_check(doc_id, doctype, name, job))
            continue
        twin = _bill_twin(company, doctype, name, (mates or {}).get(doc_id) or ()) if doc_id not in again else {}  # loop-query: 代录预检逐张判，一批有上限
        if twin:
            documents.append(_twin_row(doc_id, twin))
            continue
        if _limit(doctype, name):  # loop-query: 代录预检逐张判（同下面的 menu_item），一批有上限
            documents.append(limits.blocked(doc_id, limits.SERIAL_UNITS))
            continue
        found = write_precheck.collect_document(doctype, name)
        row = with_menu(legacy_row(doc_id, found), write_precheck.menu_item(company, doctype, name))  # loop-query: 按旧版电脑判放不下的才查钉哪台，一批里极少
        # 停在 Express 中途配方外的业务选择框（CC 桌面版 1.12.23）：那一题同样列进 needed，中途那张卡照它出选项
        row = with_menu(row, write_precheck.dialog_item(company, doctype, name))  # loop-query: 代录预检逐张判（同 menu_item），一批有上限
        target = book_target(found["result"].get("book"))
        row = {**row, "target": target} if target else row
        documents.append({**row, "precheck": write_precheck.document_view(doc_id, doctype, name, found)})
    return {"documents": documents}


UNDECIDED_LINES_TEXT = "Some lines have no product yet"


TWIN_SCAN = 20


def _amount(value):
    from decimal import Decimal, InvalidOperation

    try:
        return Decimal(str(value if value not in (None, "") else "x")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def written_twin(company, direction, result, grand_total, itself=()) -> dict:
    """这条收单记录是不是已经写进 Express 的那张票（11-08 生产 Cowork：代录等着的单，其中几张又被直写写进了真账）：这家公司里
    另一张票号相同、供应商税号相同、金额相同、已写进 Express 的采购单 → ``{doc, docnum, ref}``；没有回空。另一张还在排队（含等电脑）、
    或结果不明的也算（D-209：原来只认写成的，两张都写进去），没有单号、多带 ``reason``（`same_ticket`）。销售单上没有对方的票号
    与税号，不判。``itself``：不算另一张的采购单（它自己、`same_ticket.mates`）。``grand_total``：算这条记录合计的函数（同网页表单的算法，有同票号的单才算）。只读。"""
    number = str(result.get("doc_no") or "").strip()
    if direction != "purchase" or not number:
        return {}
    tax, total = str(result.get("supplier_tax_id") or "").strip(), None
    for state, more in (([contracts.WRITTEN, contracts.MISMATCH, contracts.HANDLED], False), ([contracts.QUEUED, contracts.HELD], True)):
        found = frappe.get_all(push.PURCHASE, filters={"company": company, "doc_no": number, "ledger_state": ["in", state],  # 作废了的当没录过（作废前已确认账本里那张不在了）
                                                       "status": push.ready(push.PURCHASE)},  # loop-query: 两种状态各一次
                               fields=["name", "supplier_tax_id", "grand_total", "ledger_docnum", "ledger_state", "ledger_reason"],
                               limit_page_length=TWIN_SCAN)
        for other in found:
            if other.name in itself or str(other.supplier_tax_id or "").strip() != tax:
                continue
            reason = _unfinished(other) if more else ""
            if more and not reason:
                continue
            total = _amount(grand_total()) if total is None else total
            if total is None:
                return {}
            if _amount(other.grand_total) == total:
                return {"doc": other.name, "docnum": str(other.ledger_docnum or ""), "ref": number, **({"reason": reason} if reason else {})}
    return {}


def _unfinished(row) -> str:
    """还没写完的采购单此刻怎样：会自己写的（排队、等电脑、对上仓就自动重排的）、结果不明；停下等人的回空（人不处理就不会写）。"""
    from pearnly_core.express_operator import same_ticket

    if contracts.result_unknown(row.ledger_state, row.ledger_reason):
        return same_ticket.UNKNOWN
    return same_ticket.QUEUED if row.ledger_state == contracts.QUEUED or str(row.ledger_reason or "") in (*contracts.POLL_REASONS, contracts.WAREHOUSE_UNMAPPED) else ""


def _bill_twin(company, doctype, name, mates=()) -> dict:
    """已经是采购单的这张，同一张票的另一张是不是写进去了 / 还在排（同 :func:`written_twin`，不算它自己）。"""
    if doctype != push.PURCHASE:
        return {}
    row = frappe.db.get_value(doctype, name, ["doc_no", "supplier_tax_id", "grand_total"], as_dict=True)
    return written_twin(company, "purchase", row, lambda: row.grand_total, itself=(name, *_bills_of(company, mates))) if row else {}


def _bills_of(company, doc_ids) -> list:
    """这几张代录单各自的采购单（还没提交的没有）。"""
    out = []
    for doc_id in doc_ids or ():
        row = _intake(company, doc_id) if str(doc_id).startswith(INTAKE + ":") else None  # loop-query: 同一张票的另几张，一两张
        found = _submitted(row) if row else _target(company, doc_id) if not str(doc_id).startswith(INTAKE + ":") else None  # loop-query: 同上
        out += [found[1]] if found and found[0] == push.PURCHASE else []
    return out


def _twin_row(doc_id, twin) -> dict:
    return {"doc_id": doc_id, "ref": twin["ref"], "state": "written", "docnum": twin["docnum"], "twin": twin["doc"], **_because(twin)}


def _because(twin) -> dict:
    return {"reason": twin["reason"]} if twin.get("reason") else {}


def tickets(company, doc_ids) -> dict:
    """这几张各是哪张票（共用层 ``tickets``，判据同 :func:`written_twin`，只认采购）：``{单: {"key", "ref"}}``。还没提交的收单记录与单据都比；
    合计要按网页表单算，只算票号与税号有重的那几条，别的不回。不按本人过滤（只拿来比）。只读。"""
    import json

    from pearnly_core.express_operator import isolate
    from pearnly_erp_portal.integrations import intake as chat_intake

    names = {prefix: [str(doc_id).partition(":")[2] for doc_id in doc_ids if str(doc_id).startswith(prefix + ":")] for prefix in (INTAKE, "P")}
    found, documents, bills = {}, {}, {}
    for row in frappe.get_all(INTAKE_DOCTYPE, filters={"company": company, "name": ["in", names[INTAKE]], "direction": "purchase"},  # bounded: 同上
                              fields=["name", "result", "purchase", "status"], limit_page_length=0) if names[INTAKE] else ():
        if row.purchase:
            bills[f"{INTAKE}:{row.name}"] = row.purchase  # 已提交出单据的按那张单据认
            continue
        if row.status != chat_intake.READY:
            continue
        try:
            result = json.loads(row.result or "{}")
        except ValueError:
            continue
        found[f"{INTAKE}:{row.name}"] = (str(result.get("doc_no") or "").strip(), str(result.get("supplier_tax_id") or "").strip(), result)
    for row in frappe.get_all(push.PURCHASE, filters={"company": company, "name": ["in", [*names["P"], *bills.values()]]},  # bounded: 一次代录的单
                              fields=["name", "doc_no", "supplier_tax_id", "grand_total"], limit_page_length=0) if names["P"] or bills else ():
        for doc_id in [*(["P:" + row.name] if row.name in names["P"] else []), *(doc for doc, bill in bills.items() if bill == row.name)]:
            found[doc_id], documents[doc_id] = (str(row.doc_no or "").strip(), str(row.supplier_tax_id or "").strip(), row.grand_total), row.name
    alike = {}
    for doc_id, (number, tax, _total) in found.items():
        if number:
            alike.setdefault((number, tax), []).append(doc_id)
    out = {}
    for (number, tax), same in alike.items():
        for doc_id in same if len(same) > 1 else ():
            value = found[doc_id][2]
            if isinstance(value, dict):
                try:
                    value = chat_intake.totals(frappe.get_doc(chat_intake.DOCTYPE, doc_id.partition(":")[2]), value).get("grand_total")  # loop-query: 只有票号重的几条
                except (*isolate.DATA_ERRORS, frappe.ValidationError):
                    frappe.clear_messages()
                    continue  # 算不出合计的认不出是哪张；它写不了由预检说
            total = _amount(value)
            if total is not None:
                out[doc_id] = {"key": repr((number, tax, total)), "ref": number, "doc": documents.get(doc_id, "")}
    return out


def _intake_precheck(company, doc_id, twins=True, judged=False, mates=()) -> dict:
    """一条待提交的收单记录：按它提交时的入参（:func:`intake_payload`，同网页表单）判写进 Express 要人选的项（`collect_form`）。
    记录自己要人定的（付款、各行物料、仓库，:func:`intake_items`）与 Express 那几项一起问；行或仓库还没定、写入那条准备先报的，
    先只问记录自己的（定了再判 Express 那几项）。已提交的按提交出的单据判。``twins``：同一张票已写进 Express 的标 ``written``
    （代录资料与交单用）；写账判定（`precheck.check`）不判这一项，由代录的待录清单定（「再录一次」照交）。``judged``：写账判定
    调的（也认 LINE 收单的记录，:func:`judged_intake`）。"""
    import json

    from pearnly_core.write_precheck import contracts as card
    from pearnly_erp_portal.express import precheck as write_precheck
    from pearnly_erp_portal.integrations import intake as chat_intake
    from pearnly_erp_portal.integrations import line_items

    row = judged_intake(company, doc_id) if judged else _intake(company, doc_id)
    if row is None:
        return {"doc_id": doc_id, "state": "blocked", "reason": "not_permitted", "message": _("Not Permitted")}
    done = _submitted(row)
    if done:
        job = jobs.find_by_name(frappe.db.get_value(*done, "ledger_job") or "")
        if job and jobs.unknown(job):
            return _unknown_check(doc_id, *done, job)
        twin = _bill_twin(company, *done, mates) if twins else {}
        if twin:
            return _twin_row(doc_id, twin)
        found = write_precheck.collect_document(*done)
        # 已提交出单据的：中途停在子菜单 / 配方外选择框时那一题同单据一样列进 needed（12-14 I：CC 放进来的销售票代录停在
        # 「选择单据菜单」，这里原样回 legacy_row、不带候选，中途卡只有「重试」、重试还是停）
        legacy = with_menu(legacy_row(doc_id, found), write_precheck.menu_item(company, *done))
        legacy = with_menu(legacy, write_precheck.dialog_item(company, *done))
        return {**legacy, "precheck": write_precheck.document_view(doc_id, *done, found)}
    if row.status != chat_intake.READY:
        return {"doc_id": doc_id, "state": "blocked", "reason": "not_ready", "message": _("This document is no longer available")}
    doc = frappe.get_doc(chat_intake.DOCTYPE, row.name)
    result = json.loads(doc.result or "{}")
    twin = written_twin(company, row.direction, result, lambda: chat_intake.totals(doc, result).get("grand_total"), itself=_bills_of(company, mates)) \
        if twins else {}
    if twin:
        # 同一张票已写进 Express（直写或网页）：默认不再交，开始前卡片标出它在 Express 里的单号，人可以勾回再录（同 Cowork，用户 11-09 定）
        return _twin_row(doc_id, twin)
    party = result.get("supplier_name") if row.direction == "purchase" else result.get("buyer_name")
    view = {"doc_id": doc_id, "ref": result.get("doc_no") or row.name, "direction": row.direction,
            **({"party": party} if party else {})}
    if judged and _book_unsure(company, result):
        # 账套要人选的先只问账套：物料、仓库、付款都按账套出题，先答了换一本就白答（D-315）
        from pearnly_erp_portal.express import conversation

        return {"doc_id": doc_id, "state": "blocked", "reason": conversation.LEDGER_NEEDED,
                "precheck": {**view, "state": card.NOT_WRITABLE, "reason": conversation.LEDGER_NEEDED}}
    # 没人定过的行按这张票写进的那本账套现算（主档后到也认上）；账套主档还不能当准、又有认不出的行：等读回，不当「没有」提新建
    waiting = line_items.refresh(doc)
    slip = _slip_item(company, doc, result)
    # 记录自己的题都是源题（`contracts` 的 ``drives``）：定了才判得出 Express 那侧的项，CC 引导卡点了就按暂答再判（车 2）
    asked = [{**item, "drives": True} for item in (*intake_items(company, doc, result), *slip)]
    # 卡上的暂答（CC 引导卡点了还没交，`precheck.assumed`）：记录自己的题照上面按原记录出（还是题，不当已定），暂答只放到内存里的记录上
    # 交 Express 那侧判，定了才判得出的项（科目、对方、存货对照……）这次一并回（车 2，12-18）
    given, assumed_keys, settled = assume_on(company, doc, write_precheck.assumed(doc_id)) if judged else (None, set(), set())
    if assumed_keys:
        asked += _units_after(company, doc, result, asked)
    if assumed_keys and not moving_lines(doc):
        # 按暂答各行都定成「只记账」（没有要入库 / 出库的行）：这一轮按原记录出的仓库题不再问（12-19 真机：三张都选只记账，卡上仍各问
        # 「请选择入库的仓库」且必答）。判据同 :func:`intake_items` 出仓库题那一句
        asked = [item for item in asked if not (item.get("kind") == "location" and str(item.get("subject") or "").endswith(":warehouse"))]
    try:
        found = {"result": {"hold": waiting}, "items": [], "data": None} if waiting else intake_found(company, doc, asked, given)
    except frappe.ValidationError:
        if chat_intake.totals(doc, result):
            raise
        # 网页同一算法算不出这张的金额（数量 0 等坏数据）：只这一张写不了（数据有误），不让同公司整批预检 / 判定 / 开录一起失败
        # （12-14 拼车补验 P5：一张数量 0 的待录单让这家公司所有代录确定都「失败 · 值无效」）
        frappe.clear_messages()
        return {"doc_id": doc_id, "state": "blocked", "reason": isolate.READ_FAILED, "message": _("Invalid value")}
    # 要人选的只放还没定的：卡上点过 / 按对方记住过的付款（source = 记住的）已定，不再问（12-03 测试机2：开始前卡片答完付款，
    # 刷新又问同一题，卡片永远到不了「就绪」）；只有预选、没人点过的照问（11-08 管钱：不按默认「已付、现金」悄悄交单）
    own = [needed_of(item, item.get("options") or []) for item in asked if item.get("source") not in SETTLED]
    if found is None:
        # 记录自己的行 / 仓没定，Express 那侧整张判不出：先把与这些答案无关的几题一起问出来，不等答完再出第二张（12-22）
        early = early_found(company, row.name, asked)
        # 写进哪本这时就带上：等行 / 仓定了才带，同一题的键中途会变，刚点的答案对不上（`contracts._by_book`，12-30）
        shown = book_target(early["result"]["book"] or line_items._book(doc, result))
        early = early["items"]
        check = {**view, **({"target": shown} if shown else {}), "state": "check", "items": [*asked, *early]}
        return {"doc_id": doc_id, "state": "choose", "reason": contracts.CHOICE + ":payment",
                "needed": [*own, *(needed_of(item, item.get("options") or []) for item in early if not item.get("value"))],
                "precheck": check}
    state, reason = write_precheck._state(found["result"])
    if slip and state != card.CHECK:
        # 小票税额抵不抵是这张 ERP 单自己的题（12-03 E11-B）：Express 那边在等电脑 / 读主档、或写不了时照样先问它，答完再按
        # 那时的判定走（等待 / 写不了如实报），不留到保存时只给「编辑」
        state, reason = card.CHECK, ""
        found = {**found, "items": []}
    if state == "ready" and any(item.get("source") not in SETTLED for item in asked):
        # Express 那边可写、记录自己还有没定的（付款只有预选没点过、行、仓）：照样出这几题，点了才算（主会话 11-16）
        state, reason = "check", ""
    shown = book_target(found["result"].get("book"))
    view = {**view, **({"target": shown} if shown else {})}
    # 同一行账本那边的「物料」题：ERP 物料还没答的照旧先不出；按暂答答了的，随之定了（新建 / 只记账 / 挂了码的物料，:func:`assume_on`）
    # 的照旧不出（交了以后也不再问），只有选了没挂 Express 码的已有物料才在同一张卡上接着问对应哪件
    holding = [item for item in asked if (item.get("kind"), item.get("subject")) not in assumed_keys - settled]
    check = {**view, "state": state, **({"reason": reason} if reason else {}), **write_precheck.waited(state, reason),
             **({"items": [*asked, *same_line_once(holding, found["items"], given)]} if state == "check" else {}),
             **({} if own else write_precheck.effect_of(found))}
    legacy = legacy_row(doc_id, found)
    if legacy["state"] == "ready" and own:
        legacy = {"doc_id": doc_id, "state": "choose", "reason": contracts.CHOICE + ":payment", "needed": own}
    elif legacy["state"] == "choose" and own:
        # Express 那边也要人选（例如同税号几个客户）：这条记录自己的几项一起问（11-08 生产前复核：原来只问 Express 那几项，
        # 付款没问，交单按默认「已付、现金」，赊销票记成了已付）
        legacy = {**legacy, "needed": [*own, *(legacy.get("needed") or [])]}
    return {**legacy, **({"target": shown} if shown else {}), "precheck": check}


def assume_on(company, doc, answers) -> tuple:
    """CC 引导卡上还没交的暂答（写账判定的 ``assume``，`precheck.assumed`）在内存里放到这条收单记录上：付款、各行物料、仓库、小票税额
    按 :func:`apply_intake_answers` 同一口径改 ``doc``（不写库、不记、不锁），值不在可选范围里的这一条不认（照没答）；其余（Express 那侧
    的项）回成 ``given``（`precheck.given_of` 的形状），交 :func:`intake_found` 当「人刚答的」判。ERP 物料答了的行，账本那边同一行的「物料」
    按交了以后会记的值（`line_items.express_item_codes`：只记账 → 记费用、新建 → 新建、已有物料 → 它挂的码；12-10「答一次两份都写」）一并
    放进 ``given``，同交了以后下一轮的判法：那一题不再问（12-20 真机：选了「新建并入库」，同卡又冒出只有「其他」的 Express 物料题）。
    回 ``(given 或 None, 认了的记录自己的题 {(kind, subject)}, 其中账本那边同一行已随之定了的 ERP 物料题 {(kind, subject)})``；没有暂答回
    ``(None, set(), set())``。"""
    if not answers:
        return None, set(), set()
    import json

    from pearnly_erp_portal.express import choices
    from pearnly_erp_portal.express import precheck as write_precheck
    from pearnly_erp_portal.integrations import line_items
    from pearnly_erp_portal.inventory import warehouses
    from pearnly_erp_portal.products import ticket_units

    subject = INTAKE_SUBJECT + doc.name
    chosen = json.loads(doc.line_choices or "null") or {"lines": []}
    face = json.loads(doc.result or "{}")
    pay = payment_subject(doc.direction, face, doc.name)
    rest, answered, taken, lines = [], False, set(), {}
    for answer in answers:
        if not isinstance(answer, dict):
            continue
        kind, value, where = answer.get("kind"), str(answer.get("value") or ""), str(answer.get("subject") or "")
        if kind == choices.SLIP_VAT and where.startswith("purchase|"):
            from pearnly_erp_portal.purchasing import recognition

            if value in (recognition.VAT_CLAIM, recognition.VAT_EXPENSE):
                chosen[choices.SLIP_CHOICE] = value
                taken.add((kind, where))
            continue
        if kind == "payment" and where == pay:
            if value == UNPAID or value in _methods(doc.direction):
                doc.update(payment_values(doc.direction, value))
                chosen["payment_decided"] = True
                taken.add((kind, where))
            continue
        if not where.startswith(subject):
            rest.append(answer)
            continue
        tail = where[len(subject):]
        if kind == "item" and tail[1:].isdigit():
            index = int(tail[1:])
            if index >= len(chosen.get("lines") or []) or not chosen["lines"][index]:
                continue
            if value == RECORD_ONLY:
                line = {"item_type": "service", "product": None, "new": False}
            elif value == card_new():
                line = {"item_type": "goods", "product": None, "new": True}
            elif product := frappe.db.exists("ERP Product", value):  # loop-query: 一张收单的几行
                line = {"item_type": "goods", "product": product, "new": False}
            else:
                continue
            chosen["lines"][index] = {**chosen["lines"][index], **line, "decided": True}
            answered = True
            taken.add((kind, where))
            if answer.get("remember") is not False:
                lines[index] = (kind, where)  # 同 :func:`apply_intake_answers` 的 ``kept``：交了会连账本那边一起记的行
        elif kind == ticket_units.KIND and tail.endswith(UNIT_TAIL):
            told = _unit_answer(answer, face, chosen, tail, doc)  # loop-query: 一张收单里单位对不上的几行
            if told:
                # 暂答当作这家公司已答过的判（`express.choices.assuming`）：写账件按它取单位与换算
                rest.append({"kind": ticket_units.KIND, "subject": told[0], "value": told[1]})
                taken.add((kind, where))
        elif kind == "location" and tail == ":warehouse" and value in warehouses.names_of(doc.company, include_inactive=False):
            chosen["warehouse"] = value
            taken.add((kind, where))
        elif kind == "party" and tail == ":customer":
            book = line_items._book(doc, face) if value.startswith(walk_in.PREFIX) else None  # loop-query: 一张收单只有一道客户题
            cash = walk_in.picked(value, book)  # loop-query: 同上
            if cash:
                value, doc.assumed_customer = walk_in.assumed(company, cash, book)  # loop-query: 同上
            elif not _own_customer(company, value):
                continue
            doc.party = value
            taken.add((kind, where))
    if answered and not chosen.get("warehouse"):
        line_items.place(doc, chosen)
    doc.line_choices = json.dumps(chosen, ensure_ascii=False)
    implied = line_items.express_item_codes(doc, sorted(lines)) if lines else []
    # 放在卡上的 Express 答案后面：同一题两边都有时按 ERP 物料的答（交了以后 `remember_express_items` 先记的也是它）
    given = write_precheck.given_of([*rest, *({"kind": "item", "subject": subject, "value": code}
                                              for _index, subject, code, _label in implied)])
    return given or None, taken, {lines[index] for index, *_rest in implied}


def same_line_once(asked, express_items, given=None) -> list:
    """同一张卡上，这条收单记录还在问「ERP 物料」的行，账本那边同一行的「物料」题先不出：答了 ERP 物料两份记忆都写
    （`line_items.remember_express_items`，评估 ④），账本那边按它定；选了没挂 Express 码的已有物料时下一轮再问对应哪件。按品名（前 50 字、
    规范化，同共用写账规则的存货对照）认同一行。依赖那一题的（新物料的单位，``when``）跟着一起先不出，除非按暂答 ``given`` 已经成立：
    被依赖的题不在卡上时共用层当它成立，会在人还没说是哪件物料时就要答（12-22 审查）。"""

    own = {choice_rules.item_norm(str(item.get("label") or "")[:50]) for item in asked
           if item.get("kind") == "item" and str(item.get("subject") or "").startswith(INTAKE_SUBJECT)}
    own.discard("")
    # 收单自己在问这一行按哪个单位记：写账规则那道「已有物料的单位」题不再出（答了单位行就对得上，填了换算行上带着换算率）
    units = {choice_rules.item_norm(str(item.get("label") or "")[:50]) for item in asked
             if item.get("kind") == choice_rules.UNIT and str(item.get("subject") or "").startswith(INTAKE_SUBJECT)}

    def waits(item):
        label = choice_rules.item_norm(str(item.get("label") or "")[:50])
        return (item.get("kind") == "item" and label in own) or (item.get("kind") == choice_rules.UNIT and label in units
                                                                 and "|unit|" in str(item.get("subject") or ""))

    told = (given or {}).get("item") or {}
    dropped = {item.get("subject") for item in express_items or () if waits(item)}
    return [item for item in express_items or () if not waits(item)
            and not ((item.get("when") or {}).get("subject") in dropped
                     and told.get(item["when"]["subject"]) != item["when"].get("value"))]


def intake_payload(doc) -> dict:
    """交写账判定的表单入参（同提交时 `intake.build_payload`）。销售单号提交时才分配（`numbering.allocate`）：判定时用将分配的那个号
    （`numbering.preview`，不占号，同网页表单上显示的号），否则还没提交的含税销售票一律判「缺票号」（H4）。
    ``intake``：只管这一张的答案（同税号几个对方档选哪个）按这条收单记，不按票面号、也不按会变的预排单号；提交时转记到单据上
    （`push.carry_party_answer`）。"""
    from pearnly_erp_portal.integrations import intake as chat_intake

    settled = pending_payment(doc.company, doc)
    if settled:
        # 付款没人定、提交前会按记住的 / 票面写明的写回（:func:`pending_payment`）：判定按写回后的值拼，只在这份副本上、不改记录（D-105）
        doc = copy.copy(doc)
        for field, value in settled.items():
            setattr(doc, field, value)
    payload = chat_intake.build_payload(doc)
    # 小票税额抵不抵由收单自己出题（:func:`_slip_item`，带 Express 历史推荐）：交判定时不再让写账规则出同一道题
    payload.pop("slip_vat", None)
    payload["intake"] = doc.name
    if getattr(doc, "amends", None):
        payload["amends"] = doc.amends  # 「修改」采购单：单头部门照原单定（`push.form_document`，同提交时 `entry.post` 的原单）
    if doc.direction == "sales" and not payload.get("system_no"):
        from pearnly_erp_portal.numbering import service as numbering

        payload["system_no"] = numbering.preview("sales", on=payload.get("doc_date") or None)
    return payload


def intake_found(company, doc, asked, given=None):
    """收单记录写进 Express 那一侧收齐的项（`precheck.collect_form`）；记录自己的行或仓库还没定（``asked`` 里有物料 / 仓库那几题）、
    写入那条准备先报的（例如「请选择仓库」），回 None：先问记录自己的，定了再判。"""
    from pearnly_erp_portal.express import choices, precheck as write_precheck
    from pearnly_erp_portal.products import ticket_units

    doctype = push.PURCHASE if doc.direction == "purchase" else push.SALES
    try:
        if not (given or {}).get(ticket_units.KIND):
            return _customer_first(doc, asked, write_precheck.collect_form(doctype, intake_payload(doc), company, given))
        with choices.assuming(company, given):  # 单位的暂答决定行上写哪个单位、带不带换算：拼单据时就要当作答过
            return _customer_first(doc, asked, write_precheck.collect_form(doctype, intake_payload(doc), company, given))
    except frappe.ValidationError:
        if not any(item.get("kind") in ("item", "location") for item in asked):
            raise
        frappe.clear_messages()
        return None


def _own_customer_asked(item) -> bool:
    return item.get("kind") == "party" and str(item.get("subject") or "").startswith(INTAKE_SUBJECT)


def _customer_first(doc, asked, found) -> dict:
    """没读到客户的票，这张自己的「选客户」还没答（卡上也没暂答）时，账本那边的对方题不出、也不认：那是按「空客户」推出来的
    「散客记到哪个客户档」，答案按这本账套长期记住；人以为在选这张票的客户，选了就把以后的散客票都写到那个客户（12-28 独立审查）。
    选了客户、或由人点「散客」以后再按它判。"""
    from pearnly_erp_portal.integrations import line_flow

    if not any(_own_customer_asked(item) for item in asked) or getattr(doc, "party", "") not in ("", None, line_flow.FROM_DOCUMENT):
        return found
    return {**found, "items": [item for item in found.get("items") or () if item.get("kind") != "party"]}


def _whatever_is_answered(item) -> bool:
    """Express 那侧这一题与行怎么定、进哪个仓无关：写哪本账套、对方档、销售的收入科目。"""
    from pearnly_erp_portal.express import choices

    return item.get("kind") in ("party", choices.ACCOUNT_SET) \
        or (item.get("kind") == "account" and item.get("subject") == choice_rules.REVENUE_SUBJECT)


def early_items(company, name, asked) -> list:
    """记录自己的题（行、仓、付款）还没答时，Express 那侧与它们无关的几题（:func:`_whatever_is_answered`）：在另取的一份记录上临时按
    各题的第一个可选值往下判一遍（不写库、不当预选给人看，同 `precheck._probe`），只取这几题。判不出就回空，照旧答完再出。"""
    return early_found(company, name, asked)["items"]


def early_found(company, name, asked, rest=()) -> dict:
    """:func:`early_items` 那几题连同核答案要的账套资料（`precheck.save` 用）：先问出来的就要能先答——LINE 一题一答，仓库排在对方档后面，
    记答时仓库还没定（12-28 真机：选了客户回「请求无效」，同一题反复问）。``rest``：人刚答的 Express 那几项。临时取的仓、行推出的
    「已定」项不带出去，免得当成这张单真的已定。"""
    from pearnly_erp_portal.integrations import intake as chat_intake

    trial = frappe.get_doc(chat_intake.DOCTYPE, name)
    answers = [dict(answer) for answer in rest]
    for item in asked:
        if _own_customer_asked(item):
            continue  # 客户不替人试：第一个选项是「散客」，会推出「散客记到哪个档」（:func:`_customer_first`）
        value = item.get("value") or next((str(row["code"]) for row in item.get("options") or () if row.get("code")), "")
        if value:
            answers.append({"kind": item.get("kind"), "subject": item.get("subject"), "value": value})
    given, _taken, _settled = assume_on(company, trial, answers)
    try:
        found = intake_found(company, trial, asked, given)
    except frappe.ValidationError:
        frappe.clear_messages()
        found = None
    found = found or {}
    return {"items": [item for item in found.get("items") or () if _whatever_is_answered(item)], "data": found.get("data"),
            "result": {"book": (found.get("result") or {}).get("book") or {}}}


def _book_unsure(company, result) -> bool:
    """本对话账套是系统自动摆上的、按这张票的日期该用的不是它（`target.pick` 同一个结论，D-315）；票面没读出日期按今天。"""
    from pearnly_erp_portal.express import conversation, target

    wanted = conversation.wanted({"name": company})
    if not isinstance(wanted, conversation.Placed):
        return False
    day = str(result.get("doc_date") or "")[:10] or site_time.today().isoformat()
    return target.pick(push._company(company), day, wanted)["reason"] == conversation.LEDGER_NEEDED


def intake_view(company, doc_id) -> dict | None:
    """写账判定（`precheck.check`）里这条收单记录的一张卡片输入：与代录预检同一份（:func:`_intake_precheck` 的 ``precheck``，带
    ``direction``）。不是本人的回 None（不报存在与否）；已不在待提交（例如被删、识别失败）的写不了。"""
    found = _intake_precheck(company, doc_id, twins=False, judged=True)
    if "precheck" in found:
        return found["precheck"]
    if found.get("reason") == "not_permitted":
        return None
    from pearnly_core.write_precheck import contracts as card

    return {"doc_id": doc_id, "state": card.NOT_WRITABLE, "reason": str(found.get("reason") or "not_ready")}


def intake_own_view(company, doc_id, row) -> dict:
    """没接 Express 的公司里 LINE 收单的一条记录（写账判定 `precheck.check`，11-19 出卡前提问）：只有记录自己要人定的
    （:func:`intake_items`：各行物料、仓库；付款上传前已在 LINE 里选过）。已提交、已取消的不再判。"""
    import json

    from pearnly_core.write_precheck import contracts as card
    from pearnly_erp_portal.express import precheck as write_precheck
    from pearnly_erp_portal.integrations import intake as chat_intake

    if _submitted(row) or row.status != chat_intake.READY:
        return {"doc_id": doc_id, "state": card.NOT_WRITABLE, "reason": "not_ready"}
    from pearnly_erp_portal.integrations import line_items

    doc = frappe.get_doc(chat_intake.DOCTYPE, row.name)
    result = json.loads(doc.result or "{}")
    party = result.get("supplier_name") if row.direction == "purchase" else result.get("buyer_name")
    head = {"doc_id": doc_id, "ref": result.get("doc_no") or row.name, "direction": row.direction,
            **({"party": party} if party else {})}
    waiting = line_items.refresh(doc)  # 同 :func:`_intake_precheck`：MR.ERP 主档整读还没做完时认不出的不当「没有」
    if waiting:
        return {**head, "state": card.WAITING, "reason": waiting, **write_precheck.waited(card.WAITING, waiting)}
    return {**head, "state": card.CHECK, "items": [*intake_items(company, doc, result), *_slip_item(company, doc, result)]}


def _slip_item(company, doc, result) -> list:
    """小票 / 简易税票的税额抵不抵（用户 12-03，提交前问）：LINE / CC 的收单在出卡前、复核前问，同一道题、同一份按供应商的记忆。
    不管有没有接 Express、Express 那边此刻能不能写都由收单自己出这一题（12-03 E11-B：原来接了 Express 的交写账判定出，判定在等电脑 /
    读主档时整张不出题，留到保存时只给「编辑」）。推荐：这家供应商在 Express 里有税额的单一贯一种就按历史（CC 桌面版上报的口径串，
    `choices.slip_suggestion`），否则记费用（按规则）。"""
    if doc.direction != "purchase" or not result.get("slip_vat"):  # = recognition.SLIP_VAT：不要问的先回，不导入识别（销售单、普通发票）
        return []
    import json

    from pearnly_core.write_precheck import contracts as card
    from pearnly_erp_portal.express import choices
    from pearnly_erp_portal.purchasing import recognition

    chosen = json.loads(doc.line_choices or "null") or {}
    if doc.direction != "purchase" or not result.get(recognition.SLIP_VAT) or result.get(recognition.VAT_CHOICE) \
            or chosen.get(choices.SLIP_CHOICE) or choices.slip_answer(company, result, doc.name, str(getattr(doc, "session_id", None) or "")):
        return []
    suggested = choices.slip_suggestion(company, result) if push.linked(company) else ""
    # 完整税票没读到买方、票种认不出的（``undecided``，12-23）：只管这一张，没有这家的历史就不预选
    from pearnly_core.express_rules.push import question_context

    undecided = result[recognition.SLIP_VAT].get("undecided")
    value = suggested or ("" if undecided else recognition.VAT_EXPENSE)
    return [{"kind": choices.SLIP_VAT, "subject": choices.slip_subject(result, doc.name), "direction": "purchase",
             "label": result.get("supplier_name") or result.get("doc_no") or doc.name,
             **({"value": value, "source": card.HISTORY if suggested else card.RULE} if value else {}),
             "options": [{"code": recognition.VAT_CLAIM}, {"code": recognition.VAT_EXPENSE}],
             "context": {"why": question_context.why_key({"kind": "vat", "undecided": undecided}, None, "purchase"),
                         **({"scope": question_context.TICKET} if undecided else {})}}]  # 描述句：与共用写账规则的 ``vat`` 题同一句（12-19）


def _intake_picked(company, row) -> dict:
    """MR.ERP 公司里这条收单记录提交后写进哪本（`mrerp.push.picked_for`，同已存单据 `mrerp.push.picked`：本对话账套 → 按单据日期；
    票面没读出日期按今天，同提交时的默认）。"""
    import json

    from pearnly_erp_portal.mrerp import push as mrerp_push

    raw = frappe.db.get_value(INTAKE_DOCTYPE, row.name, "result")
    day = str((json.loads(raw) if isinstance(raw, str) and raw else {}).get("doc_date") or "")[:10]
    return mrerp_push.picked_for(company, day or site_time.today().isoformat())


def intake_mrerp_view(company, doc_id, row) -> dict:
    """账本是 MR.ERP 的公司里一条收单记录（LINE 收单的、直写对话放进来的同一判据，`precheck.check`；用户 11-19 出卡前问完）：记录自己要人定的
    （:func:`intake_own_view`）加 MR.ERP 导入前要人定的（导入菜单、主档默认值、同期两本选哪本）——与已存单据同一份
    （`precheck.mrerp_needed`，账套按 :func:`_intake_picked`）。没有覆盖单据日期的账套：写不了（同已存单据 `precheck.mrerp_view`）。"""
    import json

    from pearnly_core.write_precheck import contracts as card
    from pearnly_erp_portal.express import choices, contracts as express_contracts, precheck as write_precheck
    from pearnly_erp_portal.integrations import intake as chat_intake
    from pearnly_erp_portal.products import ticket_units

    done = _submitted(row)
    if done and frappe.db.get_value(*done, "status") == "submitted":  # 已作废的照旧回写不了（:func:`intake_own_view`）
        # 已提交成 ERP 单：按那张单此刻的状态判（同 Express 的 :func:`_intake_precheck`）——写入时才停在要选导入菜单 / 单位的，
        # 引导卡转回来就出这几题（12-24 D-70：原来一律回写不了，卡上只剩「无法写入」）
        return write_precheck.mrerp_view(doc_id, *done)
    view = intake_own_view(company, doc_id, row)
    if view.get("state") != card.CHECK:
        return view
    picked = _intake_picked(company, row)
    if picked.get("reason") == express_contracts.NO_BOOK:
        return {**{key: view[key] for key in ("doc_id", "ref", "direction", "party") if key in view},
                "state": card.NOT_WRITABLE, "reason": write_precheck.NO_ACCOUNT_SET}
    doctype = push.PURCHASE if row.direction == "purchase" else push.SALES
    reading = write_precheck.mrerp_reading(company, doctype, picked)
    if reading:
        return {**{key: view[key] for key in ("doc_id", "ref", "direction", "party") if key in view}, **reading}
    # 卡上的暂答（CC 引导卡点了还没交，同 :func:`_intake_precheck`）放到内存里的记录上再判：选了「新建」当场接着问单位
    doc = frappe.get_doc(chat_intake.DOCTYPE, row.name)
    assumed = write_precheck.assumed(doc_id)
    given, settled, _lines = assume_on(company, doc, assumed) if assumed else (None, set(), set())
    if settled:
        view = {**view, "items": [*view["items"], *_units_after(company, doc, json.loads(doc.result or "{}"), view["items"])]}
    # 单位的暂答决定行上带不带换算（同 :func:`intake_found`）。只当收单自己那道是答过的：MR.ERP 那道的暂答也算进去，它就从卡上消失、交不出去
    told = {key: value for key, value in ((given or {}).get(choice_rules.UNIT) or {}).items() if key.startswith(ticket_units.PREFIX)}
    with choices.assuming(company, {choice_rules.UNIT: told}):
        items = write_precheck.mrerp_needed(company, doctype, picked, *intake_mrerp_body(company, doc)) or []
    # 这一行还在问是哪件 ERP 物料、或收单自己在问它按哪个单位记：MR.ERP 的单位题等它答了再看还用不用问，同一件的换算不在一张卡上问两遍
    # （同 :func:`same_line_once`；12-24 D-97 真机：两道都答了提交反被整批拒）
    asking = {choice_rules.item_norm(str(item.get("label") or "")[:50]) for item in view["items"]
              if item.get("kind") in ("item", choice_rules.UNIT) and (item["kind"], item.get("subject")) not in settled}
    items = [item for item in items
             if item["kind"] != choice_rules.UNIT or choice_rules.item_norm(str(item.get("label") or "")[:50]) not in asking]
    own = [{**item, "drives": True} if item.get("kind") in ("item", choice_rules.UNIT) else item for item in view["items"]]
    shown = write_precheck.mrerp_target(picked.get("book"))
    return {**view, **({"target": shown} if shown else {}), "items": [*own, *items]}


def intake_mrerp_body(company, doc) -> tuple:
    """收单记录将成为的（写账单据, 单据种类），给 `precheck.mrerp_needed` 判新物料的单位；字段还不全、建不成单据的回 (None, None)：先答
    记录自己的几项，单位下一轮再问。"""
    doctype = push.PURCHASE if doc.direction == "purchase" else push.SALES
    try:
        payload = intake_payload(doc)
        return push.contracts.checked(push.form_document(doctype, payload, company)), payload.get("doc_kind")
    except (frappe.ValidationError, push.contracts.DocumentError):
        frappe.clear_messages()
        return None, None


def remember_intake_mrerp(company, row, answers, seen=None) -> int:
    """MR.ERP 公司里对收单记录答的记下（LINE 收单的、直写对话放进来的同一判据；写账判定 `precheck.remember` 调）：记录自己的几项写回记录（:func:`apply_intake_answers`），
    MR.ERP 那几项按同已存单据的记法记在公司上那本账套名下（`precheck.save_mrerp`，账套按 :func:`_intake_picked`）。已提交的按提交出的
    单据记。回 MR.ERP 那边记了几项。"""
    from pearnly_erp_portal.express import precheck as write_precheck
    from pearnly_erp_portal.integrations import intake as chat_intake

    if not isinstance(answers, list) or any(not isinstance(answer, dict) for answer in answers):
        frappe.throw(_("Invalid request"))
    seen = seen if seen is not None else set()
    done = _submitted(row)
    if done:
        own = INTAKE_SUBJECT + row.name
        rest = [answer for answer in answers if not str(answer.get("subject") or "").startswith((own, INTAKE_PAY))]
        return write_precheck.save_mrerp(company, done[0], rest, seen, done[1]) if rest else 0
    doctype, picked = push.PURCHASE if row.direction == "purchase" else push.SALES, _intake_picked(company, row)

    def asked() -> set:
        body = intake_mrerp_body(company, frappe.get_doc(chat_intake.DOCTYPE, row.name))
        return {(item["kind"], item["subject"]) for item in write_precheck.mrerp_needed(company, doctype, picked, *body) or ()}

    # 收单自己那几项写回以后，MR.ERP 那边原来在问的单位可能就不用问了（换算已定）：那一条跳过，别的对不上照旧整批拒（同 :func:`remember_intake`）
    own = any(str(answer.get("subject") or "").startswith((INTAKE_SUBJECT + row.name, INTAKE_PAY)) for answer in answers)
    before = asked() if own else set()
    rest = apply_intake_answers(company, row.name, answers)
    if rest and before:
        gone = before - asked()
        rest = [answer for answer in rest if (answer.get("kind"), answer.get("subject")) not in gone]
    if not rest:
        return 0
    return write_precheck.save_mrerp(company, doctype, rest, seen, picked=picked,
                                     body=intake_mrerp_body(company, frappe.get_doc(chat_intake.DOCTYPE, row.name)))


def remember_intake(company, row, answers, seen=None) -> int:
    """开始前卡片对这条收单记录答的记下（写账判定 `precheck.remember` 调）：记录自己的几项（付款、各行物料、仓库）写回记录
    （:func:`apply_intake_answers`），其余 Express 那几项按它将成为的单据重新收齐后核值、记下（`precheck.save`，同单据）。
    已提交的按提交出的单据记。回 Express 那边记了几项。"""
    from pearnly_erp_portal.express import precheck as write_precheck
    from pearnly_erp_portal.integrations import intake as chat_intake

    if not isinstance(answers, list) or any(not isinstance(answer, dict) for answer in answers):
        frappe.throw(_("Invalid request"))
    done = _submitted(row)
    if done:
        own = INTAKE_SUBJECT + row.name
        rest = [answer for answer in answers if not str(answer.get("subject") or "").startswith((own, INTAKE_PAY))]
        return write_precheck.save_answers(company, *done, rest, seen) if rest else 0
    import json

    # 同一张卡一次交来的：记录自己的答案（例如某行改成「只记账」）会让 Express 那边的题不再问（那一行不用对应 Express 物料）。
    # 先按交之前的样子记下当时问了哪些，写回之后不再问的那几题跳过；别的对不上照旧整批拒（`precheck.save`，12-04 真机：手工新建
    # 采购的新物料行答「只记账」后，同卡的物料对应题回「没有记下」）
    before = _express_keys(company, row.name, answers)
    rest = apply_intake_answers(company, row.name, answers)
    if not rest:
        return 0
    doc = frappe.get_doc(chat_intake.DOCTYPE, row.name)
    asked = intake_items(company, doc, json.loads(doc.result or "{}"))
    found = intake_found(company, doc, asked, write_precheck.given_of(rest))
    if found is None:
        # 记录自己的还没定齐：卡片这时只问与它们无关的几题，也只认这几题的答案；核值、同一批前一张刚记下的、不认的整批拒，都照旧由
        # `precheck.save` 定
        found, before = early_found(company, row.name, asked, rest), set()
    if before:
        now = {(item["kind"], item["subject"]) for item in found["items"]}
        rest = [answer for answer in rest if (answer.get("kind"), answer.get("subject")) in now
                or (answer.get("kind"), answer.get("subject")) not in before]
        # 「允许负库存」随它那道存货题：存货题跳过了（不再问）就一起跳过
        items = {answer.get("subject") for answer in rest if answer.get("kind") == "item"}
        rest = [answer for answer in rest if answer.get("kind") != "negallow" or answer.get("subject") in items]
        if not rest:
            return 0
    return write_precheck.save(company, found, rest, seen)


def _express_keys(company, name, answers) -> set:
    """交来的答案里有记录自己的（付款、行、仓库）时：写回之前 Express 那边问了哪几题（``{(kind, subject)}``）；判不出回空集。"""
    import json

    from pearnly_erp_portal.express import precheck as write_precheck
    from pearnly_erp_portal.integrations import intake as chat_intake

    own = INTAKE_SUBJECT + name
    if not any(str(answer.get("subject") or "").startswith((own, INTAKE_PAY)) for answer in answers):
        return set()
    doc = frappe.get_doc(chat_intake.DOCTYPE, name)
    asked = intake_items(company, doc, json.loads(doc.result or "{}"))
    try:
        found = intake_found(company, doc, asked, write_precheck.given_of(answers))
    except frappe.ValidationError:
        frappe.clear_messages()
        return set()
    return {(item["kind"], item["subject"]) for item in (found or {}).get("items") or ()}


# ---------------- 收单记录在开始前卡片里要人定的（A 批 1b）----------------
#
# 开始前一张卡片问完（主会话 11-08 定案）：付款（已付哪种方式 / 未付；税票没写又没记过的不预选，12-23）、识别时定不了的行（选已有物料 /
# 新建 / 只记账；搜 ERP 物料）、有入库 / 出库行又没定仓时的仓库。归类键带记录名（``erp-intake:<记录>[:<行>]``），只管这一张，
# 不和 Express 那些项合并。答案在交单时写回收单记录（:func:`apply_intake_answers`），再用网页同一个入账函数提交。

INTAKE_SUBJECT = "erp-intake:"
ERP_ITEM_TITLE = "guide.q.erp_item"
UNPAID = "credit"
SETTLED = frozenset({"remembered", "face"})  # 付款已定、不再问的来源：点过 / 记住的，票面写明的
RECORD_ONLY = "@record"
METHOD_LABELS = {"cash": "Cash", "transfer": "Transfer", "promptpay": "PromptPay", "bank": "Bank", "cheque": "Cheque",
                 "other": "Other"}


def _methods(direction):
    from pearnly_erp_portal.integrations import line_flow

    return line_flow.PURCHASE_METHODS if direction == "purchase" else line_flow.SALES_METHODS


def _new_label(direction):
    return _("Add and receive") if direction == "purchase" else _("Add and issue")


def intake_items(company, doc, result) -> list:
    """这条收单记录在开始前卡片里的几项（卡片项的形状，共用层 `write_precheck.contracts.normalize_item`）。纯读，不写。"""
    import json

    from pearnly_core.write_precheck import contracts as card
    from pearnly_erp_portal.inventory import warehouses

    subject = INTAKE_SUBJECT + doc.name
    label = (result.get("supplier_name") if doc.direction == "purchase" else result.get("buyer_name")) \
        or result.get("doc_no") or doc.name
    from pearnly_erp_portal.express import choices

    chosen = json.loads(doc.line_choices or "null") or {}
    value = payment_default(company, doc.direction, result, str(getattr(doc, "session_id", None) or ""))
    # 卡上点过的（这一张写回了记录）、按对方记住过的（点过一次）是已定的，不再问；只按票面判出的是预选，点了才算（主会话 11-16）
    kept = bool(value) and choices.chosen(company, PAYMENT_KIND, payment_subject(doc.direction, result, doc.name), _answer_book(company, doc, result)) == value
    # 票面写明的（12-22）、销售收据按现销的（12-23）也是已定的
    printed = bool(value) and not kept and value in (printed_payment(doc.direction, result), receipt_payment(doc.direction, result))
    if chosen.get("payment_decided") or getattr(doc, "source", "") == SOURCE_LINE:
        # LINE 收单：付款在上传前已选（`line_flow` 的已付 / 未付、付款方式），是已定的
        value, kept, printed = (UNPAID if not doc.is_paid else str(doc.payment_method or "")), True, False
    # 预选的依据（推荐项下面那行，同 Express 那些题）：只给按票面判出的预选，已定的不用
    why = payment_proposal(doc.direction, result)[2] if value and not kept and not printed else ""
    methods = [{"code": code, "name": _(METHOD_LABELS[code])} for code in _methods(doc.direction)] \
        + [{"code": UNPAID, "name": _("Unpaid")}]
    items = [{"kind": "payment", "subject": payment_subject(doc.direction, result, doc.name), "label": label, "value": value,
              "source": card.REMEMBERED if kept else card.FACE if printed else card.RULE if value else "", "direction": doc.direction,
              "options": [{**row, "note": _(why)} if why and row["code"] == value else row for row in methods],
              # 描述句（12-19，同 Cowork 付款题）：只在票面没判出付款方式时说「票面没有写明…」；按票面判出了预选的那句不成立，不带
              **({} if value else {"context": {"why": "choice.why.payment"}})}]
    from pearnly_erp_portal.integrations import intake as chat_intake, line_flow

    if chat_intake.customer_missing(doc, result):
        # 没读到客户的完整税票（12-23）：选客户，或由人点「散客」；只管这一张、不预选。账套里有几个现金客户时直接列它们（12-28 D-199）
        items.insert(0, {"kind": "party", "subject": f"{subject}:customer", "label": str(result.get("doc_no") or doc.name), "value": "",
                         "direction": "sales", "search": OWN_CUSTOMERS,
                         "options": _walk_in_options(company, doc, result),
                         "context": {"why": "choice.why.customer_missing", "ask": "customer", "scope": "ticket"}})
    lines = result.get("lines") or []
    open_lines = [(index, line) for index, line in enumerate(chosen.get("lines") or []) if line and not line.get("decided")]
    if open_lines:
        from pearnly_erp_portal.integrations import line_items as intake_lines

        # 「新建并入库」下面的「允许负库存」勾选只给写进 Express 的公司（MR.ERP、没接账本的物料上没有这一项，12-18）
        quiet = {} if intake_lines.asks_negallow(company) else {card.NO_NEGALLOW: True}
        # 「新建」下面说建在哪个账本里：跟着这家公司实际接的走（12-24 真机：接 MR.ERP 的公司写着「在 Express 新建」）
        ledger = intake_lines.ledger_of(company)
        quiet = {**quiet, **({card.LEDGER: ledger} if ledger != "express" else {})}
        # 行推荐与 Cowork 存货对照题同一个分派（`preselect.propose` 的按行物料，12-04）：科目表、这家的行历史循环外一次取回
        accounts = _intake_accounts(company, result)
        history = _line_history(company, doc.direction, result,
                                [str((lines[index] if index < len(lines) else {}).get("description") or "")
                                 for index, _line in open_lines])
    for index, line in open_lines:
        description = str((lines[index] if index < len(lines) else {}).get("description") or "")
        item = {"kind": "item", "subject": f"{subject}:{index}", "direction": doc.direction, "title_key": ERP_ITEM_TITLE,
                "label": description, "search": "own_products",
                # 描述句（用户 12-17）：ERP 物料里没对上这一行，请选、新建或只记账（同 LINE 按行问的那一句）
                "context": {"ask": "erp_item", "why": "choice.why.erp_intake"}, **quiet}
        before = hinted(line, history.get(line_key(description)))
        value, source, note = line_proposal(item, doc.direction, result, accounts, before, line)
        # 这家这件以前记成的那一项：只标「推荐」、不预选（用户 12-17「保留推荐但不预选」）
        hint = line_hint(before)
        if note == "guide.why.history" and ledger != "express":
            note = "guide.why.suggested"  # 依据是 ERP 自己以前的单，这家没接 Express，不说「按 Express 历史单据」
        name = (_new_label(doc.direction) if value == card_new() else _("Record only") if value == RECORD_ONLY
                else frappe.db.get_value("ERP Product", value, "product_name") or value)  # loop-query: 一张收单的几行，只读推荐的那件物料名
        # 「新建并入库 / 只记账」是固定可点的选项（同 LINE 按行问的按钮，12-04 真机：卡上只有「新建并入库 · 推荐」和「其他」）；
        # 「选已有」走搜索。标题「ERP 物料」：同一张卡上账本那边还会问这一行对应哪个 Express 物料（也是 ``item``，标题「物料」）
        fixed = [{"code": card_new(), "name": _new_label(doc.direction)}, {"code": RECORD_ONLY, "name": _("Record only")}]
        if hint and hint not in (card_new(), RECORD_ONLY):
            # 推荐的是一件已有物料：排在最前（已有档在前、新建在后），点它就选它；其余已有的照旧走搜索
            fixed.insert(0, {"code": hint, "ref": "", "name": frappe.db.get_value("ERP Product", hint, "product_name") or hint})  # loop-query: 一张收单的几行
        before = intake_lines.offered_before(line)  # loop-query: 只有记住的物料不作数、又没有可推荐的那几行
        if before:
            fixed.append({"code": before[0], "ref": "", "name": before[1]})
        options = [{**row, "note": _(note)} if note and row["code"] == value else row for row in fixed]
        if hint:
            options = [{**row, "hint": True} for row in options if row["code"] == hint] + [row for row in options if row["code"] != hint]
        items.append({**item, "value": value, "value_label": name, "source": source, "options": options})
    items += _unit_items(company, doc, lines, chosen)
    # 没定的行（推荐只记账的也算）人可能选「新建并入库」，卡片不会为仓库再出一轮：同一轮就问仓（12-05 真机 R8T-1205-08：推荐只记账
    # 的行改选新建并入库，没问仓、写进主仓）。定成只记账的行不问
    if moving_lines(doc, chosen) and not chosen.get("warehouse"):
        from pearnly_core.write_precheck import preselect
        from pearnly_erp_portal.integrations import line_items as intake_lines

        places = warehouses.names_of(company, include_inactive=False)
        # ``ref`` 空着：交的是仓库记录号，只写名称（D-110）
        options = [{"code": place, "ref": "", "name": frappe.db.get_value("ERP Warehouse", place, "warehouse_name") or place}  # loop-query: 这家公司的几个仓
                   for place in places]
        # 只有一个仓时预选它；多仓不推荐（用户 09-24「不要默认仓」、12-04「都不推荐默认仓」）。共用分派的仓库规则，Cowork 同一个
        only = options[0]["code"] if len(options) == 1 else ""
        main, source, _note = preselect.propose({"kind": "location", "subject": "*", "current": only, "options": options})
        items.append({"kind": "location", "subject": f"{subject}:warehouse", "label": _("Warehouse"), "value": main,
                      "source": source, "direction": doc.direction, "options": options,
                      "context": {"why": intake_lines.warehouse_why(doc.direction)}})  # 描述句：同 LINE 仓库那一步（12-19）
    return items


OWN_CUSTOMERS = "own_customers"  # 收单「客户」题的搜索类型：这家公司能用的 ERP 客户（:func:`intake_search`）


def _walk_in_options(company, doc, result) -> list:
    """收单「客户」题里散客那一段：平常只有「散客」；账套里有几个现金客户、还没定记哪个的，直接列那几个（`express.walk_in`）。"""
    from pearnly_erp_portal.integrations import line_flow, line_items

    return walk_in.options(company, line_items._book(doc, result), _(line_flow.FALLBACK_LABELS["sales"]))


def _own_customer(company, value) -> bool:
    """收单「客户」题的答案能不能用：「散客」，或这家公司能用、没停用的 ERP 客户。"""
    from pearnly_erp_portal.integrations import line_flow
    from pearnly_erp_portal.masters import access as master_access

    if value == line_flow.FALLBACK:
        return True
    row = frappe.db.get_value("ERP Customer", value, ["is_active", master_access.OWNER], as_dict=True) if value else None
    return bool(row) and bool(row.is_active) and master_access.usable(row.get(master_access.OWNER), company)


def moving_lines(doc, chosen=None) -> bool:
    """这条收单记录有没有可能要入库 / 出库的行（要问仓库）：没定的行（人可能选新建并入库）或定成库存品的行；全都定成只记账的没有。
    ``chosen`` 不给按记录上此刻的行选择（含 CC 引导卡暂答放到内存里的，:func:`assume_on`）。"""
    import json

    chosen = chosen if chosen is not None else (json.loads(doc.line_choices or "null") or {"lines": []})
    return any(line and (not line.get("decided") or line.get("item_type", "goods") == "goods") for line in chosen.get("lines") or [])


def line_proposal(item, direction, result, accounts, history=None, line=None) -> tuple:
    """收单记录一行的推荐（「ERP 物料」题）→ ``(值, 来源, 依据词条)``：薄适配，按 ERP 的取法交给共用分派 `preselect.propose`
    （Cowork 存货对照题同一个函数，`tests/test_preselect_parity.py`）。「只记账」= :data:`RECORD_ONLY`；识别时已对上的物料、识别出的
    服务行一并交进去。"""
    from pearnly_core.write_precheck import preselect

    line = line or {}
    side = "supplier" if direction == "purchase" else "buyer"
    fields = {"seller_name" if direction == "purchase" else "buyer_name": result.get(f"{side}_name")}
    return preselect.propose(item, line=str(item.get("label") or ""), fields=fields, direction=direction,
                             accounts=accounts or (), expense=RECORD_ONLY, line_history=history or {},
                             matched=line.get("product") or "", service=line.get("item_type") == "service")


def _intake_accounts(company, result) -> list:
    """这张票按日期写进的那本 Express 账套的科目表（按名称配费用科目用）；不接 Express 的公司、选不出账套回空。"""
    from pearnly_erp_portal.express import book_match, facts

    book = book_match.book_for(company, result.get("doc_date"))
    data = facts.load(book["key"]) if book else None
    return (facts.reported(data).get("reported_accounts") or []) if data else []


LINE_HISTORY_ROWS = 200  # 这家供应商同名行的历史最多看最近这么多行（有界）


def line_key(description) -> str:
    """行历史按品名归键：空白归一、不分大小写（同数据库比较的规整：大小写不敏感、尾空格不计）。"""
    return " ".join(str(description or "").split()).casefold()


def _line_history(company, direction, result, descriptions) -> dict:
    """这家对方这几个品名以前在 ERP 单据上记成什么（最近一次）：``{品名键: {kind: goods / service, product}}``（键 :func:`line_key`）。
    一次查询；只算已提交的单（草稿、作废的不算）；推荐的物料已停用的不推荐那件。采购看这家供应商的采购单行（对方按单头税号，13 位；
    没有按名称）；销售看这家客户的销售单行（销售单头不存税号：按挂的客户档的税号，没有按单头买方名称）。"""
    import re

    from pearnly_core.desk import equal_rows

    names = sorted({" ".join(str(name).split()) for name in descriptions if str(name or "").strip()})
    side = "supplier" if direction == "purchase" else "buyer"
    tax = re.sub(r"\D", "", str(result.get(f"{side}_tax_id") or ""))
    party = " ".join(str(result.get(f"{side}_name") or "").split())
    if not names or not (len(tax) == 13 or party):
        return {}
    marks = ", ".join(["%s"] * len(names))
    product = """LEFT JOIN `tabERP Product` pr ON pr.name = l.product"""
    if direction == "purchase":
        match, value = ("p.supplier_tax_id = %s", (tax,)) if len(tax) == 13 else (equal_rows.sql("p.supplier_name"), (party, party))
        query = f"""SELECT l.description AS description, l.item_type AS item_type, l.product AS product,
                pr.is_active AS product_active
            FROM `tabPurchase Line` l JOIN `tabPurchase Document` p ON p.name = l.parent AND l.parenttype = 'Purchase Document'
            {product}
            WHERE p.company = %s AND {match} AND p.status = 'submitted' AND l.description IN ({marks})
            ORDER BY p.creation DESC LIMIT {LINE_HISTORY_ROWS}"""
    else:
        match, value = ("c.tax_id = %s", (tax,)) if len(tax) == 13 else (equal_rows.sql("s.buyer_name"), (party, party))
        query = f"""SELECT l.description AS description, l.item_type AS item_type, l.product AS product,
                pr.is_active AS product_active
            FROM `tabERP Sales Document Line` l JOIN `tabERP Sales Document` s ON s.name = l.parent
                AND l.parenttype = 'ERP Sales Document'
            LEFT JOIN `tabERP Customer` c ON c.name = s.customer
            {product}
            WHERE s.company = %s AND {match} AND s.status = 'submitted' AND l.description IN ({marks})
            ORDER BY s.creation DESC LIMIT {LINE_HISTORY_ROWS}"""
    rows = frappe.db.sql(query, (company, *value, *names), as_dict=True)
    from pearnly_erp_portal.products import rewritten

    found, changed = {}, rewritten.suspects((row.description, row.product) for row in rows)   # 早被改写成另一件的不推荐（D-271）
    for row in rows:
        key = line_key(row.description)
        if key in found:
            continue  # 最近一次为准
        kind = "service" if row.item_type == "service" else "goods"
        usable = kind == "goods" and row.product and bool(row.product_active) and (row.description, row.product) not in changed
        found[key] = {"kind": kind, "product": row.product if usable else ""}
    return found


def line_hint(history) -> str:
    """这家这件以前记成的那一项（物料编码，或「只记账」）：只标推荐、不预选（`preselect.history_hint`，用户 12-17）。"""
    from pearnly_core.write_precheck import preselect

    return preselect.history_hint(history, RECORD_ONLY)


def hinted(line, history):
    """这一行推荐用的历史：记住的物料不作数的行（``namesake``，D-271）推荐 ERP 里叫这个名称的那件。"""
    return {"kind": "goods", "product": line["namesake"]} if (line or {}).get("namesake") else history


def line_choice(company, direction, result, rows) -> dict:
    """LINE 按行追问各行的推荐（同卡片「ERP 物料」题，`line_proposal`）：``rows`` = ``[(序号, 品名, 这一行此刻的选择)]`` →
    ``{序号: (值, 来源, 依据词条)}``。科目表、行历史循环外一次取回。"""
    if not rows:
        return {}
    accounts = _intake_accounts(company, result)
    history = _line_history(company, direction, result, [name for _index, name, _line in rows])
    # 物料题不预选（12-16）；LINE 按钮只把这家以前记成的那一项排第一当推荐（用户 12-17「保留推荐但不预选」）
    found = {}
    for index, name, line in rows:
        before = hinted(line, history.get(line_key(name)))
        hint = line_hint(before)
        found[index] = (hint, "history", "") if hint else line_proposal(
            {"kind": "item", "subject": str(index), "label": name}, direction, result, accounts, before, line)
    return found


# 付款这一项按「方向 + 对方」归类（同一对方的几张票合成一题、答一次按对方记住），不按每条记录（11-08：24 张同一买方会问 24 遍）。
# 已定：这家公司对这个对方记住的 → 票面写明的 → 销售收据按现销（用户 12-23）。预选：采购收据推荐「现金」、到期日晚于单据日期推荐「未付」；
# 税票没写又没记过的不预选、要人定（用户 12-23，盖过 11-09 的采购兜底「已付、现金」）
INTAKE_PAY = "erp-intake-pay:"
PAYMENT_KIND = "intake_payment"
UNREAD_CUSTOMER = "@unread"  # 付款题归类键里「没读到对方」的那一家：只管这一张，不记
NO_PAYMENT_TEXT = "Payment not chosen yet"
NO_WAREHOUSE_TEXT = "Choose the warehouse"


def _warehouse_missing(company, chosen) -> bool:
    """有入库 / 出库行、这家公司有两个以上仓、记录上又没定仓：不交单（不让后面按主仓悄悄写，12-05 真机 HP691205-009），
    留下等人选仓。单仓公司照旧（识别准备时已预填那一个仓）。"""
    if chosen.get("warehouse") or not any(line and line.get("item_type", "goods") == "goods"
                                          for line in chosen.get("lines") or []):
        return False
    from pearnly_erp_portal.inventory import warehouses

    return len(warehouses.names_of(company, include_inactive=False)) >= 2


def payment_subject(direction, result, ticket="") -> str:
    """付款题的归类键。``ticket``：收单记录名，没读到对方时放进键里——几张都没读到的不并成一题，一个答案不会写到别的票上。"""
    import re

    side = ("supplier" if direction == "purchase" else "buyer")
    tax = re.sub(r"\D", "", str(result.get(f"{side}_tax_id") or ""))
    name = " ".join(str(result.get(f"{side}_name") or "").split())
    # 票面写明付款的另归一类（12-22）：同一对方写明现金的票与没写的票不合成一题；记住的「赊」是对没写明的票说的，不盖写明的；
    # 人把写明的改掉也只记给这一对方写着同样付款的票
    printed = printed_payment(direction, result)
    suffix = f"|face:{printed}" if printed else ""
    if not tax and not name:
        from pearnly_core.express_rules.push.field_rules import doc_type_payment_hint

        # 没读到对方：只管这一张、不记（:func:`apply_intake_answers`），不然下一张同样没读到的会按这张的答案带出付款（12-24）。
        # 只有销售收据、简易税票例外：没有客户就是散客，散客共用一个记忆
        if direction == "purchase" or doc_type_payment_hint(result.get("document_type")) is not True:
            name = f"{UNREAD_CUSTOMER}:{ticket}" if ticket else UNREAD_CUSTOMER
    return f"{INTAKE_PAY}{direction}|{tax or 'name:' + name}"[:140 - len(suffix)] + suffix


def printed_payment(direction, result) -> str:
    """票面写明的付款（识别时定，`tax_documents.payment_terms`）→ 付款题的值；没写明回空。"""
    from pearnly_erp_portal.integrations import line_flow

    found = line_flow.printed_payment(direction, result)
    return "" if not found else found.get("payment_method") if found["is_paid"] else UNPAID


def receipt_payment(direction, result) -> str:
    """销售收据、简易税票没写付款的直接按现销，不问（用户 12-23，同 Cowork `choices.resolve`）；印着「未付」的、没读到客户又有赊账迹象的回空，照旧要人定。"""
    from pearnly_core.express_rules.push.payment import receipt_is_paid
    from pearnly_erp_portal.integrations import intake as chat_intake

    if direction != "sales":
        return ""
    fields = chat_intake.printed_fields(result)
    return "cash" if receipt_is_paid(fields) and not choice_rules.customer_missing(fields) else ""


def _answer_book(company, doc, result) -> str:
    """这条收单上的答案记在哪一本名下：它将写进的那一本（同 `line_items._book`；没接账本、还没定的回空串）。"""
    from pearnly_erp_portal.express import book_match

    return book_match.answer_key(company, (result or {}).get("doc_date"), str(getattr(doc, "session_id", None) or ""))


def settled_payment(company, direction, result, session_id="") -> str:
    """不用再问的付款：在这张票要写的那本账套里按对方记住的（点过一次）；票面写明的；销售收据 = 现销（记住的「未付」是对税票说的，不套到收据上）。都没有回空。"""
    from pearnly_erp_portal.express import book_match, choices

    value = choices.chosen(company, PAYMENT_KIND, payment_subject(direction, result), book_match.answer_key(company, result.get("doc_date"), session_id))
    receipt = "" if printed_payment(direction, result) else receipt_payment(direction, result)
    if value in _methods(direction) or value == UNPAID and not receipt:
        return value
    return printed_payment(direction, result) or receipt


def payment_default(company, direction, result, session_id="") -> str:
    """这张票的付款预选（没有把握回空）：按对方记住的；票面写明的；销售收据 = 现销；票面到期日晚于单据日期 = 未付；都没有回空（用户 12-23）。"""
    return settled_payment(company, direction, result, session_id) or payment_proposal(direction, result)[0]


def payment_proposal(direction, result) -> tuple:
    """没记住时的付款预选 → ``(值, 来源, 依据词条)``：共用分派 `preselect.propose` 的付款（Cowork 同一个函数）。ERP 交票种（收据 = 已付）、票面到期日与
    单据日期（晚于单据日期 = 未付）；都没有就不推荐，采购、销售一样，要人定（用户 12-23，盖过 12-04 的采购兜底「现金」）。"""
    from pearnly_core.write_precheck import preselect

    # 复核卡改过的到期日以改后的为准，清空了就没有（同 `integrations.intake.build_payload`）
    fields = {"due_date": result.get("printed_due", result.get("due_date")), "date": result.get("doc_date"),
              "document_type": result.get("document_type"), **({"payment_method": "unpaid"} if result.get("printed_unpaid") else {})}
    value, source, note = preselect.propose({"kind": "payment", "subject": direction}, fields=fields, direction=direction)
    return (value, source, note) if value == UNPAID or value in _methods(direction) else ("", "", "")


def settle_payment(company, name, record=None) -> bool:
    """提交前付款定没定（代录开录、引导直写确定同一个判法）：卡上点过的；没点过、但对这个对方点过一次记住了的、或票面写明的，写回记录
    也算定了。
    只按票面到期日推荐的没点过不算，这一张留下要人定（卡上没点过的预选不生效，主会话 11-16）。"""
    import json

    from pearnly_erp_portal.integrations import intake as chat_intake

    record = record or frappe.db.get_value(chat_intake.DOCTYPE, name, ["line_choices", "result", "direction", "source", "session_id"],
                                           as_dict=True)
    if payment_decided(record):
        return True
    values = pending_payment(company, record)
    if not values:
        return False
    # 写回前加锁重读选择：卡上别的答案可能刚提交，在当前值上并（MariaDB 关了快照隔离，11-23）
    chosen = json.loads(frappe.db.get_value(chat_intake.DOCTYPE, name, "line_choices", for_update=True) or "null") or {}
    frappe.db.set_value(chat_intake.DOCTYPE, name, {**values, "line_choices": json.dumps({**chosen, "payment_decided": True})})
    return True


def payment_decided(record) -> bool:
    """这条收单记录的付款已经有人定了：卡上点过的（``payment_decided``），或 LINE 收单的（上传前在 LINE 里选过，同 :func:`intake_items`）。"""
    import json

    return bool((json.loads(getattr(record, "line_choices", None) or "null") or {}).get("payment_decided")) \
        or getattr(record, "source", None) == SOURCE_LINE


def pending_payment(company, record) -> dict:
    """付款还没人定的收单记录，提交前会写回记录的付款字段（``is_paid`` / ``payment_method``，:func:`settle_payment` 落库的就是这一份）：
    按对方记住的、票面写明的、销售收据按现销（:func:`remembered_payment`）。已定的、都没有的回空 dict。纯读。
    写账判定与「会怎么写进 Express」拼入参时也先套这一份（:func:`intake_payload`）：卡上显示的与提交后写进去的出自同一个值（D-105：
    记住赊账的供应商，卡上照记录的初值写「现金」，写进去是赊购）。"""
    if payment_decided(record):
        return {}
    value = remembered_payment(company, record)
    # 只认这个方向能写的值（同 :func:`payment_values`）；别的当没定：判定时不因记忆里的旧值整张报错，提交照旧要人定
    return payment_values(record.direction, value) if value == UNPAID or value in _methods(record.direction) else {}


def remembered_payment(company, record) -> str:
    """这条收单记录的对方按公司记住的付款（点过一次的「已付哪种方式 / 未付」），没记住的按票面写明的、销售收据按现销；都没有回空（:func:`settled_payment`）。纯读：引导结果卡说
    「为什么留下」与提交前的 :func:`settle_payment` 同一个判法（记住的算已定）。"""
    import json

    return settled_payment(company, record.direction, json.loads(record.result or "{}"), str(getattr(record, "session_id", None) or ""))


def payment_values(direction, value) -> dict:
    if value == UNPAID:
        return {"is_paid": 0}
    if value in _methods(direction):
        return {"is_paid": 1, "payment_method": value}
    frappe.throw(_("Invalid request"))


def card_new():

    return choice_rules.NEW


UNIT_TAIL = ":unit"


def _face_day(doc):
    """收单识别出的单据日期：这张票写哪一本照它（同 `line_items._book`）。"""
    import json

    return (json.loads(getattr(doc, "result", None) or "{}") or {}).get("doc_date")


def _unit_items(company, doc, lines, chosen) -> list:
    """:func:`_units_asked`；只读，几行共用同一份账套资料的名称表（一本上万件物料，每行重建一遍要好几秒）。"""
    from pearnly_core.express_rules.push import reuse

    with reuse.reading():
        return _units_asked(company, doc, lines, chosen)


def _units_asked(company, doc, lines, chosen) -> list:
    """入库 / 出库行选定了已有物料、票面单位不是它的单位（D-39，12-23）：问按哪个单位记，或填换算；同一件同一单位的几行只问一次，
    不预选，按「物料 × 票面单位」记住（`products.ticket_units`）。"""
    from pearnly_erp_portal.products import ticket_units

    from pearnly_erp_portal.express import choices
    from pearnly_erp_portal.masters.selection import plain

    out, seen, day, session_id = [], set(), _face_day(doc), str(getattr(doc, "session_id", None) or "")
    where = _answer_book(company, doc, {"doc_date": day})
    for index, line in enumerate(chosen.get("lines") or []):
        face = lines[index] if index < len(lines) else {}
        product, unit = (line or {}).get("product"), str(face.get("unit") or "").strip()
        if line and line.get("new") and not product and line.get("decided") and unit:
            base = _new_base(lines, chosen, index)
            key = (plain(face.get("description")), unit)
            if base and key not in seen and not choices.chosen(company, ticket_units.KIND, ticket_units.new_subject(face.get("description"), unit, base), where):  # loop-query: 同名两行、单位不同的才查
                seen.add(key)
                out.append(_unit_item(doc, index, face, unit, ticket_units.options([], unit, base)))
            continue
        if not product or not unit or not line.get("decided") or (line.get("item_type") or "goods") != "goods" or (product, unit) in seen:
            continue
        seen.add((product, unit))
        if not frappe.db.exists("ERP Product", product):  # loop-query: 一张收单里选了已有物料的几行
            continue
        item = frappe.get_doc("ERP Product", product)  # loop-query: 同上
        if not ticket_units.settle(company, item, unit, day, session_id)[1]:  # loop-query: 单位对不上的几行才查答案
            continue
        out.append(_unit_item(doc, index, {"description": getattr(item, "product_name", ""), **face}, unit,
                              ticket_units.options(ticket_units.allowed(company, item, unit, day, session_id), unit, ticket_units.base_of(item))))  # loop-query: 只有要出题的那几行
    return out


def _unit_item(doc, index, face, unit, options) -> dict:
    name = str(face.get("description") or "")
    return {"kind": choice_rules.UNIT, "subject": f"{INTAKE_SUBJECT}{doc.name}:{index}{UNIT_TAIL}", "label": name, "value": "", "source": "",
            "direction": doc.direction, "options": options,
            "context": {"why": "choice.why.unit_existing", "line": {"name": name, "qty": str(face.get("qty") or ""), "unit": unit, "row": index + 1}}}


def _new_base(lines, chosen, index) -> str:
    """答了「新建」的第 ``index`` 行，前面已有同名、也要新建的行时，那件物料按哪个单位建（最前面写了单位的那一行）；没有、或单位就是同一个回空。"""
    from pearnly_erp_portal.masters.selection import plain
    from pearnly_erp_portal.products import ticket_units

    face, rows = lines[index], chosen.get("lines") or []
    name, code = plain(face.get("description")), str(face.get("barcode") or "").strip()
    for at in range(index):
        row, before = rows[at], lines[at] if at < len(lines) else {}
        other = str(before.get("barcode") or "").strip()
        if row and row.get("new") and not row.get("product") and name and not (code and other and code != other) \
                and plain(before.get("description")) == name:
            base = str(before.get("unit") or "").strip() or ticket_units.default_unit()   # 前面那行没写单位：物料先按系统默认的单位建
            return "" if book_questions.same_unit(base, face.get("unit")) else base
    return ""


def unit_left(company, doc) -> bool:
    """提交前看：这张票有没有单位还没定的行（票面单位不是那件物料的）。同一批别的票刚把「新建」的那件建出来的也算（D-106：两张票同一个新品名、
    写的单位不同）。没定的停下问人，不拿去提交撞「单位未定义」。只读。"""
    import json

    from pearnly_erp_portal.integrations import line_items

    chosen = line_items.choices_of(doc)
    if not chosen:
        return False
    line_items.settle_new(doc, chosen)
    return bool(_unit_items(company, doc, json.loads(doc.result or "{}").get("lines") or [], chosen))


def _units_after(company, doc, result, asked) -> list:
    """卡上的暂答刚把某一行定成已有物料（:func:`assume_on` 已放到内存里的记录上）：它的单位题当场一起出，不等交了再来一轮。"""
    import json

    had = {item.get("subject") for item in asked}
    return [{**item, "drives": True} for item in _unit_items(company, doc, result.get("lines") or [], json.loads(doc.line_choices or "null") or {})
            if item["subject"] not in had]


def _unit_answer(answer, face, chosen, tail, doc):
    """单位题的一条答案 → ``(归类键, 值)``；不是这张能答的、值不合格的回 None。"""
    from pearnly_erp_portal.products import ticket_units

    index = tail[1:-len(UNIT_TAIL)]
    if not index.isdigit() or int(index) >= min(len(chosen.get("lines") or []), len(face.get("lines") or [])):
        return None
    product, unit = (chosen["lines"][int(index)] or {}).get("product"), str(face["lines"][int(index)].get("unit") or "").strip()
    value = str(answer.get("value") or "").strip()
    if not product and (chosen["lines"][int(index)] or {}).get("new"):
        base = _new_base(face["lines"], chosen, int(index))
        if not base or not book_questions.told_factor(value) or ticket_units.problem([], value):
            return None
        return ticket_units.new_subject(face["lines"][int(index)].get("description"), unit, base), value
    item = frappe.get_doc("ERP Product", product) if product and unit else None
    where = (face.get("doc_date"), str(getattr(doc, "session_id", None) or ""))
    if item is None or ticket_units.problem(ticket_units.allowed(doc.company, item, unit, *where), value):
        return None
    return ticket_units.subject(product, unit, ticket_units.base_of(item)), value


def apply_intake_answers(company, name, answers) -> list:
    """开始前卡片对这条收单记录答的（归类键 ``erp-intake:<记录>…``）写回记录：付款、各行物料、仓库。只认卡片给过的值（付款方式在
    可选范围里、物料是这家公司能用的、仓库是这家公司启用的）；其余答案（Express 要选的项）原样回给调用方，提交出单据后照旧记。"""
    import json

    from pearnly_erp_portal.integrations import intake as chat_intake
    from pearnly_erp_portal.inventory import warehouses

    from pearnly_erp_portal.express import choices

    # 加锁读：选择在原值上逐项改，按别人刚提交的值改（MariaDB 关了快照隔离，11-23）
    doc = frappe.get_doc(chat_intake.DOCTYPE, name, for_update=True)
    subject = INTAKE_SUBJECT + name
    chosen = json.loads(doc.line_choices or "null") or {"lines": []}
    pay = payment_subject(doc.direction, json.loads(doc.result or "{}"), name)
    from pearnly_erp_portal.products import ticket_units
    from pearnly_erp_portal.purchasing import recognition

    face = json.loads(doc.result or "{}")
    where = _answer_book(company, doc, face)   # 这几项记在这张票要写的那本名下（12-29）
    asks_slip = doc.direction == "purchase" and bool(face.get(recognition.SLIP_VAT))
    values, rest, answered, kept, ticks = {}, [], set(), set(), []
    for answer in answers or ():
        if asks_slip and isinstance(answer, dict) and answer.get("kind") == choices.SLIP_VAT \
                and str(answer.get("subject") or "").startswith("purchase|"):
            # 小票税额抵不抵（用户 12-03，提交前问）：答案写在这条收单上（提交时 `intake.build_payload` 按它重算，题的归类键是按识别的
            # 卖方税号还是选定的供应商档都认）；按供应商记住，写入计划交来的只管这一张（``remember`` 为假）不记
            value = str(answer.get("value") or "")
            if value not in (recognition.VAT_CLAIM, recognition.VAT_EXPENSE):
                frappe.throw(_("Invalid request"))
            chosen[choices.SLIP_CHOICE] = value
            if answer.get("remember") is not False:
                choices.remember(company, choices.SLIP_VAT, str(answer["subject"]), value,  # loop-query: 一张收单只有这一题
                                 str(answer.get("label") or ""), book=where)
            continue
        if isinstance(answer, dict) and answer.get("kind") == "payment" and answer.get("subject") == pay:
            value = str(answer.get("value") or "")
            values.update(payment_values(doc.direction, value))
            chosen["payment_decided"] = True
            if answer.get("remember") is not False and UNREAD_CUSTOMER not in pay:
                # 按对方记住，下次预选；写入计划交来的预选（用户同意了复述，`write_plan.agreed_answers`）只用在这一张、不记
                choices.remember(company, PAYMENT_KIND, pay, value, str(answer.get("label") or ""), book=where)
            continue
        if not isinstance(answer, dict) or not str(answer.get("subject") or "").startswith(subject):
            rest.append(answer)
            continue
        kind, value, tail = answer.get("kind"), str(answer.get("value") or ""), str(answer["subject"])[len(subject):]
        if kind == "item" and tail[1:].isdigit():
            index = int(tail[1:])
            if index >= len(chosen.get("lines") or []) or not chosen["lines"][index]:
                frappe.throw(_("Invalid request"))
            if value == RECORD_ONLY:
                line = {"item_type": "service", "product": None, "new": False}
            elif value == card_new():
                line = {"item_type": "goods", "product": None, "new": True}
            elif product := _picked_item(company, doc, value):  # loop-query: 一张收单的几行
                line = {"item_type": "goods", "product": product, "new": False}
            else:
                frappe.throw(_("Invalid request"))
            chosen["lines"][index] = {**chosen["lines"][index], **line, "decided": True, "picked": True}   # `line_items.PICKED`
            answered.add(index)
            if answer.get("remember") is not False:
                kept.add(index)  # 写入计划交来的预选只用这一张，不记（同付款）
        elif kind == "negallow" and tail[1:].isdigit():
            # 「新建并入库 / 出库」下面那个勾选（12-17）：同一张卡里这一行答了新建才认（`contracts.expand` 随新建展开），只收 Y / N
            index = int(tail[1:])
            line = (chosen.get("lines") or [])[index] if index < len(chosen.get("lines") or []) else None
            from pearnly_erp_portal.integrations import line_items as intake_lines

            if value not in ("Y", "N") or not line or not line.get("new") or not intake_lines.asks_negallow(company):  # loop-query: 一张收单几行新建
                frappe.throw(_("Invalid request"))
            line["negallow"] = value
            ticks.append((index, value))
        elif kind == ticket_units.KIND and tail.endswith(UNIT_TAIL):
            told = _unit_answer(answer, face, chosen, tail, doc)  # loop-query: 一张收单里单位对不上的几行
            if told is None:
                frappe.throw(_("Invalid request"))
            choices.remember(company, ticket_units.KIND, told[0], told[1],  # loop-query: 同上，同一件同一单位只问一次
                             str(answer.get("label") or ""), book=where)
        elif kind == "location" and tail == ":warehouse":
            if value not in warehouses.names_of(company, include_inactive=False):
                frappe.throw(_("Invalid request"))
            chosen["warehouse"] = value
        elif kind == "party" and tail == ":customer":
            if value.startswith(walk_in.PREFIX):
                from pearnly_erp_portal.integrations import line_items

                value = walk_in.settle(company, value, line_items._book(doc, face))  # loop-query: 一张收单只有这一题
                if not value:
                    frappe.throw(_("Invalid request"))
            elif not _own_customer(company, value):
                frappe.throw(_("Invalid request"))
            values["party"] = value  # 同上传前选对方那一栏：提交时按它认客户
        else:
            frappe.throw(_("Invalid request"))
    if answered and not chosen.get("warehouse"):
        # 行定成入库 / 出库、仓还没定：这几行都记过同一个仓（同一对方同一品名上次的仓）就照用（评估 12-10 第 15 节）；其余照旧由仓库题定
        from pearnly_erp_portal.integrations import line_items

        line_items.place(doc, chosen)
    values["line_choices"] = json.dumps(chosen, ensure_ascii=False)
    frappe.db.set_value(chat_intake.DOCTYPE, name, values)
    if kept:
        # 「ERP 物料」与账本那边的「物料」是同一行：答一次两份都写（评估 ④，LINE 按行追问同一个函数）
        from pearnly_erp_portal.integrations import line_items

        doc.line_choices = values["line_choices"]
        line_items.remember_express_items(doc, sorted(kept))
    if ticks:
        from pearnly_erp_portal.integrations import line_items

        doc.line_choices = values["line_choices"]
        for index, value in ticks:
            line_items.remember_express_negallow(doc, index, value)  # loop-query: 一张收单的几行新建物料
    return rest


def _picked_item(company, doc, value) -> str | None:
    """物料题上选的那件 → ERP 物料档名（要写的那本里有、ERP 没有在用档的当场启用或补建，`book_match.take`）。"""
    from pearnly_erp_portal.express import book_match

    return book_match.take(company, _book_of_intake(company, doc) if str(value or "").startswith(book_match.SHELF) else None, value)


def _book_of_intake(company, doc) -> dict | None:
    """这条收单要写的那本 Express 账套（同 `line_items._book`）。"""
    from pearnly_erp_portal.express import book_match

    return book_match.book_for(company, _face_day(doc), str(getattr(doc, "session_id", None) or ""))


def intake_search(company, doc_id, search, txt="", start=0, page_length=20) -> dict:
    """卡片里收单记录那几行的物料搜索（``own_products``）：这家公司能用的 ERP 物料（同物料页列表，服务端分页），第一页前面是「新建」
    「只记账」。Express 那些搜索（存货、科目、对方）按这条记录提交时会写进的账套搜（同已存的单，`precheck.search`）。"""
    from pearnly_erp_portal.express import precheck as write_precheck
    from pearnly_erp_portal.integrations import intake as chat_intake
    from pearnly_erp_portal.masters import link_search
    from pearnly_erp_portal.products import service as products

    row = judged_intake(company, doc_id)
    if row is None:
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    start, size = max(0, int(start or 0)), max(1, min(int(page_length or 20), write_precheck.SEARCH_MAX))
    if search == OWN_CUSTOMERS:
        from pearnly_erp_portal.masters import customers

        with companies.acting(company):
            rows = customers.list_customers(q=str(txt or "").strip() or None, start=start, limit=size + 1)
        doc = frappe.get_doc(chat_intake.DOCTYPE, row.name)
        fixed = [] if start or str(txt or "").strip() else _walk_in_options(company, doc, frappe.parse_json(doc.result or "{}"))
        # 交的是 ERP 客户的记录号（code）；写给人看的编号是它的 Express 客户编码（ref，没接 Express 的空着、只写名称，D-110）。
        # 同名的几条按 LINE 选客户同一份补税号、分店号（`masters.labels.party_labels`）；记录号、Express 编码不补（后者已在 ref）
        from pearnly_erp_portal.masters import labels as master_labels

        page = rows[:size]
        names = master_labels.party_labels([{**item, "name": "", "express_code": ""} for item in page], "customer_name")
        return {"options": fixed + [{"code": item["name"], "ref": str(item.get("express_code") or ""), "name": name or item["name"]}
                                    for item, name in zip(page, names)],
                "more": len(rows) > size, "similar": link_search.similar("ERP Customer", [item["name"] for item in page], txt)}
    if search == "own_products":
        with companies.acting(company):
            rows = products.list_products(search=str(txt or "").strip() or None, is_active=1, start=start, limit=size + 1)
        options = [{"code": item["name"], "ref": "", "name": " ".join(str(part) for part in (item.get("code"), item.get("product_name"))
                                                            if part)} for item in rows]
        fixed = [{"code": card_new(), "name": _new_label(row.direction)}, {"code": RECORD_ONLY, "name": _("Record only")}] \
            if not start and not str(txt or "").strip() else []
        shelf = []
        if not start:   # 要写的那本里有、ERP 里选不到的（现用的就是那本时没有）：列在第一页最前，不然人只能点「新建」
            from pearnly_erp_portal.express import book_match

            shelf = book_match.shelf(company, _book_of_intake(company, frappe.get_doc(chat_intake.DOCTYPE, row.name)), str(txt or "").strip(), size)
        return {"options": fixed + shelf + options[:size], "more": len(rows) > size,
                "similar": link_search.similar("ERP Product", [item["name"] for item in rows[:size]], txt)}
    doc = frappe.get_doc(chat_intake.DOCTYPE, row.name)
    return write_precheck.search_rows(intake_book(company, doc), row.direction, search, txt, start, size)


def intake_book(company, doc) -> str:
    """这条收单记录会写进的那份账套的键（Express 那些搜索按它搜）。同写账准备的选法：CC 对话放进来的按那段对话的本对话账套（记录上的
    ``session_id``：卡上的搜索是页面直接调的，不在对话里，原来按单据日期另选，一家几份账套时搜的不是卡上判的那份），否则按单据日期
    （几份时按选过的 / 试探的，同 `precheck.collect_form`）。账套不随记录自己的行、仓、付款变：引导卡上这几题答了还没交（暂答判出的
    Express 那侧题就在同一张卡上，车 2）时准备先报「请选择仓库」之类，这时按同一选法直接取（`target.pick`），不让搜索跟着报错（12-20
    真机：账本那边的物料题点开、打字都没有候选）。"""
    from pearnly_erp_portal.express import conversation, target
    from pearnly_erp_portal.express import precheck as write_precheck

    payload = intake_payload(doc)
    with conversation.for_session(str(getattr(doc, "session_id", "") or "")):
        try:
            found = write_precheck.collect_form(push.PURCHASE if doc.direction == "purchase" else push.SALES, payload, company)
            return str((found["result"].get("book") or {}).get("key") or "")
        except frappe.ValidationError:
            frappe.clear_messages()
        company_row = push._company(company)
        if not company_row:
            return ""
        picked = target.pick(company_row, str(payload.get("doc_date") or frappe.utils.nowdate()),
                             conversation.wanted_for(company_row))
        return str((picked.get("book") or {}).get("key") or "")


def legacy_needed(found) -> list:
    """收齐的项 → 原来「要人选的项」的形状 ``{kind, subject, label, options, current}``（单据页弹窗、代录预检用；``current`` 是预选）。"""
    from pearnly_erp_portal.express import precheck as write_precheck

    return [needed_of(item, write_precheck.full_options(item, found["data"])) for item in found["items"]]


def needed_of(item, options) -> dict:
    """一个卡片项 → 「要人选的项」（``{kind, subject, label, options, current, …}``）：共用层唯一出口 `write_precheck.contracts.asked`，
    整份透传（``context`` / ``record_subject`` / ``search`` 等都带出，12-19 真机 1-6：原来这里只抄 7 格，弹窗标题退回「Express」）。
    只能搜的项（物料 ``own_products`` 等，没有选项）的 ``search`` 与预选说法也随之带出（11-20 线上代录 H3）。"""
    from pearnly_core.write_precheck import contracts as card

    return card.asked(item, options)


def legacy_row(doc_id, found) -> dict:
    """一张单的代录预检行（改造前的形状）：单据本身不对 → blocked；收齐了要人选的项 → choose；主档还在读 → waiting；其余停下的原因
    → blocked；都没有 → ready。"""
    result = found["result"]
    hold = str(result.get("hold") or "")
    if "failed" in result:
        return {"doc_id": doc_id, "state": "blocked", "reason": result["failed"], "message": _(result["failed"])}
    if found["items"] or hold.startswith(contracts.CHOICE):
        kinds = ",".join(dict.fromkeys(item["kind"] for item in found["items"]))
        reason = contracts.CHOICE + ":" + kinds if kinds else hold
        return {"doc_id": doc_id, "state": "choose", "reason": reason, "needed": legacy_needed(found)}
    if hold in contracts.MASTERS_WAITS:
        return {"doc_id": doc_id, "state": "waiting", "reason": hold, "message": _(hold)}
    if hold:
        return {"doc_id": doc_id, "state": "blocked", "reason": hold, "message": _(hold)}
    if result.get("payload") and (result.get("book") or {}).get("key"):
        # 他的电脑是旧版、数量换成 Express 单位框带出的单位后放不下（3 个、一包 7 个）：开始前就说，不等交单时才停
        from pearnly_core.cc_desktop import jobs

        from pearnly_erp_portal.express import pending

        payload, book = result["payload"], result["book"]
        unfit = push.operator_units(payload, book, "")[1]
        if unfit:  # 按旧版判放不下才查钉哪台：一批单里极少，绝大多数不多查
            device = jobs.pin(frappe.session.user, book["key"], version=int(payload.get("payload_version") or 1))
            unfit = push.operator_units(payload, book, device)[1] if device is not None else ""
        if unfit:
            return {"doc_id": doc_id, "state": "blocked", "reason": unfit, "message": pending.reason_label(contracts.FAILED, unfit)}
    return {"doc_id": doc_id, "state": "ready"}


def with_menu(row, menu) -> dict:
    """代录预检行加上停在子菜单那一项（评估 2026-11-05 修法 D）：还没定的列进 ``needed``（中途选那张卡片照它出下拉），原来 ready 的
    改成 choose；已记住且仍在候选里的不再问。单据本身不对、主档在读、停在别的原因的行不动。纯函数。"""
    if not menu or menu.get("value") or row.get("state") not in ("ready", "choose"):
        return row
    need = {"kind": menu["kind"], "subject": menu["subject"], "label": menu.get("label") or "",
            "options": list(menu.get("options") or []), "current": ""}
    if row["state"] == "ready":
        return {**row, "state": "choose", "reason": contracts.CHOICE + ":" + menu["kind"], "needed": [need]}
    reason = str(row.get("reason") or contracts.CHOICE)
    reason = reason + ("," if ":" in reason else ":") + menu["kind"]
    return {**row, "reason": reason, "needed": [*(row.get("needed") or []), need]}


def book_target(book) -> dict | None:
    """这张单交了会写进哪份账套（Code 版 CC B4）：准备那一步按税号、分店、单据日期选出的那份（`express.target.pick`，与交单
    同一条准备）；``writers`` 是报过能写它的电脑。没选出（没有账套、同期几份没选）回 None。纯函数。"""
    if not isinstance(book, dict) or not book.get("key"):
        return None
    return {"account_set": str(book["key"]), "account_set_title": str(book.get("label") or book.get("path") or ""),
            "account_set_path": str(book.get("path") or ""), "connection": "", "connection_title": "",
            "writers": list(book.get("writers") or []),
            # 本地 / 云端 Express（12-16，`cc_desktop.books` 合成时带上）：问话「写入 … 的本地 / 云端 Express」按它
            **({"source": book["source"]} if book.get("source") else {})}


def _operator_held(job_name) -> bool:
    """代录交过、停在要人处理的那一件（代录可以再录）；还等着原来那台电脑核、它此刻核不了要问人的也算。"""
    job = jobs.find_by_name(job_name)
    return bool(job) and (job.get("status") == "manual" or job.get("outlet") == unknown_rules.ASK) \
        and str(job.get("request_key") or "").startswith(push.OPERATOR_KEY)


def _unknown_check(doc_id, doctype, name, job) -> dict:
    """上次写入结果不明的一张：原来那台核不了的停下问人（同 Cowork 的原因码，开始前卡照它出「没有入账 / 已入账」），能核的照常交
    （`push.recheck_operator` 交回那一件，不另交），两种都不再出别的题。"""
    from pearnly_erp_portal.express import precheck as write_precheck

    asks = job.get("outlet") == unknown_rules.ASK
    view = write_precheck.document_view(doc_id, doctype, name)
    return {"doc_id": doc_id, "ref": view["ref"], "state": "blocked" if asks else "ready", "precheck": view,
            **({"reason": push.UNKNOWN_ASK, "message": _("express.reason.resultUnknown")} if asks else {})}


def resolve(company, doc_id, entered, docnum="") -> dict:
    """结果不明的单，人在 Express 核对后标已入账 / 没有入账（共用层 ``resolve``，同 Cowork；用户 12-24 两产品一套）。单据弹窗同一条路
    （`push.resolve_unknown`）；本人不能写的、已经不是结果不明的回 ``ok`` 假。"""
    from pearnly_erp_portal.express import precheck as write_precheck

    kind, target = write_precheck.target_of(company, doc_id)
    if kind == write_precheck.INTAKE:
        target = _submitted(target)
    elif kind != write_precheck.DOCUMENT:
        target = None
    if not target or not push.resolve_unknown(*target, bool(entered), docnum):
        return {"ok": False, "reason": "not_unknown"}
    return {"ok": True}


def _remember(company, doctype, name, given, seen=None) -> None:
    """预检里人定的项按单据页「选一次」同一套核对记下（只认这一项能选的值，记在这家公司名下，`express.precheck.save_answers`；
    代录子菜单那项只认停下时的候选）。同一问题前一张已记下（例如这家公司这一年用哪套账，10-30 实测三张同问）的，这张不再问、
    不重复记。"""
    from pearnly_erp_portal.express import precheck as write_precheck

    if not isinstance(given, list):
        return
    write_precheck.save_answers(company, doctype, name, given, seen)


def _busy(error) -> bool:
    """等锁超时（1205，或入口层重来用尽回的「请稍后重试」）与数据库冲突：换一笔事务再交就可能过，代录照「等电脑」排着下一轮再交。"""
    from pearnly_core.transaction import conflicts

    return conflicts.is_busy(error) or conflicts.is_conflict(error)


def _waiting() -> str:
    from pearnly_core.express_operator.tasks import WAITING_FOR_CC

    return WAITING_FOR_CC


def _moved(batch) -> bool:
    from pearnly_core.express_operator import tasks

    return tasks.moved(batch)


def _of_the_record(doc_id, given) -> list:
    """收单记录自己的几项（付款、各行物料、仓库、小票税额抵不抵，:func:`apply_intake_answers`）：写在记录上，与写进哪本账套无关，换了账套照用。"""
    from pearnly_erp_portal.express import choices

    kind, _sep, name = str(doc_id).partition(":")
    if kind != INTAKE:
        return []
    return [item for item in given or () if isinstance(item, dict) and (
        item.get("kind") == choices.SLIP_VAT or str(item.get("subject") or "").startswith((INTAKE_SUBJECT + name, INTAKE_PAY)))]


def submit(company, doc_ids, batch, computer, answers=None) -> list:
    with walk_in.answering(answers):  # 同 `precheck.remember`：这次交来的答案里有人明确答了散客记到哪个档的，以那个为准
        return _submit(company, doc_ids, batch, computer, answers)


def _submit(company, doc_ids, batch, computer, answers=None) -> list:
    from pearnly_erp_portal.express import conversation

    again = set((batch or {}).get("again") or ())

    def one(index, doc_id):
        given, allowed = (answers or {}).get(doc_id), doc_id in again
        mates = ((batch or {}).get("mates") or {}).get(doc_id) or ()
        if (given or allowed) and "book" in (batch or {}) and _moved(batch):
            given, allowed = _of_the_record(doc_id, given), False  # 交到一半换了账套：对原来那本答的不算数（同 Cowork，D-201）
        if str(doc_id).startswith(INTAKE + ":"):
            twin = _intake_twin(company, doc_id, mates) if not allowed else {}
            if twin:
                # 同一张票已写进 Express：默认跳过（用户 11-09），原因带那张的单号；人在开始前卡片上点了「再录一次」的照交
                return {"doc_id": doc_id, "status": "written", "reason": twin.get("reason") or twin["docnum"]}
            target = _submit_intake(company, doc_id, given, task=(batch or {}).get("task"))
            if isinstance(target, dict):
                return target
            if target:
                target, given = target[:2], target[2]  # 收单记录那几项已写回记录；Express 的项记到提交出的单据上
        else:
            target = _target(company, doc_id)
        if target is None:
            return {"doc_id": doc_id, "status": "not_permitted", "reason": ""}
        doctype, name = target
        if _limit(doctype, name):
            # 预检之后才登记的按台号码，或没经预检直接交来的：不排写账件，单子照旧在单据页走直写
            return limits.refused(doc_id, limits.SERIAL_UNITS)
        if given:
            _remember(company, doctype, name, given)
            frappe.db.commit()
        try:
            recheck = push.recheck_operator(doctype, name)  # loop-query: 一次交单的几张，每张一次
            if recheck is not None:
                frappe.db.commit()
                return {"doc_id": doc_id, "status": "queued" if not recheck else "failed", "reason": recheck}
            current = frappe.db.get_value(doctype, name, "ledger_job")  # 自己已有一件在排的不再比：交单照回「已有一件」
            twin = _bill_twin(company, doctype, name, mates) if not allowed and not (current and not _operator_held(current)) else {}
            if twin:
                return {"doc_id": doc_id, "status": "written", "reason": twin.get("reason") or twin["docnum"]}
            void = operator_contracts.void_of({**(batch or {}), "doc": doc_id})
            if void and not _reaches(doctype, name, void["computer"]):  # loop-query: 只有点了【作废】的那张
                # 留下空单的那台此刻写不了：先不撤停着的那件（撤了就找不回留下的是哪张），卡片留着，等它回来再点
                return {"doc_id": doc_id, "status": "failed", "reason": contracts.NO_WRITER}
            push.release_operator(doctype, name)
            with conversation.for_task((batch or {}).get("task")), conversation.operator_handing_in():
                push.queue(doctype, name)  # loop-query: 同下面的 send。建单那时还没接上、没排过的（D-268）：该写就在这里排上；排过的、不该写的不动
            push.claim_task(doctype, name, (batch or {}).get("task"))  # loop-query: 一次交单的几张，每张一次（同下面的 send）
            result = push.send(doctype, name, operator={**batch, "index": index, "doc": doc_id, "company": company,
                                                        "computer": computer}) or {}
        except Exception as error:
            if not _busy(error):
                raise
            # 这张撞上等锁超时（1205）或冲突：只回滚这一张，照「等电脑」排着（每分钟那一轮叫醒任务再交，`tasks.wake_waiting`），
            # 不让整批交单报错、后面几张都交不上（12-03 取号等锁 ⑥）。人在开始前卡片答的已在上面落库（`_remember`）
            frappe.db.rollback()
            frappe.clear_messages()
            return {"doc_id": doc_id, "status": _waiting(), "reason": ""}
        status, reason = result.get("status") or "", result.get("reason") or ""
        if status == "held" and reason in contracts.RETRY_REASONS:
            # 电脑还没报这家的账套 / 主档还在读 / 没有电脑能写：任务排着等电脑（共用层 WAITING_FOR_CC），电脑那边好了再交（11-10）
            from pearnly_core.express_operator.tasks import WAITING_FOR_CC

            status = WAITING_FOR_CC
        return {"doc_id": doc_id, "status": status, "reason": reason,
                **({"computer": result["computer"]} if result.get("computer") else {})}


    # 一张单数据读坏只坏它自己（12-04 真机：一张数量是 abc 的旧单让整次开始失败）；途中点了停止，后面的不再交；同一张票不会两个任务
    # 同时交出两张
    return in_turn.hand(company, doc_ids, batch, one, "erp.operator.submit")


def _reaches(doctype, name, device) -> bool:
    """这台电脑此刻还能写停着的那件写的那份账套（同交单时钉电脑的判定，`jobs.pin`）。停着的那件早先已经放掉的（点过【作废】、
    上一次没到电脑上）没有要保的，交单时自己钉、钉不到那台就停下。"""
    job = jobs.find_by_name(frappe.db.get_value(doctype, name, "ledger_job") or "")
    return not job or jobs.pin(frappe.session.user, job["book_key"], chosen=device) == device


def left_empty(company, doc_ids) -> dict:
    """这几张里代录在 Express 留下空单头的（共用层 ``express_operator.left_empty``）：看单据当前那件写账件的回执，电脑是最后领它的那台。"""
    from pearnly_core.express_operator import left_empty as shared
    from pearnly_erp_portal.express import precheck as write_precheck

    out = {}
    for doc_id in doc_ids:
        if str(doc_id).startswith(INTAKE + ":"):
            row = _intake(company, doc_id)  # loop-query: 一张补问卡上的几张
            target = _submitted(row) if row else None
        else:
            target = _target(company, doc_id)  # loop-query: 同上
        row, meta = write_precheck.operator_job(*target) if target else (None, {})  # loop-query: 同上
        found = shared.of_receipt(meta) if row else {}
        device = str((row or {}).get("last_device") or (row or {}).get("written_by_device") or (row or {}).get("route_device") or "")
        if found and device:
            out[doc_id] = {**found, "computer": device}
    return out


def withdraw(company, doc_ids, task="") -> dict:
    """代录任务点了停止（共用层 `express_operator.tasks._withdraw`）：这几张还没被电脑领走的写账件撤掉，单据停在「已停止」（同 CC 桌面版
    停止后没录的单），每分钟那一轮不再交它（代录、直写都不交）。电脑正在录的记下要撤：这一轮没写成就不再派，写成了照实记。
    电脑领走后没了回执、还排着等它核的转成结果不明，不再派；已有结论的不动。撤的那一段与直写「撤回」同一份（`withdraw.pull_back`）。

    ``task``：点停止的任务；写账件是别的任务交的不撤（`withdraw.pull_back`）。

    一次可能是没轮到交的几百张（D-176）：没有写账件的一次标下来（:func:`_mark_stopped`），有写账件的才逐张锁。"""
    from pearnly_core.express_operator.tasks import STOPPED_REASON
    from pearnly_erp_portal.express import withdraw as withdrawing

    out, targets = {}, {}
    for doc_id in doc_ids:
        if str(doc_id).startswith(INTAKE + ":"):
            row = _intake(company, doc_id)  # loop-query: 一个任务里没定下来的几张
            target = _submitted(row) if row else None
            if row and not target:
                out[doc_id] = "withdrawn"  # 还没提交成单据：没有写账件
                continue
        else:
            target = _target(company, doc_id)  # loop-query: 同上
        if not target:
            continue
        targets[doc_id] = target
    marked = _mark_stopped(company, set(targets.values()), STOPPED_REASON)
    for doc_id, target in targets.items():
        # loop-query: 只有写账件还在的那几张
        out[doc_id] = marked.get(target) or withdrawing.pull_back(*target, STOPPED_REASON, operator=True, task=task)
    return out


def _mark_stopped(company, targets, reason) -> dict:
    """停止代录时没有写账件的那些 → ``{(doctype, 名): withdrawn / settled}``；有写账件的、这一刻刚排上件的不在里面，由调用方逐张撤。

    会自己写的（排队中、停在 `contracts.POLL_REASONS`，与仓没对应的——主档认到同名仓就自动重排，`push.requeue_unmapped`）一条语句标成已停止：
    不标的话电脑一好每分钟那一轮就按直写写出去。本来就不会自己写的（要人选、票面合计对不上……）原样留着：题目和原因抹掉的话，单据页上就没有出口了。已作废的不标。"""
    from pearnly_erp_portal.express import pending

    out, changed = {}, False
    for doctype in {target[0] for target in targets}:
        rows = frappe.get_all(doctype, filters={"name": ["in", [name for kind, name in targets if kind == doctype]]},  # bounded: 一个任务的单  # loop-query: 几种单据各一次
                              fields=["name", "status", "ledger_state", "ledger_reason", "ledger_job"], limit_page_length=0)
        idle = [row for row in rows if not row.ledger_job]
        waits = (*contracts.POLL_REASONS, contracts.WAREHOUSE_UNMAPPED)
        itself = {row.name for row in idle if row.status == push.ready(doctype) and (
            row.ledger_state == contracts.QUEUED or row.ledger_state == contracts.HELD and (row.ledger_reason or "") in waits)}
        for state in ({"ledger_state": contracts.QUEUED}, {"ledger_state": contracts.HELD, "ledger_reason": ["in", list(waits)]}):
            if itself:  # 条件按库里此刻的值再核一遍：刚排上件、刚被人处理、刚作废的改不到
                frappe.db.set_value(doctype, {"name": ["in", sorted(itself)], "status": push.ready(doctype), "ledger_job": ["is", "not set"], **state},  # overwrite-ok: 语句自己带着状态、写账件、作废三个条件，不照先前读到的值写  # loop-query: 每种单据两条
                                    {"ledger_state": contracts.HELD, "ledger_reason": reason, "ledger_needed": None}, update_modified=False)
        done = set(frappe.get_all(doctype, filters={"name": ["in", sorted(itself)], "ledger_state": contracts.HELD, "ledger_reason": reason},  # bounded: 上面那几张  # loop-query: 同上
                                  pluck="name", limit_page_length=0)) if itself else set()
        for name in done:
            pending.line_changed(doctype, name, {"ledger_state": contracts.HELD, "ledger_reason": reason})  # LINE 上有人在等这张的结果
        changed = changed or bool(done)
        for row in idle:
            if row.name in done or row.name not in itself:
                out[(doctype, row.name)] = "withdrawn" if row.ledger_state in (None, "", *contracts.OPEN_STATES) else "settled"
    if changed:
        from pearnly_erp_portal.masters import cc_service

        cc_service.announce(company, part="pending")
    return out


def withdraw_cloud() -> list:
    """上线迁移（12-22 代录不含云端）：写到云端 Express 账套、还没有电脑领走的代录件撤掉，单据停在「已停止」（同 :func:`withdraw`，每分钟
    那一轮不交它，人点了才直写）。领走了的、结果不明的不动。回撤回的那几张的代录编号（``P:`` / ``S:`` / ``I:``）。"""
    from pearnly_core.cc_desktop import books
    from pearnly_core.cc_desktop.wire import link_contracts
    from pearnly_core.express_operator.tasks import STOPPED_REASON

    prefixes, out = {doctype: prefix for prefix, (doctype, _capability) in KINDS.items()}, []
    for found in frappe.get_all(jobs.JOB,  # bounded: 只在上线迁移跑一次，那一刻排着的代录件
                                filters={"status": "queued", "request_key": ["like", push.OPERATOR_KEY + "%"]},
                                fields=["name", "book_key", "reason", "source_doctype", "source_name"], limit_page_length=0):
        if found.reason == jobs.LOST or found.source_doctype not in prefixes:
            continue
        book = books.find(found.book_key)  # loop-query: 只有上线时排着的那几件
        if not book or book["source"] != link_contracts.SOURCE_CLOUD:
            continue
        if frappe.db.get_value(jobs.JOB, found.name, "status", for_update=True) != "queued":  # loop-query: 同上，先锁写账件再动单据
            continue
        jobs.cancel(found.name, STOPPED_REASON)
        push._set(found.source_doctype, found.source_name, {"ledger_state": contracts.HELD, "ledger_job": None,
                                                            "ledger_reason": STOPPED_REASON, "ledger_needed": None})
        out += [f"{prefixes[found.source_doctype]}:{found.source_name}", *intake_ids(found.source_doctype, found.source_name)]
    return out


def waiting_targets() -> set:
    """代录任务里等电脑的单对应的 ERP 单据 ``{(doctype, 名)}``：每分钟那一轮（`push.poll`）不按直写重试它们（归代录）。
    收单记录（``I:``）按它提交出的单据认。"""
    from pearnly_core.express_operator import tasks

    out = set()
    for item in tasks.waiting_documents():
        prefix, _sep, name = str(item["doc_id"]).partition(":")
        if prefix in KINDS and name:
            out.add((KINDS[prefix][0], name))
        elif prefix == INTAKE and name:
            from pearnly_erp_portal.integrations import intake as chat_intake

            row = frappe.db.get_value(chat_intake.DOCTYPE, name, ["purchase", "sales_document", "direction"], as_dict=True)
            found = _submitted(row) if row else None
            if found:
                out.add(found)
    return out


def _intake_twin(company, doc_id, mates=()) -> dict:
    """还没提交的收单记录在交单这一刻是不是已写进 Express 的那张票（同 :func:`written_twin`）；已提交的、认不出的回空。"""
    import json

    from pearnly_erp_portal.integrations import intake as chat_intake

    row = _intake(company, doc_id)
    if row is None or _submitted(row) or row.status != chat_intake.READY:
        return {}
    raw = frappe.db.get_value(chat_intake.DOCTYPE, row.name, "result")
    result = json.loads(raw) if isinstance(raw, str) and raw else {}
    return written_twin(company, row.direction, result,
                        lambda: chat_intake.totals(frappe.get_doc(chat_intake.DOCTYPE, row.name), result).get("grand_total"),
                        itself=_bills_of(company, mates))


def written(company, doc_ids, mates=None) -> list:
    """这几张里同一张票已写进 Express 的（预检 ``written`` 那一项单独问，判据同 :func:`_intake_twin`）：``[{doc_id, ref, docnum}]``。
    还没提交的收单记录与已经是采购单的都看；自己上次结果不明的不看（先问那一张写没写进去）。只读。"""
    out = []
    for doc_id in doc_ids:
        intake = _intake(company, doc_id) if str(doc_id).startswith(INTAKE + ":") else None  # loop-query: 逐张按票号查一次，一次引导最多 200 张
        bill = _submitted(intake) if intake else _target(company, doc_id)  # loop-query: 同上
        job = jobs.find_by_name(frappe.db.get_value(*bill, "ledger_job") or "") if bill else None  # loop-query: 同上
        besides = (mates or {}).get(doc_id) or ()
        twin = _intake_twin(company, doc_id, besides) if intake and not bill else _bill_twin(company, *bill, besides) if bill and not (job and jobs.unknown(job)) else {}  # loop-query: 同上
        if twin:
            out.append({"doc_id": doc_id, "ref": twin["ref"], "docnum": twin["docnum"], **_because(twin)})
    return out


def _submit_intake(company, doc_id, answers=None, task=""):
    """开录时把收单记录提交成 ERP 单据（网页同一个入账函数，请求号按记录固定、只入一次），回 ``(doctype, 名, 其余答案)`` 交代录；
    开始前卡片对这条记录答的先写回记录（:func:`apply_intake_answers`），还有定不了的行不提交；提交不了回这一张的结果行（原因原样）。"""
    import json

    from pearnly_erp_portal.integrations import intake as chat_intake

    row = _intake(company, doc_id)
    if row is None:
        return {"doc_id": doc_id, "status": "not_permitted", "reason": ""}
    rest = answers or []
    if not _submitted(row):
        try:
            rest = apply_intake_answers(company, row.name, answers)
            record = frappe.db.get_value(chat_intake.DOCTYPE, row.name, ["line_choices", "result", "direction", "source", "session_id"],
                                         as_dict=True)
            chosen = json.loads(record.line_choices or "null") or {}
            if any(line and not line.get("decided") for line in chosen.get("lines") or []):
                frappe.db.commit()
                return {"doc_id": doc_id, "status": "failed", "reason": _(UNDECIDED_LINES_TEXT)}
            if _warehouse_missing(company, chosen):
                frappe.db.commit()
                return {"doc_id": doc_id, "status": "failed", "reason": _(NO_WAREHOUSE_TEXT)}
            if not settle_payment(company, row.name, record):
                frappe.db.commit()
                return {"doc_id": doc_id, "status": "failed", "reason": _(NO_PAYMENT_TEXT)}
            if unit_left(company, frappe.get_doc(chat_intake.DOCTYPE, row.name)):
                frappe.db.commit()
                return {"doc_id": doc_id, "status": "failed", "reason": contracts.CHOICE + ":unit"}   # 要人选：对话里当场出补问卡
            # 开始前卡片答的（行的选择、付款）先落库：下面建单撞等锁回滚时不连带丢掉——之后叫醒再交不带答案（`tasks.settle`）
            frappe.db.commit()
            from pearnly_erp_portal.express import conversation

            # 提交出的单不排提交后的后台直写准备：下面 `submit` 紧接着按任务交代录（11-30 真机：后台那件抢先、对话外按日期选账套）；
            # 按任务会话取本对话账套记在单上（`push.queue`，后台 `_resubmit` 里没有对话也取得到）
            with conversation.for_task(task), conversation.operator_handing_in():
                chat_intake.submit_chat(row.name)
        except Exception as error:
            if _busy(error):
                # 建单取号撞上等锁超时（1205，排在别人的建单后面）或冲突：这张照「等电脑」排着，每分钟那一轮叫醒任务再交（12-03 ⑥）
                frappe.db.rollback()
                frappe.clear_messages()
                return {"doc_id": doc_id, "status": _waiting(), "reason": ""}
            if not isinstance(error, (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError)):
                raise
            frappe.db.rollback()
            frappe.clear_messages()
            return {"doc_id": doc_id, "status": "failed", "reason": str(error)[:300]}
        row = _intake(company, doc_id)
    done = _submitted(row) if row else None
    return (*done, rest) if done else None


def _partial_docnums(halves: dict) -> dict:
    """写账件回执里代录留下的半截单号（``meta.operator.partial``，原因 partial_saved）与作废掉的（`left_empty.reported`）：
    ``{行号: 写账件}`` → ``{行号: {"docnum", "left"?}}``，一次按名单取回（不在循环里逐行查）。"""
    import json

    from pearnly_core.cc_desktop.documents import JOB
    from pearnly_core.express_operator import left_empty as shared, written_book
    from pearnly_core.express_rules.push.common import operator_left_docnum

    names = list(set(halves.values()))
    rows = frappe.get_all(JOB, filters={"name": ["in", names]}, fields=["name", "status", "meta_json"], limit_page_length=len(names))
    metas, stopped = {}, {row.name for row in rows if row.status == "manual"}
    for row in rows:
        try:
            metas[row.name] = json.loads(row.meta_json or "{}")
        except (TypeError, ValueError):
            metas[row.name] = {}
    found = {}
    for index, job in halves.items():
        left = shared.reported(metas.get(job)) if job in stopped else {}
        wrote = written_book.told(metas.get(job))   # 录进了另一本的（D-252）
        found[index] = {"docnum": operator_left_docnum(metas.get(job)), **({"left": left} if left else {}), **({"elsewhere": wrote} if wrote else {})}
    return found


def status(company, doc_ids) -> list:
    """CC 重启后恢复出来的任务，以站点为准收尾（共用层 ``status``）：按单据的 Express 写账状态——已写入 → 已入账（带单号）、
    排着写账件 → 仍在队列、停住 / 失败 / 对不上 → 未完成（带原因）、没排或已撤回、人标了手工处理 → 已取消；不是这家公司、
    本人没权限的 → unknown。"""
    out, halves, queued = [], {}, {}
    for doc_id in doc_ids:
        if str(doc_id).startswith(INTAKE + ":"):
            found = _intake(company, doc_id)
            target = _submitted(found) if found else None
            if found and not target:  # 还没提交、没交代录：单号、对方按识别出的
                from pearnly_erp_portal.integrations import intake as chat_intake

                read = next((r for r in chat_intake.chat_records([found.name]) if r["record"] == found.name), {})
                out.append({"doc_id": doc_id, "state": "cancelled", "docnum": "", "reason": "",
                            "ref": str(read.get("doc_no") or ""), "party": str(read.get("party") or "")})
                continue
        else:
            target = _target(company, doc_id)
        row = frappe.db.get_value(target[0], target[1], ["ledger_state", "ledger_docnum", "ledger_reason", "ledger_job",
                                                         "system_no", PARTY_FIELD[target[0]]],
                                  as_dict=True) if target else None
        if not row:
            out.append({"doc_id": doc_id, "state": "unknown", "docnum": "", "reason": ""})
            continue
        if row.ledger_state == contracts.WRITTEN:
            state = "saved"
        elif row.ledger_state == contracts.QUEUED and row.ledger_job:
            state = "queued"
        elif row.ledger_state in (contracts.HELD, contracts.FAILED, contracts.MISMATCH):
            state = "not_done"
        else:
            state = "cancelled"
        reason = (row.ledger_reason or "") if state == "not_done" else ""
        if reason == jobs.LOST:
            # 结果不明：原来那台核不了的换成问人的码（页面给「没有入账 / 已入账」，同 Cowork）；正等着它核的照「录入中」
            found = (jobs.find_by_name(row.ledger_job) or {}).get("outlet") if row.ledger_job else ""  # loop-query: 停在结果不明的几张
            reason = push.UNKNOWN_ASK if found == unknown_rules.ASK else reason
            state = "queued" if found == unknown_rules.CHECKING else state
        # 单号与对方一起回（同 Cowork）：CC 重启后页面没有这一页的资料清单，靠它把单据写成「单号 · 对方」
        # 未完成的单：代录保存途中停住、Express 里留下的半截单号（回执 meta.operator.partial），只多显示这个单号
        docnum = (row.ledger_docnum or "") if state == "saved" else ""
        if state == "not_done" and row.ledger_job:
            halves[len(out)] = row.ledger_job  # 半截单号：循环外按名单一次取回写账件的回执
        if state == "queued":
            queued[len(out)] = row.ledger_job
        out.append({"doc_id": doc_id, "state": state, "docnum": docnum,
                    "reason": reason if state == "not_done" else "",
                    "ref": str(getattr(row, "system_no", None) or target[1]),
                    "party": str(getattr(row, PARTY_FIELD[target[0]], None) or "")})
    if halves:
        for index, told in _partial_docnums(halves).items():
            out[index].update(told)
    if queued:
        waits = jobs.held_by_many(queued.values())
        names = {holder: _named(company, holder) for holder in set(waits.values()) if holder}  # loop-query: 挡着的单一本账套最多一张（排头），一家公司只有几本
        for index, job in queued.items():
            if job in waits:
                blocker = names.get(waits[job]) or {}
                out[index].update(waiting="held_before" if blocker else "account_busy", **({"blocked_by": blocker} if blocker else {}))
    return out


def _named(company, doc_id) -> dict:
    """排着的单在等的那张（代录停在半路、Express 留着等人）：``{doc_id, ref, party}``；不是这家公司的、本人没权限看的不说是哪张，回空。"""
    if str(doc_id).startswith(INTAKE + ":"):
        found = _intake(company, doc_id)
        target = _submitted(found) if found else None
    else:
        target = _target(company, doc_id)
    row = frappe.db.get_value(target[0], target[1], ["system_no", PARTY_FIELD[target[0]]], as_dict=True) if target else None
    if not row:
        return {}
    return {"doc_id": doc_id, "ref": str(getattr(row, "system_no", None) or target[1]),
            "party": str(getattr(row, PARTY_FIELD[target[0]], None) or "")}
