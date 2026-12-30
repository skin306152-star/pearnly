"""收银小票 → Express 现销日汇总（出入库第一期 B3a，10-25）：一家公司一天一张 HS（所有收银机合一张，现销客户），载荷 3 的 POS 日汇总，
与 Cowork 的 POS 导入同一份共用约定（`express_rules.contracts.pos`）。

- 每晚（`nightly`）把这家公司前几天还没汇总的完成小票按销售日合成「收银日汇总」（:data:`DOCTYPE`），小票记它属于哪张
  （ERP Sale.express_summary）；离线晚到的同日小票下一晚另补一张（序号 +1）。作废的不进。
- 退货（主会话 10-25）：**同一天**卖、同一天退、原小票还没汇总的退货小票并进当天这张，冲减走共用约定 ``pos_contract.net_day``
  （与 Cowork 同一处定）：净额为 0 的行与付款方式不写，一天全退（全部为 0）整张不写，冲成负数停下交人（``express.pos_net_negative``）。
- 退货单 SR（B3b，10-26）：原小票已经进了某张 HS 之后才来的退货（跨天的，或同一天晚到的）不再冲 HS，每晚按「退货那天 × 原小票所在的
  HS」合成一张退货日汇总（同一个 DocType，``doc_kind`` = SR、``against`` = 原 HS；SR 的原单号只能挂一张原单，所以按原 HS 分张），
  写成 Express 原生的退货单：退现金、货回仓、挂原 HS（Express 单号与合计交给写账规则，``refund`` 块）。原 HS 还没写进 Express 时先等
  （``express.pos_refund_waiting``，每分钟再看），写进去了自动接着写。原小票在「收银写 Express 起始日」之前（没进过 HS）的退货不写。
- 日汇总交给写账队列同采购 / 销售（`push`）：明细按品 × 仓 × 单位汇总，金额按含税合计摊成税前（`contracts.document`）；
  当天票号起止、张数、各付款方式金额作为 POS 事实（HS 借现金，PromptPay / 刷卡 / 转账各记一张「借 收款科目 / 贷 现金」，
  收款科目按付款方式问一次、按公司记住，共用写账规则 ``receipt``）。现销客户照名称「เงินสด」交给写账规则认，认不准就问一次。
- 公司按小票的仓库（仓库属于公司）。
"""
import time

import frappe

from pearnly_core.express_rules.contracts import pos as pos_contract
from pearnly_core.express_rules.push import book_questions, choices as choice_rules, pack_lines

from pearnly_erp_portal.cashier import vat as receipt_vat
from pearnly_erp_portal.express import book_codes, book_match, choices, contracts, stock_entry
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import ticket_units

DOCTYPE = "ERP POS Day Summary"
SALE = "ERP Sale"
CASH = "cash"
# 付款方式写进 Express 凭证摘要的写法（泰文，与 Express 里会计手录的叫法一致；现金按共用约定认作现金）
LABELS = {CASH: "เงินสด", "promptpay": "พร้อมเพย์", "card": "บัตรเครดิต", "transfer": "โอนเงิน"}
CASH_PARTY = "เงินสด"
DAYS_MAX = 62  # 一晚最多补几天（停机很久后回来，分几晚补完）
WRITTEN_STATES = ("written", "mismatch", "handled")  # 写进 Express 了（含人手工处理的；`masters.WRITTEN_STATES` 同一份）

