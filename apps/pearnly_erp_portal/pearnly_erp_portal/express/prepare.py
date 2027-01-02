"""一张 ERP 单 → 冻结好的 Express 写账载荷（ADR-025）。写账规则是共用的那一套（`pearnly_core.express_rules`，与 Cowork 推送
同一份），这里只备齐它要的输入：

- 票面：`contracts.pages`（方向、现 / 赊、对方档码、逐行存货码与仓库、货 / 服务都写明）；
- 账套：`target.pick` 选出的那份（路径、Express 根目录、登记行号、公司、6 个默认科目），载荷里的位置领单时再换成领取那台电脑
  的写法；CC 对话 / 代录任务里是本对话账套（`conversation.wanted`，不按单据日期另判）；
- 账套资料：最近一次读回的主档（`facts`，读的时候顺手请电脑读一次，读好了再准备）；
- 要人拿主意的项：写账规则判（`express_rules.push.choices.resolve`），选过的按公司记着（`choices`）；还没选的、同期两份账套、
  建第一个库存品不知挂哪个存货科目组：停下，在 ERP 单据上选一次。

回 ``{"payload", "book"}``（准备好了）或 ``{"hold": 原因码, "needed": [...]}``（停下）或 ``{"failed": 原因码}``（单据本身不对）。
不排队、不写库（读主档的请求除外，交给 `masters.ensure`）。
"""

import frappe

from pearnly_core import site_time
from pearnly_core.assistant import guided as assistant_guided
from pearnly_core.express_rules.push import choices as choice_rules
from pearnly_core.express_rules.push import book_questions, line_basis, question_context, reuse
from pearnly_core.express_rules.push import service_vat, stock_acc_group
from pearnly_core.express_rules.push.prepare import prepare_express
from pearnly_core.express_rules.push.preflight import ExpressContext
from pearnly_core.express_rules.targets import stock_groups

from pearnly_erp_portal.express import book_codes, choices, contracts, conversation, facts, item_codes, target

SOURCE = "erp_desk"
_NO_MAPPINGS = {"accounts": [], "clients": []}


def book_facts(data) -> dict:
    """这份账套资料里写账规则按行问、交单前换单位用的那一半（`book_questions.facts_of`）；一批单一起准备时只整理一次。"""
    return reuse.derived(data, "book_facts", lambda: book_questions.facts_of(data))


def _with_written(data) -> dict:
    """:func:`book_facts` 加上回执带回的新建物料（带着自己的单位，`facts.add_new_masters`）。"""
    read = data.get("products") or []
    codes = {str(row.get("code") or "").strip() for row in read if isinstance(row, dict)}
    units = facts.reported(data).get("reported_units")
    return book_questions.facts_of({**data, **({"units": units} if units else {}), "products": [*read, *(row for row in facts.reported(data).get("reported_products") or []
                                                                  if str(row.get("code") or "").strip() not in codes)]})


def _config(book, data, company_name):
    reported = facts.reported(data)
    # 6 个默认科目：读回资料（ISINFO 一变盯守就重读）比账套行（CC 扫描名单，最长 24 小时重扫）新就用读回的，否则以账套行为准；
    # 缺的键互相补（12-18：原来账套行总盖过读回，改了默认科目要等一天）
    read, listed = facts.mapping(data), book.get("mapping") or {}
    mapping = {**listed, **read} if read and facts.newer_than_book(data, book.get("key")) else {**read, **listed}
    config = {"account_set": book["path"], "account_dir": book["path"], "express_root": book.get("root") or "",
              "account_company": book.get("company") or "", "account_set_row": 0,
              # 写账规则的账套白名单：这一份、能写（领单时再按领取那台电脑核一遍）
              "reported_account_sets": [{"path": book["path"], "writable": True, "root": book.get("root") or ""}],
              **mapping, **reported,
              # 物料单位、结存：按行问的两题用（12-22）；一批单一起判定时整份主档只整理一次
              "book_facts": book_facts(data)}
    # 选过的组已不在这份账套的合格名单里当没选过，写账规则照「没定组」重新定 / 问（`stock_groups.still_fit`，11-22）
    group = stock_groups.still_fit(choices.chosen(company_name, choices.STOCK_GROUP, book["key"], book["key"]),
                                   config.get("reported_stock_acc_groups"))
    if group:
        config["stock_acccod"] = group
    return config


