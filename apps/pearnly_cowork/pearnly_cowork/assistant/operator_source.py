"""代录 Express 的 Cowork 这一侧（共用层 ``pearnly_core.express_operator``，``hooks.pearnly_express_operator`` 声明）。

- 谁能发起：与推送同一条判据（这个工作空间里有收单权限）；
- 单据来源：这家公司这个月「等着录入」的识别单据（没推过、推送失败或停下等人选；成功与在途的不算），与 CC 的
  ``cowork_list_documents`` 同一个查询、同一个公司范围与权限；
- 交单：逐张走推送同一条路（``tools._push_one``：要人选的停在单据上照旧），载荷加代录标记，派给选定的电脑；
  回执照推送记录原来的口径回到单据上。
"""
import calendar
import json

import frappe

from pearnly_core.cc_desktop.wire import unknown_rules
from pearnly_cowork.access import scope


def allowed(user, company) -> bool:
    return bool(company) and scope.allowed("intake", user)


def waiting_on(company, user, computer="") -> str:
    """代录任务排着等电脑时在等的本人电脑名称（共用层 ``products.waiting_on``）：这家账套所在各条连接上，``user`` 自己能写、
    此刻不在线的那几台（`folder_intake.destinations.waiting_on`）；没有回空串。``computer``：任务钉的那台（12-22），只看它。"""
    from pearnly_cowork.companies import service
    from pearnly_cowork.folder_intake import destinations

    if not service.exists(company):
        return ""
    connections = sorted({place[0] for book in service.listed_books(service.get(company), None)
                          for place in book.get("places") or [(book.get("connection"), book.get("key"))] if place[0]})
    if computer:
        states = [destinations.waiting_for(connection, computer) for connection in connections]  # loop-query: 这家账套所在的几条连接
        return "" if "" in states else next((state for state in states if state), "")
    names = []
    for connection in connections:
        names += destinations.waiting_on(connection, user)
    return ", ".join(dict.fromkeys(names))


COMPUTER_ORDER = ("intake.agent.state.offline", "intake.agent.state.noWriter",
                  "intake.agent.state.missing")  # 几条连接结论不同时报最接近能写的那个


def computer_state(company, user) -> str:
    """代录排着等电脑时，``user`` 自己的电脑能不能写这家账套（共用层 ``products.computer_state``，同 ERP）：任一条连接有在线的、
    能写的回空串；否则回网页去向同一个词条键（`public/desk/targets.js`）——他的与能替他写的电脑都关着 ``intake.agent.state.offline``、
    有电脑却都够不到 ``…noWriter``、一台都没有 ``…missing``（未连接电脑）。没有连接的回空串（另有原因）。"""
    from pearnly_cowork.companies import service
    from pearnly_cowork.folder_intake import destinations

    if not service.exists(company):
        return ""
    connections = sorted({place[0] for book in service.listed_books(service.get(company), None)
                          for place in book.get("places") or [(book.get("connection"), book.get("key"))] if place[0]})
    found = set()
    for connection in connections:
        state = destinations.owner_state(connection, user)  # loop-query: 这家账套所在的几条连接
        if not state:
            continue  # 读不出这条：不凭它下结论
        if state.get("online"):
            return ""
        found.add("intake.agent.state.missing" if not state.get("computers") else
                  "intake.agent.state.noWriter" if not state.get("writers_known") else "intake.agent.state.offline")
    return next((code for code in COMPUTER_ORDER if code in found), "")


def target(company) -> str:
    """这家公司代录录到哪种账本（ADR-026 第 6 条，共用层 ``products.target_of``）：账本是 MR.ERP 的公司在 MR.ERP 代录开了
    （全平台常量 ``contracts.MRERP_OPERATOR_ENABLED``，不按站点开）时回 ``mrerp``；其余（含常量关着时的 MR.ERP 公司）回 Express，
    与没有这个声明时一样，MR.ERP 公司的单在交单那一步照旧按 ``operator_express_only`` 拦下。"""
    from pearnly_core.express_operator import contracts

    if contracts.MRERP_OPERATOR_ENABLED and company \
            and frappe.db.get_value("Cowork Company", company, "adapter") == contracts.TARGET_MRERP:
        return contracts.TARGET_MRERP
    return contracts.TARGET_EXPRESS


def unavailable(company, user) -> str:
    """这家公司的账本不能代录的原因码（共用层 ``products.unavailable``）：账本是 MR.ERP、账套全在云端 Express 的
    （``contracts.refusal``，12-22 用户定不做）；与选公司弹窗同一处判（`companies.service.operator_refusal`）。"""
    from pearnly_cowork.companies import service

    return service.operator_refusal(service.get(company)) if company and service.exists(company) else ""


def _month(period: str):
    year, month = (int(part) for part in str(period).split("-")[:2])
    return f"{year:04d}-{month:02d}-01", f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"


def sources(company, period, offset, limit) -> dict:
    from pearnly_cowork.assistant import tools
    from pearnly_cowork.companies import rules

    first, last = _month(period)
    # 只列进本人待录的（用户 12-04：同事没确认的单不进别人的代录；定时任务的单暂不按人分，见 `folder_intake.ownership`）
    found = json.loads(tools.list_documents({"company": company, "push_state": "waiting", "own_only": True, "invoice_date_from": first,
                                             "invoice_date_to": last, "limit": limit, "offset": offset}))
    if found.get("status") == "failed":
        return {"documents": [], "next_offset": None, "failed": found.get("reason")}
    rows = found.get("documents") or []
    # 本人在这家公司的代录任务里放进来、单据日期不在这个月的：也列出、带 other_month（只在第一页补）
    others = _other_month(company, first, last, {row.get("name") for row in rows}) if not int(offset or 0) else []
    rows = rows + others
    pages = _primary_fields([row.get("name") for row in rows])
    memory = rules.groups(company)
    directions = _directions([row.get("name") for row in others]) if others else {}
    other_names = {row.get("name") for row in others}
    documents = []
    for row in rows:
        direction = row.get("direction") or directions.get(row.get("name")) or ""
        fields = pages.get(row.get("name")) or {}
        group = _group(row, fields, row.get("posting_kind"), memory)[0]
        documents.append({"doc_id": row.get("name"), "kind": direction, "group": group,
                          "moves": [other for other in ENTRY_GROUPS if other != group] if group in ENTRY_GROUPS else [],
                          "date": str(row.get("invoice_date") or ""),
                          "party": row.get("buyer_name") if direction == "sales" else row.get("seller_name"),
                          "ref": row.get("invoice_no") or "", "total": str(row.get("total_amount") or ""),
                          "stopped": row.get("last_push_reason") or "",
                          **({"other_month": str(row.get("invoice_date"))[:7]} if row.get("name") in other_names else {})})
    return {"documents": documents, "next_offset": found.get("next_offset"), "total": found.get("total")}