NET_NEGATIVE = "express.pos_net_negative"  # 退货冲减后为负数（停下交人）
REFUND_WAITING = contracts.REFUND_WAITING  # 退货单的原 HS 还没写进 Express（等它写成再写，`push.poll` 每分钟再看）
HS, SR = "HS", "SR"  # 日汇总的单别：现销日汇总 / 退货日汇总
# 一张现销里混有免税商品（主会话 10-26）：Express 销项税记录（ISVAT）AMT01 只记应税行的税前合计，免税部分记 AMTRAT0。
# 依据 S 盘副本里 Express 原生写的单（验收 10-26 实录第 10 条：6412NLT 的 HH2200117 AMT01 28734.07 / AMTRAT0 1146，
# 整张免税的退货 SR002100392 AMT01 0 / AMTRAT0 6220.56）。逐行 VAT 没开的账套照同一写法：免税销售额在销项税报表里本就单列。
# CC 照载荷 `vat_fields` 写，不用发新版。
ISVAT_TAXABLE_FIELD = "AMT01"
ISVAT_EXEMPT_FIELD = "AMTRAT0"
VAT_FIELDS_PAYLOAD_VERSION = 9  # 带 `vat_fields` 的载荷：旧版 CC 会按整张税前写应税基数，诚实拒收
# 账套没开逐行 VAT（ISINFO.VAT_INITEM 不是 Y，Express 自己整张计税）而单里有免税商品：按公司问一次怎么写、记住复用（主会话 10-26）
EXEMPT_MODE = "exempt_mode"
EXEMPT_SPLIT, EXEMPT_WHOLE = "split", "whole"  # 按商品免税拆开写（建议）/ 照账套现在的设置整张计税
VAT_REGISTERED = "vat_registered"  # 单据上问一次的那一项：这家公司是不是增值税登记户（记在公司上，`masters.company`）
# 只汇总公司「接上时刻」（`push.linked_at`：勾着且主档同步落库那一刻，断开清空、重新接上重记；主会话 11-01）之后卖的小票：
# 之前的不补写（会计可能已手录过、期间可能已关账；验收 10-25），断开期间卖的重新接上后也不补。没接上的公司一张都不汇总。
# 销售小票，加上原单同一天卖的退货小票。
# 自连接原单（o）而不是子查询：UPDATE 里子查询读同一张表 MariaDB 不一定认
_TABLES = """`tabERP Sale` s JOIN `tabERP Warehouse` w ON w.name = s.warehouse
    JOIN `tabERP Company` c ON c.name = w.company LEFT JOIN `tabERP Sale` o ON o.name = s.return_against"""
_RECEIPTS = """w.company = %(company)s AND s.status = 'completed'
    AND (s.sale_type = 'sale' OR (s.sale_type = 'refund' AND DATE(o.sold_at) = DATE(s.sold_at)
                                  AND COALESCE(o.express_summary, '') = ''))
    AND c.express_enabled = 1 AND c.express_linked_at IS NOT NULL AND s.sold_at >= c.express_linked_at"""
_SCOPE = f"FROM {_TABLES} WHERE {_RECEIPTS}"
# 退货单 SR 收的退货小票：原小票已经进了某张日汇总（HS），退货自己还没汇总，且是接上之后退的（断开期间的不补）
_REFUNDS = f"""FROM {_TABLES} WHERE w.company = %(company)s AND s.status = 'completed' AND s.sale_type = 'refund'
    AND COALESCE(s.express_summary, '') = '' AND COALESCE(o.express_summary, '') != ''
    AND c.express_enabled = 1 AND c.express_linked_at IS NOT NULL AND s.sold_at >= c.express_linked_at"""
# 退货小票上的数量、金额、收款都是正数：并进日汇总时记负数
_SIGN = "(CASE WHEN s.sale_type = 'refund' THEN -1 ELSE 1 END)"


def _unfit(lines) -> str:
    """合并好的行按 ERP 自己定的包装换（就地改，同 `push._lines`）：换算率 Express 四位小数放不下的换成物料基本单位的数量；换成的数也放不下的
    回停下原因，没有回空。账本自己的包装不看：电脑按账本的系数写。"""
    for index, line in enumerate(lines, start=1):
        base, product = line.pop("base", ""), line.pop("product", None)
        factor = contracts.d(line.get("factor") or 1)
        qty = book_questions.times(line["qty"], factor)
        if not line["stock"] or book_questions.storable(factor) and book_questions.storable(qty):
            continue
        if line["code"] and ticket_units.book_pack(product, line["unit"]):  # loop-query: 只有放不下的那几行
            continue
        if not book_questions.storable(qty):
            return book_questions.unfit_reason(book_questions.UNFIT, index, line["qty"], line["unit"], qty, base or line["unit"], line["name"])
        line.pop("factor"), line.pop(pack_lines.KEY, None)
        line.update(qty=stock_entry._plain(qty), unit=base, converted=True)
    return ""


def pending_days(company, before) -> list:
    """这家公司 ``before`` 之前还没汇总的完成小票落在哪几天（最多 :data:`DAYS_MAX` 天，早的在前）。"""
    rows = frappe.db.sql(f"""SELECT DISTINCT DATE(s.sold_at) AS day {_SCOPE}
        AND COALESCE(s.express_summary, '') = '' AND s.sold_at < %(before)s ORDER BY day LIMIT {DAYS_MAX}""",
                         {"company": company, "before": before}, as_dict=True)
    return [row.day for row in rows]


def summarize(company, day):
    """把这家公司 ``day`` 还没汇总的完成小票合成一张日汇总并排进写账队列 → 日汇总名；一张都没有回 None。"""
    # 先选再改（不在一条 UPDATE 里自连接判断原小票汇总了没有：原小票同一句里也在改，MariaDB 读到哪个值不确定）
    names = frappe.db.sql_list(f"""SELECT s.name {_SCOPE} AND COALESCE(s.express_summary, '') = ''
        AND DATE(s.sold_at) = %(day)s""", {"company": company, "day": day})
    return _summarize(company, day, HS, names)


