"""没有记忆时的预选规则（多产品共用，纯函数；评估 `docs/work/2026-11-04-precheck-card.md` 1.1–1.6，主会话 11-04 审定）。

每条只给一个值或空串（空 = 没把握，这一项留作未定）；来源由调用方按 `contracts` 记成 ``rule`` / ``history``。
预选**不自动生效**：要人在卡片上点「开始」才算数，定时任务、自动推里也一样（Q2）。已记住、公司规则、Express 历史定的
不走这里（那是已定）。

| 规则 | 类 | 判法 |
|---|---|---|
| :func:`party` | 对方档 | 同税号的档里这本账套用得最多的；没有次数时分店一致的唯一档；只有一个同税号档就它；一个都没有就「新建」 |
| :func:`most_used` | 存货科目组等 | 次数最多的（只在给定范围里），平手取编码小的 |
| :func:`vat` / :func:`vat_from_history` | 小票 / 简易税票的税额抵不抵 | 这家在 Express 里有税额的单一贯一种就照它（12-03，`input_vat`），否则「不抵」（简易税票一般不能抵进项，CC 在对话里提醒会计核对，Q7）；完整税票没读到买方、票种认不出的没有历史就不预选（12-23） |
| :func:`payment` | 现购 / 赊购 | 票面写明的、人定过的；票面自己给了依据的才推荐：收据在场就是已付、到期日晚于单据日期的推荐赊；什么都没给的税票不预选，也没有产品口径的兜底（用户 12-23「都不预选」） |
| :func:`refund_account` | 收银退货科目 | 科目表里名称含「รับคืน / ลดหนี้」的唯一科目 |
| :func:`vat_registered` | 是否增值税登记户 | 公司税号 13 位、有过带税的销售 → 是 |
| :func:`receipt_account` | 非现金收款科目 | 按付款方式认类（转账 / QR、刷卡、外卖平台），科目表里对得上的唯一科目 |
| :func:`document_policy` | 转账凭条、预扣税凭证录不录 | 「不录」（与 ERP 的口径一致，Q5） |
| :func:`service_vat` | 服务品进项税口径 | 这本账套各家口径的并集一贯一种就它，否则 เกณฑ์สิทธิ（语料里多数） |
| :func:`posting_kind` | 部分行没声明服务 / 存货 | 没声明的行按识别的品类，全部一致才给 |
| :func:`revenue_account` | 销项收入科目 | 账套默认收入科目（写账规则给的 ``current``），在科目表里才给 |
| :func:`location` | 仓库 | 只有一个可选仓时就是它；多仓不推荐（用户 12-04） |
| :func:`service_vat_history` | 服务品税口径的历史 | 进项取供应商档、销项取客户档的口径串并集（写账规则出题时带在 ``history`` 上） |

**唯一的分派入口** :func:`propose`（12-04，主会话审定）：两个产品（ERP `express.precheck._preselect`、Cowork 推送服务
`push.application.service._choices` 与判定 `assistant.precheck_source._preselect`）对每一道题只调它，各自把取到的数据按同一形状交进来
（题目本身是共用写账规则 `express_rules.push.choices.resolve` 出的 ``{kind, subject, label, current, options, history}``，另加科目表、
建议、票面、次数等关键字参数），回 ``(值, 来源, 依据词条)``。同一份输入两边结果必须相同（`tests/test_preselect_parity.py`）；只一边有的
题型也在这里分派，另一边没有这题自然不调用。依据词条在共用层术语表（四语），产品按本轮语言翻好放进选项的 ``note``。
"""
from __future__ import annotations

import unicodedata
from typing import Any, Iterable, Mapping, Optional

from pearnly_core.express_rules.contracts import pos as pos_contract
from pearnly_core.express_rules.push import service_vat as service_vat_rules
from pearnly_core.express_rules.push.choices import NEW, PAYMENT_VALUES, REVENUE_SUBJECT, VAT_VALUES, branch5, digits
from pearnly_core.express_rules.push.payment import SRC_DOC_TYPE, payment_verdict
from pearnly_core.tax_documents.payment_terms import on_credit
from pearnly_core.tax_documents.rules import paid_hint
from pearnly_core.write_precheck import account_suggest
from pearnly_core.write_precheck import contracts as card