def _needed_book(picked, company_name):
    return [{"kind": choices.ACCOUNT_SET, "subject": picked["subject"], "label": company_name,
             "options": picked["options"], "current": ""}]


def _needed_group(config, book):
    groups = stock_acc_group.fit_stock_acc_groups(config)
    return [{"kind": choices.STOCK_GROUP, "subject": book["key"], "label": book.get("label") or "",
             "options": [{"code": row["acccod"], "name": row.get("name") or ""} for row in groups], "current": ""}]


def new_stock_group(payload, config) -> tuple:
    """这张要在 Express 里新建库存品、这份账套又没选过存货科目组时，新品挂哪个组 → ``(组码, 停下原因)``；判据在共用层
    （`express_rules.push.stock_acc_group.new_item_group`，Cowork 同用，11-19）：能证明挂得最多的是合格组照旧交电脑；证明不了的
    合格的只有 1 个就带上它，几个就停下问一次（``choice_needed:stock_group``，按账套记住），一个都没有就停下（缺存货科目组）。
    回 ``("", "")`` = 不用管。"""
    found = stock_acc_group.new_item_group(payload, config)
    if found.fail_reason == stock_acc_group.REASON_ACC_GROUP_REQUIRED:
        return "", contracts.CHOICE + ":" + choices.STOCK_GROUP
    return found.acccod, found.fail_reason


def _current_codes(pages, config):
    """明细行的存货码（ERP 商品上记的 Express 编码）这份账套里已经没有了（Express 改了 / 删了，ERP 还没同步）：去掉这个码，
    交给写账规则按品名认，认不出就停下让人在 ERP 里选（不把认不出的码交给电脑，写一次失败一次）。没读到存货表时不核。
    仓库同理（12-22）：行上带的仓码这份账套的仓库表里没有了就去掉，多仓的照规则按这一行问仓（原来问了也没用：行上的旧码盖过
    人的回答，直写回 ``ERR_LOCATION``、代录录到仓格才停）。没读到仓库表、或不出仓库题时不核。"""
    warehouses = {str(row.get("code") or "").strip() for row in config.get("reported_warehouses") or []}
    if not choice_rules.warehouses_in_use(config.get("reported_warehouses")):
        warehouses = set()  # 不会出仓库题（在用的仓不到两个）：留着旧码让写账停下，不清空后悄悄写进主仓
    for item in pages[0]["fields"]["items"] if warehouses else ():
        if item.get("loccod") and str(item["loccod"]).strip() not in warehouses:
            item["loccod"] = ""
    catalog = config.get("reported_products")
    codes = reuse.derived(catalog, "stock_codes", lambda: {str(row.get("code") or "").strip() for row in catalog or []
                                                           if str(row.get("kind") or "stock") == "stock"})
    if not codes:
        return pages
    for item in pages[0]["fields"]["items"]:
        if item["posting_kind"] == "stock" and item["code"] and item["code"] not in codes:
            item["code"] = ""
    return pages


def _own_accounts(pages, config) -> bool:
    """服务行认出的 Express 物料，编码就是这份账套科目表里的科目（Express 里费用类条目常以科目号作编码，STKTYP=3）：这一行按它自己的
    科目记（写账规则按行拆借方、直接科目行 STKCOD = 这个科目）。返回「服务行都有自己的科目」——那就不用再问费用科目、
    也不套用按供应商记住的（10-24 验收问题 24：记住的电费科目盖掉了仓库维修）。"""
    accounts = {str(row.get("code") or "").strip() for row in config.get("reported_accounts") or []}
    service = [item for item in pages[0]["fields"]["items"] if item["posting_kind"] != "stock"]
    for item in service:
        if item["code"] and item["code"] in accounts:
            item["account"] = item["code"]
    return bool(service) and all(item.get("account") for item in service)


