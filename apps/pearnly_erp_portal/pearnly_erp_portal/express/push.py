"""ERP 采购 / 销售单写进 Express（CC 桌面版直连 ERP，ADR-025），并把结果（Express 单号、停下的原因）记回 ERP 单据。

所有入口（网页手录、网页拍照、LINE 拍照）都汇到 `sales.entry.post` / `purchasing.entry.post`，提交前调 :func:`queue`：这张单该写
（是真进货 / 真销售，本公司的账套有 CC 桌面版报过）就标「排队中」，事务提交后在后台准备（:func:`send`）：选账套、按共用写账规则
备好载荷（`prepare`），交进共用机器通道的写账队列（`pearnly_core.cc_desktop.jobs`，录入人 = 开这张单的人）。之后由电脑领、写、
回报；每次状态变了，共用通道在同一事务里交回 :func:`job_changed`，单据上记 Express 单号或原因（HTTP 成功、交进队列都不算写入）。

停下的单（要人选的、没有账套、没有电脑能写、主档还在读）记原因；会自己好的与没有账套的（`contracts.POLL_REASONS`）每分钟再准备一次
（:func:`poll`），要人选的在单据上选一次（`api.answer`）后再准备。ERP 自己的库存照旧按单过账，写进 Express 后由主档同步对齐。

写不写只有一条判据（主会话 11-01）：公司勾着「接 Express」、有「接上时刻」（:func:`linked_at`，第一次主档同步落库时记，断开清空），
且单据开始时刻（:func:`started`：盘点 = 开盘点，其余 = 建单，采购「修改」出的新单沿原单）不早于它。不看此刻 CC 桌面版报没报账套：
提交时正好没报的照排，停在「没有账套」每分钟再试。断开优先：断开时这家公司还没写进去的单撤掉、标「已断开」（:func:`detach`）。
"""
import json
import time

import frappe
from frappe import _
from frappe.utils import now_datetime

from pearnly_core.cc_desktop import books, devices, jobs
from pearnly_core.cc_desktop.wire import ack_rules, link_contracts, unknown_rules
from pearnly_core.desk import equal_rows, text_search
from pearnly_core.transaction import conflicts
from pearnly_core.express_rules.contracts import pos as pos_contract
from pearnly_core.express_rules.push import book_questions, choices as choice_rules, credit_days, desktop_units, line_basis, pack_lines

from pearnly_erp_portal.express import book_codes, book_match, choices, code_holders, contracts, conversation, facts, item_codes, own_book, pos_day, prepare, printed, stock_entry, stock_keep, target
from pearnly_erp_portal.masters import company as companies, document_department
from pearnly_erp_portal import mrerp
from pearnly_erp_portal.mrerp import contracts as mrerp_contracts, push as mrerp_push
from pearnly_erp_portal.products import rewritten, ticket_units

SALES = "ERP Sales Document"
PURCHASE = "Purchase Document"
STOCK = stock_entry.DOCTYPE  # 出入库单 / 盘点调整（载荷 6，出入库第一期 B 段）
POS_DAY = pos_day.DOCTYPE  # 收银日汇总（载荷 3 的 POS 日汇总现销，B3a）
COUNT = stock_entry.COUNT_DOCTYPE  # 已过账的盘点：整份轧差写一张盘点调整 TK（载荷 6，验收 10-25）
DIRECTIONS = {SALES: "sales", PURCHASE: "purchase", STOCK: "stock", POS_DAY: "sales", COUNT: "stock"}
READY = {COUNT: "Posted"}  # 单据「可以写了」的状态（其余是 submitted）


def ready(doctype) -> str:
    return READY.get(doctype, "submitted")
POLL_MAX = 100  # 改状态的整批重排（:func:`detach`、:func:`requeue_unmapped`）一批取几张，取到空为止
# 每分钟那一轮（:func:`poll`）最多做这么久：定时任务的默认时限是 300 秒，超了整轮被杀、代录叫醒与 MR.ERP 巡检都不跑。做不完的
# 下一轮从停下的地方接着（:func:`_retry`），不是每轮都从最旧的开始
POLL_SECONDS = 120
REJUDGE_SECONDS = 10  # 名单变化时当场重判（:func:`rejudge_no_book`，在报名单的那次请求里）最多做这么久，剩下的归下一分钟那一轮
COMPANY = "ERP Company"
MATCHED = "party_matched"  # 表单入参里的对方档是系统按票面税号自动挂的，不是人选的（`integrations.intake.build_payload`，D-140）


def _company(name):
    return frappe.db.get_value(COMPANY, name, ["name", "company_name", "tax_id", "branch"], as_dict=True) if name else None


def connected(company) -> bool:
    """CC 桌面版报过这家公司（税号 + 分店）的账套（不看公司上的「接 Express」）。"""
    row = _company(company)
    return bool(row and contracts.tax13(row.tax_id) and books.for_company(row.tax_id, row.branch))


def source(company) -> str:
    """这家公司的账套由哪种 Express 报来（``books`` 每份的 ``source``）：全是云端才是 ``cloud``，否则 ``local``。
    公司页「本地 Express / 云端 Express」一节的标题按它。"""
    row = _company(company)
    found = books.for_company(row.tax_id, row.branch) if row and contracts.tax13(row.tax_id) else []
    cloud = bool(found) and all(book["source"] == link_contracts.SOURCE_CLOUD for book in found)
    return link_contracts.SOURCE_CLOUD if cloud else link_contracts.SOURCE_LOCAL


def linked(company) -> bool:
    """这家公司此刻接着 Express：公司勾了「接 Express」（用户 10-29）且已连上。同步、建仓、期初、页面开关按它；单据写不写按
    :func:`started_linked`。"""
    return bool(company and frappe.db.get_value("ERP Company", company, "express_enabled") and connected(company))


def enabled(company) -> bool:
    return bool(company and frappe.db.get_value(COMPANY, company, "express_enabled"))


def linked_at(company):
    """这家公司的「接上时刻」：勾着「接 Express」，且第一次主档同步落了库（`masters.apply`）或人先选定了账套（:func:`link_now`）才有；
    断开 / 取消勾选清空、重新接上重记。"""
    row = frappe.db.get_value(COMPANY, company, ["express_enabled", "express_linked_at"], as_dict=True) if company else None
    return frappe.utils.get_datetime(row.express_linked_at) if row and row.express_enabled and row.express_linked_at else None


QUEUED_AT = "ledger_queued_at"  # 排上写 Express 的时刻，只在 :func:`queue` 记
QUEUED_DOCTYPES = (PURCHASE, SALES, STOCK, COUNT)  # 有这一栏的单据（收银日汇总不看开始时刻）
AMEND_DEPTH = 50  # 采购「修改」链最多往回找几张（正常只有几张；防坏数据成环）


def started(doctype, name):
    """单据的开始时刻：建单（含草稿）的时刻，盘点是开盘点的时刻；采购「修改」出的新单沿 ``corrected_from`` 取最早那张的。这张或链上哪张排过
    写账（``ledger_queued_at``），按最近那次排上的时刻：接上时刻可能就是它提交时记的、晚于它建单（:func:`link_now`），它和「修改」出的新单
    照写；断开前排的早于重新接上的时刻，照旧不写（12-30 D-268）。"""
    fields = ["creation", *([QUEUED_AT] if doctype in QUEUED_DOCTYPES else []), *(["corrected_from"] if doctype == PURCHASE else [])]
    row = frappe.db.get_value(doctype, name, fields, as_dict=True) if name else None
    seen, queued = {name}, [row.get(QUEUED_AT)] if row else []
    while row and doctype == PURCHASE and row.corrected_from and row.corrected_from not in seen and len(seen) < AMEND_DEPTH:
        seen.add(row.corrected_from)
        row = frappe.db.get_value(doctype, row.corrected_from, fields, as_dict=True) or row
        queued.append(row.get(QUEUED_AT))
    at = max((frappe.utils.get_datetime(moment) for moment in queued if moment), default=None)
    return at or (frappe.utils.get_datetime(row.creation) if row and row.creation else None)


def counts_from(company, at) -> bool:
    """``at`` 开始的单这家公司写不写进 Express：勾着且接上了、开始时刻不早于接上时刻。在此刻这段已选好账套的 CC 对话 / 代录里开始的单也写，
    不看接上时刻（12-30 D-268：主档还没落过库就没有接上时刻，原来单建了、不排写账，代录只报失败，不说原因）。"""
    if not at or not enabled(company):
        return False
    at, since = frappe.utils.get_datetime(at), linked_at(company)
    if since is not None and at >= since:
        return True
    begun = conversation.began(_company(company))
    return bool(begun) and at >= frappe.utils.get_datetime(begun)


def link_now(company) -> None:
    """人为这家公司选定了账套（公司页 `masters.choose_book`、LINE `book_choice.choose`、CC 对话 `cc_projects.remember_ledger`），或在选好账套的对话里建了单（:func:`queue`）：从此刻
    起算接上，不等主档第一次落库——那要等电脑读完、同期几本时还要先选现用的，这期间建的单永远不写（D-268）。记的总是此刻，不拨回到那张单
    开始的时候：以前的收银小票会跟着补写进账本。已接上的、没勾「接 Express」的不动。顺手排一次主档同步。和调用方同一次提交。"""
    if not enabled(company) or linked_at(company) is not None:
        return
    from pearnly_erp_portal.express import masters

    now = frappe.utils.now_datetime()
    # overwrite-ok: 只在还没有接上时刻时写，别人（主档落库、另一张单）先写了的不动
    frappe.db.set_value(COMPANY, {"name": company, "express_enabled": 1, "express_linked_at": ["is", "not set"]},
                        {"express_linked_at": now, "express_pos_from": str(now)[:10]}, update_modified=False)
    masters.queue(company)


def started_linked(doctype, name, company=None) -> bool:
    """这张单开始时这家公司已接上 Express（:func:`counts_from`）：各入口写不写、随单建的主档归不归这家公司都按它。"""
    company = company or company_of(doctype, name)
    return counts_from(company, started(doctype, name))


def owner(company, at):
    """随单 / 盘点里新建的客户、供应商、商品归哪家公司：单据开始时已接上的归这家（写进去后挂码），否则是各家共用的本地档。"""
    return company if company and counts_from(company, at or frappe.utils.now_datetime()) else None


def remember_picked_party(doctype, name) -> bool:
    """网页表单 / LINE 编辑页提交时人在客户 / 供应商栏选的档（`masters.selection.require_pick` 多档时必选）：这个税号在这家公司有几个档时，
    按这张票自己的键（`choices.party_document_subject`，写账准备同一个票面）记成这张票的答案。写账规则在几个档时不认单上挂的码
    （旧单可能是旧规则自动挂的，12-14），只认这张票的答案。只有一个档时，存下的单看不出是人选的还是系统自动挂的：票面税号与选的档不同、
    或这一家以前答过别的（「新建」或另一个档）时也记下，免得推送时不照这次选的（D-139 / D-140）。其余只有一个档、没接账本、单据不合形状、
    没挂码都不记。"""
    from pearnly_erp_portal.masters.selection import several_by_tax

    company, direction, fields, book, here = _face_in(doctype, name)
    if book and not here:
        return False  # 要写的那本此刻不在：档上的编码是不是它里面的核不了，等它回来再问（D-289）
    code = str(fields.get("party_code") or "").strip()
    side, kind = ("buyer", "customer") if direction == "sales" else ("seller", "supplier")
    tax, name = fields.get(f"{side}_tax"), str(fields.get(f"{side}_name") or "")
    if not code or not (several_by_tax(kind, tax, company=company) or choice_rules.other_tax(tax, fields.get("party_code_tax"))
                        or choices.chosen(company, "party", choice_rules.party_subject(direction, tax, fields.get(f"{side}_branch"), name), book)
                        not in ("", code)):
        return False
    choices.remember(company, "party", choice_rules.party_document_subject(fields, direction), code,  # overwrite-ok: 人刚在表单里选的档就是这张票的答案，以它为准
                     str(fields.get(f"{side}_name") or ""), book=book)
    return True


def keep_attached_party(doctype, name) -> bool:
    """上线迁移（12-27 D-139 / D-140）：以前提交、还没写成的单没有记下对方是不是人选的，照上线前那样用单上挂着的那个，不被这一家更早的答案或票面
    税号改掉。同税号几个档的不补（12-14 起每张都要人选）；接过 MR.ERP 的公司不补（换过账本，编码可能已是另一家，要重新判）。回补记了没有。"""
    from pearnly_erp_portal.masters.selection import several_by_tax

    company, direction, fields, book = _face(doctype, name)
    if not fields or frappe.db.get_value(COMPANY, company, "mrerp_connection"):
        return False
    side, kind = ("buyer", "customer") if direction == "sales" else ("seller", "supplier")
    if several_by_tax(kind, fields.get(f"{side}_tax"), company=company) \
            or choices.chosen(company, "party", choice_rules.party_document_subject(fields, direction), book):
        return False
    return remember_picked_party(doctype, name)


def _face(doctype, name) -> tuple:
    """:func:`_face_in` 的前四项。"""
    return _face_in(doctype, name)[:4]


def _face_in(doctype, name) -> tuple:
    """存下的发票类单据按写账准备看到的票面 ``(公司, 方向, fields, 写进哪一本, 那本此刻在不在)``（末两项是 `book_match.answer_book`，前一个即 `choices` 的 ``book``）；没接账本（Express、MR.ERP）、单据不合形状回空票面（记不下只是写账时再问一次，
    不挡提交；不合形状的单写账准备另报原因）。"""
    company = frappe.db.get_value(doctype, name, "company") if doctype in (SALES, PURCHASE) else None
    if not enabled(company) and not mrerp_push.handles(company):
        return company, "", {}, "", False
    try:
        doc = contracts.checked(document(doctype, name))
    except Exception:  # noqa: BLE001 — 见上
        frappe.clear_messages()
        return company, "", {}, "", False
    from pearnly_erp_portal.express import book_match

    return (company, doc["direction"], contracts.pages(doc)[0]["fields"],
            *book_match.answer_book(company, doc["date"], recorded=doc.get(contracts.CONVERSATION_BOOK) or ""))


def carry_party_answer(intake, doctype, name) -> bool:
    """收单提交成单据的那一刻（同一个事务、排写账之前）：LINE / CC 里答过的「同税号几个对方档选哪个」从收单的键转记到这张单自己的键上
    （票面税号、名称没改才是同一题）。提交前的答案按收单记（`operator.intake_payload`），单据按我方单号记。回转记了没有。"""
    company, direction, fields, book = _face(doctype, name)
    if not fields:
        return False
    value = choices.chosen(company, "party", choice_rules.party_document_subject({**fields, "ticket_key": intake}, direction), book)
    if not value:
        return False
    side = "buyer" if direction == "sales" else "seller"
    asked = choice_rules.party_document_subject({**fields, "ticket_key": intake}, direction)
    choices.remember(company, "party", choice_rules.party_document_subject(fields, direction), value,  # overwrite-ok: 同一张票的同一个答案，换成单据的键
                     choices.labels_of(company, "party", [asked], book).get(("party", asked)) or str(fields.get(f"{side}_name") or ""), book=book)
    return True


def carry_cost_answers(intake, doctype, name) -> int:
    """同 :func:`carry_party_answer`：CC 开始前答过的出库成本（`line_basis`，只管这一张）从收单的键转记到这张销售单自己的键上。回转了几条。"""
    company, _direction, fields, book = _face(doctype, name) if doctype == SALES else (None, "", {}, "")
    ticket = str(fields.get("ticket_key") or "")
    if not ticket:
        return 0
    before = line_basis.cost_prefix(intake)
    found = choices.chosen_many(company, line_basis.COST, choices.under(company, line_basis.COST, before, book), book)
    for subject, value in found.items():
        choices.remember(company, line_basis.COST, line_basis.cost_prefix(ticket) + subject[len(before):], value, book=book)  # overwrite-ok: 同一张票的同一个答案，换成单据的键
    return len(found)


PARTY_FACE = {PURCHASE: ("supplier_name", "tax_id"), SALES: ("customer_name", "tax_id")}


def answered_party(doc):
    """这条收单上答过的对方档 → ERP 客户 / 供应商档名（网页编辑页打开时填进那一栏，不让人再选一遍）；没答、选了「新建」、这家公司没有
    挂这个码的档回空。"""
    from pearnly_erp_portal.express import book_match, operator
    from pearnly_erp_portal.masters import access as master_access

    doctype, master = (PURCHASE, "ERP Supplier") if doc.direction == "purchase" else (SALES, "ERP Customer")
    if not enabled(doc.company):
        return ""
    try:
        face = contracts.checked(form_document(doctype, operator.intake_payload(doc), doc.company))
    except Exception:  # noqa: BLE001 — 认不出只是照旧留空让人选（网页照样必填）
        frappe.clear_messages()
        return ""
    fields = contracts.pages(face)[0]["fields"]
    book = book_match.answer_key(doc.company, face["date"], str(getattr(doc, "session_id", None) or ""))
    code = choices.chosen(doc.company, "party", choice_rules.party_document_subject(fields, face["direction"]), book)
    if not code or code == choice_rules.NEW:
        return ""
    found = equal_rows.rows(master, "express_code", code, {master_access.OWNER: doc.company, "is_active": 1}, ["name", *PARTY_FACE[doctype]])
    if len(found) > 1:   # 几本账套里同一个编码是不同的家（D-257）：答的时候存的名称是哪一家就是哪一家，对不上照旧留空让人选
        subject = choice_rules.party_document_subject(fields, face["direction"])
        label = choices.labels_of(doc.company, "party", [subject], book).get(("party", subject))
        found = [row for row in found if label and book_codes.same_party(label, "", {"code": code, "name": row.get(PARTY_FACE[doctype][0])})]
    return found[0]["name"] if found else ""