CLAIM, EXPENSE = VAT_VALUES  # 小票税额：抵进项 / 记费用
CASH, CREDIT = PAYMENT_VALUES
SKIP = "skip"  # 录不录：不录（Cowork `contracts.document_policy.SKIP` 的值）
VAT_YES = "yes"  # 增值税登记户：是（ERP `masters.company.VAT_YES` 的值）
REFUND_WORDS = ("รับคืน", "ลดหนี้")
# 付款方式 → 认它的词（付款方式的写法，`pos.norm_label` 之后）与对得上的科目名称里的词
RECEIPT_CLASSES = (
    (("promptpay", "prompt pay", "พร้อมเพย์", "qr", "คิวอาร์", "transfer", "โอน", "bank", "ธนาคาร"),
     ("เงินฝาก", "ธนาคาร", "bank")),
    (("card", "บัตร", "visa", "master", "credit card", "edc"), ("บัตร", "card", "edc")),
)
PLATFORMS = ("grab", "lineman", "line man", "foodpanda", "shopee", "robinhood", "lazada")
GOODS, SERVICE_TYPE = "goods", "service"  # 识别的品类（明细行 ``item_type``）
POSTING_BY_TYPE = {GOODS: "stock", SERVICE_TYPE: "service"}  # → 入账类型（`contracts.push.VALID_POSTING_KINDS`）
EXEMPT_SPLIT = "split"  # 收银免税商品写法：按行拆开（ERP `express.pos_day.EXEMPT_SPLIT` 的值）

# 依据（卡上推荐项下面那行灰字）：共用层术语表的键，产品按本轮语言翻
NOTE_SAME_BRANCH = "express.precheck.note.sameBranch"    # 同税号、同分店的档
NOTE_ONLY_RECORD = "express.precheck.note.onlyRecord"    # 这个税号只有这一个档
NOTE_NOT_IN_BOOK = "express.precheck.note.notInBook"     # 账套里还没有
NOTE_VAT_EXPENSE = "express.precheck.note.vatExpense"    # 小票、简易税票的税额一般不抵进项
NOTE_VAT_HISTORY = "express.precheck.note.vatHistory"    # 这家在 Express 里有税额的单一贯这么记（`input_vat`，12-03）
NOTE_WRITABLE = "express.precheck.note.writable"         # 有电脑能写的那份
NOTE_ACCOUNT_NAME = "express.precheck.note.accountName"  # 科目名称对得上（票面的品名 / 卖方名，或会计员说的类别）
NOTE_MOST_USED = "express.precheck.note.mostUsedGroup"   # 账套里挂得最多的合格组
NOTE_BOOK_BASIS = "express.precheck.note.bookBasis"      # 这本账套的口径
NOTE_VAT_SALES = "express.precheck.note.vatSales"        # 税号 13 位，卖过带税的商品
NOTE_SPLIT = "express.precheck.note.splitExempt"         # 免税商品按行不计税
NOTE_HISTORY = "guide.why.history"                       # 这家以往的单据常记这个（科目建议的历史一条）
NOTE_BOOK_SETTING = "guide.why.book_setting"             # 账套设置（默认收入科目）
NOTE_RULE = "guide.why.rule"                             # 按规则判断（付款按到期日 / 产品口径的兜底）
# 科目建议的来源（`account_suggest` 的 ``source``）→ 依据
SUGGEST_NOTES = {"hint": NOTE_ACCOUNT_NAME, "history": NOTE_HISTORY, "name": NOTE_ACCOUNT_NAME}


def _norm(value) -> str:
    return unicodedata.normalize("NFC", str(value or "")).casefold()