# 电脑回报这几种（对方档有疑似重复 / 同税号分店认不准）：重试结论一样，要在 ERP 里选一次现成的对方档
PARTY_CODES = frozenset({"CUSTOMER_DUP_SUSPECTED", "SUPPLIER_DUP_SUSPECTED", "CUSTOMER_BRANCH_AMBIGUOUS",
                         "SUPPLIER_BRANCH_AMBIGUOUS"})


# 电脑回报散客记哪个客户定不了（D-248）：客户表重读以后准备里就会问，停下时直接把那一题拿出来，不先让人点一次「重试」（D-253）
WALK_IN_CODES = frozenset({"WALK_IN_CUSTOMER_UNCLEAR"})


# 电脑回报新建库存品挂的存货科目组不合格 / 没配：在 ERP 里选一次组（按账套记住，之后新建库存品都挂它）
GROUP_CODES = frozenset({"STOCK_ACC_GROUP_UNFIT"})


# 电脑回报赊购单服务品的进项税口径这本账套的历史定不了（10-29）：在 ERP 里选一次（按这本账套 × 这家供应商记住）
SERVICE_VAT_CODES = frozenset({service_vat.CHOICE_CODE})


# 电脑回报随单新建的库存物料定不了单位（12-22）：在 ERP 里选一次单位再交
UNIT_CODES = frozenset({"UNIT_CHOICE"})


def units_asked(result) -> list:
    """准备的结论（`push.prepare_only`，采购 / 销售 / 收银日汇总 / 出入库 / 调拨 / 盘点同一条路）里已定新建、只差单位的那几项（``kind = unit``，
    一张单几件新物料一次列全）。没有（已选过、单位表读回了票面那个单位）回 []：点「重试」照新的准备再写。"""
    return [item for item in (result or {}).get("needed") or () if item.get("kind") == choice_rules.UNIT and not item.get("when")]


def walk_in_asked(result) -> list:
    """准备的结论（`push.prepare_only`）里散客记哪个客户那一题（归类键 `choices.walk_in_subject`）。客户表还没重读回来时准备里不问，回 []：
    照旧只给「重试」。"""
    mark = choice_rules.walk_in_subject()
    return [item for item in (result or {}).get("needed") or ()
            if item.get("kind") == "party" and str(item.get("subject") or "").startswith(mark) and not item.get("when")]


def service_vat_needed(doc, company_row):
    """被电脑以服务品进项税口径为由拦下后让人选的那一项（``kind = service_vat``，选项 เกณฑ์สิทธิ / เกณฑ์เงินสด）。
    归类键同写账规则问的那一项（`choices.service_vat_subject`，带账套键）；没有账套回 []。"""
    doc = contracts.checked(doc)
    book = target.pick(company_row, doc["date"], conversation.wanted_for(company_row, doc.get(contracts.CONVERSATION_BOOK))).get("book")
    if not book:
        return []
    party = doc["party"]
    subject = choice_rules.service_vat_subject("purchase", party["tax_id"], party["name"], book["key"])
    return [{"kind": service_vat.KIND, "subject": subject, "label": party["name"],
             "options": [{"code": code} for code in service_vat.OPTIONS], "current": ""}]


def group_needed(doc, company_row):
    """被电脑以存货科目组为由拦下后让人选的那一项（``kind = stock_group``）：这份账套过了存货科目判据的组；没有合格的组
    （要先在 Express 里配）或读不到账套资料回 []。"""
    doc = contracts.checked(doc)
    return book_group_needed(company_row, doc["date"], doc.get(contracts.CONVERSATION_BOOK))


def book_group_needed(company_row, date, recorded=""):
    """这家公司这个日期用的那份账套要人选的存货科目组（:func:`group_needed`；库存单在 CC 里新建存货被拦下也用它，多仓闭环 P3x）。
    ``recorded``：单上记的本对话账套（`push.document` 的 `contracts.CONVERSATION_BOOK`）。"""
    picked = target.pick(company_row, date, conversation.wanted_for(company_row, recorded))
    book = picked.get("book")
    data = facts.load(book["key"]) if book else None
    if data is None:
        return []
    needed = _needed_group(_config(book, data, company_row["name"]), book)
    return needed if needed[0]["options"] else []