def refund_groups(company, before) -> list:
    """这家公司 ``before`` 之前还没写退货单的退货小票按 (退货那天, 原 HS) 分成几组（早的在前，最多 :data:`DAYS_MAX` 组）。"""
    return frappe.db.sql(f"""SELECT DATE(s.sold_at) AS day, o.express_summary AS against {_REFUNDS}
        AND s.sold_at < %(before)s GROUP BY DATE(s.sold_at), o.express_summary ORDER BY day, against LIMIT {DAYS_MAX}""",
                         {"company": company, "before": before}, as_dict=True)


def summarize_refunds(company, day, against):
    """把这家公司 ``day`` 退的、原小票在 ``against``（HS）里的退货小票合成一张退货日汇总并排进写账队列 → 名；没有回 None。"""
    names = frappe.db.sql_list(f"""SELECT s.name {_REFUNDS} AND DATE(s.sold_at) = %(day)s AND o.express_summary = %(against)s""",
                               {"company": company, "day": day, "against": against})
    return _summarize(company, day, SR, names, against=against)


def _summarize(company, day, kind, names, against=None):
    if not names:
        return None
    # 加单别之前建的日汇总单别是空的，都是 HS
    seq = frappe.db.sql(f"""SELECT COUNT(*) FROM `tab{DOCTYPE}` WHERE company = %s AND day = %s
        AND COALESCE(NULLIF(doc_kind, ''), %s) = %s""", (company, day, HS, kind))[0][0] + 1
    doc = frappe.get_doc({"doctype": DOCTYPE, "company": company, "day": day, "seq": seq, "status": "submitted",
                          "doc_kind": kind, "against": against})
    doc.insert(ignore_permissions=True)
    # 再核一次完成状态：选出来之后被作废的小票不进（验收 10-26，毫秒级竞态）
    frappe.db.sql("""UPDATE `tabERP Sale` SET express_summary = %s WHERE name IN %s AND COALESCE(express_summary, '') = ''
        AND status = 'completed'""", (doc.name, tuple(names)))
    sign = _sign(kind)
    totals = frappe.db.sql(f"""SELECT COUNT(*) AS receipts, COALESCE(SUM(s.sale_type = %s), 0) AS count,
        COALESCE(SUM({sign} * s.grand_total), 0) AS total, COALESCE(SUM({sign} * s.vat_amount), 0) AS vat
        FROM `tabERP Sale` s WHERE s.express_summary = %s""", ("refund" if kind == SR else "sale", doc.name),
                           as_dict=True)[0]
    if not totals.receipts:
        frappe.delete_doc(DOCTYPE, doc.name, ignore_permissions=True, force=True)
        return None
    first, last = receipt_range(doc.name)
    frappe.db.set_value(DOCTYPE, doc.name, {"sales_count": totals.count, "grand_total": totals.total,
                                            "vat_amount": totals.vat, "first_receipt": first, "last_receipt": last},
                        update_modified=False)
    from pearnly_erp_portal.express import push

    push.queue(DOCTYPE, doc.name)
    return doc.name


def pending_refunds(company) -> int:
    """这家公司还没写进 Express 的退货小票张数（「待写退货」，公司页 Express 区）：原小票已进日汇总、退货自己还没进写成的
    退货单（没汇总、退货单在排队 / 等原日汇总 / 停下）。原小票在收银写 Express 起始日之前的不算（那些不写）。"""
    return frappe.db.sql(f"""SELECT COUNT(*) {_REFUNDS.replace("AND COALESCE(s.express_summary, '') = ''", "")}
        AND COALESCE(s.express_summary, '') != o.express_summary
        AND NOT EXISTS (SELECT 1 FROM `tab{DOCTYPE}` d WHERE d.name = s.express_summary AND d.ledger_state IN %(written)s)""",
                         {"company": company, "written": WRITTEN_STATES})[0][0]


def _sign(kind) -> str:
    """金额符号：现销日汇总里退货小票记负数；退货日汇总里全是退货小票，照正数记（退了多少）。"""
    return "1" if kind == SR else _SIGN


def _natural(value):
    import re

    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", str(value or ""))]