def _code(row) -> str:
    return str(row.get("code") or "").strip() if isinstance(row, Mapping) else ""


def most_used(counts: Optional[Mapping[str, Any]], allowed: Optional[Iterable[str]] = None) -> str:
    """次数最多的编码（次数 > 0，``allowed`` 给了就只在其中挑）；平手取编码小的；没有就空串。"""
    pool = set(allowed) if allowed is not None else None
    best = ("", 0)
    for code, count in sorted((counts or {}).items()):
        try:
            number = int(count)
        except (TypeError, ValueError):
            continue
        if number > best[1] and (pool is None or code in pool):
            best = (str(code), number)
    return best[0]


def party(options: Iterable[Mapping[str, Any]], counts: Optional[Mapping[str, Any]] = None, branch: Any = "") -> str:
    """对方档：``options`` 是同税号的档 ``[{code, branch}]``（共用写账规则问 party 时给的），``counts`` 是这本账套里各档用过几次。"""
    rows = [row for row in options or () if _code(row) and _code(row) != NEW]
    if not rows:
        return NEW
    codes = [_code(row) for row in rows]
    if len(codes) >= 2:
        # 几个档里挑一个：不预选、不推荐（12-14 用户：分店是主档信息，同税号几个档每批必选；「用得最多」「同分店」都是替人挑）
        return ""
    used = most_used(counts, codes)
    if used:
        return used
    exact = [_code(row) for row in rows if branch5(row.get("branch")) == branch5(branch)]
    if len(exact) == 1:
        return exact[0]
    return codes[0] if len(codes) == 1 else ""


def vat(history: Iterable[str] = ()) -> str:
    """小票 / 简易税票的税额：这家以往的记法一贯一种就照它，否则「不抵（记费用）」。"""
    seen = {str(value) for value in history or () if str(value) in VAT_VALUES}
    return seen.pop() if len(seen) == 1 else EXPENSE


def vat_from_history(history: Any = "") -> tuple:
    """小票税额抵不抵，按这家在 Express 里的口径串（`express_rules.push.input_vat`）：一贯一种 → ``(那一种, True)``（依据
    「按 Express 历史」）；两种都有、没有历史 → ``(记费用, False)``（按规则，用户 12-03）。"""
    from pearnly_core.express_rules.push import input_vat

    seen = input_vat.values(history)
    return (seen[0], True) if len(seen) == 1 else (EXPENSE, False)


def payment(fields: Mapping[str, Any], direction: str = "purchase") -> str:
    """现购 / 赊购：共用付款判定漏斗（`express_rules.push.payment.payment_verdict`）里人工裁决、票面写明的、供应商档案与银行流水；
    票种只认收据、简易税票（在场就是已付；又印着账期、更晚的到期日的两头矛盾，不推荐），税票不按票种猜赊（用户 12-23）。定不了回空串。"""
    paid, source = payment_verdict(dict(fields or {}), direction=direction)
    if source == SRC_DOC_TYPE:
        return CASH if paid and not on_credit(fields or {}) else ""
    if paid is True:
        return CASH
    return CREDIT if paid is False else ""


def _unique(accounts, words) -> str:
    found = [_code(row) for row in accounts or () if _code(row)
             and any(word in _norm(row.get("name")) for word in words)]
    return found[0] if len(found) == 1 else ""


def refund_account(accounts: Iterable[Mapping[str, Any]]) -> str:
    """收银退货单 SR 的退货科目：科目表 ``[{code, name}]`` 里名称含「รับคืน / ลดหนี้」的唯一科目；没有或不止一个回空串。"""
    return _unique(accounts, REFUND_WORDS)


def vat_registered(tax_id: Any, taxed_sales: bool) -> str:
    """公司是不是增值税登记户：税号 13 位、而且有过带税的销售 → 是；否则不预选（「不是」要人自己定）。"""
    return VAT_YES if len(digits(tax_id)) == 13 and taxed_sales else ""