def party_needed(doc, company_row):
    """写进去被电脑以对方档为由拦下后，让人选的那一项（``kind = party``）：这份账套里同税号的对方档，没税号按名称相近的，
    都没有就整张对方档表。选的值按公司、这份账套记住（与写账规则问对方档同一个归类键），再准备时照选的写。读不到账套资料回 []。"""
    doc = contracts.checked(doc)
    picked = target.pick(company_row, doc["date"], conversation.wanted_for(company_row, doc.get(contracts.CONVERSATION_BOOK)))
    data = facts.load(picked["book"]["key"]) if picked.get("book") else None
    if data is None:
        return []
    party = doc["party"]
    rows = facts.reported(data).get("reported_customers" if doc["direction"] == "sales" else "reported_suppliers") or []
    tax, name = choice_rules.digits(party["tax_id"]), choice_rules.norm_name(party["name"])
    same = [row for row in rows if len(tax) == 13 and choice_rules.digits(row.get("tax_id")) == tax]
    if not same and name:
        same = [row for row in rows if name in choice_rules.norm_name(row.get("name"))
                or (choice_rules.norm_name(row.get("name")) or "\0") in name]
    options = [{"code": row["code"], "name": row.get("name") or "", "branch": choice_rules.branch5(row.get("branch"))}
               for row in (same or rows)]
    several = choice_rules.several_party_question(contracts.pages(doc)[0]["fields"], doc["direction"], rows)
    if several:
        # 同税号几个档（12-14 每批必选）：同写账规则那一题，答了记在这张票上
        return [several]
    subject = choice_rules.party_subject(doc["direction"], party["tax_id"], party["branch"], party["name"])
    # 现成的档之外也给「新建」：选了新建，写账规则带 confirmed_new，电脑不再按疑似重复拦（10-24 验收：真是新客户被误判时
    # 只能挑错档）
    return [{"kind": "party", "subject": subject, "label": party["name"], "options": options, "current": ""}]


def master_party(payload, data):
    """挂现成的 Express 对方档（给了编码、不新建）时，名称与税号用那条档登记的：税票报表（ISVAT）照它写（10-24 验收：选了
    现成档后 ISVAT 的税号为空、名称是手输的）。读不到那条档就照原样。"""
    side = "customer" if payload.get("direction") == "sales" else "supplier"
    block = payload.get(side)
    if not isinstance(block, dict) or not block.get("code") or block.get(f"{side}_new"):
        return payload
    rows = facts.reported(data).get(f"reported_{side}s") or []
    row = next((item for item in rows if str(item.get("code") or "") == str(block["code"])), None)
    if row is None:
        return payload
    tax = choice_rules.digits(row.get("tax_id"))
    return {**payload, side: {**block, "name": row.get("name") or block.get("name"),
                              **({"tax_id": tax} if len(tax) == 13 else {})}}


def printed_party(payload, printed_tax):
    """档上没有税号的，写账件带上票面读到的那个（`choices.kept_tax`，12-27）：税票报表、随单新建的档都照它。"""
    side = "customer" if payload.get("direction") == "sales" else "supplier"
    block = payload.get(side)
    if not printed_tax or not isinstance(block, dict) or choice_rules.digits(block.get("tax_id")):
        return payload
    return {**payload, side: {**block, "tax_id": choice_rules.kept_tax("", printed_tax, block.get("name"), block.get("code"))}}


def _receipts(doc):
    """收银日汇总（B3a）里非现金的付款方式 ``[(归类键, 写法)]``：每一种要一个收款科目（共用写账规则 ``receipt``，按公司记住）。"""
    from pearnly_core.express_rules.contracts import pos as pos_contract

    pos = doc.get("pos") if isinstance(doc.get("pos"), dict) else {}
    return [(pos_contract.method_subject(label), label) for label, _amount in pos.get("payments") or []
            if not pos_contract.is_cash(label)]


DECIDED_KINDS = ("account", "vat")  # 写入前确认卡上列进「已定」、可改的类（同 Cowork `precheck_source.SHOWN_DECIDED`；现 / 赊 ERP 单据自带）