def _units(name, refund) -> dict:
    """这张日汇总里各小票登记的台，按合并键（品 × 仓 × 单位，同 :func:`document`）分好：现销日汇总是当天卖出的台去掉同一天退回的
    （退货冲进当天，同 `pos_contract.net_day`），退货日汇总是退回的台。"""
    from collections import Counter

    rows = frappe.db.sql("""SELECT l.product, l.warehouse, l.unit, s.sale_type, u.serial_no, u.secondary_no, u.color
        FROM `tabERP Line Serial` u JOIN `tabERP Sale` s ON s.name = u.parent AND u.parenttype = 'ERP Sale'
        JOIN `tabERP Sale Line` l ON l.parent = s.name AND l.parenttype = 'ERP Sale' AND l.idx = u.line_no
        WHERE s.express_summary = %s ORDER BY s.name, u.line_no, u.idx""", (name,), as_dict=True)
    returned = Counter() if refund else Counter(str(row.serial_no or "").upper() for row in rows if row.sale_type == "refund")
    out = {}
    for row in rows:
        number = str(row.serial_no or "").upper()
        if not refund and row.sale_type == "refund":
            continue
        if returned[number]:
            returned[number] -= 1
            continue
        out.setdefault((row.product or row.unit, row.warehouse, row.unit), []).append(
            {"serial_no": row.serial_no or "", "secondary_no": row.secondary_no or "", "color": row.color or ""})
    return out


def receipt_range(summary):
    """销售票号起止（同 Cowork 不含退款单）；只有退货小票时（晚到的同日退货）按退货小票。"""
    numbers = frappe.db.sql_list("SELECT receipt_no FROM `tabERP Sale` WHERE express_summary = %s AND sale_type = 'sale'",
                                 (summary,)) or \
        frappe.db.sql_list("SELECT receipt_no FROM `tabERP Sale` WHERE express_summary = %s", (summary,))
    numbers = sorted((str(number).strip() for number in numbers if str(number or "").strip()), key=_natural)
    return (numbers[0], numbers[-1]) if numbers else (summary, summary)


def linked_companies():
    """接上了 Express 的公司（启用、勾着、有接上时刻）。此刻 CC 桌面版没报账套的也汇总：日汇总停在「没有账套」等它回来。"""
    filters = {"is_active": 1, "express_enabled": 1, "express_linked_at": ["is", "set"]}
    return frappe.get_all("ERP Company", filters=filters, fields=["name"], order_by="name asc",  # bounded: 接上 Express 的公司
                          limit_page_length=0)


ASK_SECONDS = 60  # 一晚问税务局最多花这么久：连不上时一家要等 10 秒，别拖得后面的公司当晚合不成


def nightly():
    """每晚：接了 Express 的公司，昨天及更早还没汇总的完成小票按天合成日汇总（没接 Express 的站点什么都不做）。"""
    today = frappe.utils.nowdate()
    asking_until = time.monotonic() + ASK_SECONDS
    for company in linked_companies():
        days = pending_days(company.name, today)  # loop-query: 每晚一次，每家接了 Express 的公司一次
        if time.monotonic() < asking_until and (days or refund_groups(company.name, today)):  # loop-query: 同上
            # 还没记是不是增值税登记户的，趁后台没人等着问一次税务局；单据准备（:func:`document`）不去问，还不知道就在单据上问人
            # overwrite-ok: 传过去的只是公司名；写之前在 vat_registered 里加锁再读过，有人先选了就不写
            companies.vat_registered(company.name, lookup=True)  # loop-query: 同上，问税务局另有一分钟上限
            frappe.db.commit()
        for day in days:
            summarize(company.name, day)
            frappe.db.commit()
        # 现销日汇总合完再合退货单：同一天卖、同一天退、原小票还没汇总的退货已经并进 HS，剩下的才是要写 SR 的
        for group in refund_groups(company.name, today):
            summarize_refunds(company.name, group.day, group.against)
            frappe.db.commit()