def requeue_several(doctype, name) -> bool:
    """上线迁移（12-14 主会话：旧单不能按旧码静默写）：这张单已交进队列、还没领走（排队中 / 转人工），对方税号在这家公司有几个档
    （单上挂的码可能是旧规则自动挂的，分不出就重新问）：撤掉那件、标回「排队中、还没交」，下一分钟 :func:`poll` 按新规则重新准备，
    几个档时出题停下。电脑正在写的不动（领走的撤不了）。回撤了没有。"""
    from pearnly_erp_portal.masters.selection import several_by_tax

    row = frappe.db.get_value(doctype, name, ["company", "ledger_job"], as_dict=True) if doctype in (SALES, PURCHASE) else None
    if not row or not row.ledger_job:
        return False
    job = frappe.db.get_value(jobs.JOB, row.ledger_job, ["status", "reason"], as_dict=True) or {}
    if job.get("status") not in ("queued", "manual") or jobs.unknown(job):  # 结果不明的不换：可能已写进去，换一件就是第二张
        return False
    try:
        doc = contracts.checked(document(doctype, name))
    except Exception:  # noqa: BLE001 — 不合形状的单照旧（写账准备另报原因）
        frappe.clear_messages()
        return False
    fields = contracts.pages(doc)[0]["fields"]
    side, kind = ("buyer", "customer") if doc["direction"] == "sales" else ("seller", "supplier")
    if not str(fields.get("party_code") or "").strip() or not several_by_tax(kind, fields.get(f"{side}_tax"), company=row.company):
        return False
    jobs.cancel(row.ledger_job, "replaced")
    _set(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_job": None, "ledger_reason": ""})
    return True


def payment_changed(doctype, name) -> bool:
    """单据收付清 / 撤销了收付款（同一事务，`purchasing.entry.payment` / `sales.entry.payment`）：已排的写账件还是按原来的现 / 赊准备的，
    就撤掉它、按单据现状重新准备（12-23：排队后点了收款，写进 Express 的还是赊销）。电脑领走的（正在写、结果不明）、写进去的、归代录的
    不动；部分收付照旧整张记赊。回重排了没有。"""
    row = frappe.db.get_value(doctype, name, ["ledger_state", "ledger_job", "payment_status"], as_dict=True, for_update=True)
    if not row or not row.ledger_job or row.ledger_state not in contracts.OPEN_STATES or operator_owned(doctype, name):
        return False
    job = frappe.db.get_value(jobs.JOB, row.ledger_job, ["status", "reason", "payload"], as_dict=True, for_update=True)
    if not job or job.status not in ("queued", "manual") or job.reason == jobs.LOST:
        return False
    written = PAYMENT_OF.get(str(json.loads(job.payload or "{}").get("doctype") or ""))
    if not written or (written == "cash") == (row.payment_status == "paid"):
        return False
    jobs.cancel(row.ledger_job, "replaced")
    _set(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_job": None, "ledger_reason": "", "ledger_needed": None})
    frappe.enqueue("pearnly_erp_portal.express.push.send", queue="short", enqueue_after_commit=True, doctype=doctype, name=name)
    return True


PAYMENT_OF = {"HP": "cash", "RR": "credit", "HS": "cash", "IV": "credit"}  # 写账件的单据类型 → 现 / 赊


def company_of(doctype, name):
    """单据属于哪家公司：采购 / 销售单记在单上；出入库单按单头仓库的公司。"""
    if doctype in (STOCK, COUNT):
        return stock_entry.company_of(name, doctype)
    return frappe.db.get_value(doctype, name, "company")


def _eligible(doctype, doc) -> bool:
    if doc.get("status") != ready(doctype):
        return False
    if doctype == STOCK:
        kind_ok = stock_entry.eligible(doc)
    elif doctype in (POS_DAY, COUNT):
        kind_ok = True  # 收银日汇总只收接上之后卖的小票（`pos_day`）
    else:
        kinds = contracts.SALES_KINDS if doctype == SALES else contracts.PURCHASE_KINDS
        kind_ok = (doc.get("doc_kind") or "") in kinds
    return kind_ok and started_linked(doctype, doc.name, doc.get("company"))


def noted_book(doctype, name) -> str:
    """单上记着的本对话账套；网页「修改」对话里建的采购单出的新单（``corrected_from``，单据号不同、账本栏不随单复制）沿用原单记的。
    排写账、出题、记答案都问这里：新单提交那一刻还没排上，只看它自己会按日期挑到另一本，答案记在那本、单却写原来那本（12-30）。"""
    fields = ["ledger_book", "ledger_book_from"]
    row = frappe.db.get_value(doctype, name, [*fields, *(["corrected_from"] if doctype == PURCHASE else [])], as_dict=True) if name else None
    if not row:
        return ""
    return conversation.recorded(row) or (conversation.recorded(frappe.db.get_value(doctype, row.corrected_from, fields, as_dict=True))
                                          if row.get("corrected_from") else "")


def _fits(pin, doctype, name) -> bool:
    """本对话账套记不记在这张单上：系统自动摆上的、按这张的日期该用的不是它，就不记（D-315）——记了，之后不在对话里重试会当成人选的写进去。"""
    wanted = conversation.key_of(pin)
    return not isinstance(wanted, conversation.Placed) or wanted.fits(frappe.db.get_value(doctype, name, own_book.DATES[doctype]))


def queue(doctype, name):
    """提交事务里调（`post` 的 ``finalize`` 之后、提交之前）：该写（:func:`_eligible`）就标「排队中」并排提交后的准备；不该写
    什么都不做。提交时 CC 桌面版正好没报账套也排上，停在「没有账套」等它回来（原来那一刻判没接上，这张单就永远不写）。"""
    if doctype not in DIRECTIONS:
        return
    fields = ["name", "status", "ref_type", "direction", "ledger_state"] if doctype == STOCK else \
        ["name", "status", "ledger_state"] if doctype == COUNT else \
        ["name", "status", "company", "ledger_state"] if doctype == POS_DAY else \
        ["name", "status", "doc_kind", "company", "ledger_state"]
    doc = frappe.db.get_value(doctype, name, fields, as_dict=True)
    if doc and doctype in (STOCK, COUNT):
        doc.company = stock_entry.company_of(name, doctype)
    if doc and mrerp_push.handles(doc.company):
        # 这家公司的账本是 MR.ERP（`pearnly_erp_portal.mrerp`，功能开着才有）：交给 MR.ERP 导入直写，不排 Express
        mrerp_push.queue(doctype, doc)
        return
    if not doc or doc.ledger_state or not _eligible(doctype, doc):
        return
    link_now(doc.company)
    values = {"ledger_state": contracts.QUEUED, "ledger_reason": "", "ledger_target": contracts.LEDGER_EXPRESS}
    if doctype in QUEUED_DOCTYPES:
        values[QUEUED_AT] = frappe.utils.now_datetime()  # 在上面记接上时刻之后取，不会早于它
    pin = conversation.pinned(_company(doc.company)) if doc.company else None
    if pin and pin["status"] == "set" and pin["key"] and _fits(pin, doctype, name):
        # CC 对话 / 代录里建的单：建单这一刻把本对话账套记在单上（与排队同一事务）。之后不在对话里准备（每分钟重试、「再写一次」、
        # 答题后重准备、代录中途出错留下的排队单）也写这一本（`conversation.wanted_for`），不按单据日期另挑（12-02 单上记账套兜底）。
        # ``ledger_book_from`` 只在这里写
        values.update({"ledger_book": pin["key"], "ledger_book_from": conversation.FROM_CONVERSATION})
    elif doctype == PURCHASE:
        kept = noted_book(doctype, name)
        if kept:
            values.update({"ledger_book": kept, "ledger_book_from": conversation.FROM_CONVERSATION})
    if conversation.handing_in() and conversation.task() and doctype in TASK_FIELD:
        values["ledger_task"] = conversation.task()  # 代录交单提交的：同一事务记下归哪个任务（巡检按它判，`task_open`）
    with stock_keep.booked(doctype, name, values, new=doctype != POS_DAY):   # 要写进别的那本的，不算进现用账套的结存（D-277）；日汇总里的小票早就过账了
        frappe.db.set_value(doctype, name, values, update_modified=False)
    if conversation.handing_in():
        return  # 代录交单时提交的：同一请求里紧接着按任务交代录，不排后台直写（`conversation.operator_handing_in`）
    carried = conversation.carried()  # CC 引导确定时提交的：后台按那段对话写（本对话账套、写入计划）
    frappe.enqueue("pearnly_erp_portal.express.push.send", queue="short", enqueue_after_commit=True,
                   doctype=doctype, name=name, **({"session": carried} if carried else {}))


def ref(name, creation) -> str:
    """单据标识：单号 + 建单时刻。单号在一个站点里不重复，但站点从备份恢复、重建后会从头再编，带上建单时刻免得撞上以前写过的
    同号单（写账队列按它认是不是同一件）。"""
    stamp = frappe.utils.get_datetime(creation).strftime("%Y%m%d%H%M%S%f") if creation else ""
    return f"{name}@{stamp}" if stamp else str(name)


def _party(doctype, doc):
    if doctype == SALES:
        row = frappe.db.get_value("ERP Customer", doc.customer, ["express_code", "ledger", "customer_name", "tax_id", "branch_no", "address",
                                                                 "contact_phone", "contact_email"],
                                  as_dict=True) if doc.customer else None
        return {**party_of(SALES, row, doc.buyer_name, address=getattr(doc, "address", ""), ledger=ledger_of(getattr(doc, "company", None))), **marks_of(getattr(doc, "ocr_review", None))}
    row = frappe.db.get_value("ERP Supplier", doc.supplier, ["express_code", "ledger", "supplier_name", "tax_id", "branch_no", "address", "phone"],
                              as_dict=True) if doc.supplier else None
    return {**party_of(doctype, row, doc.supplier_name, doc.supplier_tax_id, doc.supplier_branch_no, getattr(doc, "supplier_address", ""),
                       ledger=ledger_of(getattr(doc, "company", None))),
            **marks_of(getattr(doc, "ocr_review", None))}


def marks_of(review) -> dict:
    """识别标记（``ocr_review`` JSON，`recognition.checks.marks`）里的票面对方记号 → ``{customer_no?, branch_text?}``，连同票面读到的
    对方税号 ``printed_tax``（只有销售单带）；没有回空。"""
    try:
        found = json.loads(review) if isinstance(review, str) and review else review
    except ValueError:
        return {}
    marks = (found or {}).get("party") if isinstance(found, dict) else None
    return {name: str(marks[key]) for key, name in (("customer_no", "customer_no"), ("branch_text", "branch_text"), ("tax", "printed_tax"))
            if isinstance(marks, dict) and str(marks.get(key) or "").strip()}


def _term_days(review, party) -> int:
    """票面写明的账期天数，Express 里新建的对方档带它。公用的「一般供应商」「散客」不带：那是好多家共用的档，不能记某一张票的账期。"""
    shared = _walk_in_names() | {_("General supplier", lang=lang) for lang in ("en", "zh", "th", "ja")}
    return 0 if party.get("walk_in") or str(party.get("name") or "").strip() in shared else credit_days.marked(review)


def _walk_in_names() -> set:
    """没有客户档的销售单上写的占位名（各语言）：「散客」与以前没读到客户时写的「未知买方」。"""
    return {_(text, lang=lang) for text in ("Walk-in customer", "Unknown buyer") for lang in ("en", "zh", "th", "ja")}


def due_of(doctype, doc) -> str:
    """赊账单写账用的到期日，没有回空（沿用对方档的账期）。销售单上的到期日只有票面读出或人填的，有就用；采购表单的到期日有按设置
    带出的默认，票面写了或人填过才用（`purchasing.amendment.due_of`），LINE / CC 收单、网页手填同一个判法。"""
    if doctype == SALES:
        return str(doc.get("due_date") or "")[:10]
    from pearnly_erp_portal.purchasing import amendment

    return amendment.due_of(doc)


def ledger_of(company) -> str:
    """这家公司现在的账本（主档 ``ledger`` 栏的写法）。"""
    return mrerp_contracts.LEDGER_MRERP if company and mrerp_push.handles(company) else contracts.LEDGER_EXPRESS


def _code_of(row, ledger) -> dict:
    """挂的对方档的编码与这份档自己的税号。档是从另一种账本同步来的（公司换过账本）：那是另一本账的编码，这本里同码的可能是另一家，不交
    （12-27 D-139，Express 与 MR.ERP 两个方向同一条）。没记来源的照旧交。"""
    code = row.get("express_code") or ""
    if not code or ledger and row.get("ledger") and row["ledger"] != ledger:
        return {"code": ""}
    return {"code": code, "code_tax": row.get("tax_id") or "", "code_name": row.get("customer_name") or row.get("supplier_name") or ""}


def party_of(doctype, row, name, tax_id="", branch="", address="", ledger=""):
    """交给写账规则的对方（码、名称、税号、分店）：挂的档 ``row`` + 单头的名称（采购还有单头的税号、分店，销售单不存）。
    推送（:func:`_party`，存下的单）与提交前的判定（:func:`form_document`，提交时会挂上的档）都从这里取，「要人选一次」的答案
    按同一个对方记、同一个对方找（12-02 散客：判定按名称记、推送按客户档税号找，答了照样停下）。"""
    if doctype == SALES:
        walk_in = not row and str(name or "").strip() in {"", "-", *_walk_in_names()}
        row = row or {}
        return {**_code_of(row, ledger), "name": name or row.get("customer_name"),
                "tax_id": row.get("tax_id") or "", "branch": row.get("branch_no") or "", **({"walk_in": True} if walk_in else {}),
                **_contact(address or row.get("address"), row.get("contact_phone"), row.get("contact_email"))}
    row = row or {}
    return {**_code_of(row, ledger), "name": name or row.get("supplier_name"),
            "tax_id": tax_id or row.get("tax_id") or "", "branch": branch or row.get("branch_no") or "",
            **_contact(address or row.get("address"), row.get("phone"))}


def _contact(address, phone, email="") -> dict:
    """随单新建的对方档带的地址、电话、邮箱（D-112）：单头写的地址优先，没有用对方档的；空的不放。联系人两本账都没有对应栏，不交。"""
    return {key: str(value).strip() for key, value in (("address", address), ("phone", phone), ("email", email)) if str(value or "").strip()}


def _lines(doctype, doc):
    company = getattr(doc, "company", None)
    products, warehouses, out = {}, {}, []
    # 采购单 0 税率的行标免税：混合税率（有的行 0）照旧；勾了税务发票（has_vat）而全是 0% 的整单免税也标（主会话 10-29：语料 158 本
    # 免税单原生一律价格类型 1 / 2 + 明细 VATCOD '0' + 零税额）。CC 桌面版写价含税的现购时不摊税给它、明细记 VATCOD '0'
    # （验收复核测试包 e2 10-26；同收银日汇总的免税行）。没勾税务发票的整张无税不标（供应商不开税票，原生 FLGVAT 0）
    exempt_rates = doctype == PURCHASE and (bool(getattr(doc, "has_vat", 0)) or any(_rate(line) > 0 for line in doc.lines))
    units = stock_entry.line_units(doc)
    tables = _unit_tables(company, doc.lines) if mrerp_push.handles(company) else {}
    doubt = doubtful_lines(doc)
    for index, line in enumerate(doc.lines, start=1):
        product = products.get(line.product)
        if line.product and product is None:
            product = products[line.product] = frappe.db.get_value(
                "ERP Product", line.product, ["product_name", "express_code", "express_stock", "base_unit", "unit",
                                              "serial_kind", "barcode", "express_claimed_from"], as_dict=True) or {}
        product = product or {}
        if line.warehouse and line.warehouse not in warehouses:
            warehouses[line.warehouse] = book_match.warehouse_code(line.warehouse, doc.doc_date)
        code = product.get("express_code") or ""
        # 动不动库存按行定（11-06 按行选物料与库存，评估 4.4）：只记账的行即使挂的是 Express 存货也写成非库存行、不带存货码
        # （按名写非库存品；评估 12 节 #6 允许，不拦）
        goods = (line.get("item_type") or "goods") == "goods"
        if code and goods:
            stock = bool(product.get("express_stock"))
        elif code and product.get("express_stock"):
            stock, code = False, ""
        else:
            stock = goods and bool(line.product)
        # 包装单位（箱 = 12）：带上 ERP 商品单位表的换算率（CC 桌面版按 Express 主档的包装单位照原生记法写，认不出时按它换；验收 10-25）
        qty, converted = line.qty, False
        base, factor = stock_entry.base_unit(line.product, product, line.unit, strict=False, company=company,
                                             document=getattr(doc, "name", None), day=getattr(doc, "doc_date", None)) \
            if line.product and (stock or line.product in tables) else ("", None)  # MR.ERP 的数量每行都要换到它的单位，不只库存行
        # 随单自动建的物料票面没写单位：不拿系统默认的单位当票面写的，用人选的（12-23 D-38）
        # 还没提交的收单行带着「票面读来的」记号（`ticket_units.READ`）：票面真印了那个默认单位，照票面
        printed = code or not (stock and line.product) or (line.unit and line.get(ticket_units.READ))
        unit = line.unit if printed else ticket_units.sent_unit(product, line.unit, line.product, getattr(doc, "name", None) or "-")  # loop-query: 只有抄了默认单位的旧行才查一次
        if factor and line.product not in tables and not book_questions.storable(contracts.d(factor)):
            # 换算率 4 位小数放不下（1 个 = 1/12 箱，D-97）：照票面记会差一点（24 × 0.0833），换成库存单位的数量交；MR.ERP 在共用层按票面换
            qty, unit, factor, converted = book_questions.times(line.qty, factor), base, None, True
        elif factor == 1 and unit and unit != base and ticket_units.told(company, line.product, unit, base, getattr(doc, "name", None), getattr(doc, "doc_date", None)):  # loop-query: 只有票面单位与物料单位不同、换算又是 1 的那几行
            unit = base  # 人答过 1 个对 1 个：按物料的单位交，写账规则不再问第二遍
        out.append({"name": line.description or product.get("product_name") or code, "code": code, "unit": unit, **book_codes.own(product, line.qty, line.unit), **item_codes.own(line.product, product),
                    **({book_codes.DOUBT: 1} if (str(line.description or ""), line.product) in doubt else {}),
                    "qty": qty, **({"converted": True} if converted else {}), "amount": line.line_total, "stock": stock, "warehouse": line.warehouse or "",
                    "loccod": warehouses.get(line.warehouse, "") if line.warehouse else "",
                    **({"factor": factor} if factor and factor != 1 else {}),
                    **(pack_lines.pack(base, factor) if stock and factor and not code else {}),  # 随单新建时按基本单位交（12-23 D-61）
                    **({pack_lines.TABLE: _unit_table(product, tables.get(line.product), unit, factor)} if line.product in tables else {}),
                    **({"vat_exempt": True} if exempt_rates and not _rate(line) > 0 else {}),
                    **stock_entry.remarks_of(units.get(index), product)})
    return out



def doubtful_lines(doc) -> set:
    """这张采购 / 销售单上不能照着写的 ``{(品名, 物料)}``：换上新版以前建的单，挂的物料早被旧版改写成另一件（`rewritten.in_old`，D-271）。写账准备
    停下出「选择物料」题（`prepare.settle_doubts`）；直写、代录、再写一次都经 :func:`_lines`。已写进账本的不核。接 MR.ERP 的不核：
    那边没有这道题，停下说不清原因，照原来的写。"""
    if not getattr(doc, "name", None) or getattr(doc, "ledger_state", None) in (contracts.WRITTEN, contracts.MISMATCH, contracts.HANDLED) \
            or mrerp_push.handles(getattr(doc, "company", None)):
        return set()
    return rewritten.in_old(doc)


def _unit_tables(company, lines) -> dict:
    """这几件物料在 ERP 的包装换算 ``{物料: [(单位, 几个基本单位)]}``（MR.ERP 按它自己的进货 / 销售单位记数量，换算在共用层做）。"""
    names = list(dict.fromkeys(line.product for line in lines if line.product))
    out = {name: [] for name in names}
    for row in frappe.get_all("ERP Product Unit", filters={"parenttype": "ERP Product", "parent": ["in", names]},  # bounded: 一张单的物料
                              fields=["parent", "unit_name", "factor_to_base"], order_by="idx asc", limit_page_length=0) if names else []:
        if row.unit_name and contracts.d(row.factor_to_base) > 0:
            out[row.parent].append((row.unit_name, row.factor_to_base))
    return out


def _unit_table(product, packs, unit, factor) -> list:
    """一件物料的单位表 ``[[单位, 几个基本单位], …]``，基本单位排第一；连同人给这个票面单位填过的换算。基本单位没人写过的（系统默认）不算。"""
    base = ticket_units.base_of(product)
    if not base or (ticket_units.unstated(product) and not packs):
        return []
    rows = {base: "1", **{name: str(contracts.d(value).normalize()) for name, value in packs or () if name != base}}
    if unit and factor and contracts.d(factor) != 1:
        rows.setdefault(unit, str(contracts.d(factor).normalize()))
    return [[name, value] for name, value in rows.items()]


def _rate(line):
    return contracts.d(line.get("vat_rate") or 0)


def form_document(doctype, payload, company) -> dict:
    """表单此刻的内容（还没存）→ 交给写账规则的单（与 :func:`document` 同一个形状）：提交前问要人定的项用
    （`api.preflight`）。金额用表单同一套计算（`entry.preview`），对方档、存货码、仓库码照表单选的主档取。"""
    if doctype == SALES:
        from pearnly_erp_portal.sales import entry

        totals = entry.preview(payload)
        # 对方按提交时会挂上的档取（同提交的认法，只查不建），与推送同一个 :func:`party_of`
        party = {**party_of(SALES, entry.submitted_customer(payload, company), str(payload.get("buyer_name") or "").strip(),
                            address=payload.get("address") or "", ledger=ledger_of(company)),
                 **marks_of(payload.get("ocr_review"))}
        party["name"] = party["name"] or "-"
        if payload.get("customer") and not payload.get(MATCHED):
            party["picked"] = True  # 客户栏里人选的档（同税号几个档时就是这张票的答案，12-14）
        paid = str(payload.get("is_paid", 1)) not in ("0", "False", "false", "")
        number, currency = payload.get("system_no") or "-", "THB"
    else:
        from pearnly_erp_portal.purchasing import entry

        totals = entry.preview(payload)
        party = {**party_of(PURCHASE, entry.submitted_supplier(payload, company),
                            str(payload.get("supplier_name") or "").strip(), payload.get("supplier_tax_id"),
                            payload.get("supplier_branch_no"), payload.get("supplier_address") or "",
                            ledger=ledger_of(company)), **marks_of(payload.get("ocr_review"))}
        party["name"] = party["name"] or "-"
        if payload.get("supplier"):
            party["picked"] = True  # 供应商栏里人选的档（同上）
        paid = str(payload.get("is_paid") or 0) not in ("0", "False", "false", "")
        number, currency = payload.get("doc_no") or payload.get("system_no") or "-", payload.get("currency") or "THB"
    from pearnly_erp_portal.inventory import warehouses

    stocked = str(payload.get("update_stock", 1)) not in ("0", "False", "false", "")
    # 认不到物料的入库 / 出库行提交时随单建档（采购；销售收据同口径，11-06 按行选物料与库存）
    creates = doctype == PURCHASE or str(payload.get("doc_kind") or "receipt") == "receipt"
    lines = []
    for line, computed in zip(payload.get("lines") or [], totals.get("lines") or []):
        line = frappe._dict({**line, "line_total": computed.get("line_total")})
        if not line.get("warehouse") and payload.get("warehouse"):
            line.warehouse = payload.get("warehouse")  # 单头仓给行上没写的（同提交时 `positions.prepare`，多仓闭环 P1）
        goods = (line.get("item_type") or "goods") == "goods"
        if goods and not line.get("product"):
            line.product = _matched_product(line, company)  # 提交时同样按条码 / 编码 / 品名认（不建档）
            line[ticket_units.READ] = 1  # 按品名认的行，写着的单位是票面 / 人写的（同提交时 `ticket_units.line_unit`）
        if goods and stocked and (creates or line.product) and not warehouses.receiving(
                line.get("warehouse"), company=company):
            # 提交时也会这样拒（`positions.prepare`）：先报表单的错，别让人答完 Express 的选择又被打回（10-24 验收）
            frappe.throw(_("Warehouse not found"))
        lines.append(line)
    out = _lines(doctype, frappe._dict({"lines": lines, "company": company}))
    unfit = _unfit(lines, out) or (_second_units(payload, company, lines, out) if creates else {})
    for line, item in zip(lines, out):
        if creates and (line.get("item_type") or "goods") == "goods" and not line.get("product"):
            # 认不到的入库 / 出库行提交时自动建档（采购，销售收据同口径）：按库存品准备，不误问费用科目（10-24 审查）
            item["stock"] = True
    company_row = frappe.db.get_value(COMPANY, company, ["tax_id", "branch"], as_dict=True) or {}
    day = str(payload.get("doc_date") or frappe.utils.nowdate())
    place = payload.get("warehouse") or next((line.get("warehouse") for line in lines if line.get("warehouse")), None)
    department = _intake_department(doctype, payload, company, day, place)
    return {**unfit, **contracts.document(ref="preflight", direction=DIRECTIONS[doctype], doc_date=day,
                              number=number, company=company_row, party=party, paid=paid, department=department,
                              has_vat=str(payload.get("has_vat", 1)) not in ("0", "False", "false", ""), due=due_of(doctype, payload),
                              term_days=_term_days(payload.get("ocr_review"), party),
                              total=totals.get("grand_total"), vat=totals.get("vat_amount"), lines=out,
                              currency=currency, ticket=str(payload.get("intake") or ""),
                              unnumbered=doctype == PURCHASE and not str(payload.get("doc_no") or "").strip(),
                              paid_by=contracts.PAID_BY.get(str(payload.get("payment_method") or ""), ""),
                              # 抵不抵：LINE / CC 的收单在提交前的题里问；网页用 Tax Invoice 勾选（`recognition.fit_slip`），不再问一遍
                              slip=payload.get("slip_vat") if doctype == PURCHASE and payload.get("source") in ("line", "cc")
                              else None)}


def _second_units(payload, company, lines, out) -> dict:
    """还没提交的表单里同名的两行都要新建、单位不同（12-30）：物料照第一行的单位建，后一行的换算收单那道题答过的，这里就按第一行的单位交（就地改
    ``out``），同提交后写进去的一样；不然出卡前写账规则又问一遍同一道。没答过的不动。换出来放不下的回停下原因（同 :func:`_unfit`）。"""
    from pearnly_erp_portal.masters.selection import plain

    first, book = {}, None
    for row, (line, item) in enumerate(zip(lines, out), start=1):
        name, unit = plain(line.get("description")), str(line.get("unit") or "").strip()
        if (line.get("item_type") or "goods") != "goods" or line.get("product") or not name or not unit:
            continue
        base = first.setdefault(name, unit)
        if book_questions.same_unit(base, unit):
            continue
        if book is None:
            session = frappe.db.get_value("ERP LINE Intake", payload["intake"], "session_id") if payload.get("intake") else ""
            book = book_match.answer_key(company, payload.get("doc_date"), session or "")
        factor = ticket_units.new_factor(company, line.get("description"), unit, base, book)  # loop-query: 只有同名、单位不同的那几行
        if not factor:
            continue
        converted = book_questions.times(line.qty, factor)
        if not book_questions.storable(converted):
            return {UNFIT_KEY: book_questions.unfit_reason(book_questions.UNFIT, row, line.qty, unit, converted, base, item["name"])}
        item.update({"qty": converted, "unit": base, "converted": True})
    return {}


def _intake_department(doctype, payload, company, day, warehouse) -> str:
    """收单记录（CC、LINE，`operator.intake_payload` 标了 ``intake``）存成单据时单头会记的部门在账本里的码，交 :func:`form_document`：
    与存单同一个判法、同一组参数（`document_department.settle`，同 `purchasing.entry.post` / `sales.entry`：「修改」原单照原单，其余是新单；
    单头仓 = 给的仓或第一条有仓的行）。判定与「会怎么写进 Express」拿的部门就是存下后写进去的那个（D-105 同类：原来判定这边不带，
    存单时按账本建议补上、写进去带了）。网页表单不在此列（部门栏就在表单上，提交前的判定不显示写账结果），照旧不带。
    这一刻判不出的（卡上选的部门已停用）不带、不拦：存单时照常报。"""
    if not payload.get("intake"):
        return ""
    original = frappe.db.get_value(PURCHASE, payload["amends"], ["department", "department_cleared"], as_dict=True) \
        if doctype == PURCHASE and payload.get("amends") else None
    value = payload.get("department", (original.department or "") if original else document_department.NOT_GIVEN)
    try:
        kind = document_department.SALES if doctype == SALES else document_department.PURCHASE
        settled = document_department.settle(company, kind, value, keep=original.department if original else None, day=day,
                                             warehouse=warehouse, was_cleared=original.department_cleared if original else None)
    except frappe.ValidationError:
        frappe.clear_messages()
        return ""
    return document_department.wire(frappe._dict(settled))


UNFIT_KEY = stock_entry.UNFIT_KEY  # 单上带的记号：有一行换成库存单位后 Express 的数量栏放不下（:func:`_prepare_body` 停下）


def _unfit(lines, out) -> dict:
    """有一行按人填的换算（或 ERP 自己定的包装）换成库存单位后，小数多到 Express 存不下（25 个、一箱 12 个，D-97）→ 停下原因；没有回空。
    单位是 Express 自己的包装的不看：电脑按 Express 的系数写。"""
    for row, (line, item) in enumerate(zip(lines, out), start=1):
        converted = book_questions.times(item["qty"], item.get("factor") or 1)
        if not item["stock"] or not line.product or pack_lines.TABLE in item or book_questions.storable(converted):
            continue
        if item.get("factor") and item["code"] and ticket_units.book_pack(line.product, line.unit):  # loop-query: 只有放不下的那几行
            continue
        product = frappe.db.get_value("ERP Product", line.product, ["base_unit", "unit"], as_dict=True) or {}  # loop-query: 同上，找到就回
        return {UNFIT_KEY: book_questions.unfit_reason(book_questions.UNFIT, row, line.qty, line.unit, converted,
                                                       product.get("base_unit") or product.get("unit"), item["name"])}
    return {}


def _matched_product(line, company):
    """没选商品的明细行：照提交时的认法（`products.purchase.resolve` / `products.sales.resolve`）认一件，认不出或不止一件回 None。"""
    from pearnly_erp_portal.masters.selection import match_product
    from pearnly_erp_portal.products import service

    for field in ("barcode", "code"):
        found = service.find(field, line.get(field), company)
        if found:
            return found
    name, count = match_product(line.get("description") or "", company)
    return name if count == 1 else None


def document(doctype, name) -> dict:
    """这张 ERP 单交给写账规则的样子（`contracts.document`）；出入库单是库存单的样子（`stock_entry.document`）。单上记了本对话账套
    （``ledger_book_from`` 是对话定的）时带 `contracts.CONVERSATION_BOOK`，准备按它选账套。"""
    body = _document(doctype, name)
    row = frappe.db.get_value(doctype, name, ["ledger_book", "ledger_book_from", *TASK_FIELD.get(doctype, ())], as_dict=True)
    # 代录任务的单没记 ``ledger_book`` 时按任务那段对话的账套（`conversation.recorded_for`）
    recorded = conversation.recorded_for(row, _company(company_of(doctype, name)) if row and row.get("ledger_task") else None) or \
        (noted_book(doctype, name) if doctype == PURCHASE else "")
    if recorded:
        body[contracts.CONVERSATION_BOOK] = recorded
    return body


def _document(doctype, name) -> dict:
    if doctype == STOCK:
        return stock_entry.document(name, ref(name, frappe.db.get_value(STOCK, name, "creation")))
    if doctype == POS_DAY:
        return pos_day.document(name, ref(name, frappe.db.get_value(POS_DAY, name, "creation")))
    if doctype == COUNT:
        return stock_entry.count_document(name, ref(name, frappe.db.get_value(COUNT, name, "creation")))
    doc = frappe.get_doc(doctype, name)
    company = frappe.db.get_value(COMPANY, doc.company, ["tax_id", "branch"], as_dict=True) or {}
    if doctype == SALES:
        number, paid, currency = doc.system_no, doc.payment_status == "paid", "THB"
    else:
        number, paid = doc.doc_no or doc.system_no, bool(doc.is_paid) or doc.payment_status == "paid"
        currency = doc.currency or "THB"
    lines = _lines(doctype, doc)
    party = _party(doctype, doc)
    body = contracts.document(ref=ref(doc.name, doc.creation), direction=DIRECTIONS[doctype],
                              doc_date=str(doc.doc_date), number=number,
                              company=company, party=party, paid=paid, has_vat=bool(doc.has_vat),
                              total=doc.grand_total, vat=doc.vat_amount, lines=lines, currency=currency, due=due_of(doctype, doc),
                              term_days=_term_days(getattr(doc, "ocr_review", None), party),
                              paid_by=contracts.PAID_BY.get(paid_method(doctype, name), ""),
                              # 只管这一张的答案按这张单记（我方单号，每张不同），不按供应商的发票号（12-22）
                              ticket=doc.system_no or doc.name,
                              unnumbered=doctype == PURCHASE and not str(doc.doc_no or "").strip(),
                              department=document_department.wire(doc))
    missing = contracts.unmapped({line["warehouse"]: line["loccod"] for line in lines if line["stock"] and line["warehouse"]})
    if missing:
        body["unmapped_warehouses"] = missing
    body.update(_unfit(doc.lines, lines))
    if any(item.get("vat_exempt") for item in body["items"]):
        fields = vat_fields(body, _exempt_base(doc))
        if fields:
            body["vat_fields"] = fields
    return body


def _exempt_base(doc):
    """采购单 0 税率各行扣了整单折扣后的计税基数之和（按这张单自己的计算版本重算，`amounts.for_document`；验收复核 e3：
    明细的 line_total 是整单折扣分摊前的，与扣了折扣的税前合计口径不同）。很早的单（计算版本 1）没有整单折扣先于 VAT，照行金额。"""
    if (doc.get("calculation_version") or 0) >= 2:
        from pearnly_erp_portal.purchasing import amounts

        rows = amounts.for_document(doc)["lines"]
        return sum((contracts.d(row["vat_base"]) for row in rows if not contracts.d(row["vat_rate"]) > 0), contracts.d(0))
    return sum((contracts.d(line.line_total) for line in doc.lines if not _rate(line) > 0), contracts.d(0))


def vat_fields(body, exempt) -> dict:
    """采购单有免税行（0 税率的行标了免税，见 :func:`_lines`）：进项税记录 AMT01 只记应税部分、免税部分记 AMTRAT0（单头同记），
    同原生（S 盘副本 HP67012204：AMT01 383.18 = 税前 410.18 − 免税 27；整单免税 RR680121-011：AMT01 0、AMTRAT0 全额）。
    ``exempt`` = 免税行扣了整单折扣后的税前额。算法在共用写账规则（`express_rules.contracts.pos.exempt_vat_fields`）。"""
    return pos_contract.exempt_vat_fields(contracts.d(body["subtotal"]), contracts.d(exempt))


def _set(doctype, name, values):
    """写单据上的账本栏（通用列 ``ledger_*``，现在账本只有 Express；不改修改时间）。改到状态或原因时，这张单进出 ERP 版 CC 的「待处理」就给能看这家公司的人推一次
    （`pending.notify`，提交后）；LINE 上有人在等这张的结果（卡片「保存」后），叫醒它回结果（提交后，用户 11-22）。"""
    from pearnly_erp_portal.express import pending

    before = pending.ledger_of(doctype, name) if {"ledger_state", "ledger_reason"} & set(values) else None
    frappe.db.set_value(doctype, name, values, update_modified=False)
    if before is not None:
        pending.notify(doctype, name, before)
    pending.line_changed(doctype, name, values)


def requeue_answered(doctype, name) -> bool:
    """停在「要人选」的单答完了：放回排队中、清掉停下的原因（调用方提交后再 :func:`send`；那一次没准备成，每分钟巡检接着写）。
    锁内重读，此刻仍停在要人选（或已放回排队）、没有写账件才改：答题途中作废了、被人撤回了、别处已交出去或写成的，不盖回去，回 False
    （D-172：原来只看停着，把撤回的也放回去写了）。单据的账本是 MR.ERP、公司已改接 Express 的不排，标「已断开」（`mrerp.push.left_behind`，D-171）。"""
    row = frappe.db.get_value(doctype, name, ["ledger_state", "ledger_job", "ledger_reason", "ledger_target"], as_dict=True, for_update=True) or {}
    if row.get("ledger_state") not in (contracts.HELD, contracts.QUEUED) or row.get("ledger_job"):
        return False
    if row.get("ledger_state") == contracts.HELD and not str(row.get("ledger_reason") or "").startswith(contracts.CHOICE):
        return False
    if row.get("ledger_target") == mrerp_contracts.LEDGER_MRERP and mrerp_push.left_behind(doctype, name):
        return False
    _set(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_reason": "", "ledger_needed": None})
    return True


def send_answered(doctype, name) -> dict:
    """:func:`requeue_answered` 提交之后接着写（单据页「选一次」、待处理、LINE 三处同一个）。撞冲突、等锁整笔重来（:func:`send` 按名字自己读、
    带请求号，重来只排得出一件）；重来用尽就留在「排队中」，每分钟巡检接着写，回 ``queued``，不报错——答案已经记下了（12-28 真库并发）。"""
    from pearnly_core.transaction import conflicts

    try:
        return conflicts.retried(send, doctype, name, busy=True) or {}
    except (conflicts.Exhausted, conflicts.RollbackFailed):
        frappe.db.rollback()
        return {"status": contracts.QUEUED}


def requeue_failed(doctype, name, seen, job=None) -> bool:
    """失败、确定没写进去的单放回排队中（`api.resend`，调用方提交后再 :func:`send`）。``seen``：调用方判的时候看到的那一行；``job``：要撤掉的
    那件转人工的写账件。锁内重读，状态、原因、写账件有一样变了（连点两次、别处先交了、交了又被撤回、刚作废）就不改，回 False。
    先锁写账件、再锁单据（同领单、撤回的次序）；比过了才撤件——撤件会当场把「已撤」写回单据（:func:`job_changed`）。"""
    if job:
        frappe.db.get_value(jobs.JOB, job, "status", for_update=True)
    row = frappe.db.get_value(doctype, name, ["status", "ledger_state", "ledger_reason", "ledger_job", "ledger_docnum"], as_dict=True, for_update=True) or {}
    if row.get("status") != ready(doctype) or row.get("ledger_docnum") or row.get("ledger_state") not in (contracts.HELD, contracts.FAILED) \
            or any((row.get(field) or "") != (seen.get(field) or "") for field in ("ledger_state", "ledger_reason", "ledger_job")):
        return False
    if job:
        jobs.cancel(job, "replaced")
    _set(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_job": None, "ledger_reason": "", "ledger_needed": None})
    return True


def _prepare_body(doctype, company, body):
    """按写账规则准备一张（`send` 与代录预检 `prepare_only` 同一条路）：回 ``(结论, vat_fields, 没有 Express 码的仓)``。
    结论同 ``prepare.prepare``：``{"payload", "book"}`` / ``{"hold", "needed"}`` / ``{"failed"}``。"""
    from pearnly_erp_portal.express import masters

    vat_fields = body.pop("vat_fields", None)
    unmapped = body.pop("unmapped_warehouses", None)
    # 盘点当场新建、Express 中没有的商品（``unmapped_items``）：`stock_entry.prepare` 按存货表问一次选现有或新建（P3x）；
    # 存货表还没读到时停在 item_unmapped
    if doctype == POS_DAY and "hold" in body:
        return body, vat_fields, unmapped  # 还不知道这家公司是不是增值税登记户：在单据上问一次（`pos_day.document`）
    unfit = body.pop(UNFIT_KEY, None)
    prepared = stock_entry.prepare if doctype in (STOCK, COUNT) else prepare.prepare
    result = prepared(body, _company(company), masters.ensure)
    if unfit and ("payload" in result or result.get("hold") == desktop_units.FINE_QTY):  # 判定卡、代录预检、写入都经这里：同一个结论，说得出哪一行
        result = {"failed": unfit, "book": result.get("book") or {}}
    return result, vat_fields, unmapped


def prepare_only(doctype, name) -> dict:
    """``send`` 的准备那一半：不写单据、不排写账件（代录预检用，主会话 10-27「预检必须走产品的准备、新商品 / 要人选的项预检里
    就报」）。回准备的结论；准备好了但单上的仓没有 Express 码时回 ``{"hold": WAREHOUSE_UNMAPPED}``（与 `send` 同一条规则）。"""
    stop = printed.hold(doctype, name)
    if stop:
        return {"hold": stop}
    result, _vat_fields, unmapped = _prepare_body(doctype, company_of(doctype, name), document(doctype, name))
    if unmapped and "failed" not in result and "hold" not in result:
        return {"hold": contracts.WAREHOUSE_UNMAPPED, "book": result.get("book") or {}}
    return result


OPERATOR_KEY = "erp:operator:"  # 代录交的写账件的请求号前缀（`send`）


def operator_owned(doctype, name) -> bool:
    """这张单归代录：最近一件写账是代录交的（请求号带 ``OPERATOR_KEY``）、还没录成也没撤掉。归代录的单直写不接。"""
    found = jobs.of_source(doctype, name)
    last = found[-1] if found else None
    return bool(last) and str(last.get("request_key") or "").startswith(OPERATOR_KEY) \
        and last.get("status") not in ("success", "cancelled")


def recheck_operator(doctype, name) -> str | None:
    """代录再录一次前：上一件是代录交的、停在结果不明（电脑领走后没了回执，Express 里可能已有）——不撤旧件另交一件（会录出第二张），
    原样再排、钉回原来那台电脑，由它核过再说（同单据页「再写一次」遇到结果不明，`api.retry`）。
    回空串 = 排回去了；那台此刻核不了的（关着、移除、够不到账套、丢满次数，`jobs.outlet`）不排，回 :data:`UNKNOWN_ASK`，问人；
    不是这种情形回 ``None``。"""
    current = frappe.db.get_value(doctype, name, "ledger_job")
    job = jobs.find_by_name(current) if current else None
    if not job or not jobs.unknown(job) or not str(job.get("request_key") or "").startswith(OPERATOR_KEY):
        return None
    if job.get("outlet") != unknown_rules.ASK and other_book(company_of(doctype, name), job):
        jobs.ask_person(job["job"])  # 对话里现在选的是另一本：交回去会照原来那本写，问人；答没有入账后按这一本重新准备
        return UNKNOWN_ASK
    if job.get("outlet") == unknown_rules.ASK:
        return UNKNOWN_ASK
    if job["status"] == "manual":
        jobs.retry(job["job"])
    return ""  # 本来就等着它核的（:data:`unknown_rules.CHECKING`）不用再交


def other_book(company, job) -> bool:
    """在对话 / 代录里，本对话账套已定、而这件写账是交到另一本的（只写对话选中的账套）。不在对话里回假。"""
    pin = conversation.pinned(_company(company)) if company else None
    return bool(pin and pin.get("key") and job.get("book_key") and pin["key"] != job["book_key"])


# 结果不明、要问人「没有入账 / 已入账」的（共用层与页面按这个码出题，同 Cowork）；``jobs.LOST`` 是能【重试】的
UNKNOWN_ASK = unknown_rules.ASK_REASON


def resolve_unknown(doctype, name, entered, docnum="") -> bool:
    """Express 结果不明的单，人核对后记下（单据弹窗、CC 卡与对话同一条）：转给写账件（`jobs.resolve`，单据由 :func:`job_changed` 跟着改），
    谁何时判了什么记在单据评论里（同 `mrerp.push.resolve_unknown`）。已经不是结果不明的回假、不改。权限由调用方核；调用方提交。"""
    before = frappe.db.get_value(doctype, name, ["ledger_job", "ledger_reason"], as_dict=True) or {}
    if before.get("ledger_job"):
        frappe.db.get_value(jobs.JOB, before["ledger_job"], "name", for_update=True)   # 先锁写账件、再锁单据，和回执同一个次序
    with stock_keep.kept(doctype, name):
        if not before.get("ledger_job") or jobs.resolve(before["ledger_job"], entered, docnum) is None:
            return False
    answered(doctype, name, entered, docnum, before.get("ledger_reason"))
    return True


def answered(doctype, name, entered, docnum="", before="") -> None:
    """核对记录：内部记录，不经翻译。"""
    frappe.get_doc({"doctype": "Comment", "comment_type": "Info", "reference_doctype": doctype, "reference_name": name,
                    "content": f"Express check by {frappe.session.user}: " + (f"entered {docnum or ''}".strip() if entered else "not entered")
                               + f" (was {before or jobs.LOST})"}).insert(ignore_permissions=True)


def release_operator(doctype, name) -> bool:
    """代录再录一次前：这张单上一件是代录交的、转人工了（停在要人处理），撤掉它、单据回到排队，好让代录重新交（同「再写一次」
    撤旧件的做法，只是之后仍交代录）。不是代录的件、或件还在排队 / 在写，什么都不做。"""
    current = frappe.db.get_value(doctype, name, "ledger_job")
    job = jobs.find_by_name(current) if current else None
    if not job or job.get("status") not in ("manual", "cancelled") \
            or not str(job.get("request_key") or "").startswith(OPERATOR_KEY):
        return False
    if job["status"] == "manual":
        jobs.cancel(job["job"], "replaced")
    # 已撤掉的（停止时电脑正拿着、没写成就撤了，12-22）：件不用再撤，单据照样回到排队，「继续」才交得出去
    _set(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_job": None, "ledger_reason": "", "ledger_needed": None})
    return True


def release_stopped(doctype, name) -> bool:
    """人在对话里明确再推一张代录停止了的单（直写）：锁里仍是停止了的才放回排队（撤回了的另走【重试】，`withdraw.release`）。调用方接着
    :func:`send`，那边不接人撤下来的。"""
    row = frappe.db.get_value(doctype, name, ["ledger_state", "ledger_reason", "ledger_job"], as_dict=True, for_update=True) or {}
    if not taken_back(row) or row.get("ledger_reason") == contracts.WITHDRAWN or row.get("ledger_job"):
        return False
    _set(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_reason": "", "ledger_needed": None})
    return True


# 写入计划里这张单的编号（`cc_tools` 的 ``<类>:<单号>``，与写账前置判定的单号；出入库单两边前缀不同，两种都认）
PLAN_PREFIXES = {PURCHASE: ("P",), SALES: ("S",), STOCK: ("M", "T"), POS_DAY: ("D",), COUNT: ("C",)}


def taken_back(row) -> bool:
    """单据停在「人撤下来的」：直写「撤回」、代录「停止」（`withdraw.pull_back`）。人点【重试】或明确再推之前，哪条路都不许再写。"""
    from pearnly_core.express_operator.tasks import STOPPED_REASON

    return row.get("ledger_state") == contracts.HELD and row.get("ledger_reason") in (contracts.WITHDRAWN, STOPPED_REASON)


def requeue(doctype, name) -> bool:
    """交直写撞上等锁超时 / 冲突、整笔回滚之后（CC 对话直写，12-02 取号等锁）：这张还停在可交的状态（排队中 / 停下、没有件、
    账本是 Express）就标回「排队中、还没交进队列」并提交，每分钟 :func:`poll` 自己再交（锁内按现值再判）；回标没标上。
    人撤下来的（直写「撤回」、代录「停止」）不标：撞的往往就是撤回那把锁，盖回去巡检就写进账套了（D-172 同类）。标不上（别的状态、撞锁）不抛。"""
    if doctype not in DIRECTIONS:
        return False
    try:
        row = frappe.db.get_value(doctype, name, ["ledger_state", "ledger_job", "ledger_target", "ledger_reason"], as_dict=True,
                                  for_update=True) or {}
        if row.get("ledger_state") not in contracts.OPEN_STATES or row.get("ledger_job") \
                or row.get("ledger_target") == mrerp_contracts.LEDGER_MRERP or taken_back(row):
            frappe.db.commit()  # 只做过加锁读：放掉行锁（调用方接着在对话里等别的单的结论）
            return False
        _set(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_reason": ""})
        frappe.db.commit()
        return True
    except Exception:  # noqa: BLE001 — 标不上就照实说没交成
        frappe.db.rollback()
        frappe.clear_messages()
        return False


def intake_ids(doctype, name) -> list:
    """这张单是 CC 对话收单记录提交出来的：那条记录的编号（``I:<记录>``，引导「确定」时写入计划里记的是它）。"""
    link = {PURCHASE: "purchase", SALES: "sales_document"}.get(doctype)
    if not link:
        return []
    return [f"I:{record}" for record in frappe.get_all("ERP LINE Intake", filters={link: name, "source": "cc"}, pluck="name",
                                                       limit_page_length=5)]


def plan_refusal(doctype, name) -> dict | None:
    """CC 对话里直写（非代录）推之前问写入计划（`write_plan.permit`，A 线 B：写入只走计划，下沉到推送入口）：在本对话已开始的
    计划里回 None；不在回 ``{"status": "not_pushed", "reason", "note"}``，单据不动。不在 CC 对话里执行（网页、LINE、每分钟重试、
    定时、代录交单另走 `express_operator`）不经这里。"""
    if not conversation.session():
        return None
    from pearnly_core.assistant import write_plan

    ids = [f"{prefix}:{name}" for prefix in PLAN_PREFIXES.get(doctype, ())]
    ids += intake_ids(doctype, name)
    allowed, refused = write_plan.permit(ids)
    if allowed or not refused:
        return None
    reason = next(iter(refused.values()))
    return {"status": "not_pushed", "reason": reason, "note": write_plan.PERMIT_NOTES.get(reason, "")}


def send(doctype, name, operator=None, session="", poll=False):
    """准备并交进写账队列（后台任务；停下的单每分钟由 :func:`poll` 再叫）。已经交进去的不再交。

    ``operator``：代录 Express 的批次信息（共用层 ``pearnly_core.express_operator``，CC「代录」里交的）：同一份载荷加代录标记
    （载荷 16），由 CC 桌面版在 Express 界面里录、不直写；回执照直写同一条（`job_changed`）。回这次的结论（代录交单用）。
    代录按批次的任务号（``task``）取任务会话的本对话账套（`conversation.for_task`）。CC 对话里直写只推已开始计划里的单
    （:func:`plan_refusal`）。"""
    if doctype not in DIRECTIONS:
        return
    if session and not operator:
        # CC 引导确定时提交、排进后台的（`queue` 带来的对话）：照那段对话的本对话账套与写入计划写
        with conversation.for_session(session):
            return send(doctype, name)
    if not operator:
        refused = plan_refusal(doctype, name)
        if refused:
            return refused
        return _send(doctype, name, None, poll=poll)
    with conversation.for_task((operator or {}).get("task")):
        return _send(doctype, name, operator)


def _conversation_lost(company, operator) -> str:
    """代录交单、CC 对话里的直写（硬拦，11-30 管钱底线「只写对话选中的账套」）：这一次是在对话 / 代录任务里交的，却拿不到这家的
    本对话账套（任务找不到会话、会话挂的不是这家）→ 回 ``ledger_needed`` 停下，不退回按单据日期另选一本写。网页、LINE、每分钟巡检
    不在对话里，照旧按日期。"""
    if not (operator or conversation.session()):
        return ""
    if conversation.pinned(_company(company)) is None and enabled(company):
        return conversation.LEDGER_NEEDED
    return ""


# 写回前再核的账本栏与单据状态（准备途中提交过、作废恰好在这个空档完成：状态变了也放弃这次排件，11-28 B ③）
LEDGER_SEEN = ("ledger_state", "ledger_job", "ledger_reason", "ledger_book", "ledger_needed", "status")


def _ledger_seen_of(row) -> tuple:
    return tuple(str(row.get(field) or "") for field in LEDGER_SEEN)


def _ledger_seen(doctype, name) -> tuple:
    """锁内（SELECT … FOR UPDATE）重读这张单此刻的账本栏。"""
    return _ledger_seen_of(frappe.db.get_value(doctype, name, list(LEDGER_SEEN), as_dict=True, for_update=True) or {})


def _polled(row) -> bool:
    """每分钟巡检（:func:`poll`）该交的单：排队中、还没有件，或停在会自己好的原因上（:data:`contracts.POLL_REASONS`）。"""
    return not row.ledger_job and (row.ledger_state == contracts.QUEUED or (row.ledger_reason or "") in contracts.POLL_REASONS)


# 记代录任务号的单据（收单记录只会提交成这两种，`operator._submit_intake`）
TASK_FIELD = {PURCHASE: ("ledger_task",), SALES: ("ledger_task",)}
TASK_CACHE = "pearnly_erp_task_open"


def task_open(task) -> bool:
    """代录任务还没结束：不是完成 / 停止、也没失效（共用层 `express_operator.tasks.expired` 现有判法：7 天没动静、同公司开了更新的任务）。
    任务删了算结束。只读。"""
    from pearnly_core.express_operator import tasks

    if not task:
        return False
    seen = getattr(frappe.local, TASK_CACHE, None)  # 一轮巡检（:func:`poll`）里一个任务只查一次；别处现查
    if seen is not None and task in seen:
        return seen[task]
    doc = frappe.get_doc(tasks.DOCTYPE, task) if frappe.db.exists(tasks.DOCTYPE, task) else None
    found = bool(doc) and doc.status not in tasks.FINAL and not tasks.expired(doc)
    if seen is not None:
        seen[task] = found
    return found


def claim_task(doctype, name, task) -> None:
    """代录交单前把这张单记到这一次交单的任务名下（旧任务已结束后在新任务里再交：巡检按新任务判，`task_open`）。同任务不写。"""
    if not task or doctype not in TASK_FIELD:
        return
    before = frappe.db.get_value(doctype, name, "ledger_task", for_update=True)  # 行锁：随后 `_send` 同一把锁
    if before != task and not task_open(before):  # 旧任务还开着就仍归它（两个任务同时交同一张时不来回改）
        frappe.db.set_value(doctype, name, "ledger_task", task, update_modified=False)


def operator_units(payload, book, device) -> tuple:
    """代录的单换成那台电脑录得对的单位（`desktop_units.for_operator`）→ ``(载荷, 停下原因)``；预检（`operator.legacy_row`）同一判法。
    ``device``：钉的电脑，空 = 他没登记过电脑（按旧版判）。"""
    from pearnly_core.cc_desktop import devices

    peer = devices.peers().get(device) if device else None
    return desktop_units.for_operator(payload, prepare.book_facts(facts.load(book["key"])), peer.payload_version if peer else None)


def _send(doctype, name, operator, poll=False):
    if not poll and not operator and operator_owned(doctype, name):
        return {"status": "held", "reason": contracts.OPERATOR_OWNED}
    # 行锁（原生 SELECT … FOR UPDATE，锁到这次准备写回、提交为止）：同一张单的几次准备（提交后的后台一轮、每分钟 poll、答题后
    # `api.answer`、代录交单、收银日汇总合成后的同步交）一次只进一个，后来的在锁里读到已排的件就退出（11-16 验收：两次准备并行，
    # 晚落库的那次把答题后的账套与要问的项盖回去；按件数现算请求号时还会排出第二件、写两次账）
    row = frappe.db.get_value(doctype, name, ["name", "creation", "status", "owner", *LEDGER_SEEN, "ledger_target",
                                              "ledger_book_from", *TASK_FIELD.get(doctype, ())], as_dict=True, for_update=True)
    # 巡检的放在拿到行锁之后：先做普通读会建读视图，锁到以后读到的记忆（选过哪本账套）还是等锁之前的，会照人刚改掉的那本写（D-213 独立审查）
    if poll and not operator and operator_owned(doctype, name):
        return {"status": "held", "reason": contracts.OPERATOR_OWNED}
    if row and row.ledger_target == mrerp_contracts.LEDGER_MRERP and mrerp.enabled():
        return mrerp_push.send(doctype, name)  # 账本是 MR.ERP 的单（「再写一次」、对话直写）：走 MR.ERP 导入直写
    if not row or row.status != ready(doctype) or row.ledger_job or row.ledger_state not in contracts.OPEN_STATES:
        return {"status": "already_queued" if row and row.ledger_job else "not_ready"}
    if not operator and taken_back(row):
        return {"status": "held", "reason": row.ledger_reason}  # 撤回、代录停止了的：晚到的后台准备不接，人点【重试】/ 明确再推先放回排队
    if poll and not _polled(row):
        # 巡检用普通读列出这张时它还该交，拿到锁时已被别的路径改了（转成要人选、被人改原因…）：按锁内的现值放弃，不准备、不排件
        # （11-28 B ③b：按旧值决定要不要写）。人工「再写一次」、答题后的 `resume` 不带 ``poll``，照原路径
        return {"status": "skipped", "reason": row.ledger_reason or ""}
    if poll and row.get("ledger_task") and task_open(row.ledger_task):
        # 代录任务的单（交单时提交、与单据同一事务记下任务号，`queue`）：任务没结束就归代录，巡检不接——包括提交到代录拿行锁之间
        # 那一下（masters-match-2 小窗口）与那次请求中途出错留下的排队单（在写入计划里再写一次即交代录）；任务完成 / 停止 / 失效后
        # 巡检接走，按单上记的本对话账套写（12-02 D(a')，按归属判、不按时间）
        return {"status": "skipped", "reason": row.ledger_reason or ""}
    company = company_of(doctype, name)
    if not enabled(company):
        # 排上之后这家公司断开了（断开时撤单与这一件同时发生）：不写，照实标已断开
        _set(doctype, name, {"ledger_state": contracts.DETACHED, "ledger_reason": contracts.DISCONNECTED,
                             "ledger_needed": None})
        frappe.db.commit()
        return {"status": "held", "reason": contracts.DISCONNECTED}
    stop = printed.hold(doctype, name)
    if stop:
        _set(doctype, name, {"ledger_state": contracts.HELD, "ledger_reason": stop, "ledger_needed": None})
        frappe.db.commit()
        return {"status": "held", "reason": stop}
    body = document(doctype, name)
    if doctype == POS_DAY and body.get("net_negative"):
        # 同一天的退货冲减后是负数（共用约定 `net_day`）：不硬写，停下交人
        _set(doctype, name, {"ledger_state": contracts.HELD, "ledger_reason": pos_day.NET_NEGATIVE, "ledger_needed": None})
        frappe.db.commit()
        return {"status": "held", "reason": pos_day.NET_NEGATIVE}
    if (doctype in (STOCK, COUNT) and not body["lines"]) or (doctype == POS_DAY and body.get("empty")):
        # 整份盘点 / 物料调整单轧差后没有要调的（只有仓位之间挪动）、收银日一天全退（冲减后全部为 0）：Express 里什么都不用写
        _set(doctype, name, {"ledger_state": None, "ledger_reason": "", "ledger_needed": None})
        frappe.db.commit()
        return {"status": "nothing_to_write"}
    if poll and row.ledger_reason == contracts.BOOK_AWAY:
        back = choices.returned(target.pick(_company(company), body["date"]), row.ledger_needed)
        if back is None:
            return {"status": "held", "reason": row.ledger_reason}
        if not back:  # 选过的已经被人删掉、名单里剩的没有一本是人选过的：不自己写，等人答
            _set(doctype, name, {"ledger_reason": f"{contracts.CHOICE}:{choices.ACCOUNT_SET}"})
            frappe.db.commit()
            return {"status": "held", "reason": f"{contracts.CHOICE}:{choices.ACCOUNT_SET}"}
    lost = _conversation_lost(company, operator)
    if lost:
        _set(doctype, name, {"ledger_state": contracts.HELD, "ledger_reason": lost, "ledger_needed": None})
        frappe.db.commit()
        return {"status": "held", "reason": lost}
    result, vat_fields, unmapped = _prepare_body(doctype, company, body)
    # 写回前再核：准备途中可能提交过（主档落地「不带着事务等」，`masters`），行锁随之放开；锁内重读，账本栏与开始时不一样
    # （这期间有人答了题、另一次准备已排件或停下）就放弃这次的结论，以后到的为准，不盖回旧的「停下、要问」、不再排一件
    if _ledger_seen(doctype, name) != _ledger_seen_of(row):
        frappe.db.rollback()
        now = frappe.db.get_value(doctype, name, ["ledger_state", "ledger_job", "ledger_reason"], as_dict=True) or {}
        if now.get("ledger_job"):
            return {"status": "already_queued"}
        return {"status": "held" if now.get("ledger_state") == contracts.HELD else "not_ready",
                "reason": str(now.get("ledger_reason") or "")[:300]}
    book = result.get("book") or {}
    # 停下时记这次准备用的那本（要问的项按它出、网页按它列选项）；没选出时：单上记着本对话账套就不改写（原来写空，会抹掉对话那本）
    kept = {"ledger_book": book["key"]} if book.get("key") else {} if conversation.recorded(row) else {"ledger_book": None}

    def settle(values):
        with stock_keep.booked(doctype, name, values):   # 这次准备选定的那本和原来记的不是同一本：结存当场跟着变
            _set(doctype, name, values)

    if "failed" in result:
        settle({"ledger_state": contracts.FAILED, "ledger_reason": result["failed"][:500], "ledger_needed": None, **({"ledger_book": book["key"]} if book.get("key") else {})})
    elif "hold" in result:
        settle({"ledger_state": contracts.HELD, "ledger_reason": result["hold"][:500], **kept,
                "ledger_needed": json.dumps(result.get("needed") or [], ensure_ascii=False) or None})
        if result["hold"].startswith(contracts.CHOICE) and result["hold"] != (row.ledger_reason or ""):
            # 提交时还问不了（主档那时还没读到），读到后才发现要人选：同样主动弹出，只在要问的变了时推一次
            frappe.publish_realtime(NEEDED_EVENT, {"doctype": doctype, "name": name}, user=row.owner, after_commit=True)
    elif unmapped:
        # 单上的仓在 Express 里没有对应的仓库（主档同步已读过、仍没有码）：不写进 Express 主仓，停下交人（G15）；
        # 在 Express 建好同名仓库、主档同步认领后「再写一次」，或在 Express 里手工处理后标记已处理
        settle({"ledger_state": contracts.HELD, "ledger_reason": contracts.WAREHOUSE_UNMAPPED, **kept,
                "ledger_needed": None})
    else:
        settle({"ledger_book": book["key"], "ledger_needed": None, "ledger_sent_at": now_datetime()})
        payload = result["payload"]
        adopt_units(doctype, name, payload, book)  # overwrite-ok: 物料在里面加锁重读，只在单位仍没人写过时写
        payload = ticket_units.in_base_units(payload, _told_lines(doctype, name, payload.get("items")))
        too_fine = desktop_units.unfit(payload)
        if too_fine:
            # 换成基本单位后小数多到 Express 存不下（2.5 × 0.3333）：同写账规则那道检查，不悄悄舍入，由人改单位或数量
            _set(doctype, name, {"ledger_state": contracts.FAILED, "ledger_reason": too_fine, "ledger_sent_at": None})
            frappe.db.commit()
            return {"status": "failed", "reason": too_fine}
        if operator:
            from pearnly_core.express_operator import contracts as operator_contracts

            # 定制菜单的子菜单多个候选（评估 2026-11-05 修法 D）：这家这份账套这种单记住的菜单文字，与按单据付款方式认的现金 / 转账
            payload = operator_contracts.for_operator(
                payload, operator, form_choice=choices.operator_form(company, book["key"], payload.get("doctype")),
                pay_route=operator_pay_route(doctype, name),
                # 中途配方外的业务选择框这家公司答过的（CC 桌面版 1.12.23 照点，旧版忽略）
                dialog_answers_by_digest=choices.operator_dialogs(company, book["key"]))
        if vat_fields:
            # 混有免税商品的现销日汇总 / 混合税率的采购：税记录的应税基数按规则交（载荷 9，旧版 CC 诚实拒收）
            payload = {**payload, "vat_fields": vat_fields,
                       "payload_version": max(int(payload.get("payload_version") or 1), pos_day.VAT_FIELDS_PAYLOAD_VERSION)}
        version = int(payload.get("payload_version") or 1)
        # 一张单同时最多一件没撤销的写账件（作废件另算）：清掉 `ledger_job` 重交的路径（再写一次、改选对方档、代录再录）
        # 都先撤旧件；锁里仍见没撤销的就不再排（接回它），不会因并发或漏撤排出第二件、写两次账
        earlier = jobs.of_source(doctype, name)
        live = [job for job in earlier if job["status"] != "cancelled"
                and not str(job.get("request_key") or "").startswith(stock_entry.VOID_REQUEST)]
        if live:
            _set(doctype, name, {"ledger_job": live[-1]["job"]})
            frappe.db.commit()
            return {"status": "already_queued"}
        # 代录归点开始的人、钉在他自己的电脑上（谁的活谁的电脑做，12-22 真机：同一本账套挂两台时落到了另一台）；直写仍归开单人、领单时判
        actor = frappe.session.user if operator else actor_of(doctype, row, book["key"])
        from pearnly_core.express_operator import contracts as operator_contracts, left_empty

        void = operator_contracts.void_of(operator)
        pinned = left_empty.route(operator, jobs.pin(actor, book["key"], chosen=str(void.get("computer") or operator.get("computer") or ""),
                                                     version=version)) if operator else ""
        if pinned is None:
            # 他自己的电脑没有一台能写这份账套：停下说明，不落到同事的电脑上（代录要占用那台的 Express）；他的电脑报上来后任务再交
            _set(doctype, name, {"ledger_state": contracts.HELD, "ledger_reason": contracts.NO_WRITER})
            frappe.db.commit()
            return {"status": "held", "reason": contracts.NO_WRITER}
        if operator:
            payload, unfit = operator_units(payload, book, pinned)
            if unfit:
                # 旧版电脑的单位框带出的单位装不下这个数：不录，由人改单位或数量（同 :func:`_unfit`）
                _set(doctype, name, {"ledger_state": contracts.FAILED, "ledger_reason": unfit[:500], "ledger_sent_at": None})
                frappe.db.commit()
                return {"status": "failed", "reason": unfit[:300]}
        # 撤掉的那几件（与作废件）占着原来的请求号：后面的按第几件编号。锁里、且已核过没有没撤销的件，这个数只在显式撤旧件
        # 再交时增加，不会因并发现算成下一件（编号算法与线上已排的件一致）
        key = (f"{OPERATOR_KEY}{operator['id']}:" if operator else f"erp:{DIRECTIONS[doctype]}:") + body['ref'] \
            + (f"#{len(earlier) + 1}" if earlier else "")
        job = jobs.enqueue(source_doctype=doctype, source_name=name, request_key=key,
                           actor=actor, book_key=book["key"], payload=payload, payload_version=version,
                           label=body["number"], route_device=pinned)
        _set(doctype, name, {"ledger_job": job["job"]})
        # 交进队列这一刻就记下此刻为什么还没人写（电脑没开 / 没连 CC / 够不到账套），不等每分钟巡检（12-03 真机：测试环境调度停着时
        # 原因一直空，LINE 回执与列表都只说「录入中」）；写成 / 被领走时由 :func:`job_changed` 清掉
        waits = jobs.waiting_computer(job["job"]) if pinned else None
        note = contracts.waiting_computer(waits) if waits is not None else (
            "" if pinned else idle_note(actor, company_of(doctype, name), book["key"]))
        if note:
            # 带上状态：LINE 上等这张结果的人当场收到「录入中 · 原因」（`pending.line_changed` → `contracts.waiting_on_person`）
            _set(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_reason": note})
    frappe.db.commit()
    if "failed" in result:
        return {"status": "failed", "reason": result["failed"][:300]}
    if "hold" in result:
        return {"status": "held", "reason": result["hold"][:300]}
    if unmapped:
        return {"status": "held", "reason": contracts.WAREHOUSE_UNMAPPED}
    return {"status": "sent", **({"computer": pinned} if pinned else {})}


def paid_method(doctype, name) -> str:
    """已付清 / 已收清的采购、销售单上的付款方式（单据选项里的码：cash / transfer / promptpay / bank / cheque / other），定不下来、没付清回空。
    采购按付款明细（撤销过的不算），几次不一样回 :data:`MIXED`；没有明细按单头「付款方式」（``payment_method``）。没付清的单不给
    （赊购 / 赊销；采购的付款方式默认是现金，不算数）。"""
    if doctype == PURCHASE:
        row = frappe.db.get_value(doctype, name, ["is_paid", "payment_status", "payment_method"], as_dict=True) or {}
        paid = bool(row.get("is_paid")) or row.get("payment_status") == "paid"
    elif doctype == SALES:
        row = frappe.db.get_value(doctype, name, ["payment_status", "payment_method"], as_dict=True) or {}
        paid = row.get("payment_status") == "paid"
    else:
        return ""
    if not paid:
        return ""
    header = str(row.get("payment_method") or "")
    if doctype != PURCHASE:
        return header
    every, methods = [], []
    for item in frappe.get_all(PURCHASE_PAYMENT, filters={"parent": name, "parenttype": doctype},  # bounded: 一张单的付款明细
                               fields=["method", "is_reversal"], order_by="idx asc", limit_page_length=PAYMENT_ROWS_MAX):
        if item.get("is_reversal"):
            methods = []  # 撤销付款冲掉前面的全部（`purchasing.entry._reverse_payments`）：之后怎么付的才算
        elif item.get("method"):
            methods.append(str(item["method"]))
            every.append(methods[-1])
    methods = methods or every
    if len(set(methods)) > 1:
        return MIXED
    return methods[0] if methods else header


MIXED = "mixed"  # 几次付款方式不一样：没有哪一种说得上是这张单的


def operator_pay_route(doctype, name) -> str:
    """代录载荷 ``operator.pay_route``：单上的付款方式（:func:`paid_method`，几次不一样时按单头）认现金 / 转账，定不下来回空
    （`pearnly_core.express_operator.menu_choice.pay_route`）。"""
    from pearnly_core.express_operator.menu_choice import pay_route

    method = paid_method(doctype, name)
    return pay_route(frappe.db.get_value(doctype, name, "payment_method") if method == MIXED else method)


PURCHASE_PAYMENT = "ERP Purchase Payment"
PAYMENT_ROWS_MAX = 200  # 一张采购单的付款明细（正常几行）


def mrerp_run(doctype, name):
    """（后台任务）账本是 MR.ERP 的单导入一次（`mrerp.push.run`）：建单据仍用本模块的 :func:`document`（交给写账规则的同一形状）。"""
    return mrerp_push.run(doctype, name, document, link_mrerp)


def mrerp_look_again(doctype, name):
    """（后台任务）结果不明的单系统自己去 MR.ERP 找一次（`mrerp.push.look_again`）。"""
    return mrerp_push.look_again(doctype, name, link_mrerp)


def link_mrerp(doctype, name, company, codes, prepared, book) -> None:
    """写进 MR.ERP 后，把那边实际用的代码挂回这张单的对方与随单建的本地物料（:func:`link_party` / :func:`link_products`，与写 Express
    同一条规则），人选的单位写回物料与单据行（:func:`adopt_units`）。不挂的话主档同步认不出，会另建一件同名的（12-24 D-71）。"""
    from pearnly_core.mrerp import new_units
    from pearnly_core.mrerp.push import known_parties

    if doctype not in LINES:
        return
    link_party(doctype, name, company, codes.get("party"), mrerp_contracts.LEDGER_MRERP)
    told = ((prepared.get("payload") or {}).get("mappings") or {}).get(known_parties.MAPPING) or {}
    for subject in known_parties.written_new(told, prepared.get("direction"), codes.get("party")):
        choices.replace(company, "party", subject, choice_rules.NEW, codes["party"], mrerp_contracts.LEDGER_MRERP, str((book or {}).get("key") or ""))  # loop-query: 同一家记过的几条（一般一条）
    if _moved_on(company, mrerp_contracts.LEDGER_MRERP):
        frappe.db.commit()  # 上面换过的答案；物料的单位、代码都不挂了
        return
    items = codes.get("items") or []
    units = ((prepared.get("payload") or {}).get("mappings") or {}).get(new_units.MAPPING) or {}
    table = (mrerp_push.choices.observed(prepared["company"], book) or {}).get("unit") or []
    told = [{"name": line[1][:50], "unit_code": units.get(new_units.product_code(line[1])) or ""} for line in _product_lines(doctype, name)]
    names = {row["code"]: row.get("name") or row["code"] for row in table}
    adopt_units(doctype, name, {"items": told}, book, names)  # overwrite-ok: 物料在里面加锁重读，只在单位仍没人写过时写（同 Express 那处）
    link_products(doctype, name, company, [{"name": item["name"], "code": item["code"]} for item in items],
                  {item["code"] for item in items if item.get("created")}, mrerp_contracts.LEDGER_MRERP)
    frappe.db.commit()


def detach(company) -> int:
    """断开 Express（公司页「断开」、取消勾选）：这家公司排队中、停下的单不再写 —— 还没被电脑领走的写账件撤掉，单据标「已断开」
    （原因 :data:`contracts.DISCONNECTED`），页面照常看得见；电脑正在写的撤不了，结果回来照记（写成了记写入，没写成标已断开，
    见 :func:`job_changed`）。已写进 Express 的单不动（之后在 ERP 作废照样排 Express 作废）。回标了几张。"""
    from pearnly_erp_portal.inventory import warehouses

    count = 0
    for doctype in DIRECTIONS:
        mine = ({"warehouse": ["in", warehouses.names_of(company) or [""]]} if doctype in (STOCK, COUNT)
                else {"company": company})
        filters = {"ledger_state": ["in", contracts.OPEN_STATES], **mine}
        fields = ["ledger_job", *(["ledger_target"] if doctype in mrerp_push.DIRECTIONS else [])]
        skipped = []
        while True:
            names = frappe.get_all(doctype, filters={**filters, "name": ["not in", skipped or [""]]},  # bounded: 一批 POLL_MAX，改完不再命中
                                   pluck="name", order_by="modified asc", limit_page_length=POLL_MAX)
            for name in names:
                row = frappe.db.get_value(doctype, name, fields, as_dict=True) or {}
                if row.get("ledger_target") == mrerp_contracts.LEDGER_MRERP:
                    if mrerp_push.let_go(doctype, name):  # loop-query: 只有公司从 MR.ERP 改接过 Express 的单
                        count += 1
                    else:
                        skipped.append(name)
                    continue
                job = jobs.find_by_name(row["ledger_job"]) if row.get("ledger_job") else None
                if job and job["status"] in ("queued", "manual"):
                    # 回执记回单据（`job_changed`），随后改成已断开；结果不明的不撤，单据停在「结果不明」等核对
                    if jobs.drop(job["job"], jobs.DISCONNECTED)["status"] != "cancelled":  # loop-query: 一批 POLL_MAX
                        skipped.append(name)
                        continue
                elif job and job["status"] not in ("cancelled", "done"):
                    if job["status"] == "leased":
                        jobs.request_cancel(job["job"], jobs.DISCONNECTED)  # loop-query: 同上；这一轮没写进去就撤掉，不再派
                    skipped.append(name)  # 电脑正在写：等结果
                    continue
                _set(doctype, name, {"ledger_state": contracts.DETACHED, "ledger_reason": contracts.DISCONNECTED,
                                     "ledger_needed": None})
                count += 1
            if len(names) < POLL_MAX:
                break
    return count


VOIDED = "voided"


def void(doctype, name):
    """ERP 作废一张单时（作废事务里叫）：还没写进 Express 的，排队中 / 转人工的写账件撤掉、清账本栏（电脑正在写的撤不了，写完回执
    到了见 `job_changed`）——出入库单、采购单、销售单都这样（11-13：采购 / 销售放行排队后作废，原来照冻结载荷写进 Express）。
    已写进去的出入库单再排一件「照 Express 原生作废原单」的写账（出入库第一期 B 段 ①）；采购 / 销售没有原生作废载荷，不排。
    准备不了（账套不在了）记在作废栏上，人看到后处理。"""
    if doctype not in (STOCK, PURCHASE, SALES):
        return
    with stock_keep.kept(doctype, name, voided=True):   # 账本没变，不会有人再排对齐：结存在这里当场跟上
        _void(doctype, name)


def _void(doctype, name):
    """:func:`void` 里账本栏与写账件那一段；ERP 早已作废、电脑这时才写完的（:func:`job_changed`）直接走这里。"""
    fields = ["name", "creation", "owner", "ledger_state", "ledger_docnum", "ledger_job", "ledger_reason"]
    # 加锁读（作废事务已锁着这张单）：普通读是事务开头的旧值，看不到另一路刚排上的写账件，撤不掉它，作废了的单照样写进 Express
    # （关快照隔离后，11-28 B ③）
    row = frappe.db.get_value(doctype, name, fields + (["ledger_void_job"] if doctype == STOCK else []), as_dict=True,
                              for_update=True)
    if not row or row.get("ledger_void_job"):
        return
    # 不变式（11-28 B ③）：作废的单没有没撤销的写账件。按来源单据在写账件表里加锁找出全部还没写的（排队中、转人工）一律撤掉，
    # 不只认单据上记的 ``ledger_job``：作废前用旧副本保存过的路径（「修改」作废原单、别的事务里调作废）会把它盖回空。
    # 「照 Express 原生作废原单」那一件不在此列。电脑正在写的撤不了，写完回执到了再按作废处理（`job_changed`）。
    # 结果不明的（电脑领走后没了回执）不撤：单据停在「结果不明」，迟到的回执说写成了再照作废处理，说没写进去才撤（12-23）
    unwritten, kept = _cancel_unwritten(doctype, name)
    # 迟到写成转人工（停下，但确实写进了 Express、单号在单据上，11-28 ④）按已写入作废：不清账本栏（清了就成了「没写过」，
    # Express 里那张没人管；「修改」作废原单后再写新单也不会被当成第一张），出入库照样排作废原单
    late = row.ledger_state == contracts.HELD and row.ledger_reason == contracts.MOVED_DURING_WRITE and bool(row.ledger_docnum)
    if row.ledger_state in contracts.OPEN_STATES and not late:
        if kept:
            return
        # 还没写进去：排队中的写账撤掉（电脑正在写的撤不了，写完回执到了再作废，见 `job_changed`；验收 10-25）
        job = jobs.find_by_name(row.ledger_job) if row.ledger_job else None
        if job and job["job"] not in unwritten and job["status"] in ("queued", "manual"):
            # 单据上记的那件照旧也撤（与按来源单据撤的取并集）；结果不明的同上不撤
            if jobs.drop(job["job"], "voided")["status"] != "cancelled":
                return
        if not job or job["job"] in unwritten or job["status"] in ("queued", "manual", "cancelled"):
            _set(doctype, name, {"ledger_state": None, "ledger_job": None, "ledger_reason": "", "ledger_needed": None})
        return
    if doctype != STOCK or not (late or row.ledger_state in (contracts.WRITTEN, contracts.MISMATCH)):
        return
    if not row.ledger_docnum:
        # 人核对后记了已入账、没填单号（`resolve_unknown`）：不知道作废 Express 里哪一张，照实说作废后还在 Express，由人去作废
        _set(doctype, name, {"ledger_void_state": contracts.HELD, "ledger_void_reason": contracts.VOIDED_AFTER_WRITE})
        return
    company = company_of(doctype, name)
    result = stock_entry.void_payload(name, _company(company)) if company else {"hold": contracts.NO_BOOK}
    if "hold" in result:
        _set(doctype, name, {"ledger_void_state": contracts.HELD, "ledger_void_reason": result["hold"][:500]})
        return
    payload = result["payload"]
    job = jobs.enqueue(source_doctype=doctype, source_name=name, request_key=stock_entry.VOID_REQUEST + ref(name, row.creation),
                       actor=frappe.session.user or row.owner, book_key=result["book"]["key"], payload=payload,
                       payload_version=int(payload["payload_version"]), label=row.ledger_docnum)
    _set(doctype, name, {"ledger_void_state": contracts.QUEUED, "ledger_void_job": job["job"], "ledger_void_reason": ""})


def _cancel_unwritten(doctype, name) -> tuple:
    """撤掉这张单全部还没写的写账件（排队中、转人工；不含原生作废那一件），回（撤掉的件名，结果不明没撤的件名）。加锁读：别人刚排上的
    也看得到。"""
    rows = frappe.db.sql(f"""SELECT name, request_key FROM `tab{jobs.JOB}` WHERE source_doctype = %s AND source_name = %s
        AND status IN ('queued', 'manual') FOR UPDATE""", (doctype, name), as_dict=True)
    done, kept = set(), set()
    for row in rows:
        if str(row.request_key or "").startswith(stock_entry.VOID_REQUEST):
            continue
        (done if jobs.drop(row.name, "voided")["status"] == "cancelled" else kept).add(row.name)
    return done, kept


def _void_changed(view):
    doctype, name = view.get("source_doctype"), view.get("source_name")
    status = view.get("status")
    waits = status in ("queued", "leased") and view.get("outlet") != unknown_rules.ASK  # 原来那台核不了、要问人的不说录入中（同 :func:`_state`）
    state = VOIDED if status == "success" else contracts.QUEUED if waits else contracts.HELD
    values = {"ledger_void_state": state, "ledger_void_job": view.get("job"),
              "ledger_void_reason": "" if state != contracts.HELD else str(view.get("reason") or "")[:500]}
    if state == VOIDED:
        _set(doctype, name, values)
        stock_keep.read_again(company_of(doctype, name))   # 账本变了、还没读回：读回来再对齐
        return
    if not frappe.db.get_value(doctype, name, "ledger_void_state"):
        # 刚排上（`_void` 里 `jobs.enqueue` 当场回调到这里）：作废的结存由外层 :func:`void` / :func:`resolve_unknown` 一起算，这里再补就多扣一份
        _set(doctype, name, values)
        return
    with stock_keep.kept(doctype, name):   # 没做成、又排上去：账本没变，结存当场跟着账本 / 扣掉冲销
        _set(doctype, name, values)


def _state(view):
    status = view.get("status")
    if status == "success":
        return contracts.MISMATCH if view.get("verify_state") == "mismatch" else contracts.WRITTEN
    if status == "queued" and view.get("outlet") == unknown_rules.ASK:
        return contracts.HELD  # 还等着原电脑核、它此刻核不了：不再说「录入中」，停在结果不明、问人（12-24）；它回来领走就变回去
    if status in ("queued", "leased"):
        return contracts.QUEUED
    if status == "cancelled" and view.get("reason") == jobs.NOT_ENTERED:
        return contracts.HELD  # 人核对过、没有入账（`jobs.resolve`）：停下，点【重试】从头再写
    if status == "cancelled" or str(view.get("reason") or "") in contracts.AUTO_RETRY_REASONS:
        # 转人工的件没人会自己再交：原因与「每分钟再试」的同码时（代录钉的电脑断开了，`jobs.release_pins` 的没有能写的电脑）记失败，
        # 不记停下——停下 + 这些原因算「录入中」（`contracts.ledger_word`），人会一直等
        return contracts.FAILED
    return contracts.HELD


def _follow_up(doctype, name, state, values) -> None:
    """CC 对话里推的这张到点没等到结论（`cc_tools._follow_up` 记下了）：结论到了在那段对话里补一句（11-08 生产第 9 条，
    ``push_followup``）。只是补一句：出错只记日志。"""
    from pearnly_core.assistant import push_followup

    entered = state in (contracts.WRITTEN, contracts.MISMATCH)
    try:
        from pearnly_erp_portal.express import pending

        push_followup.tell("erp", f"{doctype}:{name}", entered, "Express", docnum=values.get("ledger_docnum") or "",
                           reason="" if entered else values.get("ledger_reason") or "",
                           explain=lambda raw: pending.reason_label(state, raw))
    except Exception:
        frappe.log_error(title="Push follow-up failed")


def still_wanted(view) -> bool:
    """电脑领单前问一次（11-13 作废单兜底）：来源单据已在 ERP 作废的写账件不要了（作废时撤写账件那一步没接上的路径也挡住）；
    「照 Express 原生作废原单」那一件照写。别的（收款、找不到单据）一律要，由原来的回执处理。"""
    doctype, name = view.get("source_doctype"), view.get("source_name")
    if doctype not in DIRECTIONS or not name:
        return True
    if str(view.get("request_key") or "").startswith(stock_entry.VOID_REQUEST):
        return True
    # 加锁读：领单那笔事务前面已有普通读（排头），关快照隔离后普通读看不到读视图之后才提交的作废（11-28 B ③，最后一道闸）
    row = frappe.db.get_value(doctype, name, ["status", "ledger_job"], as_dict=True, for_update=True)
    if not row:
        return True
    # 单据上记的已不是这件（被换掉的旧件；迟到写成转人工后还排着的那件，`job_changed`）：不交电脑写，Express 里不会多一张
    # （11-28 ④）。还没记上件的照旧要（换件都先撤旧件、再交新件，见 `_send`）
    return row.status != "void" and (not row.ledger_job or row.ledger_job == view.get("job"))


def _awaited(row, view) -> bool:
    """现在那件写成了，单据还在等它的结果：排队中 / 写入中；这件自己转了人工（结果不明 ``LOST``、代录半截单号）之后补报写成
    （共用通道只收这几种迟到的成功，`jobs.acknowledge`；单据有件时别的路径不会把它改成停下——`_send` 见有件就退出、答题与再写一次
    都先撤件）；同一份回执重放。别的（失败、已断开、已手工处理、已清空、已记着另一张单号、已转人工的迟到写成）都是被改过了。"""
    if row.ledger_state == contracts.QUEUED:
        return True
    if row.ledger_state == contracts.HELD:
        return row.ledger_reason != contracts.MOVED_DURING_WRITE
    # 同一件只写一次：人核对后记了已入账（单号没填、填错），原电脑后来报上真单号，照它的
    return row.ledger_state in (contracts.WRITTEN, contracts.MISMATCH) and (
        (row.ledger_docnum or "") == (view.get("docnum") or "") or bool(view.get("answered")))


def _hold_written(doctype, name, row, view):
    """写成了、单据却已不在等这件（主会话 11-28 定，同 MR.ERP 记结论遇到意外状态的第三种，`mrerp.push._conclude`）：Express 里有了
    这张，不记成干净的「已写入」，也不盖现在那件——转人工、停在结果不明（`MOVED_DURING_WRITE`），这件的单号记在单据上、
    ``ledger_job`` 指着它，另记一条错误日志带原状态、原来那件与单号。单据作废了的照「写进去后作废」。

    之后不再自动写：单据记着件，`_send` / 巡检 / 代录再录都不再排件，「再写一次」只认转人工的件；还排着的别的件（现在那件
    没被领走的、收回的）领单前由 `still_wanted` 撤掉。若被领走的那件之后也写成，回执照这里再记一次：两张单号在写账件表里各在各件
    那一行（``docnum``），单据记最后写成的那件，错误日志两张都带。"""
    frappe.log_error(title="ERP Express write landed after the document moved on",
                     message=f"{doctype} {name}: {row.ledger_state} {row.ledger_reason} job {row.ledger_job} "
                             f"Express {row.ledger_docnum or '-'}; job {view.get('job')} wrote Express {view.get('docnum') or '-'}")
    _set(doctype, name, {"ledger_state": contracts.HELD, "ledger_job": view.get("job"), "ledger_docnum": view.get("docnum") or "",
                         "ledger_reason": contracts.VOIDED_AFTER_WRITE if row.status == "void" else contracts.MOVED_DURING_WRITE,
                         "ledger_needed": None})
    stock_keep.read_again(company_of(doctype, name))
    if row.status != "void":
        frappe.get_doc(doctype, name).add_comment("Comment", _written_note(row, view))


def _written_note(row, view) -> str:
    """转人工时记在单据时间线上的一句（原生评论：谁、什么时候由时间线带出，同「已在 Express 手工处理」那条）：旧件 / 现在那件
    各写进 Express 的单号。旧 / 现在按写账件建的先后（单据记着的那件与这次写成的这件）；单据上原来记着另一张单号的，两张都写。"""
    landed, other = view.get("docnum") or "", row.ledger_docnum or ""
    current = not row.ledger_job or row.ledger_job == view.get("job") or str(
        frappe.db.get_value(jobs.JOB, view.get("job"), "creation") or "") >= str(
        frappe.db.get_value(jobs.JOB, row.ledger_job, "creation") or "")
    if other and other != landed:
        earlier, now = (other, landed) if current else (landed, other)
        return _(contracts.COMMENT_TWICE).format(earlier, now)
    return _(contracts.COMMENT_CHANGED if current else contracts.COMMENT_EARLIER).format(landed)


def job_changed(view):
    """共用写账队列里这张单有了新状态（同一事务里叫）：记回单据；第一次写进去后排一次主档同步（库存按 Express 对齐）。

    只认单据上现在那件（``ledger_job``；还没记上件的，如刚交进队列的那一次，也算）。加锁读单据：回执在电脑回报那笔事务里，
    关快照隔离后普通读可能是旧值（11-28 ④）。不是现在那件、或单据已因迟到写成转了人工的：没写成的不盖（现在那件为准），写成了的
    转人工（:func:`_hold_written`）；现在那件写成了、单据却已不在等它（:func:`_awaited`）同样转人工。作废照原规则。"""
    doctype, name = view.get("source_doctype"), view.get("source_name")
    if doctype not in DIRECTIONS or not name or not frappe.db.exists(doctype, name):
        return
    if str(view.get("request_key") or "").startswith(stock_entry.VOID_REQUEST):
        _void_changed(view)  # 作废那一件：记在作废栏上，写入时的单号与状态不动
        return
    row = frappe.db.get_value(doctype, name, ["status", "ledger_state", "ledger_job", "ledger_docnum", "ledger_reason"],
                              as_dict=True, for_update=True)
    if view.get("status") == "cancelled" and row.status == "void":
        # 单据作废后撤掉的那件（作废时撤、或领单前兜底 `still_wanted`）：清账本栏，不记成「失败」（11-13）；已写进 Express 的单
        # 撤的是多出来的件（作废时按来源单据全撤，11-28 B ③），写入状态与单号照旧留着（出入库单另排原生作废那一件）
        if row.ledger_state not in (contracts.WRITTEN, contracts.MISMATCH):
            _set(doctype, name, {"ledger_state": None, "ledger_job": None, "ledger_reason": "", "ledger_needed": None})
        return
    landed = view.get("status") == "success"
    held = row.ledger_state == contracts.HELD and row.ledger_reason == contracts.MOVED_DURING_WRITE
    if held or (row.ledger_job and row.ledger_job != view.get("job")):
        if landed:
            _hold_written(doctype, name, row, view)
        return
    if landed and row.status != "void" and not _awaited(row, view):
        _hold_written(doctype, name, row, view)
        return
    before = row
    before.company = company_of(doctype, name)
    state = _state(view)
    values = {"ledger_state": state, "ledger_job": view.get("job"), "ledger_docnum": view.get("docnum") or "",
              "ledger_reason": "" if state in (contracts.WRITTEN, contracts.QUEUED)
              else str(view.get("reason") or "")[:ack_rules.OPERATOR_REASON_MAX]}
    if view.get("status") == "cancelled" and state == contracts.HELD:
        values["ledger_job"] = None  # 没有入账、那件了结了：再写另交一件；那件万一迟到写成，按单据此刻的样子收（:func:`_awaited` / :func:`_hold_written`）
    _set(doctype, name, values)
    if state != contracts.QUEUED:
        _follow_up(doctype, name, state, values)
    if state not in (contracts.WRITTEN, contracts.MISMATCH) and not jobs.unknown(view) and before.company and not enabled(before.company):
        # 断开时电脑正在写、结果没写成（或撤掉的那件）：不再写，标已断开（:func:`detach`）；结果不明的照实留着
        _set(doctype, name, {"ledger_state": contracts.DETACHED, "ledger_reason": contracts.DISCONNECTED,
                             "ledger_needed": None})
        return
    if doctype == STOCK and state in (contracts.WRITTEN, contracts.MISMATCH) and \
            frappe.db.get_value(doctype, name, "status") == "void":
        _void(doctype, name)  # 电脑写的时候 ERP 这边已作废：写完立刻照 Express 原生作废原单
    if doctype in (PURCHASE, SALES) and state in (contracts.WRITTEN, contracts.MISMATCH) and \
            frappe.db.get_value(doctype, name, "status") == "void":
        # 电脑写的时候 ERP 这边已作废（撤不了）：Express 里有了这张，不记成干净的「已写入」，转人工、单号如实留着（11-13）
        _set(doctype, name, {"ledger_state": contracts.HELD, "ledger_reason": contracts.VOIDED_AFTER_WRITE})
        stock_keep.read_again(before.company)
        return
    if state in (contracts.WRITTEN, contracts.MISMATCH) and (before.ledger_state, before.ledger_docnum or "") != (
            state, values["ledger_docnum"]) and before.company:
        from pearnly_erp_portal.express import masters

        link_party(doctype, name, before.company, view.get("party_code"), contracts.LEDGER_EXPRESS, view.get("book_key") or "")  # overwrite-ok: 单据的公司提交后不变；对方档在里面另读，码以这张回执为准
        written_new_party(before.company, view)
        written_line_accounts(before.company, view)
        link_products(doctype, name, before.company, view.get("line_codes"), _created_items(view), contracts.LEDGER_EXPRESS, view.get("book_key") or "")
        masters.forget(view.get("book_key"))
        masters.queue(before.company)
    if view.get("status") == "manual" and _needs_choice(view.get("reason")):
        # 电脑写时才发现、要人在 ERP 里选一次的（疑似重复对方档、存货科目组不合格）：推给录入人，页面在线就直接弹出
        # 这张单的 Express 弹窗（用户 10-23：不让人去找右上角）
        owner = frappe.db.get_value(doctype, name, "owner")
        if owner:
            frappe.publish_realtime(NEEDED_EVENT, {"doctype": doctype, "name": name}, user=owner, after_commit=True)


NEEDED_EVENT = "pearnly_erp_express_needed"


def _needs_choice(reason):
    # 关账、库存不足也弹出（只有原因、能重试；10-24 验收：页面不自动弹）
    return ack_rules.error_code(reason) in prepare.PARTY_CODES | prepare.GROUP_CODES | prepare.SERVICE_VAT_CODES | prepare.WALK_IN_CODES | {
        "PERIOD_LOCKED", "STOCK_INSUFFICIENT"}


PARTIES = {SALES: ("ERP Customer", "customer"), PURCHASE: ("ERP Supplier", "supplier")}


def written_new_party(company, view):
    """按「新建」写成的对方：这家公司记忆里同一对方记成「新建」的改记成回执带回的码（共用 `choices.written_new_party`，Cowork 收回执
    同调），主档读回之前的下一张不再带 confirmed_new 又建一个重复档（12-04 审查）。"""
    code = str(view.get("party_code") or "").strip()
    job = frappe.db.get_value(jobs.JOB, view.get("job"), ["payload", "book_key"], as_dict=True) if code and view.get("job") else None
    if not job or not job.payload:
        return
    try:
        payload = json.loads(job.payload)
    except ValueError:
        return
    # 记成「新建」的对方加锁读出（同时来的回执、有人正改着的排队），只改此刻仍是「新建」的
    book = str(job.book_key or "")   # 记在写成的那一本名下（12-29）
    remembered = choices.locked_values(company, "party", choice_rules.NEW, book)
    for subject, value in choice_rules.written_new_party(remembered, payload, code):
        # 只在这一项此刻仍是「新建」时改（`choices.replace` 加锁读出再比）
        choices.replace(company, "party", subject, choice_rules.NEW, value, contracts.LEDGER_EXPRESS, book)  # loop-query: 同一对方记过的几条（一般一条）


def written_line_accounts(company, view):
    """写成的进项：每一条直接科目行实际记的费用科目按「对方 × 品名」记进这家公司的费用科目记忆（共用 `choices.written_line_accounts`，
    Cowork 收回执同调；直写、代录同一份，12-10 用户定）。同一对方下一张同品名的行照它，不再跟着这家对方记的那一个科目走。"""
    job = frappe.db.get_value(jobs.JOB, view.get("job"), ["payload", "book_key"], as_dict=True) if view.get("job") else None
    if not job or not job.payload:
        return
    try:
        payload = json.loads(job.payload)
    except ValueError:
        return
    book = str(job.book_key or "")
    label = str(((payload.get("supplier") if isinstance(payload, dict) else None) or {}).get("name") or "")
    for subject, value in choice_rules.written_line_accounts(payload):
        if choices.chosen(company, "account", subject, book) != value:  # loop-query: 一张单的几条费用行
            choices.remember(company, "account", subject, value, label, book=book)  # loop-query: 同上


def _moved_on(company, wrote) -> bool:
    """写成的是 ``wrote`` 那种账本，公司现在接着另一种（D-170）。都没接（刚断开）的不算：接回同一本时还用得着。"""
    now = choices.ledger_kind(choices.company_ledger(company)) if wrote else ""
    return bool(now) and now != wrote


def link_party(doctype, name, company, code, wrote="", book=""):
    """写进 Express 后，把单上还没挂码的对方档挂上电脑实际用的码（10-24 验收：手输新客户写进去后，同步回来又多一条）：
    这家公司已有挂这个码的档（选了现成档 / 同步先到）→ 单据改指那条，自动建的那条只这张单用过就停用；否则这条档只被这家
    公司的单用过 → 挂上这家公司和这个码，之后主档同步按码认它、不另建。别家公司也用过的本地档不动（各家共用）。
    ``wrote``：写成的是哪种账本。公司已换成另一种账本才到的回执不挂：那个编码不是现在这本账的（D-170）。"""
    party_doctype, field = PARTIES.get(doctype, (None, None))
    code = str(code or "").strip()
    if _moved_on(company, wrote):
        return
    current = frappe.db.get_value(doctype, name, field) if party_doctype and code and company else None
    if not current:
        return
    title, tax = PARTY_FACE[doctype]
    row = frappe.db.get_value(party_doctype, current, ["express_code", "express_company", title, tax], as_dict=True)
    if not row or row.express_code or (row.express_company or company) != company:
        return
    ledger = wrote or ledger_of(company)
    face, apart = row, _several_books(company, ledger)   # 几本账套里同一个编码可以是不同的家（D-257）
    mapped = next((row.name for row in frappe.get_all(party_doctype, filters={"express_company": company, "express_code": code, "is_active": 1},
                                                      fields=["name", "express_code", "ledger", title, tax], limit_page_length=equal_rows.LIMIT)
                   if text_search.same(row.express_code, code)  # 库里「等于」不论泰文声调（D-118）
                   and (row.ledger or ledger) == ledger   # 换过账本：另一本账同码的档不是它（D-139）
                   and (not apart or book_codes.same_party(face.get(title), face.get(tax), {"code": code, "name": row.get(title), "tax_id": row.get(tax)}))), None)
    if mapped and mapped != current:
        _set(doctype, name, {field: mapped})  # overwrite-ok: mapped 读自对方主档，不是这张单的旧值；单据只改指那个档
        if not frappe.get_all(doctype, filters={field: current, "name": ["!=", name]}, limit=1):
            frappe.db.set_value(party_doctype, current, "is_active", 0, update_modified=False)
        return
    if frappe.get_all(doctype, filters={field: current, "company": ["!=", company]}, limit=1):
        return
    frappe.db.set_value(party_doctype, current, {"express_company": company, "express_code": code, "ledger": ledger,
                                                    **_from_book(company, ledger, book)}, update_modified=False)


def _several_books(company, ledger) -> bool:
    return (ledger or contracts.LEDGER_EXPRESS) == contracts.LEDGER_EXPRESS and book_codes.several(_company(company))


def _from_book(company, ledger, book) -> dict:
    """几本账套的公司，回执挂上的编码记下是哪一本的：现用那本同步时不当它没了、也不把同码的别的档盖到它上面（D-257）。"""
    return {"express_claimed_from": book} if book and _several_books(company, ledger) else {}


LINES = {SALES: "ERP Sales Document Line", PURCHASE: "Purchase Line"}
# 引用商品的表 → 哪一列说明「是这张单的」（None：只要引用就算别处用过）；结存跟着流水走，不另看
PRODUCT_USES = {"Purchase Line": "parent", "ERP Sales Document Line": "parent", "ERP Sale Line": "parent",
                "ERP Stock Entry Line": "parent", "ERP Stock Movement": "ref_id", "ERP Stock Count Entry": None,
                "ERP Stock Count Item": None, "ERP Stock Opening": None}
# 同一批表 → 怎么认这一行是哪家公司的：明细表看主表上的公司 / 仓库 ``(主表, 栏)``，其余（None）直接看这一行的仓库
PRODUCT_OWNERS = {"Purchase Line": (PURCHASE, "company"), "ERP Sales Document Line": (SALES, "company"), "ERP Sale Line": ("ERP Sale", "warehouse"),
                  "ERP Stock Entry Line": (STOCK, "warehouse"), "ERP Stock Movement": None, "ERP Stock Count Entry": None,
                  "ERP Stock Count Item": None, "ERP Stock Opening": None}


def _created_items(view) -> set:
    """这一件写账时电脑真的新建出来的存货码（回执 ``new_masters``；旧版 CC 桌面版不报，空）。"""
    return {str(row.get("code") or "").strip() for row in (view.get("new_masters") or {}).get("products") or [] if isinstance(row, dict)} - {""}


def _book_name(value) -> str:
    """品名进账本后的样子（写账件与电脑回执里的就是它）：去掉泰文码页写不下的字（中文、日文整个没了）、截 50 字。两边都这样换过再比。"""
    from pearnly_core.express_rules.push.common import thai_dbf_safe

    return " ".join(thai_dbf_safe(str(value or "")[:50]).split())


def _only_line_named(lines, label):
    """没有行序号的回执按品名认行：唯一的那一行才算，回 None 是认不准。品名带着账本写不下的字的是没净化过的原文（MR.ERP 收得下），
    照原文比；其余两边都换成账本的样子比，几行变成同一个样子的不认。"""
    from pearnly_core.express_rules.push.common import thai_dbf_safe

    if not label:
        return None
    same = [entry for entry in lines if entry[1] == label] if thai_dbf_safe(label) != label else \
        [entry for entry in lines if _book_name(entry[1]) == _book_name(label)]
    return same[0] if same and len({entry[0] for entry in same}) == 1 else None


def _by_product_name(lines) -> list:
    """同 :func:`_product_lines`，品名换成 ERP 物料的：几本账套的公司，行上写的可能是它（`book_codes.settle_items`）。"""
    wanted = sorted({product for product, _label in lines if product})
    names = {row.name: row.product_name for row in frappe.get_all("ERP Product", filters={"name": ["in", wanted]},  # bounded: 一张单上的物料
                                                                 fields=["name", "product_name"], limit_page_length=0)} if wanted else {}
    return [(product, str(names.get(product) or "").strip()) for product, _label in lines]


def link_products(doctype, name, company, codes, created=(), wrote="", book=""):
    """写进 Express 后，把这张单随单自动建的本地商品挂上电脑实际用的存货码（同 :func:`link_party`；10-24：认不到的货物行
    提交时建本地档，电脑在 Express 里另建存货，几家公司的租户主档同步不认领本地档，会按新码再建一条同名档）。
    采购 / 销售：随单新建出来的（``created``）只要别家公司没用过就挂，对到账套原有存货的只认领只被这张单用过的本地档；出入库、盘点、
    收银日汇总（P3x：库存单里新建的、收银卖的）只认领没在别家公司的仓里动过库存的本地档。这家公司已有这一件的、已有别的档挂着这个码的，由 `code_holders` 定谁留着（D-274）。逐行按序号对上（收银日汇总按品名）、
    品名（按 :func:`_book_name` 比）也一致才认。``created``（:func:`_created_items`）：账套里这件是照 ERP 的基本单位新建的，ERP 自己定的包装换算记下来，主档同步时留着（单位名改成了
    账套的也认得）。``wrote``：同 :func:`link_party`，换了账本以后才到的回执不挂。"""
    if _moved_on(company, wrote):
        return
    lines = _product_lines(doctype, name) if company and isinstance(codes, list) else None
    if lines is None:
        return
    origin, several, company_row = _from_book(company, wrote, book), _several_books(company, wrote), _company(company)
    named = _by_product_name(lines) if isinstance(lines, list) and any(isinstance(row, dict) and not isinstance(row.get("seq"), int) for row in codes) else []
    merged, taken = set(), {}   # 这张单上已经并走的本地档；前面几行刚定下的 {编码: 档名}
    for row in codes:
        if not isinstance(row, dict):
            continue
        seq, code = row.get("seq"), str(row.get("code") or "").strip()
        label = str(row.get("name") or "").strip()
        if isinstance(lines, dict):
            line = _only_line_named(lines.values(), label)  # 收银日汇总：一行是几张小票合起来的，按品名认
        elif isinstance(seq, int):
            line = lines[seq - 1] if 1 <= seq <= len(lines) else None
        else:
            # 代录回执只报随单新建的存货 {name, code}、没有序号（`common.written_codes`）：按品名认，品名唯一的那一行才认
            line = _only_line_named(lines, label) or _only_line_named(named, label)
        if not code or not line or not line[0]:
            continue
        if line[0] in merged:
            continue
        product = frappe.db.get_value("ERP Product", line[0], ["product_name", "express_code", "express_company"], as_dict=True)  # loop-query: 一张单里的几件
        # 接上时随单 / 盘点里建的档已归这家公司、还没有码（`count.create_product_here`）：同对方档（`link_party`）照挂
        if not product or (product.express_company or company) != company:
            continue
        if doctype in LINES and rewritten.in_old({"creation": frappe.db.get_value(doctype, name, "creation")}, [(line[1], line[0])]):  # loop-query: 一张单里还没挂码的几件
            continue   # 早被旧版改写成另一件的（D-271）：写进去的不是它，码不挂给它
        if _book_name(label) not in {_book_name(line[1]), _book_name(product.product_name)}:
            continue
        if several:
            item_codes.written(company, line[0], code, label, book)   # 这件物料在这一本里就是这个编码（12-30）
        if product.express_code:
            taken.setdefault(code, line[0])
            continue
        elsewhere = _used_by_others(line[0], company) if doctype in LINES else _moved_elsewhere(line[0], company)  # loop-query: 一张单里还没挂码的几件，每件固定几张表各取一行
        # 不该挂码的（品名、物料对不上的、别家公司也用着的）都在这一行以前跳过：下面会让占着编码的那条让出来
        if elsewhere:
            continue
        receipt = code_holders.Receipt(company, company_row, book, wrote or contracts.LEDGER_EXPRESS, code, label, line[0], created=code in created,  # loop-query: 同上
                                       several=several, document=name, taken=taken)
        if not receipt.product or receipt.product["express_code"]:
            continue   # 等锁的时候别处已经挂上
        verdict, keeper = receipt.decide()
        if verdict == code_holders.MERGE:
            receipt.merge(keeper, lambda new, old=line[0]: _repoint(doctype, name, old, new), MOVED_BY.get(doctype))
            merged.add(line[0])
            taken.setdefault(code, keeper["name"])
            if doctype == STOCK:   # 行上附的库存卡先前更新到了并走的那条：行已改指留下的这条，照先后规则再更新一次
                from pearnly_erp_portal.products import stock_card

                stock_card.queue_entry(frappe._dict(name=name, lines=frappe.get_all("ERP Stock Entry Line", filters={"parent": name, "parenttype": STOCK, "product": keeper["name"]},  # loop-query: 一张单里并走的一两件  # bounded: 这一件的一两行
                                                                                    fields=["stock_card"], limit_page_length=0)))
        elif verdict == code_holders.APART:
            receipt.apart()
        if verdict != code_holders.LINK:
            continue
        # 对到的是账套原有的存货，单位可能和 ERP 的不同：别的单也用着时不挂，免得同步改了单位、那几张的数量跟着错。账套里照 ERP 这件新建的：
        # 第一张写成之前本公司已经开了几张单的也挂，不然主档同步又建一件同名的（12-24 D-71）
        if code not in created and doctype in LINES and _used_elsewhere(line[0], name):
            continue
        receipt.give_way()
        taken[code] = line[0]
        # 交给电脑的这一行是库存行（随单建的本地物料、出入库 / 盘点 / 收银的物料都按存货写），电脑建的就是库存品：码与「是库存品」一起挂，
        # 不然下一张单这件物料成了「有码、非库存」的 Express 费用品，被当成科目行问科目（12-14 拼车 C2-P2）
        frappe.db.set_value("ERP Product", line[0], {"express_company": company, "express_code": code, "express_stock": 1,
                                                     **({code_holders.CLAIMED_FROM: book} if receipt.holders and book else origin)},
                            update_modified=False)  # overwrite-ok: 以回执为准；这一件与占着编码的几条已在 `code_holders.Receipt` 里加锁重读
        if code in created:
            frappe.db.set_value("ERP Product Unit", {"parenttype": "ERP Product", "parent": line[0]}, ticket_units.SOURCE,  # loop-query: 一张单里新建的几件  # overwrite-ok: 写的是固定记号，不是由读到的值算出来的
                                ticket_units.OWN, update_modified=False)


MOVED_BY = {PURCHASE: "purchase", SALES: SALES, STOCK: "stock_entry"}   # 这张单的库存流水记的来源


def _repoint(doctype, name, old, new) -> None:
    """单上这件物料的行改指 ``new``（同 :func:`link_party`；数量、单位、金额不动）。只记账的行不动。"""
    table = {**LINES, STOCK: "ERP Stock Entry Line"}.get(doctype)
    if table:
        rows = frappe.get_all(table, filters={"parent": name, "parenttype": doctype, "product": old}, fields=["name", *(["item_type"] if doctype in LINES else [])],  # bounded: 一张单的明细
                              limit_page_length=0)
        for row in rows:
            if (row.get("item_type") or "goods") == "goods":
                frappe.db.set_value(table, row.name, "product", new, update_modified=False)  # loop-query: 同一件物料的一两行  # overwrite-ok: 写的是并进的那条，不是由读到的值算的


def adopt_units(doctype, name, payload, book, names=None) -> None:
    """随单新建、票面没写单位的物料：人选的单位（载荷行 ``unit_code``）写回 ERP 的物料与单据行，ERP 里显示的与写进 Express 的是同一个
    （12-23 D-38：原来留着系统默认的「ชิ้น」）。单位已有人写过的不动。单位名取这本账套的单位表
    （``names`` ``{码: 名}`` 给了就用它，MR.ERP 的）。"""
    items = (payload or {}).get("items") or []
    if doctype not in LINES or not any(item.get("unit_code") for item in items):
        return
    names = contracts.unit_names(facts.load(book["key"]) or {}) if names is None else names
    rows = frappe.get_all(LINES[doctype], filters={"parent": name, "parenttype": doctype},  # bounded: 一张单的明细
                          fields=["name", "product", "description", "unit"], order_by="idx asc", limit_page_length=0)
    aligned = len(rows) == len(items)  # 写账件一行对单据一行（同 `_told_lines`）；行数不同时按品名核过才认
    for row, item in zip(rows, items):
        code = str(item.get("unit_code") or "")
        if not code or not row.product or not (aligned or _book_name(row.description) == _book_name(item.get("name"))):
            continue
        fields = ["express_code", "base_unit", "unit"]
        product = frappe.db.get_value("ERP Product", row.product, fields, as_dict=True, for_update=True)  # loop-query: 一张单里新建的几件
        unit = names.get(code) or code
        if ticket_units.unstated(product, row.unit):
            frappe.db.set_value("ERP Product", row.product, {"unit": unit, "base_unit": unit}, update_modified=False)
            # 只改这张单上这件物料的行（按行名）：别的单没写单位的行本来就空着，写账时取物料的单位；不按物料更新整张明细表（会扫全表、一路加锁）
            for same in rows:
                if same.product == row.product and str(same.unit or "") in ("", str(product.base_unit or "")):
                    frappe.db.set_value(LINES[doctype], same.name, "unit", unit, update_modified=False)  # loop-query: 同一张单的几行


def _told_lines(doctype, name, items) -> dict:
    """这张单里按收单那道单位题填的换算算的行 ``{序号: (物料的基本单位, 换算率)}``（写账件上的换算率只有两位小数，D-48，这里取原数）：行上的单位不是物料自己的单位、又带着换算率的。ERP 里定的、账本没有的包装（`ticket_units.OWN`）
    也算；单位就是物料在账本里的（ERP 与账套的单位不同，写账规则那道 `line_basis` 问的）照旧交。"""
    if doctype not in LINES or not any(item.get("factor") for item in items or []):
        return {}
    rows = frappe.get_all(LINES[doctype], filters={"parent": name, "parenttype": doctype},  # bounded: 一张单的明细
                          fields=["product", "unit"], order_by="idx asc", limit_page_length=0)
    products = [row.product for row in rows if row.product] or [""]
    found = frappe.get_all("ERP Product", filters={"name": ["in", products]}, fields=["name", "base_unit", "unit"], limit_page_length=0)  # bounded: 一张单的物料
    packs = frappe.get_all("ERP Product Unit", filters={"parenttype": "ERP Product", "parent": ["in", products]},  # bounded: 同上
                           fields=["parent", "unit_name", "factor_to_base", ticket_units.SOURCE], limit_page_length=0)
    bases = {row.name: ticket_units.base_of(row) for row in found}
    own = {*((row.name, unit) for row in found for unit in (row.base_unit, row.unit)), *((row.parent, row.unit_name) for row in packs if row.get(ticket_units.SOURCE) != ticket_units.OWN)}
    ours = {(row.parent, row.unit_name): contracts.d(row.factor_to_base) for row in packs}
    company, out, day = company_of(doctype, name), {}, frappe.db.get_value(doctype, name, "doc_date")
    for index, (row, item) in enumerate(zip(rows, items)):
        if book_questions._has_factor(item) and row.product in bases and row.unit and (row.product, row.unit) not in own:
            base = bases[row.product]
            factor = ticket_units.posted_factor(name, row.product, row.unit)  # loop-query: 只有填过换算的几行
            factor = factor or ours.get((row.product, row.unit)) or ticket_units.factor_of(company, row.product, row.unit, base, day)  # loop-query: 同上
            if factor:
                out[index] = (base, factor)
    return out


def _product_lines(doctype, name):
    """这张单交给电脑的明细 → ``[(ERP 商品, 行上的品名)]``（按序号）；收银日汇总回 ``{品名: (ERP 商品, 品名)}``；别的单回 None。"""
    if doctype in LINES:
        rows = frappe.get_all(LINES[doctype], filters={"parent": name, "parenttype": doctype},  # bounded: 一张单的明细
                              fields=["product", "description", "item_type"], order_by="idx asc", limit_page_length=0)
        # 只记账的行在 Express 写成非库存品（11-06 按行选）：电脑回的码不挂到这一行的 ERP 物料上（它可能是库存物料）
        return [(row.product if (row.item_type or "goods") == "goods" else None, str(row.description or "").strip())
                for row in rows]
    if doctype == STOCK:
        return [(line["product"], line["name"]) for line in stock_entry.document(name, "link")["lines"]]
    if doctype == COUNT:
        return [(line["product"], line["name"]) for line in stock_entry.count_document(name, "link")["lines"]]
    if doctype == POS_DAY:
        rows = frappe.db.sql("""SELECT DISTINCT l.product, p.product_name FROM `tabERP Sale Line` l
            JOIN `tabERP Sale` s ON s.name = l.parent AND l.parenttype = 'ERP Sale'
            JOIN `tabERP Product` p ON p.name = l.product WHERE s.express_summary = %s""", (name,), as_dict=True)
        return {str(row.product_name or "").strip(): (row.product, str(row.product_name or "").strip()) for row in rows}
    return None


def _moved_elsewhere(product, company):
    """这件本地商品在别家公司的仓里动过库存（各家共用的本地档不挂某一家的码）。"""
    own = frappe.get_all("ERP Warehouse", filters={"company": company}, pluck="name", limit_page_length=0)  # bounded: 一家公司的仓
    return bool(frappe.get_all("ERP Stock Movement", filters={"product": product, "warehouse": ["not in", own or [""]]},
                               limit=1))


def _used_elsewhere(product, name):
    for table, own in PRODUCT_USES.items():
        filters = {"product": product}
        if own:
            filters[own] = ["!=", name]
        if frappe.get_all(table, filters=filters, limit=1):
            return True
    return False


def _used_by_others(product, company) -> bool:
    """这件本地商品别家公司也用着：各家共用的本地档不挂某一家的码。本公司自己开过几张单都不算。"""
    places = frappe.get_all("ERP Warehouse", filters={"company": ["!=", company]}, pluck="name", limit_page_length=0)  # bounded: 别家公司的仓
    for table, head in PRODUCT_OWNERS.items():
        theirs = ["!=", company] if head and head[1] == "company" else ["in", places]
        if theirs == ["in", []]:
            continue
        if head is None:
            found = frappe.get_all(table, filters={"product": product, "warehouse": theirs}, limit=1)  # loop-query: 固定的几张表，各取一行
        else:
            doctype, field = head  # 原生的子表条件：一条带 LIMIT 的联表查询
            found = frappe.get_all(doctype, filters=[[table, "product", "=", product], [doctype, field, *theirs]], limit=1)  # loop-query: 同上
        if found:
            return True
    return False


def actor_of(doctype, row, book_key):
    """写账作业归谁：开单人本人（ERP 单据上记的也是他）。谁的电脑写在电脑来领单那一刻判（共用 ``cc_desktop.jobs``，用户 11-17
    定稿，两产品同一条）：本人的电脑在线用自己的；否则公司里在线、够得到这份账套、登录人对这家公司有权限的那台替他写（:func:`may_write`）；
    都不在线就排队，谁先上线谁写。11-16 在排队时就换成办公室同事的写法（``office_actor``）作废。"""
    del doctype, book_key
    return row.owner


def may_write(user, company) -> bool:
    """``user`` 此刻能不能用自己登录 CC 的电脑替别人写这家公司的单：签发有效（在职、能连 CC）、对这家公司有权限。"""
    return bool(company) and devices.issuer_valid(user) and company in companies.allowed_companies(user)


def writers_of(actor, company, book_key) -> dict:
    """``actor`` 交到这家公司 ``book_key`` 的单此刻有没有电脑写（本人的、加上能替他写的，`cc_desktop.jobs.writers`）。"""
    return jobs.writers(actor, book_key, eligible=lambda user: may_write(user, company))


def _queued_note(doctype, row):
    """排队中的单此刻为什么还没写（页面写原因，不改状态）：这件作业归的人一台登录过 CC 的电脑都没有 →「CC 桌面版未连接」；
    他的与能替他写的电脑都关着 → 离线；都够不到这份账套 → 没有电脑能写。"""
    # 这件钉在一台此刻不在线的电脑上（领走后失联、收回时钉回它）：别的电脑不写，就是在等那台——先说它（11-25 两台电脑实测：
    # 同公司另一台在线时 writers 报 ok，页面只写「录入中」）
    pinned = jobs.waiting_computer(row.ledger_job) if row.get("ledger_job") else None
    if pinned is not None:
        return contracts.waiting_computer(pinned)
    # 按件上的人看：代录的件归点开始的人，不是开单人（12-22）
    actor = row.get("ledger_job") and frappe.db.get_value(jobs.JOB, row.ledger_job, "actor")
    return idle_note(actor or actor_of(doctype, row, row.ledger_book), company_of(doctype, row.name), row.ledger_book) \
        if row.ledger_book else ""


def idle_note(actor, company, book_key) -> str:
    """``actor`` 交到这家公司 ``book_key`` 的单此刻为什么没人写：一台登录过 CC 的电脑都没有 → 未连接；能写的都关着 → 离线；
    都够不到这份账套 → 没有电脑能写；有电脑能写回空。排队中的单（:func:`_queued_note`）与 LINE 出卡前（`intake.writer_reason`）同用。"""
    found = writers_of(actor, company, book_key)
    return {"missing": contracts.NOT_CONNECTED, "offline": contracts.OFFLINE,
            "unreachable": contracts.NO_WRITER}.get(found["state"], "")


def requeue_unmapped(company) -> int:
    """这家公司停在「仓库在 Express 里没有对应的仓库」的单重新排队（下一分钟 :func:`poll` 再交）：主档同步认领了新仓库码、
    或在 ERP 给仓选了 Express 仓之后叫（验收复核 P0，多仓闭环 P1）。仍没有码的，再交时照样停下。回重排的张数。"""
    from pearnly_erp_portal.inventory import warehouses

    count = 0
    for doctype in DIRECTIONS:
        # 公司条件放进查询（验收复核 P1：先取最早的 100 张再逐张判公司，别家停着 100 张以上时这家一张都轮不到）；
        # 只重排还能写的单（作废的停单不改成排队中）；一批改完就不再命中，取到空为止
        mine = ({"warehouse": ["in", warehouses.names_of(company) or [""]]} if doctype in (STOCK, COUNT)
                else {"company": company})
        filters = {"ledger_state": contracts.HELD, "ledger_reason": contracts.WAREHOUSE_UNMAPPED,
                   "status": ready(doctype), **mine}
        while True:
            names = frappe.get_all(doctype, filters=filters, pluck="name",  # bounded: 一批 POLL_MAX，改完不再命中
                                   order_by="modified asc", limit_page_length=POLL_MAX)
            for name in names:
                _set(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_reason": ""})
            count += len(names)
            if len(names) < POLL_MAX:
                break
    return count


def poll():
    """每分钟：停下的单里会自己好的再准备一次；排队中还没交进队列的交一次；排队中的记下此刻为什么还没写。没有要看的就只是
    一条带索引的查询。"""
    from pearnly_core.express_operator import tasks as hands_on_tasks
    from pearnly_erp_portal.express import operator

    jobs.sweep()  # 只有一台电脑、领走后关机的：没有别的电脑来领单，靠这里收回、改成问人（12-24）
    setattr(frappe.local, TASK_CACHE, {})  # 这一轮里一个代录任务只查一次（`task_open`）；frappe.local 随这次后台任务结束
    # 交给代录、在任务里等电脑的单不按直写重试（归代录；原来会被这一轮当成直写写进去），由任务自己再交（11-10）
    hands_on = operator.waiting_targets()
    for doctype in DIRECTIONS:
        until = time.monotonic() + POLL_SECONDS / len(DIRECTIONS)  # 每类各一份时间：一类积压很多时别的类照样轮到
        _retry(doctype, {"ledger_state": ["in", contracts.OPEN_STATES], "status": ready(doctype)}, hands_on, until)
    hands_on_tasks.wake_waiting()  # 代录任务里等电脑的单：叫醒任务再按代录交一次（电脑没好就继续等）
    mrerp_push.poll()  # 功能关着时直接返回
    setattr(frappe.local, TASK_CACHE, None)


def rejudge_no_book():
    """账套名单有变化（电脑新报上 / 改了账套，`companies.announce`）：停在「没有账套」、等选过的那本回来的单当场按此刻的名单再准备一次，不等每分钟那
    一轮（12-04 testerp：准备时这家一本账套都没连，之后账套报上来了，单子却一直停着，待处理那句按此刻名单列期间、读起来自相矛盾；
    测试环境调度停着时一直不好）。同每分钟那一轮：交给代录的不动、MR.ERP 的不看、最多做 :data:`REJUDGE_SECONDS`、一张撞等锁只回滚这一张。"""
    from pearnly_erp_portal.express import operator

    setattr(frappe.local, TASK_CACHE, {})
    hands_on = operator.waiting_targets()
    until = time.monotonic() + REJUDGE_SECONDS
    try:
        for doctype in DIRECTIONS:
            _retry(doctype, {"ledger_state": ["in", contracts.OPEN_STATES], "ledger_reason": ["in", [contracts.NO_BOOK, contracts.BOOK_AWAY]],
                             "status": ready(doctype)}, hands_on, until)
    finally:
        setattr(frappe.local, TASK_CACHE, None)


def _due(doctype, filters) -> list:
    """按 ``filters`` 取这一类停着的单里这一轮真有事可做的，全部、最旧的先：排队中的（没有件的交一次、有件的记下为什么还没写），
    和停在会自己好的原因上的。要人处理的停单在库里就排除（12-22：原来先取最旧的 100 张再逐张跳过，要人处理的旧单
    一直占着这 100 个位置，后面等电脑的单永远轮不到）。"""
    return frappe.get_all(doctype, filters=filters,  # bounded: 只有还没写进账本、会自己往下走的单
                          or_filters=[["ledger_state", "=", contracts.QUEUED],
                                      ["ledger_reason", "in", list(contracts.POLL_REASONS)]],
                          fields=["name", "owner", "ledger_state", "ledger_reason", "ledger_job", "ledger_book", "ledger_target"],
                          order_by="modified asc, name asc", limit_page_length=0)


def _resume_key(doctype) -> str:
    return f"pearnly:erp:poll-from:{doctype}"


def _retry(doctype, filters, hands_on, until=None):
    """每分钟那一轮与名单变化重判共用：:func:`_due` 逐张再看。``until``（每分钟那一轮给）：到点就停，下一轮从停下的那张接着。"""
    rows = _due(doctype, filters)
    if until is not None and rows:
        stopped = frappe.cache.get_value(_resume_key(doctype))
        at = next((index for index, row in enumerate(rows) if row.name == stopped), 0) if stopped else 0
        rows = rows[at:] + rows[:at]
        if stopped:
            frappe.cache.delete_value(_resume_key(doctype))
    for row in rows:
        if until is not None and time.monotonic() >= until:
            frappe.cache.set_value(_resume_key(doctype), row.name, expires_in_sec=3600)
            break
        if row.ledger_target == mrerp_contracts.LEDGER_MRERP:
            continue  # MR.ERP 的单由 `mrerp.push.poll` 看
        if (doctype, row.name) in hands_on:
            continue
        frappe.db.commit()  # 前面几张记下的「为什么还没写」先落库：下面这张撞等锁回滚时不连带丢掉
        try:
            if _polled(row):
                send(doctype, row.name, poll=True)  # 锁内按现值再判一次（:func:`_send`）
            elif row.ledger_job and row.ledger_state == contracts.QUEUED:
                note = _queued_note(doctype, row)
                if note != (row.ledger_reason or ""):
                    _set(doctype, row.name, {"ledger_reason": note})
        except Exception as error:
            # 一张撞上等锁超时（1205，建单取号排在别人后面）或冲突：只回滚这一张，单子还停在原处，下一分钟这一轮再交；
            # 不让整轮停掉、后面的单和代录叫醒、MR.ERP 巡检都跟着不跑（12-03 取号等锁 ⑥）。别的错误照旧抛
            if not (conflicts.is_busy(error) or conflicts.is_conflict(error)):
                raise
            frappe.db.rollback()
            frappe.clear_messages()
    frappe.db.commit()