ELSEWHERE_MAX = 500  # 这个月以外最多数这么多张（两段日期各自分页取，到上限就停：只为说「其他月份还有几张」）


def elsewhere(company, period) -> list:
    """这家公司**这个月以外**还等着录的单，按单据月份计数 ``[{"month": "YYYY-MM", "count": n}]``（新到旧）。代录计划这个月没有可录的单
    时交给 CC 说清、再问要不要改这次代录的月份（11-13 测试机1：6 月的单放在 10 月的代录对话里，只回「0 张」不说原因）。与
    :func:`sources` 同一个列表（`tools.list_documents` 的 ``push_state=waiting``、按公司账套筛），只换日期；任务里放进来的月份外的单
    已经在资料区（带 ``other_month``），这里照样数进它所在的月份。"""
    from datetime import date, timedelta

    from pearnly_cowork.assistant import tools

    first, last = _month(period)
    before = (date.fromisoformat(first) - timedelta(days=1)).isoformat()
    after = (date.fromisoformat(last) + timedelta(days=1)).isoformat()
    counts, seen = {}, 0
    for window in ({"invoice_date_to": before}, {"invoice_date_from": after}):
        offset = 0
        while seen < ELSEWHERE_MAX:
            query = {"company": company, "push_state": "waiting", "own_only": True, "limit": tools.LIST_MAX, "offset": offset, **window}
            found = json.loads(tools.list_documents(query))  # loop-query: 服务端分页，合计到 ELSEWHERE_MAX 张就停
            if found.get("status") == "failed":
                return []
            rows = found.get("documents") or []
            for row in rows:
                month = str(row.get("invoice_date") or "")[:7]
                if month:
                    counts[month] = counts.get(month, 0) + 1
            seen += len(rows)
            following = found.get("next_offset")
            if not rows or following is None or int(following) <= offset:
                break
            offset = int(following)
    return [{"month": month, "count": counts[month]} for month in sorted(counts, reverse=True)]


OTHER_TASKS_MAX, OTHER_BATCHES_MAX = 200, 1000  # 一个任务最多记 1000 份上传（`shapes.UPLOADS_MAX`），先看最近的


def _other_month(company, first, last, seen) -> list:
    """本人在这家公司的代录任务里放进来的单（任务上传记下的识别批次，`express_operator.uploads`），单据日期不在这个月、还等着录的。
    11-10 线上压测 S5b（ERP 同类已修 0372c19c5）：11 月的任务里放了 8 月的票，只按月份列的资料里一张都不出现，CC 让用户「放进系统
    再说」；不是本月的由 CC 在对话里说清、再问怎么处理（主会话 11-10），不悄悄丢掉。"""
    from pearnly_core.express_operator import tasks as operator_tasks
    from pearnly_core.express_operator import uploads as operator_uploads
    from pearnly_cowork.assistant import tools

    owned = frappe.get_all(operator_tasks.DOCTYPE, filters={"company": company, "owner": frappe.session.user},
                           pluck="name", limit_page_length=OTHER_TASKS_MAX)
    batches = frappe.get_all(operator_uploads.UPLOAD, filters={"parent": ["in", owned], "batch": ["is", "set"]},
                             pluck="batch", order_by="creation desc", limit_page_length=OTHER_BATCHES_MAX) if owned else []
    names = []
    for batch in dict.fromkeys(batches):
        try:
            names += tools._recognition().detail(batch).get("history_records") or []
        except (frappe.DoesNotExistError, frappe.PermissionError):
            frappe.clear_messages()
    names = [name for name in dict.fromkeys(names) if name and name not in seen]
    if not names:
        return []
    rows = frappe.get_all("Cowork OCR History", filters={"name": ["in", names],
                                                         "last_push_status": ["not in", tools.PUSHED_OR_ON_ITS_WAY],
                                                         "guide_rejected": 0},   # 引导卡上拒绝的单不列
                          fields=["name", "posting_kind", "invoice_date", "invoice_no", "seller_name", "buyer_name",
                                  "total_amount", "last_push_reason"], limit_page_length=len(names))
    return [dict(row) for row in rows if row.get("invoice_date") and not (first <= str(row.get("invoice_date")) <= last)]