def document(name, ref) -> dict:
    """这张日汇总交给写账规则的样子（同采购 / 销售的 `contracts.document`，另带 ``pos``）。

    税额（主会话 10-25）：标价含税，增值税登记户的小票逐行拆出税额（`cashier.vat`），日汇总合计各行税额、明细按各行税前额交
    （尾差由 `contracts.document` 落到税前）；还不知道这家公司是不是登记户时停下，在单据上问一次（这里不去问税务局：有人等着，
    只由每晚合成时问，:func:`nightly`）。"""
    summary = frappe.db.get_value(DOCTYPE, name, ["company", "day", "first_receipt", "last_receipt", "sales_count",
                                                  "doc_kind", "against", "ledger_book", "ledger_book_from"], as_dict=True)
    from pearnly_erp_portal.express import conversation

    recorded = conversation.recorded(summary)  # 单上记的本对话账套（对话外重试也写它，`conversation.wanted_for`）
    refund = (summary.doc_kind or HS) == SR
    against = None
    if refund:
        # 退货单挂原 HS：原 HS 写进 Express 了才写（要它的 Express 单号；还在排队、停下、转人工的先等，`push.poll` 每分钟再看）
        against = frappe.db.get_value(DOCTYPE, summary.against, ["ledger_state", "ledger_docnum", "grand_total", "day",
                                                                 "ledger_book", "ledger_book_from"],
                                      as_dict=True) if summary.against else None
        # 人核对后记了已入账、没填单号的（12-24）同样不知道单号，等不来
        if against and (against.ledger_state == contracts.HANDLED or (against.ledger_state in WRITTEN_STATES and not against.ledger_docnum)):
            return {"ref": ref, "hold": contracts.REFUND_ORIGINAL_MANUAL}
        if not against or against.ledger_state not in WRITTEN_STATES or not against.ledger_docnum:
            return {"ref": ref, "hold": REFUND_WAITING}
        # 原 HS 在上一年度的账套（年度账套分开）：照 Express 原生写进退货那天的账套，挂原单号与原单合计、明细「AVGPR」按平均成本回冲
        # （B3b 实录点 ②，S 盘 4,079 张原生 SR 如此；主会话 10-26 定不再停人工）
        # 原 HS 那本：它建单时记了本对话账套就是那本（写进去的就是它），没记按原单日期
        original_book = conversation.recorded(against)
        original_book = original_book or getattr(against, "ledger_book", "") or ""  # 写进过哪本就是哪本，不按日期重新挑
        if original_book and not _original_book(summary.company, against.day, original_book):
            return {"ref": ref, "hold": contracts.NO_BOOK}  # 原单那本此刻没连接、也没有接替它的：等它连上再写（每分钟再看），不当同年写
        cross_year = _cross_year(summary.company, against.day, summary.day, recorded, original_book)
        against_book = _book_path(summary.company, against.day, original_book) if cross_year else ""
    if not _registered(summary.company):
        return {"ref": ref, "hold": f"{contracts.CHOICE}:{VAT_REGISTERED}",
                "needed": [{"kind": VAT_REGISTERED, "subject": "company", "label": "",
                            "options": [{"code": companies.VAT_YES, "name": ""}, {"code": companies.VAT_NO, "name": ""}]}]}
    receipts = frappe.db.sql_list("SELECT name FROM `tabERP Sale` WHERE express_summary = %s", (name,))
    receipt_vat.refresh(receipts)
    sign = _sign(SR if refund else HS)
    sums = frappe.db.sql(f"""SELECT COALESCE(SUM({sign} * s.grand_total), 0) AS total,
        COALESCE(SUM({sign} * s.vat_amount), 0) AS vat FROM `tabERP Sale` s WHERE s.express_summary = %s""",
                         (name,), as_dict=True)[0]
    frappe.db.set_value(DOCTYPE, name, {"grand_total": sums.total, "vat_amount": sums.vat}, update_modified=False)
    summary.grand_total, summary.vat_amount = sums.total, sums.vat
    company = frappe.db.get_value("ERP Company", summary.company, ["tax_id", "branch"], as_dict=True) or {}
    rows = frappe.db.sql(f"""SELECT l.product, l.warehouse, l.unit, SUM({sign} * l.qty) AS qty,
        SUM({sign} * (l.line_total - COALESCE(l.vat_amount, 0))) AS amount, SUM(ABS(COALESCE(l.vat_amount, 0))) AS vat,
        SUM({sign} * l.line_total) AS gross
        FROM `tabERP Sale Line` l JOIN `tabERP Sale` s ON s.name = l.parent AND l.parenttype = 'ERP Sale'
        WHERE s.express_summary = %s GROUP BY l.product, l.warehouse, l.unit ORDER BY MIN(l.idx)""", (name,), as_dict=True)
    products, warehouses, merged = {}, {}, {}
    for row in rows:
        product = products.get(row.product)
        if row.product and product is None:
            product = products[row.product] = frappe.db.get_value(
                "ERP Product", row.product, ["product_name", "express_code", "express_stock", "base_unit", "unit",
                                             "serial_kind", "barcode"], as_dict=True) or {}
        product = product or {}
        if row.warehouse and row.warehouse not in warehouses:
            warehouses[row.warehouse] = book_match.warehouse_code(row.warehouse, summary.day)
        code = product.get("express_code") or ""
        # 小票行可以是包装单位：同出入库单照行上单位交、带 ERP 的换算率，CC 按 Express 主档的包装单位写（验收 10-25）
        base, factor = stock_entry.base_unit(row.product, product, row.unit, strict=False) if row.product else ("", contracts.d(1))
        key = (row.product or row.unit, row.warehouse, row.unit)
        line = merged.setdefault(key, {"name": product.get("product_name") or code or "-", "code": code, **book_codes.own(product),
                                       "unit": row.unit if code else ticket_units.sent_unit(product, row.unit, row.product),  # loop-query: 只有抄了默认单位的旧行才查一次（同 `push._lines`）
                                       "qty": contracts.d(0), "amount": contracts.d(0), "gross": contracts.d(0),
                                       "stock": bool(product.get("express_stock")) if code else bool(row.product),
                                       "warehouse": row.warehouse or "", "loccod": warehouses.get(row.warehouse, ""), "product": row.product})
        if factor != 1:
            line["base"] = base
            line["factor"] = stock_entry._plain(factor)
            line.update({} if code else pack_lines.pack(base, factor))  # 随单新建时按基本单位交（同 `push._lines`）
        line["qty"] += contracts.d(row.qty)
        line["amount"] += contracts.d(row.amount)
        line["gross"] += contracts.d(row.gross)
        # 这一行没拆出税额（免税商品）：CC 桌面版摊各行含税额时不摊税给它（退货单明细的含税额，验收实测 10-26）
        line["vat_exempt"] = line.get("vat_exempt", True) and not contracts.d(row.vat)
    # 按台号码（评估 2026-11-02）：合并行下挂这一天这件品卖出（退货日汇总：退回）的台，CC 桌面版写进 Express 这一行的附加说明
    for key, units in _units(name, refund).items():
        if key in merged:
            merged[key].update(stock_entry.remarks_of(units, products.get(key[0])))
    total, vat = contracts.d(summary.grand_total), contracts.d(summary.vat_amount)
    paid = {row.method: contracts.d(row.amount) for row in frappe.db.sql(
        f"""SELECT p.method, SUM({sign} * p.amount) AS amount FROM `tabERP Sale Payment` p
        JOIN `tabERP Sale` s ON s.name = p.parent AND p.parenttype = 'ERP Sale'
        WHERE s.express_summary = %s AND p.method != %s GROUP BY p.method""", (name, CASH), as_dict=True)}
    if refund:
        # 退货单：全是退货小票、照正数记（退回的数量、税前额与退给客户的钱），不冲减
        payments, items = payments_of(total, paid), [line for line in merged.values() if line["qty"] or line["amount"]]
    else:
        # 同一天的退货冲减（共用约定，与 Cowork 同一处定）：全部为 0 整张不写，冲成负数停下交人
        try:
            net = pos_contract.net_day(total, payments_of(total, paid), list(merged.values()))
        except pos_contract.NetError:
            return {"ref": ref, "items": [], "net_negative": True}
        if net is None:
            return {"ref": ref, "items": [], "empty": True}
        payments, items = list(net.payments), net.items
    # 免税行（这一行没拆出税额）只在增值税登记户的单里标：ISVAT AMT01 只记应税部分、免税部分记 AMTRAT0，明细免税行 VATCOD '0'
    exempt = _registered(summary.company) == companies.VAT_YES and any(line.get("vat_exempt") for line in items)
    whole = False
    if exempt:
        mode, where = _exempt_mode(summary.company, summary.day, recorded)
        if not mode:
            return {"ref": ref, "book": where, "hold": f"{contracts.CHOICE}:{EXEMPT_MODE}",
                    "needed": [{"kind": EXEMPT_MODE, "subject": "company", "label": "",
                                "options": [{"code": EXEMPT_SPLIT, "name": ""}, {"code": EXEMPT_WHOLE, "name": ""}]}]}
        exempt = mode == EXEMPT_SPLIT
        # 整张计税只管混有应税商品的单：全是免税商品（小票一分税都没拆出来）的一天照免税写、税额 0，同原生对全免税的单不计税
        # （验收复核测试包 d 10-26）
        if mode == EXEMPT_WHOLE and vat > 0:
            # 照账套现在的设置整张计税（主会话 10-26 选 A）：同 Express 没开逐行 VAT 的账套，整张按含税价倒算税额（合计 × 7/107），
            # 税前 = 合计 − 税额，销项税记录、凭证跟着这个；与收银小票逐行拆出的税额不同，日汇总上标明（`vat_whole_document`）
            from pearnly_erp_portal.cashier import contracts as cashier

            vat = cashier.included_vat(total)
            whole = True
    lines = [{**{key: value for key, value in line.items() if key != "gross" and (key != "vat_exempt" or exempt)},
              "qty": stock_entry._plain(line["qty"]), "amount": contracts.money(line["amount"])} for line in items]
    unfit = _unfit(lines)
    if whole:
        # 整张计税各行税前 = 含税额 × 100/107（同 Express 没开逐行 VAT 的账套）：按各行含税额摊整张税前，免税商品也照含税价算；
        # CC 桌面版再按税前占比摊回各行含税额就是收银小票的含税额（价含税的单明细记含税，主会话 10-26 转试点窗口发现）
        for line, amount in zip(lines, contracts.spread([contracts.d(line["gross"]) for line in items], total - vat)):
            line["amount"] = contracts.money(amount)
    if exempt:
        # 免税行与应税行分两组各自摊到税前合计（复核 10-26：有整单折扣时统一按比例摊，免税行明细 44.79 而 AMTRAT0 是收银小票按含税额
        # 摊折扣的 45.00）：免税组合计 = 收银小票的免税净额（同 `vat_fields` 的 AMTRAT0），应税组摊其余，明细与销项税记录对得上
        exempt_net = (-1 if refund else 1) * receipt_vat.exempt_total(receipts)
        base = contracts.d(total) - contracts.d(vat)
        groups = ([index for index, line in enumerate(lines) if line.get("vat_exempt")],
                  [index for index, line in enumerate(lines) if not line.get("vat_exempt")])
        for indexes, target in zip(groups, (exempt_net, base - exempt_net)):
            for index, amount in zip(indexes, contracts.spread([contracts.d(lines[i]["amount"]) for i in indexes], target)):
                lines[index]["amount"] = contracts.money(amount)
    body = contracts.document(ref=ref, direction="sales", doc_date=str(summary.day),
                              # 参考号写进 Express 的 YOUREF / 销项税 REFNUM（≤15 字节）：同 Cowork 的 POS 导入用共用约定的
                              # `day_ref`（放不下就缩写，完整起止在 `pos` 里）；10-25 实验栈：「首-尾」27 字被 CC 拦下
                              number=pos_contract.day_ref(summary.first_receipt, summary.last_receipt,
                                                          frappe.utils.getdate(summary.day)),
                              company=company, party={"code": "", "name": CASH_PARTY,
                                                      # 记到账套自己的散客档（D-54）；退货单的客户照原单，不在此列
                                                      **({} if refund else {"walk_in": choice_rules.POS_DAY})}, paid=True, has_vat=vat > 0,
                              total=total, vat=vat, lines=lines)
    if exempt:
        # 退货日汇总全是退货小票：免税净额照正数算（`exempt_total` 对退货记负数），与原 HS 同一套规则，两边应税基数对得上。
        # 整张都是免税的也带（AMT01 0、AMTRAT0 全额，同原生 SR002100392），CC 桌面版照样写销项税记录
        fields = vat_fields(receipts, contracts.d(body["subtotal"]), sign=-1 if refund else 1)
        if fields:
            body["vat_fields"] = fields
    missing = contracts.unmapped({line["warehouse"]: line["loccod"] for line in items if line["stock"] and line["warehouse"]})
    if unfit:
        body[stock_entry.UNFIT_KEY] = unfit
    if missing:
        body["unmapped_warehouses"] = missing  # Express 里没有对应仓库的仓：`push.send` 停下交人（G15）
    frappe.db.set_value(DOCTYPE, name, "vat_whole_document", 1 if whole else 0, update_modified=False)
    body["pos"] = {"first": summary.first_receipt, "last": summary.last_receipt, "count": int(summary.sales_count or 0),
                   "payments": [[label, contracts.money(amount)] for label, amount in payments]}
    if refund:
        # 挂原 HS：Express 单号（SONUM）与原单含税合计（IVCAMT），写账规则据此出退货单 SR（退现金、货回仓）
        body["refund"] = {"against": against.ledger_docnum, "against_total": contracts.money(against.grand_total),
                          **({"cross_year": True, "against_book": against_book} if cross_year else {})}
    return body