def _decided(applied, trace) -> dict:
    """这次照记住的值定下的项 ``{"decided": {kind: {subject, value}}}``（写账规则 ``trace`` 记下用了哪个归类键；任务默认定的不算）；
    没有回空 dict。写入前确认卡把它们列进「已定」（`precheck.decided_items`，再按库里真记着的核一遍）。"""
    found = {}
    for kind in DECIDED_KINDS:
        subjects = [subject for subject in (trace or {}).get(kind) or () if subject]
        if applied.get(kind) and subjects:
            found[kind] = {"subject": subjects[0], "value": str(applied[kind])}
    return {"decided": found} if found else {}


def _line_asks(doc) -> dict:
    """已有物料的单位、出库成本两题（`line_basis`，12-22 主会话定）：只在 CC 对话的开始前判定里问，写单时只用答过的；成本只给直写的
    普通销售单——代录由 Express 自己定、收银的不问。成本的答案只管这一张，与对方档答案同一个记号（``ticket``：提交前是收单记录，提交时转记到单据，`push.carry_cost_answers`）。"""
    plain = doc["direction"] == "sales" and not doc.get("pos") and not doc.get("refund") and not conversation.operating()
    return {"asking": assistant_guided.active() and choices.judging(), "document": str(doc.get("ticket") or doc["ref"]),
            "cost": line_basis.COST_ASK if plain else line_basis.COST_OFF}


def _recommended(needed, printed) -> list:
    """「选择物料」题：这本里有与票面同名的那件（``printed``，`book_codes.same_as_printed`），排第一、标推荐（D-290）。"""
    return [{**item, "first": [code], "same": code} if item["kind"] == "item" and not item.get("first") and (code := printed.get(item["label"])) else item
            for item in needed]


def _asked_of_erp(needed, fields, direction) -> list:
    """每题说清哪张票、哪一行、问什么、管多久（共用层一处算，提问重做 12-16）；ERP 的原件就在单据页上，不另给地址。
    ERP 的存货叫物料（题名「选择物料」、描述句也说物料）。"""
    return [{**item, "context": question_context.with_why(item["context"], "erp_item")} if item["context"]["ask"] == "item" else item
            for item in question_context.with_context(needed, fields, direction)]


def settle_doubts(company_row, book, data, fields) -> list:
    """带着 `book_codes.DOUBT` 的行（挂的 ERP 物料早被旧版改写成另一件，D-271）：人在这本账套里答过的照答的，没答过的出「选择物料」题。
    账本里有票面同名的也要问，只排第一当推荐。答的就是单上那件，编码与单位换算照旧带着；答的是另一件，换成它的编码，数量、单位退回票面的。"""
    # 只记账、又没带编码的行不问：照票面写，与挂着哪件无关
    doubted = [item for item in fields["items"] if item.pop(book_codes.DOUBT, None) and (item.get("code") or item["posting_kind"] == "stock")]
    if not doubted:
        return []
    direction, needed = fields["direction"], []
    name, tax, _branch = choice_rules._party(fields, direction)
    told = choices.remembered(company_row["name"], book["key"])
    for item in doubted:
        label = str(item.get("name") or "").strip()[:50]
        subject, service = choice_rules.item_subject(direction, tax, name, label), item["posting_kind"] != "stock"
        subject = choice_rules.service_item_subject(subject) if service else subject
        own = book_codes.code_here(company_row, item, data)  # loop-query: 一张旧单上可疑的那几行
        answer = str((told.get("item") or {}).get(subject) or "").strip()
        if answer != choice_rules.NEW and not book_codes.has(data, answer, not service):   # 没答过；答的不是一件物料（记费用）、这本里已经没有的重问
            same = book_codes.code_named(data, label, not service)
            needed.append({"kind": "item", "subject": subject, "label": label, "current": "", "non_stock": service, "expense": False,
                           **({choice_rules.SERVICE_ONLY: True} if service else {}), "first": [code for code in dict.fromkeys((same, own)) if code], "same": same})
        elif answer != own:
            item["code"] = "" if answer == choice_rules.NEW else answer
            book_codes.as_printed(item)
            for key in (book_codes.NAME, book_codes.BARCODE, book_codes.BASE, *item_codes.KEYS):
                item.pop(key, None)
    return list({question["subject"]: question for question in needed}.values())