def receipt_account(method: Any, accounts: Iterable[Mapping[str, Any]]) -> str:
    """POS 非现金付款方式（付款方式的原写法）记哪个收款科目：外卖平台找名称含平台名的科目；转账 / QR 找存款、银行科目；
    刷卡找名称含「บัตร / card」的科目。都要正好一个才给。现金不问。"""
    label = pos_contract.norm_label(method)
    if not label or pos_contract.is_cash(method):
        return ""
    accounts = list(accounts or ())
    for platform in PLATFORMS:
        if platform in label:
            return _unique(accounts, (platform, platform.replace(" ", "")))
    for words, names in RECEIPT_CLASSES:
        if any(word in label for word in words):
            return _unique(accounts, names)
    return ""


def document_policy(kind: str = "") -> str:
    """转账凭条、预扣税凭证录不录：预选「不录」（Q5）。按租户选过的是已定，不走这里。"""
    return SKIP


def service_vat(supplier_verdicts: Iterable[str] = ()) -> str:
    """服务品进项税口径（选项编码 ``accrual`` / ``cash_basis``）：这本账套各家的口径串并起来一贯一种就它，否则 ``accrual``。"""
    book = service_vat_rules.book_verdict(supplier_verdicts or ())
    if book == service_vat_rules.CASH_BASIS:
        return "cash_basis"
    return "accrual"


def posting_kind(lines: Iterable[Mapping[str, Any]]) -> str:
    """一张单部分行没声明入账类型：没声明的行（``posting_kind`` 空）按识别的品类 ``item_type``，全部一致才给 ``stock`` /
    ``service``；有读不出或不一致的回空串。"""
    kinds = set()
    for line in lines or ():
        if not isinstance(line, Mapping) or str(line.get("posting_kind") or "").strip():
            continue
        kinds.add(POSTING_BY_TYPE.get(str(line.get("item_type") or "").strip().lower(), ""))
    return kinds.pop() if len(kinds) == 1 and "" not in kinds else ""


def revenue_account(current: Any, accounts: Iterable[Mapping[str, Any]] = ()) -> str:
    """销项收入科目：账套默认收入科目（写账规则给的 ``current``），科目表给了就要在里面；没有回空串。"""
    value = str(current or "").strip()
    codes = {_code(row) for row in accounts or () if _code(row)}
    return value if value and (not codes or value in codes) else ""


def location(current: Any, options: Iterable[Mapping[str, Any]] = ()) -> str:
    """仓库：只有一个可选仓时就是它；多仓**不推荐、不预选**（用户 12-04「都不推荐默认仓」，ERP 与 Cowork 同一个；一键确认 / 同意写入
    计划会照推荐写，等于变相的默认仓）。不问时写入照主仓的兜底不在这里（没定仓的行不带仓码，桌面版写主仓）。"""
    value = str(current or "").strip()
    codes = {_code(row) for row in options or () if _code(row)}
    if len(codes) > 1:
        return ""
    return value if value and (not codes or value in codes) else ""


def service_vat_history(subject: Any, config: Optional[Mapping[str, Any]]) -> str:
    """服务品税口径那一题的历史：这本账套各家的口径串并集。销项（归类键 ``sales|`` 开头，`choices.sales_service_vat_subject`）取
    客户档，进项取供应商档（同 `choices._sales_service_vat` / `_service_vat` 的取法）；没报口径串回空串。"""
    key = "reported_customers" if str(subject or "").startswith("sales|") else "reported_suppliers"
    rows = [row for row in (config or {}).get(key) or () if isinstance(row, Mapping) and "srv" in row]
    return service_vat_rules.book_verdict(row.get("srv") for row in rows)