def _registered(company) -> str:
    """公司是不是增值税登记户（`masters.company.vat_registered`）。写账前置判定里还不知道时，按判定临时当作选过的值往下算
    （`choices.assuming`，不写库；记在公司上要等人在卡片上答了，`express.precheck.remember`）。"""
    return choices.assumed(company, VAT_REGISTERED, "company") or companies.vat_registered(company)


def _original_book(company, day, original="") -> dict:
    """原 HS 所在的那本账套：原 HS 建单时记了本对话账套（``original``，`conversation.recorded`）就是那本；没记按原单日期选（年度账套
    按期间划分；同期几本时用这家选过的那本）。不看此刻的本对话账套——它只管退货写进哪本。以前取位置时带了本对话账套，在 CC 对话 / 代录里会把退货当期那本当成「原年度账套」，CC 桌面版复制客户档时
    认出不是更早年度而转人工（已知问题 #1，12-04）。"""
    from pearnly_erp_portal.express import push, target

    row = push._company(company)
    if not original:
        return target.pick(row, str(day)).get("book") or {}
    kept = target.named(row, original)
    if kept:
        return kept
    # 账套搬到新电脑、新服务器后编号会变，旧的那本不再报：同一家、本年期间含原单那天的只有一本，就是接替它的
    heirs = [book for book in target.books_of(row) if str(book.get("period_start") or "9") <= str(day)[:10] <= str(book.get("period_end") or "")]
    # 有几本的（同一本又挂了副本），用这家这一年选过的那本；没选过的认不出，停下
    chosen = (target.pick(row, str(day)).get("book") or {}).get("key") if len(heirs) > 1 else None
    return next((book for book in heirs if len(heirs) == 1 or book.get("key") == chosen), {})