def precheck(company, doc_ids, again=(), mates=None) -> dict:
    """开录前逐张预检（`assistant.precheck_source.operator_check`：写账前置判定同一次判断里原来的回包，不建推送记录）。按公司
    记住的分组先落到单据上（方向、入账类型，同拖动那条路），再按这张单交单时用的入账类型预检。开始前要人定的项由 CC 调
    ``write_precheck.api.check`` 取、用 ``ask_user`` 问（主会话 11-05），这里的形状不变。"""
    from pearnly_core.express_rules.push import reuse
    from pearnly_cowork.companies import rules
    from pearnly_cowork.assistant import precheck_source as checking

    memory = rules.groups(company)
    out = []
    with reuse.reading():  # 一批单的账套名单、主档、连接只读一次（同写账前置判定 `write_precheck.products.check`）：对话账套每张都要问
        for name in doc_ids:
            twin = written_twin(name, mates=(mates or {}).get(name) or ()) if name not in again else {}  # 人答了「再写一次」的照没录过的判
            if twin:
                # 同一张票已由直写（或别的识别单）写进 Express：默认不再交，开始前卡片标出已写入的单号，人可以勾回再录（用户 11-09 定）
                out.append({"doc_id": name, "ref": twin["ref"], "state": "written", "docnum": twin["docnum"], "twin": twin["doc_id"], **_because(twin)})
                continue
            out.append({"doc_id": name, **checking.operator_check(name, posting_kind=_settle(name, memory))})
    return {"documents": out}


def limit_of(pages) -> str:
    """这张单代录录不了、直写能写的原因码（`express_operator.limits`）；能录回空串。``pages``：识别记录的各页（JSON 文本或已解开的）。
    收银日汇总（POS 导入按天建的票）：直写另记各付款方式的转账凭证与票号起止，代录当普通现销录会少这两样（12-22 G-13）。"""
    from pearnly_core.express_operator import limits
    from pearnly_core.express_rules.contracts import pos

    if isinstance(pages, str):
        try:
            pages = json.loads(pages or "[]")
        except ValueError:
            return ""
    return limits.POS_DAY if any(pos.present(page) for page in pages or ()) else ""