def _party(item, data):
    rows = [row for row in item.get("options") or () if _code(row) and _code(row) != NEW]
    if item.get("missing"):
        return "", "", ""  # 票上没读到客户：客户表里只有一个也不预选，由人点（12-23）
    if "|name:" in str(item.get("subject") or "") or item.get("similar"):
        # ``similar``：票上有税号、账套里没有这个税号的档，候选只是名称相近的（`choices.same_entity_possible`）：同上不推荐，
        # 不按分店当成「税号和分店都对得上」（12-14 真机 P8）
        # 票上没有税号、按名称相近问的（疑似重复，`choices.suspected_duplicates`）：是不是同一家只有人判得了，不推荐（原来按分店都是
        # 总店「对得上」，依据写成「税号和分店都对得上」，12-05 真机 R9N-1205-07）
        return "", "", ""
    branch = data.get("branch")
    value = party(rows, data.get("counts"), branch)
    if value == NEW:
        # 对方档没报全（`choices.incomplete`）：没看到这个分店不等于没有，不推荐新建
        return ("", "", "") if item.get("incomplete") else (value, card.RULE, NOTE_NOT_IN_BOOK)
    if not value:
        return "", "", ""
    exact = [row for row in rows if branch5(row.get("branch")) == branch5(branch)]
    return value, card.RULE, NOTE_SAME_BRANCH if len(exact) == 1 else NOTE_ONLY_RECORD


def _account(item, data):
    subject = str(item.get("subject") or "")
    if subject == REVENUE_SUBJECT:
        value = revenue_account(item.get("current"), data.get("accounts") or ())
        return (value, card.RULE, NOTE_BOOK_SETTING) if value else ("", "", "")
    if subject.startswith(card.STOCK_ACCOUNT_PREFIX):
        return "", "", ""  # 出入库单科目：按单别记，没有可依的规则
    first = next((row for row in data.get("suggested") or () if isinstance(row, Mapping) and _code(row)), None)
    # 按行问的费用科目题带着对方记过的整单科目（``current``，`choices.resolve`；12-14 用户定「对方整单科目只用来预选」）：
    # 会计员在对话里说的类别仍排第一，其次是它，再其次才是科目名称 / 历史建议。科目表给了就要在里面
    current = str(item.get("current") or "").strip()
    codes = {_code(row) for row in data.get("accounts") or () if isinstance(row, Mapping)}
    if current and (not codes or current in codes) and not (first and str(first.get("source") or "") == "hint"):
        return current, card.SUGGESTED, NOTE_HISTORY
    if not first:
        return "", "", ""
    return _code(first), card.SUGGESTED, SUGGEST_NOTES.get(str(first.get("source") or ""), NOTE_ACCOUNT_NAME)


def _vat(item, data):
    value, from_history = vat_from_history(item.get("history"))
    if item.get("undecided") and not from_history:
        return "", "", ""  # 程序定不了的（完整税票没读到买方、票种认不出）：没有这家的历史就不预选，免得顺手点过去（12-23）
    return (value, card.HISTORY, NOTE_VAT_HISTORY) if from_history else (value, card.RULE, NOTE_VAT_EXPENSE)


def _stock_group(item, data):
    value = most_used(data.get("counts"), data.get("allowed"))
    return (value, card.HISTORY, NOTE_MOST_USED) if value else ("", "", "")