def _cross_year(company, original_day, refund_day, recorded="", original="") -> bool:
    """原 HS 与退货落在不同的账套（年度账套分开时）：照 Express 原生跨年退货写（主会话 10-26）。原 HS 那本按它当时的日期
    （:func:`_original_book`）；退货写进的那本同写账准备（`conversation.wanted_for`：本对话账套 → 单上记的 ``recorded`` → 日期）。"""
    from pearnly_erp_portal.express import conversation, push, target

    first = _original_book(company, original_day, original).get("key")
    row = push._company(company)
    second = (target.pick(row, str(refund_day), conversation.wanted_for(row, recorded)).get("book") or {}).get("key")
    return bool(first and second and first != second)


def _book_path(company, day, original="") -> str:
    """原 HS 那本账套所在位置（跨年退货：新年度账套没有现金客户档时 CC 桌面版从这本复制）。与 :func:`_cross_year` 判原单那本
    同一个选法（按原单日期），两处不会指向不同的账套。"""
    return str(_original_book(company, day, original).get("path") or "")


def _exempt_mode(company, day, recorded="") -> tuple:
    """单里有免税商品时怎么写：账套开了逐行 VAT（或电脑还没回报这一项）拆开写；没开的这份账套问一次、记住复用（没问过回空）。回 ``(写法, 那份账套)``。
    看的账套同写账准备（`conversation.wanted_for`，``recorded`` 是单上记的本对话账套）。"""
    from pearnly_erp_portal.express import choices, conversation, facts, push, target

    row = push._company(company)
    book = target.pick(row, str(day), conversation.wanted_for(row, recorded)).get("book") or {}
    if not book.get("key") or facts.vat_initem(facts.load(book["key"])) in (None, "Y"):
        return EXEMPT_SPLIT, book
    return choices.chosen(company, EXEMPT_MODE, "company", book["key"]), book