def _ticket(row) -> tuple:
    """认同一张票的判据：票号、买卖双方税号、金额；没有票号的认不出，回空。"""
    from decimal import Decimal, InvalidOperation

    number = str(row.get("invoice_no") or "").strip()
    try:
        total = Decimal(str(row.get("total_amount") or "0")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        total = None
    return (number, row.get("seller_tax") or "", row.get("buyer_tax") or "", total) if number else ()


def tickets(company, doc_ids) -> dict:
    """这几张识别单各是哪张票（共用层 ``tickets``，判据同 :func:`written_twin`）：``{单: {"key", "ref"}}``。只读。"""
    rows = frappe.get_all(HISTORY, filters={"name": ["in", list(doc_ids)]},  # bounded: 一次代录的单
                          fields=["name", "workspace", *_TICKET], limit_page_length=0) if doc_ids else []
    return {row.name: {"key": repr((row.workspace, *_ticket(row))), "ref": _ticket(row)[0]} for row in rows if _ticket(row)}


def written_twin(name, company=None, task="", mates=()) -> dict:
    """这张识别单是不是已经写进 Express 的那张票（11-08 生产：同一份 PDF 的 24 张在代录里等着，岳父又逐张截图直写了其中 4 张）：
    同一工作区、同一条连接与账套里，另一张票号相同、对方税号相同、金额相同、已推送成功的识别单 → ``{doc_id, docnum, ref}``（它在
    Express 里的单号、票号）；没有回空。``mates``：不算另一张的（`same_ticket.mates`）。另一张还在排队、或结果不明的也算（D-209：原来只认写成的，两张都写进去），没有单号、多带
    ``reason``（`same_ticket`）。只读。对话里（交单时给 ``company``、``task``）看的是要写进的那一本——本对话账套，几条连接上的几处都算——
    不是票上原来的去向（D-201）。"""
    from pearnly_core.express_operator import same_ticket
    from pearnly_cowork.assistant import write_scope
    from pearnly_cowork.push import lifecycle

    row = frappe.db.get_value(HISTORY, name, ["name", "workspace", *_TICKET, "push_connection", "push_account_set"], as_dict=True)
    if not isinstance(row, dict) or not _ticket(row):
        return {}
    ticket = _ticket(row)
    pin = write_scope.pinned(company, task)
    if pin and not pin.get("key"):
        return {}  # 对话的账套还没定（或断开了）：写不了，也没有「写进过那一本」可说，不退回票上的去向去问
    places = pin["places"] if pin and pin.get("key") else [(row.get("push_connection"), row.get("push_account_set"))]
    if not places[0][0]:
        return {}
    books = {(connection, write_scope.key_of(key)) for connection, key in places}

    states = ("success", "pending", "manual")  # 已写成的排前面：有单号可说
    found = frappe.get_all(HISTORY, filters={"workspace": row.workspace, "invoice_no": ticket[0], "name": ["not in", [row.name, *mates]],
                                             "push_connection": ["in", sorted({connection for connection, _key in books})],
                                             "last_push_status": ["in", list(states)]},
                           fields=["name", *_TICKET, "push_connection", "push_account_set", "last_push_record", "last_push_status",
                                   "last_push_reason"], limit_page_length=TWIN_SCAN)
    for other in sorted(found, key=lambda item: states.index(item.last_push_status)):
        if _ticket({**other, "invoice_no": ticket[0]}) != ticket or (other.push_connection, write_scope.key_of(other.push_account_set)) not in books:
            continue
        if other.last_push_status == "success":
            docnum = frappe.db.get_value("Cowork Push Record", other.last_push_record, "external_docnum") if other.last_push_record else ""
            return {"doc_id": other.name, "docnum": str(docnum or ""), "ref": ticket[0]}
        if other.last_push_status == "pending" or lifecycle.result_unknown(other.last_push_status, other.last_push_reason):
            return {"doc_id": other.name, "docnum": "", "ref": ticket[0],
                    "reason": same_ticket.QUEUED if other.last_push_status == "pending" else same_ticket.UNKNOWN}
    return {}


def _because(twin) -> dict:
    return {"reason": twin["reason"]} if twin.get("reason") else {}


def written(company, doc_ids, mates=None) -> list:
    """这几张里同一张票已写进 Express 的（预检 ``written`` 那一项单独问，同一个 :func:`written_twin`）：``[{doc_id, ref, docnum}]``，
    另一张还没写完的带 ``reason``。只读。"""
    from pearnly_core.express_rules.push import reuse

    with reuse.reading():  # 对话账套只算一次
        found = {name: written_twin(name, mates=(mates or {}).get(name) or ()) for name in doc_ids}  # loop-query: 逐张按票号查一次，一次引导最多 200 张
    return [{"doc_id": name, "ref": twin["ref"], "docnum": twin["docnum"], **_because(twin)} for name, twin in found.items() if twin]


_TICKET = ("invoice_no", "seller_tax", "buyer_tax", "total_amount")
HISTORY = "Cowork OCR History"
TWIN_SCAN = 60


# 资料区分组（设计稿右栏「资料」）：只用识别已有的字段，不另判
GROUPS = ("purchase", "sales", "expense", "payment", "skip")
ENTRY_GROUPS = ("purchase", "expense", "sales")  # 入账的三组：拖动与按公司记住只在这三组之间（收付款、不入账随第 1 期）
_EXPENSE_TYPES = ("receipt", "simplified_tax_invoice")  # 同共用写账规则的「费用类票据」（express_rules.push.choices）
# 电商订单截图、票种「其他」（含选了录入的预扣税凭证）：不抵进项，直写按费用推；代录同一份载荷，照录（12-22 代录对照直写 G-14）。
# 这两种票种不套这家公司按对方记住的分组：那是给这家的发票记的，直写也不看，套了会让同一张单按走库存交
_AS_READ_TYPES = ("order_evidence", "other")
# 每组写到单据上的方向与入账类型（同复核页的方向 / 过账类型两个字段）
_FIELDS = {"purchase": {"direction": "purchase", "posting_kind": "stock"},
           "expense": {"direction": "purchase", "posting_kind": "service"},
           "sales": {"direction": "sales"}}


def group_of(row, posting="") -> str:
    """一张识别单在资料区归哪组：不是发票（含租户选了不录入的）→ 不入账；付款凭据 → 收付款；销项 → 销售；进项按入账类型
    （``posting``：交单时用的那个，走库存 → 采购、记费用 → 费用），没定的收据、简易税票、订单凭据、其他 → 费用，其余 → 采购。
    能不能写只看直写那一处判定（`push.application.service._document_block` 等），这里不另拦票种。"""
    kind = str(row.get("document_type") or "")
    if row.get("is_not_invoice"):
        return "skip"
    if kind == "payment_evidence":
        return "payment"
    if (row.get("direction") or "") == "sales":
        return "sales"
    if posting in ("stock", "service"):
        return "purchase" if posting == "stock" else "expense"
    return "expense" if kind in _EXPENSE_TYPES + _AS_READ_TYPES else "purchase"


def _digits(value) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def party_key(fields, direction) -> tuple:
    """按公司记分组的归类键：对方（进项看卖方、销项看买方）税号 + 分店，没有税号按名称（主会话 10-27）。回 (键, 对方名)；
    都没有回 ("", "")。"""
    from pearnly_core.express_rules.push.choices import norm_name

    side = "buyer" if direction == "sales" else "seller"
    name = str(fields.get(f"{side}_name") or "").strip()
    tax = _digits(fields.get(f"{side}_tax") or fields.get(f"{side}_tax_id"))
    if len(tax) == 13:
        branch = _digits(fields.get(f"{side}_branch"))
        return f"party|{tax}|{int(branch) if branch else 0}", name
    key = norm_name(name)
    return (f"party|name:{key}", name) if key else ("", "")


def _posting(fields, column) -> str:
    """交单时用的入账类型：单据页面上的（复核页、拖动写的）优先，没有用识别那一批选的（单据列）。"""
    from pearnly_core.express_rules.contracts.push import normalize_posting_kind

    return normalize_posting_kind(fields.get("posting_kind")) or normalize_posting_kind(column) or ""


def _group(row, fields, column, memory) -> tuple:
    """(这张单现在归哪组, 识别 / 页面字段本身定的组)：入账三组里这家公司按对方记过的，以记住的为准。"""
    from pearnly_core.express_rules.contracts.push import normalize_direction

    direction = normalize_direction(fields.get("direction")) or row.get("direction") or ""
    # 票种、是不是发票：清单行上没带的（别的月份放进来的单、清单不出「不是发票」）按页面字段，与交单前 :func:`_settle` 判成同一组
    row = {**row, **{key: row.get(key) or fields.get(key) for key in ("document_type", "is_not_invoice")}}
    own = group_of({**row, "direction": direction}, _posting(fields, column))
    if own not in ENTRY_GROUPS or str(row["document_type"] or "") in _AS_READ_TYPES:
        return own, own
    subject, _name = party_key({**row, **fields}, direction)
    return memory.get(subject, own) if subject else own, own


def _primary_fields(names) -> dict:
    """这些单的主页面字段（一次查询；单号来自已按权限列出的单据）。"""
    from pearnly_core.express_rules.contracts.history import primary_page_fields

    names = [name for name in names if name]
    if not names:
        return {}
    rows = frappe.db.get_all("Cowork OCR History", filters={"name": ["in", names]}, fields=["name", "pages"],
                             limit_page_length=len(names))
    out = {}
    for row in rows:
        try:
            pages = json.loads(row.pages) if isinstance(row.pages, str) else row.pages
        except ValueError:
            pages = None
        out[row.name] = primary_page_fields(pages if isinstance(pages, list) else [])
    return out


def _directions(names) -> dict:
    """这些单各自的方向（`tools.judged_direction`：票上声明的，没声明按推送同一套税号判据；判不出是空串）。资料区分组、交单前
    落分组、对方说买方还是卖方都用它（11-09：本公司开出的销售票截图没声明方向，资料区归进了「采购」）。"""
    from pearnly_core.express_rules.contracts.history import primary_page_fields
    from pearnly_cowork.assistant import tools

    names = [name for name in names if name]
    if not names:
        return {}
    rows = frappe.db.get_all("Cowork OCR History", filters={"name": ["in", names]},
                             fields=["name", "pages", "workspace", "push_connection", "push_account_set"],
                             limit_page_length=len(names))
    anchors, out = tools.direction_anchors(), {}
    for row in rows:
        try:
            pages = json.loads(row.pages) if isinstance(row.pages, str) else row.pages
        except ValueError:
            pages = None
        fields = primary_page_fields(pages if isinstance(pages, list) else [])
        out[row.name] = tools.judged_direction(fields, row.get("workspace"), row.get("push_connection"),
                                               row.get("push_account_set"), anchors)
    return out


def _write_group(doc_id, group) -> dict:
    """把这一组的方向与入账类型写到单据各页（同复核页改方向 / 过账类型，`history.api.save` 那条路）。回写之前的主页面字段。"""
    from pearnly_core.express_rules.contracts.history import primary_page_fields
    from pearnly_cowork.history import api as history

    detail = history.detail(doc_id)
    pages = json.loads(detail["pages"]) if isinstance(detail.get("pages"), str) else (detail.get("pages") or [])
    before = dict(primary_page_fields(pages))
    for page in pages:
        page.setdefault("fields", {}).update(_FIELDS[group])
    history.save(doc_id, json.dumps(pages, ensure_ascii=False), detail.get("record_version"))
    return before


def group_fields(group) -> dict:
    """这一组（采购 / 费用 / 销售）在单据各页上的方向与入账类型（:func:`_write_group` 写的那几栏）。"""
    return dict(_FIELDS[group])


def _settle(doc_id, memory, write=True) -> str:
    """开录前：这家公司记住的分组与单据现在的不同 → 写到单据上；回交单时用的入账类型（没有回空）。``write`` 为假（CC 引导卡「只看」
    那一次）：不写，只按记住的分组回入账类型。"""
    from pearnly_cowork.history import storage

    doc = storage.read(doc_id)
    fields = _primary_fields([doc_id]).get(doc_id) or {}
    row = {"direction": _directions([doc_id]).get(doc_id) or "",
           "document_type": fields.get("document_type"), "is_not_invoice": fields.get("is_not_invoice"),
           "seller_name": doc.get("seller_name"), "seller_tax": doc.get("seller_tax"),
           "buyer_name": doc.get("buyer_name"), "buyer_tax": doc.get("buyer_tax")}
    group, own = _group(row, fields, doc.get("posting_kind"), memory)
    if group != own and not write:
        return _posting({**fields, **_FIELDS[group]}, doc.get("posting_kind"))
    if group != own:
        _write_group(doc_id, group)
        # 当场提交：接着判卡片的 `precheck_source.document` 「只是看」要回滚，没提交的分组会被冲掉，卡片按新分组判、单据仍是
        # 旧分组，直写推送照单据推（11-19 回滚审计）
        frappe.db.commit()
        fields = {**fields, **_FIELDS[group]}
    return _posting(fields, doc.get("posting_kind"))


def intake(company, filename, content, request_key) -> dict:
    """资料区上传一张 / 引导卡交文件：存成来源文件（原件层），按 :func:`intake_target` 定的连接与账套交识别（同录入工作台的上传 → 识别
    两步），识别好后出现在这家公司的资料里。"""
    from pearnly_cowork.files import service as files
    from pearnly_cowork.ocr.execution import service as ocr

    row = frappe.db.get_value("Cowork Company", company, ["workspace", "seed_connection", "seed_account_set"],
                              as_dict=True)
    if not row:
        frappe.throw(frappe._("cowork.company.pending.no_target"))
    connection, account_set = intake_target(company, row.seed_connection, row.seed_account_set)
    if not connection:
        frappe.throw(frappe._("cowork.company.pending.no_target"))
    source = files.create(row.workspace, filename, content, request_key)
    result = ocr.submit(source["name"], f"{request_key}:ocr"[:128], connection=connection,
                        account_set_key=account_set or None, company=company)
    return {"accepted": True, "source": source["name"], **{k: v for k, v in (result or {}).items() if k != "accepted"}}


def intake_target(company, seed_connection="", seed_account_set="") -> tuple:
    """交识别时票写进哪（连接，账套键），票上记下的去向就是它（写账判定按它核是不是这家公司的账本）。顺序（用户「只写对话选中的
    账套」；12-03 实测：去向一直用建档时的账套，那本已不在这家当前账套里，选了本对话账套的票被判「其他公司的账套」）：

    1. 本对话（代录对话按它的任务）的账套：在 CC 对话里交的，就写进对话选中的那本；
    2. 这家公司选过、用着的那本（`companies.left_over.settled`）；它此刻不在、只剩另一本的，仍记它，不改记剩下的（D-222）；
       没选过的，这家公司当前覆盖这个月、写得进的账套（月份：对话的处理月份，不在对话里用今天）；建档时那本在其中就仍用它；
    3. 建档时的账套（``seed_*``），只作最后兜底。
    读账套目录出错不挡上传，退回建档时的账套。"""
    from pearnly_cowork.assistant import write_scope

    try:
        pin = write_scope.pinned()
        if pin and pin.get("key"):
            return tuple(write_scope.place(pin))
        from pearnly_cowork.companies import identity, left_over, service

        period = write_scope.conversation_period() or frappe.utils.nowdate()[:7]
        sets = [item for item in service.work_sets(company) if item.get("writable")]
        covering = identity.covering(sets, str(period)[:7])
        used = left_over.settled(company, str(period)[:7]) if covering else None
        if used:
            return used
        seed = (str(seed_connection or ""), write_scope.key_of(seed_account_set))
        for item in covering:
            if seed in {(str(c or ""), write_scope.key_of(k)) for c, k in item.get("places") or ()}:
                return str(seed_connection or ""), str(seed_account_set or "")
        if covering:
            # 说不出选过哪本：照旧取第一本
            place = (covering[0].get("places") or [(covering[0].get("connection"), covering[0].get("key"))])[0]
            return str(place[0] or ""), str(place[1] or "")
    except Exception:  # noqa: BLE001 — 账套目录读不出不挡上传，照旧按建档时的账套交
        frappe.log_error(title="Cowork intake target fallback")
    return str(seed_connection or ""), str(seed_account_set or "")


_DONE_PHASES = ("saved", "not_invoice")
_FAILED_WORK = ("failed", "uncertain", "cancelled")


def upload_state(project) -> dict:
    """一份识别任务（`ocr.execution.service.detail` 的回包）→ 代录上传卡片的状态（共用层 ``shapes.UPLOAD_STATES``）：存好了 /
    不是单据 → 已识别；共用队列落定失败 / 结果不确定 / 取消 → 失败（带失败码）；其余按录入工作台等候页同一个判据分排队中、识别中
    （``reading``：已离开队列）。纯函数。"""
    from pearnly_core.express_operator import shapes

    state = str(project.get("state") or "")
    return shapes.upload_state(done=state in _DONE_PHASES, failed=state in _FAILED_WORK, reading=bool(project.get("reading")),
                               pages_done=project.get("pages_done") or 0, page_count=project.get("page_count") or 0,
                               checked=project.get("checked") or 0, to_check=project.get("to_check") or 0,
                               code=str(project.get("last_code") or (state if state in _FAILED_WORK else "")))


def uploads(company, period, batches) -> dict:
    """代录任务里上传的那几份此刻识别到哪了（共用层 ``uploads`` 钩子，只读）：逐份读识别任务（同录入工作台等候页，权限在
    `ocr.execution.access.require_batch`），已识别的带出识别出的单（单号、日期、对方、还在不在等着录入，同 ``sources`` 的口径）。
    读不到的（删了、没权限了）不回，页面显示读不到。"""
    from pearnly_cowork.assistant import tools
    from pearnly_cowork.ocr.execution import service as ocr

    out, records = {}, {}
    for batch in dict.fromkeys(str(item) for item in batches or () if item):
        try:
            project = ocr.detail(batch)
        except (frappe.DoesNotExistError, frappe.PermissionError):
            frappe.clear_messages()
            continue
        out[batch] = upload_state(project)
        if out[batch]["state"] == "done":
            records[batch] = [str(name) for name in project.get("history_records") or [] if name]
    names = [name for found in records.values() for name in found]
    rows = {row.name: row for row in frappe.db.get_all(
        "Cowork OCR History", filters={"name": ["in", names]},
        fields=["name", "invoice_no", "invoice_date", "seller_name", "buyer_name", "last_push_status", "guide_rejected"],
        limit_page_length=len(names))} if names else {}
    directions = _directions(names)
    for batch, found in records.items():
        documents = []
        for name in found:
            row = rows.get(name)
            if not row:
                continue
            sales = directions.get(name) == "sales"
            documents.append({"doc_id": name, "ref": row.invoice_no or "", "date": str(row.invoice_date or ""),
                              "party": (row.buyer_name if sales else row.seller_name) or "",
                              "waiting": str(row.last_push_status or "") not in tools.PUSHED_OR_ON_ITS_WAY
                              and not row.guide_rejected, **({"rejected": True} if row.guide_rejected else {}),
                              # 判不出进 / 销项的标上：引导卡按这次选的业务写上（`guide_documents._declare_business`），不再逐张读一遍
                              **({} if directions.get(name) else {"undirected": True})})
        out[batch]["documents"] = documents
    return out


def regroup(company, doc_id, group) -> dict:
    """资料区拖到别的组：采购 / 费用 / 销售之间改这张单的方向与入账类型（同复核页），并按公司记住（公司规则「分组」，
    键是拖之前这张单的对方），这家以后同一对方的单照这次分。收付款、不入账的改法随第 1 期，这里回不支持。"""
    from pearnly_cowork.companies import rules

    if group not in ENTRY_GROUPS:
        return {"ok": False, "reason": "unsupported"}
    judged = _directions([doc_id]).get(doc_id) or "purchase"  # 拖之前这张单的方向（键是那时的对方）
    before = _write_group(doc_id, group)
    subject, name = party_key(before, judged)
    if subject:
        workspace = frappe.db.get_value("Cowork Company", company, "workspace")
        rules.save(company, workspace=workspace, kind=rules.GROUP, subject=subject, value=group, subject_label=name,
                   evidence={"document": doc_id})
    return {"ok": True}


def _release_kick(doc_ids):
    """人在开始前卡片上点了「开始」：这批单要用的 MR.ERP 账号被踢过的标记清一次（`push.mrerp.runner.release_kick`，11-09
    风险 7），同批后续被踢了照样快速失败、不再自己登录。读不到的票跳过（交单时照常报原因）。"""
    from pearnly_cowork.history import storage
    from pearnly_cowork.push.mrerp import runner

    seen = set()
    for name in doc_ids or ():
        try:
            doc = storage.read(name)
        except (frappe.DoesNotExistError, frappe.PermissionError):
            continue
        place = (doc.push_connection, doc.workspace, doc.client)
        if doc.push_connection and place not in seen:
            seen.add(place)
            runner.release_kick(*place)


def _moved(batch) -> bool:
    if "book" not in (batch or {}):
        return False
    from pearnly_core.express_operator import tasks

    return tasks.moved(batch)


def submit(company, doc_ids, batch, computer, answers=None) -> list:
    """``answers``：预检里人定的（``{doc_id: [{kind, subject, value, label}]}``），先按写账前置判定同一套记法记下
    （`assistant.precheck_source.remember`：写账规则的项走复核页同一条路，值须在账套主档里或「新建」），再交代录；不经待处理、
    不会按直写重推。"""
    from pearnly_cowork.assistant import tools
    from pearnly_cowork.companies import rules
    from pearnly_cowork.assistant import precheck_source as checking

    memory = rules.groups(company)
    again = set((batch or {}).get("again") or ())
    if target(company) == "mrerp":
        _release_kick(doc_ids)
    from pearnly_core.express_operator import in_turn, limits

    def one(index, name):
        kept = not (name in again or (answers or {}).get(name)) or not _moved(batch)  # 交到一半换了账套：对原来那本答的不算数
        twin = written_twin(name, company, str((batch or {}).get("task") or ""), ((batch or {}).get("mates") or {}).get(name) or ()) if name not in again or not kept else {}
        if twin:
            # 同一张票已写进 Express：默认跳过（用户 11-09），原因带那张的单号；人在开始前卡片上点了「再录一次」的照交
            # 相同的那张还没写完的，原因是它此刻怎样
            return {"doc_id": name, "status": "written", "reason": twin.get("reason") or twin["docnum"]}
        limit = limit_of(frappe.db.get_value(HISTORY, name, "pages"))
        if limit:
            return limits.refused(name, limit)  # 没经预检直接交来的也不录：不建推送记录，单子照旧可走直写
        given = (answers or {}).get(name) if kept else None
        if given:
            checking.remember(company, {name: given})
            frappe.db.commit()
        # 入账类型明传：单据列（识别那一批选的）在推送里比页面字段优先，拖动 / 记住的分组写在页面上，不明传就不生效
        posting = _settle(name, memory) or None
        result = tools._push_one(name, posting_kind=posting, route_device=computer, operator={**batch, "index": index, "doc": name, "company": company})
        return {"doc_id": name, "status": result.get("status") or "", "reason": str(result.get("reason") or ""),
                **({"computer": result["computer"]} if result.get("computer") else {})}

    # 一张单数据读坏只坏它自己（12-04 真机：一张旧坏单让整次开始失败）；途中点了停止，后面的不再交；同一张票不会两个任务同时交出两张
    return in_turn.hand(company, doc_ids, batch, one, "cowork.operator.submit")


def status(company, doc_ids) -> list:
    """CC 重启后恢复出来的任务，以站点为准收尾（共用层 ``status``）：按推送记录在票上的结论说这张单现在怎样——成功 → 已入账
    （带 Express 单号）、在途 → 仍在队列、停下等人 / 失败 → 未完成（带原因）、没推过或已撤回 → 已取消；读不到（不是本人能看的、
    已删除）→ unknown。"""
    from pearnly_cowork.push import recheck
    from pearnly_cowork.history import storage
    from pearnly_cowork.push import lifecycle
    from pearnly_cowork.push.application.service import RESULT_UNKNOWN

    out, halves, queued, stopped = [], {}, {}, set()
    for name in doc_ids:
        try:
            doc = storage.read(name)
        except (frappe.DoesNotExistError, frappe.PermissionError):
            frappe.clear_messages()
            out.append({"doc_id": name, "state": "unknown", "docnum": "", "reason": ""})
            continue
        pushed = str(doc.get("last_push_status") or "")
        docnum = ""
        if pushed == "success" and doc.get("last_push_record"):
            docnum = frappe.db.get_value("Cowork Push Record", doc.get("last_push_record"), "external_docnum") or ""
        state = {"success": "saved", "pending": "queued", "manual": "not_done", "failed": "not_done",
                 "blocked": "not_done"}.get(pushed, "cancelled")
        if state == "not_done" and doc.get("last_push_record"):
            halves[len(out)] = doc.get("last_push_record")  # 半截单号：循环外按名单一次取回推送记录的回执
            if pushed == "manual":  # 再交时又停下（要人选、没有能写的电脑）只改原因，报的仍是上一次的回执：`left_empty.settled` 认得出
                stopped.add(doc.get("last_push_record"))
        sales = _directions([name]).get(name) == "sales"
        # 单号与对方一起回：CC 重启后页面没有这一页的资料清单，靠它把单据写成「单号 · 对方」
        reason = str(doc.get("last_push_reason") or "") if state == "not_done" else ""
        if lifecycle.result_unknown(pushed, reason):
            # 推送结果不明：原来那台电脑核不了的，同开始前确认一个原因码，页面给「没有入账」「已入账」（10-29 测试机）；能核的给【重试】，
            # 正等着它核的照「录入中」（用户 12-24，与 ERP 一份判据）
            found = recheck.outlet(doc.get("last_push_record"))
            state = "queued" if found == unknown_rules.CHECKING else state
            reason = RESULT_UNKNOWN if found not in (unknown_rules.RECHECK, unknown_rules.CHECKING) \
                else unknown_rules.RECHECK_REASON if found == unknown_rules.RECHECK else ""
        row = {"doc_id": name, "state": state, "docnum": docnum, "reason": reason,
               "ref": str(doc.get("invoice_no") or ""),
               "party": str(doc.get("buyer_name" if sales else "seller_name") or "")}
        if state == "queued" and doc.get("last_push_record"):
            queued[len(out)] = doc.get("last_push_record")
        out.append(row)
    if halves:
        names = list(set(halves.values()))
        found = {r.name: r.response_json for r in frappe.get_all("Cowork Push Record", filters={"name": ["in", names]},
                                                                  fields=["name", "response_json"], limit_page_length=len(names))}
        for index, record in halves.items():
            out[index].update(_partial(found.get(record), record in stopped))
    if queued:
        from pearnly_cowork.push import express_wait

        waits = express_wait.held_by(queued.values())
        names = {holder: _named(holder) for holder in set(waits.values()) if holder}
        for index, record in queued.items():
            if record in waits:
                blocker = names.get(waits[record]) or {}
                out[index].update(waiting="held_before" if blocker else "account_busy", **({"blocked_by": blocker} if blocker else {}))
    return out


def left_empty(company, doc_ids) -> dict:
    """这几张里代录在 Express 留下空单头的（共用层 ``express_operator.left_empty``）：看最近一次转了人工的推送记录存下的回执，电脑是写它的那台。"""
    from pearnly_core.express_operator import left_empty as shared
    from pearnly_cowork.history import storage

    records = {}
    for name in doc_ids:
        try:
            doc = storage.read(name)  # loop-query: 一张补问卡上的几张
        except (frappe.DoesNotExistError, frappe.PermissionError):
            frappe.clear_messages()
            continue
        if str(doc.get("last_push_status") or "") == "manual" and doc.get("last_push_record"):
            records[doc.get("last_push_record")] = name
    out = {}
    for row in frappe.get_all("Cowork Push Record", filters={"name": ["in", list(records)]}, limit_page_length=len(records),
                              fields=["name", "response_json", "written_by_device", "route_device"]) if records else ():
        try:
            response = json.loads(row.response_json or "{}")
        except (TypeError, ValueError):
            continue
        found = shared.of_receipt(response.get("meta") if isinstance(response, dict) else None)
        device = str(row.written_by_device or row.route_device or "")
        if found and device:
            out[records[row.name]] = {**found, "computer": device}
    return out


def withdraw(company, doc_ids, task="") -> dict:
    """代录任务点了停止（共用层 `express_operator.tasks._withdraw`）：这几张还在排队的推送撤回（同录入页「撤回」一条路，
    `push.application.service.withdraw`）；电脑正在写的记「撤回中」，这一轮没写成就撤掉；还没推的没有东西要撤；已有结论、结果不明的不动。
    一次可能是一个任务里没轮到交的几百张：从没推过的一次查出来，不逐张读票（D-176）。``task``：点停止的任务；推送是别的、此刻还在录的任务交的不碰，
    回 withdrawn（这个任务里没有东西要撤）。"""
    from pearnly_core.express_operator import contracts as operator_contracts, tasks

    from pearnly_cowork.history import storage
    from pearnly_cowork.push.application import service

    pushed = set(frappe.get_all("Cowork OCR History", filters={"name": ["in", list(doc_ids)], "last_push_record": ["is", "set"]},  # bounded: 一个任务的单
                                pluck="name", limit_page_length=0)) if doc_ids else set()
    out = {name: "withdrawn" for name in doc_ids if name not in pushed}
    for name in [name for name in doc_ids if name in pushed]:
        try:
            doc = storage.read(name)
        except (frappe.DoesNotExistError, frappe.PermissionError):
            frappe.clear_messages()
            continue
        if not service.operator_owned(doc):  # 还没推出去（在等电脑），或上一次推送早已了结
            out[name] = "settled" if doc.get("last_push_status") in ("success", "pending") else "withdrawn"
            continue
        if doc.get("last_push_status") != "pending":
            out[name] = "settled"
            continue
        owner = operator_contracts.batch_of(frappe.db.get_value("Cowork Push Record", doc.get("last_push_record"), "payload_json")) if task else ""  # loop-query: 只有还在路上的代录件
        if owner != task and tasks.running(owner):  # loop-query: 同上；原任务已收尾、由这个任务接手的照撤
            out[name] = "withdrawn"
            continue
        try:
            found = service.withdraw(doc.get("last_push_record"))
        except frappe.ValidationError:
            frappe.clear_messages()  # 撤的那一刻刚有了结论
            out[name] = "settled"
            continue
        out[name] = "withdrawn" if found.get("status") == "cancelled" else "writing"
    return out


def _partial(raw, stopped) -> dict:
    """代录保存途中停住、Express 里留下的半截单号（回执 ``meta.operator.partial``）：未完成的单只多显示这个单号。``stopped``：这条就是
    此刻停下的那次的回执，另带它对空单头怎么说（``left``，`left_empty.reported`）。回 ``{"docnum", "left"?}``。"""
    from pearnly_core.express_operator import left_empty as shared, written_book
    from pearnly_core.express_rules.push.common import operator_partial_docnum

    try:
        response = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {"docnum": ""}
    meta = response.get("meta") if isinstance(response, dict) else None
    left = shared.reported(meta) if stopped else {}
    wrote = written_book.told(meta)   # 录进了另一本的（D-252）
    return {"docnum": operator_partial_docnum(meta), **({"left": left} if left else {}), **({"elsewhere": wrote} if wrote else {})}


def _named(name) -> dict:
    """挡着别的单的那一张：``{doc_id, ref, party}``；本人看不到的不说是哪张，回空。"""
    from pearnly_cowork.history import storage

    try:
        doc = storage.read(name)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        frappe.clear_messages()
        return {}
    sales = _directions([doc.name]).get(doc.name) == "sales"
    return {"doc_id": doc.name, "ref": str(doc.get("invoice_no") or ""),
            "party": str(doc.get("buyer_name" if sales else "seller_name") or "")}


def pending_documents() -> list:
    """本人此刻在 Cowork「待处理」里列着的单（识别单据号，与 ``companies.pending`` 同一口径）：共用层「待处理」的代录一组按单据
    去重用。"""
    from pearnly_cowork.companies import pending

    return pending.documents()


def resolve(company, doc_id, entered, docnum="") -> dict:
    """开始前确认里「结果不明」的单，人在 Express 核对后标已入账 / 没入账：只认这张单自己的最近一次推送记录，走复核页「核对」
    同一条路（``push.application.service.resolve_unknown``，权限、状态校验都在那里）。"""
    from pearnly_cowork.history import storage
    from pearnly_cowork.push import lifecycle
    from pearnly_cowork.push.application import service

    doc = storage.read(doc_id)
    if not lifecycle.result_unknown(doc.get("last_push_status"), doc.get("last_push_reason")) or not doc.get("last_push_record"):
        return {"ok": False, "reason": "not_unknown"}
    service.resolve_unknown(doc.get("last_push_record"), bool(entered), docnum or None)
    return {"ok": True}