def _line(item, data):
    """一行明细记成什么（ERP 收单的「ERP 物料」题、Cowork 没声明过账类型的行的存货对照题；没给 ``line`` 的是 Express 存货对照，
    照旧预选「新建」）。``data``：``line``（这一行的品名）、``fields``（卖方名）、``accounts``（科目表）、``expense``（「只记账 / 记费用」那个
    选项的编码，没有这个选项给空）、``line_history``（这家这件以前记成什么 ``{kind: goods / service, product}``）、``matched``（识别时
    已对上的物料）、``service``（识别出是服务行）。顺序：历史 → 已对上的物料 → 这一行的品名配得上费用科目（同 `account_suggest`，不另立
    关键词表、不用卖方名）→ 识别出的服务行 → 新建。"""
    if data.get("line") is None:
        return NEW, card.RULE, NOTE_NOT_IN_BOOK
    expense = str(data.get("expense") or "")
    history = data.get("line_history") or {}
    if history.get("kind") == "service" and expense:
        return expense, card.HISTORY, NOTE_HISTORY
    if history.get("product"):
        return str(history["product"]), card.HISTORY, NOTE_HISTORY
    if data.get("matched"):
        return str(data["matched"]), card.RULE, ""
    if expense:
        # 只用这一行的品名配费用科目，不用卖方名：卖方名命中（例如加油站）会让整张单的商品行都推荐「只记账」，一键确认 / 同意计划 /
        # 复核页默认照推荐交单就把商品记成费用、不入库（12-04 审查）。费用科目题自己的建议仍用卖方名（那是另一题）
        found = account_suggest.suggest({"items": [{"name": str(data.get("line") or "")}]}, accounts=data.get("accounts") or ())
        if found:
            return expense, card.SUGGESTED, NOTE_ACCOUNT_NAME
        if data.get("service"):
            return expense, card.RULE, ""
    return NEW, card.RULE, NOTE_NOT_IN_BOOK


def history_hint(line_history: Optional[Mapping[str, Any]], expense: str = "") -> str:
    """存货 / 物料题的历史推荐（用户 12-17「保留推荐但不预选」）：这家这件以前记成什么 → 那一项的编码（记过费用 / 只记账回 ``expense``），
    没有历史回空。只用来在那一项上标「推荐」，不当预选值（存货题不预选，必须点一次）。"""
    history = line_history or {}
    if history.get("kind") == "service" and expense:
        return expense
    return str(history.get("product") or "")


MIXED = "*"  # 一批行的推荐各不相同（:func:`common`）


def common(values: Iterable[Any]) -> str:
    """一批行的推荐（LINE 按行追问的「全部…」按钮）：每行推荐都一样就是它；每行都有推荐但不一样回 :data:`MIXED`（调用方推荐
    「逐项选择」）；有的行没有推荐、或一行都没有回空串（不标推荐、照原顺序）。"""
    seen = [str(value or "") for value in values]
    if not seen or "" in seen:
        return ""
    return seen[0] if len(set(seen)) == 1 else MIXED


def _payment(item, data):
    """现 / 赊（付款方式）：票面写明的、人定过的、收据（:func:`payment`）；没有时票面到期日晚于单据日期 → 赊（收据、简易税票在场就是已收，
    不看到期日）；再没有就不预选，两个产品一样（用户 12-23，盖过 12-04 ERP 采购兜底「现金」与按票种推荐）。"""
    fields = data.get("fields") or {}
    value = payment(fields, data.get("direction") or "purchase")
    if value:
        return value, card.RULE, ""
    due, day = str(fields.get("due_date") or ""), str(fields.get("date") or fields.get("doc_date") or "")
    if due and day and due > day and paid_hint(fields.get("document_type")) is not True:
        return CREDIT, card.RULE, NOTE_RULE
    return "", "", ""


def _ruled(value, note=""):
    return (value, card.RULE, note) if value else ("", "", "")


_DISPATCH = {
    "account_set": lambda item, data: _ruled(str(data.get("writable") or ""), NOTE_WRITABLE),
    "party": _party,
    # 存货 / 物料题不预选（用户 12-16「不预选，必须点一次」，各入口同一份；`_line` 留给按行推荐的说明与测试，不再进分派）
    "item": lambda item, data: ("", "", ""),
    "account": _account,
    "payment": _payment,
    "vat": _vat,
    service_vat_rules.KIND: lambda item, data: _ruled(service_vat([item.get("history") or ""]), NOTE_BOOK_BASIS),
    pos_contract.RECEIPT_KIND: lambda item, data: _ruled(receipt_account(item.get("label"), data.get("accounts") or ()),
                                                        NOTE_ACCOUNT_NAME),
    pos_contract.REFUND_KIND: lambda item, data: _ruled(refund_account(data.get("accounts") or ()), NOTE_ACCOUNT_NAME),
    "location": lambda item, data: _ruled(location(item.get("current"), item.get("options") or ())),
    "stock_group": _stock_group,
    "vat_registered": lambda item, data: _ruled(vat_registered(data.get("tax_id"), bool(data.get("taxed_sales"))),
                                                NOTE_VAT_SALES),
    "exempt_mode": lambda item, data: (EXEMPT_SPLIT, card.RULE, NOTE_SPLIT),
    "document_policy": lambda item, data: (document_policy(str(item.get("subject") or "")), card.RULE, ""),
    "goods_posting": lambda item, data: ("service" if data.get("unreported") else "stock", card.RULE, ""),
}
KINDS = frozenset(_DISPATCH)