def vat_fields(receipts, base, sign=1) -> dict:
    """混有免税商品的现销 / 退货日汇总写进 Express 销项税记录的金额栏（`ISVAT_TAXABLE_FIELD` / `ISVAT_EXEMPT_FIELD`）：
    应税基数 = 税前合计 − 免税行净额；没有免税行回空（CC 照整张税前写，同以前）。``sign`` = -1：退货日汇总（全是退货）。"""
    exempt = sign * receipt_vat.exempt_total(receipts)
    if exempt <= 0:
        return {}
    fields = {ISVAT_TAXABLE_FIELD: contracts.money(base - exempt)}
    if ISVAT_EXEMPT_FIELD:
        fields[ISVAT_EXEMPT_FIELD] = contracts.money(exempt)
    return fields


def payments_of(total, paid) -> list:
    """当天各付款方式 → ``[(写法, 金额)]``：非现金照收到的（找零只在现金上；同一天的退货记负数），现金 = 含税合计 − 非现金
    （找零已扣），和恰好等于合计（共用约定的核对）。没有一笔非现金时整天记现金。净额为 0 的付款方式不列。"""
    out = [(LABELS.get(method, method), amount) for method, amount in sorted(paid.items()) if amount != 0]
    cash = contracts.d(total) - sum((amount for _label, amount in out), contracts.d(0))
    if cash or not out:
        out.insert(0, (LABELS[CASH], cash))
    return out


__all__ = ["DOCTYPE", "HS", "EXEMPT_MODE", "ISVAT_EXEMPT_FIELD", "ISVAT_TAXABLE_FIELD", "LABELS", "NET_NEGATIVE", "REFUND_WAITING", "SR",
           "VAT_FIELDS_PAYLOAD_VERSION", "document", "nightly", "payments_of", "pending_days", "receipt_range", "refund_groups",
           "pending_refunds", "summarize", "summarize_refunds", "vat_fields"]