def prepare(doc, company_row, ensure_masters):
    """``doc``：`push.document` 出的单；``company_row``：ERP 公司（name、tax_id、branch、company_name）；
    ``ensure_masters(company, book)``：这份账套还没读过主档时请电脑读（`masters.ensure`）。"""
    try:
        doc = contracts.checked(doc)
    except contracts.DocumentError as error:
        return {"failed": error.code}
    picked = target.pick(company_row, doc["date"], conversation.wanted_for(company_row, doc.get(contracts.CONVERSATION_BOOK)))
    company_name = company_row.get("company_name") or company_row["name"]
    if picked["reason"] == contracts.SEVERAL_BOOKS:
        return {"hold": target.hold_of(picked), "needed": _needed_book(picked, company_name)}
    if picked["reason"]:
        return {"hold": picked["reason"], "book": picked.get("book"), **({"missing": True} if picked.get("missing") else {})}
    book = picked["book"]
    data = facts.load(book["key"])
    if data is None:
        ensure_masters(company_row["name"], book)  # 读好了的在这里落地，这一次就接着准备
        data = facts.load(book["key"])
    if data is None:
        from pearnly_erp_portal.express import book_match

        return {"hold": book_match.masters_hold(book), "book": book}  # 在读 / 电脑没开 / 要更新 / 读失败分开报（12-03）
    config = _config(book, data, company_row["name"])
    pages = contracts.pages(doc)
    doc = dict(doc)
    doubts = settle_doubts(company_row, book, data, pages[0]["fields"])
    if doubts:
        return {"hold": contracts.CHOICE + ":item", "book": book, "needed": _asked_of_erp(doubts, pages[0]["fields"], doc["direction"])}
    stop, asked = book_codes.settle(company_row, book, data, pages, doc)   # 别的账套带来的编码换成这本里的（D-257）
    if asked and any(not item["options"] for item in asked):
        stop = contracts.WAREHOUSE_UNMAPPED   # 这本里一个仓都没有：没得选，停下说明
    if stop:
        return {"hold": stop, "book": book}
    if asked:
        return {"hold": contracts.CHOICE + ":" + ",".join(dict.fromkeys(item["kind"] for item in asked)), "book": book,
                "needed": question_context.with_context(asked, pages[0]["fields"], doc["direction"])}
    pages = _current_codes(pages, config)
    config["book_facts"] = _with_written(data)   # 刚写成、还没重读回来的新建物料也要问得出单位（12-30 D-276）
    # 只认在这一本里答过的（12-29）；写成哪一件按各行自己的 ERP 物料定，不按品名（12-30）
    answers, asked, keys = item_codes.settle(company_row["name"], book["key"], data, pages[0]["fields"], choices.remembered(company_row["name"], book["key"]))
    printed = book_codes.same_as_printed(pages[0]["fields"]["items"], data)
    item_codes.strip(pages[0]["fields"]["items"])
    if asked:
        return {"hold": contracts.CHOICE + ":item", "book": book, "needed": _asked_of_erp(_recommended(asked, printed), pages[0]["fields"], doc["direction"])}
    for item in pages[0]["fields"]["items"]:
        item.setdefault(line_basis.ASK, line_basis.KNOWN)   # 单位对不上又没有换算：哪个入口都问，不照票面数写（用户 12-30）
    own = _own_accounts(pages, config)   # 销项的服务行同样按自己的收入科目记
    trace = {}
    decision = choice_rules.resolve(pages[0]["fields"], direction=doc["direction"], posting_kind=None, config=config,
                                    remembered=answers,
                                    # 单头选的部门（12-22）：与 Cowork 按批预选走同一个入口；没带的照旧由单据簿默认定
                                    fixed={"department": doc["department"]} if doc.get("department") else None,
                                    account_resolved=own and doc["direction"] == "purchase", receipts=_receipts(doc),
                                    refund=bool(doc.get("refund")),  # 收银退货单 SR：退货科目问一次、按公司记住
                                    book=book["key"],  # 服务品进项税口径按这本账套 × 这家供应商问、记（ERP 按公司 × 账套记，键也带账套）
                                    guided=assistant_guided.active(),  # CC 对话里判定与写入都按引导卡口径（引导式录入第 1 期）
                                    line_asks=_line_asks(doc),
                                    trace=trace)
    decided = _decided(decision["applied"], trace)
    side = "buyer" if doc["direction"] == "sales" else "seller"
    if len(choice_rules.several_party_rows(config, doc["direction"], pages[0]["fields"].get(f"{side}_tax"))) >= 2:
        try:
            choices.forget_several(company_row["name"], config, book["key"])  # 同税号几个档：旧的对方档记忆删掉（12-14）
        except Exception:  # noqa: BLE001 — 失败不挡这一张（判定本来就不用它们）
            frappe.log_error(title="ERP several parties cleanup failed", message=frappe.get_traceback()[-1500:])
            frappe.clear_messages()
    if decision.get("party_review"):
        decided["party_review"] = decision["party_review"]  # 同税号几个档时配到的那一个：卡上「已定」列出、可逐张改（12-14）
    if any(item["kind"] == "party" and item.get("unread") for item in decision["needed"]):
        # 这份账套的对方资料从未读回（12-14）：不知道同税号有几个档，不问、不交电脑自己找，等主档（在读 / 电脑没开 / 要更新分开报）
        from pearnly_erp_portal.express import book_match

        # 主档读过、却没有对方资料：只有太旧的 CC 桌面版才这样（再读也不会有），请更新；主档还没读过照等主档（12-14 审查）
        return {"hold": contracts.MASTERS_UPDATE if data else book_match.masters_hold(book), "book": book}
    if decision["applied"].get(line_basis.UNREAD):
        return {"hold": contracts.MASTERS_UPDATE, "book": book}   # 单位表没读回（旧版 CC 桌面版）：出不了单位题，不照票面数量写
    if decision["needed"]:
        decision["needed"] = item_codes.mark(_asked_of_erp(_recommended(decision["needed"], printed), pages[0]["fields"], doc["direction"]), keys)
        kinds = ",".join(dict.fromkeys(item["kind"] for item in decision["needed"]))
        return {"hold": contracts.CHOICE + ":" + kinds, "needed": decision["needed"], "book": book, **decided}
    config["choices"] = decision["applied"]
    history = {"id": doc["ref"], "source": SOURCE, "direction": doc["direction"], "pages": pages}
    today = site_time.today()
    prepared = prepare_express({"adapter": "express", "config": config}, history, context=ExpressContext(
        enabled=True, today=today, own_tax_id=doc["company"]["tax_id"], tenant_id=frappe.local.site,
        mappings=dict(_NO_MAPPINGS), account_tax_id=book.get("tax_id") or ""))
    if prepared.disposition == "ready":
        group, stop = new_stock_group(prepared.payload, config)
        if stop == stock_acc_group.REASON_ACC_GROUP_MISSING:
            return {"hold": stop, "book": book}  # 没有合格的组可选：要在 Express 里配，写不了
        if stop:
            return {"hold": stop, "needed": _needed_group(config, book), "book": book}  # 同零主档那一档：选一次
        payload = {**prepared.payload, "stock_acccod": group} if group else prepared.payload
        # 单据日期所在的会计期在 Express 里已关账（上一年度账套常全年锁）：CC 桌面版不写、回 PERIOD_LOCKED，单据上显示原因
        # （用户 10-23）。Cowork 的推送不带这个标记，照旧。
        return {"payload": {**printed_party(master_party(payload, data), doc["party"].get("printed_tax")), "respect_period_lock": True},
                "book": book, **decided}
    if prepared.reason == stock_acc_group.REASON_ACC_GROUP_REQUIRED:
        return {"hold": contracts.CHOICE + ":" + choices.STOCK_GROUP, "needed": _needed_group(config, book),
                "book": book}
    return {"hold": str(prepared.reason or "express.not_ready")[:200], "book": book}