def propose(item: Mapping[str, Any], **data: Any) -> tuple:
    """一道题没有记忆时的预选 → ``(值, 来源, 依据词条)``；没把握、这类不预选回 ``("", "", "")``。两个产品只经这里预选。

    ``item``：共用写账规则出的题 ``{kind, subject, label?, current?, options?, history?}``（产品自己出的题同形状）。``data``（各题用到的才给）：

    - ``accounts``：这本账套的科目表 ``[{code, name, type?}]``（收入科目、收款 / 退货科目）；
    - ``suggested``：费用科目建议（`account_suggest.suggest` 的结果，第一个作推荐）；
    - ``branch`` / ``counts``：对方档的票面分店、各档用过几次；``counts`` / ``allowed`` 也给存货科目组（挂了几件、合格的组）；
    - ``fields`` / ``direction``：票面与方向（现 / 赊）；``writable``：按日期选出、有电脑能写的那本账套键；
    - ``tax_id`` / ``taxed_sales``：增值税登记户；``unreported``：商品单入账方式（引导模式下这本账套还没报记账画像）；
    - ``line`` / ``expense`` / ``line_history`` / ``matched`` / ``service``：按行的物料题（:func:`_line`）。
    """
    if not isinstance(item, Mapping):
        return "", "", ""
    rule = _DISPATCH.get(str(item.get("kind") or ""))
    return rule(item, data) if rule else ("", "", "")


def card_location(rows: Iterable[Mapping[str, Any]]) -> Optional[dict]:
    """引导卡上的仓库题先定哪个仓（ERP 出库、调拨调出仓、物料调整、入库、新建盘点）→ 引导的默认值；只有一个启用仓就是它，多仓回 None
    照问：不拿本人上次、卖货仓来推荐或预选（用户 12-04，D-85）。判据就是 :func:`propose` 仓位那一条。``rows``：``[{code, name}]``。"""
    rows = list(rows or ())
    only = _code(rows[0]) if len(rows) == 1 else ""
    value, source, _note = propose({"kind": "location", "subject": "*", "current": only, "options": rows})
    row = next((row for row in rows if value and _code(row) == value), None)
    return {"value": value, "value_label": row.get("name") or value, "source": source} if row else None


__all__ = ["CASH", "CLAIM", "CREDIT", "EXEMPT_SPLIT", "EXPENSE", "KINDS", "NOTE_ACCOUNT_NAME", "NOTE_BOOK_BASIS",
           "NOTE_BOOK_SETTING", "NOTE_HISTORY", "NOTE_MOST_USED", "NOTE_NOT_IN_BOOK", "NOTE_ONLY_RECORD", "NOTE_RULE", "NOTE_SAME_BRANCH",
           "NOTE_SPLIT", "NOTE_VAT_EXPENSE", "NOTE_VAT_HISTORY", "NOTE_VAT_SALES", "NOTE_WRITABLE", "PLATFORMS",
           "REFUND_WORDS", "REVENUE_SUBJECT", "MIXED", "SKIP", "common", "SUGGEST_NOTES", "VAT_YES", "card_location", "document_policy", "location", "most_used",
           "party", "payment", "posting_kind", "propose", "receipt_account", "refund_account", "revenue_account",
           "service_vat", "service_vat_history", "vat", "vat_registered"]
