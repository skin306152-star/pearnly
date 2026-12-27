"""ERP 单据 → MR.ERP 导入直写的规范载荷，与导入结论 → 单据账本栏（纯函数：不连库、不依赖 Frappe、不做 IO）。

规范载荷与 Cowork 冻结进推送账本的同一个形状（`pearnly_cowork.push.application.service._prepare_mrerp`）::

    {"histories": [票面], "mappings": {"accounts": [], "clients": [], "_own_tax_id": 本公司税号,
                                      "_mrerp_menus": {单据类型: 菜单号}, "_mrerp_defaults": {主档字段: 代码}}}

票面是 Cowork 的拍平票面（`express_rules.push.history.flatten_history_for_mrerp` 出的那种）里 MR.ERP 规则读到的键，由 ERP 交给
Express 写账规则的单据（`express.contracts.document`）换来：本方 = ERP 公司，对方 = 供应商 / 客户；方向明确给（采购 / 销售）；
付款按单据（已付的采购是现购：共用层第 9 列放现金供应商、第 10 列真实卖家，同 Cowork）；采购货 / 费按单据种类。
``id`` 用单据标识（单号 + 建单时刻，`express.push.ref`）的摘要：MR.ERP 单号的序号取它末 8 位十六进制（`derive_mrerp_invoice_no`），
同一张单重推得同一个号（导入「单号已存在」时回读认领），不同单不撞。
"""
from __future__ import annotations

import hashlib
import json

from pearnly_core.cc_desktop.wire import ack_rules
from pearnly_core.express_rules.push import credit_days, pack_lines
from pearnly_core.express_rules.push.choices import PARTY_REFUSALS
from pearnly_core.mrerp import item_units, new_units
from pearnly_core.mrerp.push import again, party_tax

LEDGER_MRERP = "mrerp"
# 单据上的账本原因码（``ledger_reason``）：MR.ERP 这一条自己的
NOT_CONFIGURED = "mrerp.not_configured"        # 公司没选 MR.ERP 账套 / 连接没网址
NO_LOGIN = "mrerp.login_missing"               # 连接还没在 CC 桌面版里授权登录
ACCOUNT_BUSY = "mrerp.account_busy"            # 这个 MR.ERP 账号正被代录占着：等账号（不算失败）
IMPORTING = "mrerp.importing"                  # 已领、正在导入（进程死掉过期后转结果不明）
UNKNOWN = "mrerp.result_unknown"               # 导入受理了却查不到 / 发出后出错：可能已落库，不自动重推
# 没发出去、过一会儿自动再试（排队中的原因，12-26）：``mrerp.retry:<下一次是第几次>:<上一次的原因>``。次数与间隔同 Cowork
# （`pearnly_core.mrerp.push.again`、`cc_desktop.wire.ack_rules`）；记在原因里，不另加栏
RETRY = "mrerp.retry"
# 结果不明由人去 MR.ERP 核对后说「没有入账」（同 Cowork 推送记录的 ``confirmed_not_entered``）：可以再推 / 撤回
CONFIRMED_NOT_ENTERED = "mrerp.confirmed_not_entered"
# 公司已改接 Express、这张还没写进 MR.ERP（`push.left_behind`，D-171）：同 Express 的「已断开」，说的是 MR.ERP
DISCONNECTED = "mrerp.disconnected"
# ERP 里作废以后才知道已经导入了（12-24 起自己的码，文案说 MR.ERP）；以前记的是 Express 那个码，两个都认
VOIDED_AFTER_WRITE = "mrerp.voided_after_write"
VOIDED = (VOIDED_AFTER_WRITE, "express.voided_after_write")
DOCNUM_MAX = 140
CHOICE = "choice_needed:mrerp"                 # 要人选一次导入菜单 / 主档默认值（以 `express.contracts.CHOICE` 开头）
# 每分钟会自己好的（代录放开账号）
RETRY_REASONS = (ACCOUNT_BUSY,)
# 导入发出之后、记结论时这张已被别的路径改成意外的状态（不是本次领取、不是作废、不是巡检转的结果不明）：结果不明的码
# （停在结果不明、单号留着，`push._conclude`；收款同用，`collection.mrerp._conclude`）
MOVED_DURING_IMPORT = "ERR_MOVED_DURING_IMPORT"
IMPORTING_MINUTES = 15  # 导入任务最多 600 秒；超过这么久还在「正在导入」就是进程死了
KINDS = ("purchase", "sales")
EXPENSE_KINDS = ("expense", "service")  # 采购单种类 → 赊购费用（其余赊购货品）


def history_id(ref: str) -> str:
    return "ERP-" + hashlib.sha256(str(ref or "").encode("utf-8")).hexdigest()[:24]


def _quantity(item) -> dict:
    """数量、单价照票面交，连同这件物料在 ERP 的单位表：换成 MR.ERP 那件物料记账的单位只在共用层一处做（`pearnly_core.mrerp.item_units`，
    D-80），那时才知道它在 MR.ERP 按什么单位买、卖。随单新建的物料建档用基本单位（``unit``，D-61），票面单位另记在 ``printed``。"""
    unit, printed, pack = pack_lines.unit_text(item), str(item.get("unit") or "").strip(), pack_lines.of(item)
    table = item.get(item_units.TABLE) or ([[pack["unit"], "1"], [printed, pack["factor"]]] if pack else [])
    return {"qty": item["qty"], "unit_price": item["price"], "amount": item["amount"],
            **({"unit": unit} if printed else {}),
            **({item_units.PRINTED: {"qty": item["qty"], "unit": printed}} if printed and printed != unit else {}),
            **({item_units.TABLE: [list(row) for row in table]} if table else {})}


def read_party(ocr_review) -> dict:
    """识别标记（`recognition.checks.marks`）里票面读到的对方 → ``{name, tax}``；手工录的、没读到的回空。"""
    try:
        found = json.loads(ocr_review or "null")
    except (TypeError, ValueError):
        return {}
    marks = found.get("party") if isinstance(found, dict) else None
    return {"name": str(marks.get("read_name") or ""), "tax": str(marks.get("read_tax") or "")} if isinstance(marks, dict) else {}


def history(body: dict, *, company_name: str, doc_kind: str = "", payment_method: str = "", party_id: str = "",
            read: dict = None) -> dict:
    """ERP 单据（`express.contracts.document` 的形状）→ MR.ERP 规则读的拍平票面。

    11-14 TEST2019 真写补的三样（与 Cowork 票面同名的键）：``payment_method``（已收款的销售按它分现金栏 / 银行科目，原来没有，
    转账收款记进了现金栏）；``client_id`` = ERP 对方记录号（对方没有税号时 MR.ERP 按「C + 记录号」自建，原来落进「เงินสด」）；
    对方分店与币种（自建对方的分店、外币单的防呆，同 Cowork）。
    ``read``：票面读到的对方 ``{name, tax}``（:func:`read_party`；手工录的单交空的），往已有的档里补税号只认它
    （`pearnly_core.mrerp.push.party_tax`）：单据上的名称、税号是人选了哪一档之后的。"""
    direction = body["direction"]
    own = {"name": str(company_name or "").strip(), "tax": body["company"]["tax_id"], "branch": body["company"]["branch"]}
    party = {"name": body["party"]["name"], "tax": body["party"]["tax_id"], "branch": body["party"]["branch"]}
    seller, buyer = (party, own) if direction == "purchase" else (own, party)
    items = [{"name": item["name"], **_quantity(item), **({new_units.EXPENSE_LINE: True} if item.get(new_units.EXPENSE_LINE) else {})}
             for item in body["items"]]
    fields = {"invoice_number": body["number"], "date": body["date"], "subtotal": body["subtotal"], "vat": body["vat"],
              "total_amount": body["total"], "direction": direction, "items": items,
              "seller_name": seller["name"], "seller_tax": seller["tax"],
              "buyer_name": buyer["name"], "buyer_tax": buyer["tax"],
              "seller_branch": seller["branch"], "buyer_branch": buyer["branch"], "currency": body.get("currency") or "THB",
              "posting_payment_manual": "cash" if body["paid"] else "credit"}
    side = "seller" if direction == "purchase" else "buyer"
    for key, field in (("address", f"{side}_addr"), ("phone", "seller_phone" if side == "seller" else "customer_phone"),
                       ("email", "seller_email" if side == "seller" else "customer_email")):
        if body["party"].get(key):
            fields[field] = body["party"][key]  # 随单新建的对方档带地址、电话、邮箱（`autocreate`，D-112）
    if body["party"].get("printed_tax"):
        fields[f"{side}_tax_printed"] = body["party"]["printed_tax"]  # 只给随单新建的档填税号（`autocreate`），不拿它认对方
    if read is not None:
        fields[party_tax.READ] = dict(read)
    if body["paid"] and payment_method:
        fields["payment_method"] = str(payment_method)
    if body.get("due_date"):
        fields["due_date"] = body["due_date"]  # 票面的到期日与账期天数：随单新建的对方档带账期用（`autocreate._with_terms`）
    if body.get("credit_days"):
        fields[credit_days.KEY] = body["credit_days"]
    if direction == "purchase":
        fields["posting_item_type_manual"] = "expense" if doc_kind in EXPENSE_KINDS else "goods"
    out = {"id": history_id(body["ref"]), "invoice_no": body["number"], "invoice_date": body["date"],
           "total_amount": body["total"], "direction": direction, "fields": fields}
    if party_id:
        out["client_id"] = str(party_id)
    return out


def mark_expensed_vat(body: dict, names) -> dict:
    """采购单上识别补的「不可抵扣的增值税」那一行（不抵进项、票面价外另加 VAT 时补的一行服务，`purchasing.recognition._non_claimable_vat`）
    → 标成记在通用费用物料上（`pearnly_core.mrerp.new_units.EXPENSE_LINE`），回改好的副本；没有这一行的原样回。

    同类只一套记法（主会话 12-25 定 B）：写 Express 这一行是非库存行；Cowork 记费用写 MR.ERP 用通用费用物料 EXPENSE（类型 บริการ, ค่าใช้จ่าย，
    科目是这份账套选的费用科目）。这里同用那一件：货品行照常入库、成本不含税，税那一行挂 EXPENSE，税率 นอกระบบ（单据不带 VAT）。原来这一行
    当成一件新物料：问它的单位、在 MR.ERP 建出一件「ภาษีซื้อที่ขอคืนไม่ได้」（12-25 D-114，PG691225-843529）。``names``：这一行可能的品名
    （各语言的站点用词）；认行同网页重排这一行（`purchasing.recognition.fit_slip`）：品名对上、不是库存行、没挂物料代码。"""
    wanted = {str(name or "").strip() for name in names or ()} - {""}
    items = list(body.get("items") or ())

    def expensed(item):
        return str(item.get("name") or "").strip() in wanted and not item.get("stock") and not item.get("code")

    if not any(expensed(item) for item in items):
        return body
    return {**body, "items": [{**item, new_units.EXPENSE_LINE: True} if expensed(item) else item for item in items]}


def products(body: dict, ledger_codes=None) -> list:
    """明细里带着账本商品代码的行（ERP 物料从 MR.ERP 读来、记着它的代码）→ 共用层商品查找表 ``[{item_name, erp_code}]``
    （`pearnly_core.mrerp.push.xlsx.lookups._build_product_lookup`）：导入先按它认出已有商品，认不出的才按品名新建
    （`autocreate.provision_products`）。原来不带，从 MR.ERP 读来的物料也按品名新建，撞上同名的已有商品建不出，导入报
    「รหัสสินค้าเป็นค่าว่าง」（11-24 MR.ERP 专属测试账套真写）。

    ``ledger_codes``：这家公司账本是 MR.ERP 的物料代码（调用方查好）；不在里面的代码（从 Express 同步来的旧档）不放，照旧按品名新建。
    查找表按品名认：同一品名对着几个不同代码的不放（认不准，交给按品名新建）。"""
    allowed = None if ledger_codes is None else {str(code) for code in ledger_codes}
    codes = {}
    for item in body.get("items") or ():
        name, code = str(item.get("name") or "").strip(), str(item.get("code") or "").strip()
        if name and code and (allowed is None or code in allowed):
            codes.setdefault(name, set()).add(code)
    return [{"item_name": name, "erp_code": next(iter(found))} for name, found in codes.items() if len(found) == 1]


def payload(flat: dict, *, own_tax_id: str, menus: dict, defaults: dict, products: list = (), units: dict = None, answers: dict = None,
            party: dict = None) -> dict:
    """规范载荷（纯 JSON，同 Cowork 冻结进账本前的 ``json.dumps(..., default=str)``）。``products``：:func:`products`，没有就不放；
    ``units``：随单新建的物料用哪个单位（`pearnly_core.mrerp.new_units.judge`），没有就不放；
    ``answers``：已有物料那道单位题答过的（`item_units.judge`），同上；``party``：认 MR.ERP 里已有的对方档用（`push.known_parties.frozen`）。"""
    from pearnly_core.mrerp import new_units
    from pearnly_core.mrerp.push import known_parties

    mappings = {"accounts": [], "clients": []}
    if units:
        mappings[new_units.MAPPING] = dict(units)
    if answers:
        mappings[item_units.ANSWERS] = dict(answers)
    if party:
        mappings[known_parties.MAPPING] = dict(party)
    if products:
        mappings["products"] = list(products)
    if own_tax_id:
        mappings["_own_tax_id"] = own_tax_id
    mappings["_mrerp_menus"] = dict(menus or {})
    mappings["_mrerp_defaults"] = dict(defaults or {})
    return json.loads(json.dumps({"histories": [flat], "mappings": mappings}, ensure_ascii=False, default=str))


# 导入结论（`pearnly_core.mrerp.push.execute.execute`）里要人选一次的原因码
CHOICE_CODES = ("ERR_MRERP_MENU_CHOICE_REQUIRED", "ERR_MRERP_MENU_CHANGED",
                "ERR_MRERP_DEFAULT_CHOICE_REQUIRED", "ERR_MRERP_DEFAULT_CHANGED")


def retry_of(reason) -> tuple:
    """原因栏 → ``(下一次是第几次, 上一次的原因)``；不是在等再试的回 ``(1, "")``。"""
    prefix, _sep, rest = str(reason or "").partition(RETRY + ":")
    attempt, _sep, last = rest.partition(":")
    return (int(attempt), last) if not prefix and attempt.isdigit() else (1, "")


def queued_again(outcome: dict, attempt: int):
    """没写进去的导入结论要不要回去排着（单据与收款同一处判）→ 排队中的原因；不排（要人处理、次数用完、发出过）回 ``None``。
    连不上的计次再试；等账号的不计次，排在第几次照旧（第 1 次原因留空，显示「录入中」）。"""
    reason = str(outcome.get("reason") or "")
    if outcome.get("status") != "failed" or not outcome.get("again"):
        return None
    step = ack_rules.acknowledgement(branch="legacy", attempt=attempt, success=False, outcome=again.stage(outcome), error=reason)
    if not step.retry:
        return None
    if step.attempt < 2:
        return ""
    last = reason if step.attempt > attempt else "ERR_TECHNICAL"  # 等账号这一次不算：原因仍是之前连不上
    return f"{RETRY}:{step.attempt}:{last}"[:500]


def settle(outcome: dict, attempt: int = 1) -> dict:
    """导入结论 → 单据账本栏的值（状态码同 `express.contracts`：written / mismatch / held / failed；没发出去、自动再试的回 queued）。
    ``attempt``：这是第几次（:func:`retry_of`）。"""
    waiting = queued_again(outcome, attempt)
    if waiting is not None:
        return {"ledger_state": "queued", "ledger_reason": waiting}
    status, reason = outcome.get("status"), str(outcome.get("reason") or "")
    if status == "success":
        # 写后核对（共用层读回列表核含税合计，`pearnly_core.mrerp.push.readback.amount_check`）核不上：同 Express 的
        # 「写入核不上」（mismatch），只记不拦、单号照记
        verify = ((outcome.get("meta") or {}).get("verify") or {}).get("state")
        return {"ledger_state": "mismatch" if verify == "mismatch" else "written",
                "ledger_docnum": str(outcome.get("docnum") or "")[:140], "ledger_reason": ""}
    if status == "unknown":
        return {"ledger_state": "held", "ledger_reason": f"{UNKNOWN}: {reason}"[:500]}
    if any(code in reason for code in CHOICE_CODES) or ack_rules.error_code(reason) in {ack_rules.UNIT_CHOICE, *PARTY_REFUSALS}:
        return {"ledger_state": "held", "ledger_reason": CHOICE}
    return {"ledger_state": "failed", "ledger_reason": reason[:500]}


def checked(entered, docnum=None) -> dict:
    """结果不明由人在 MR.ERP 核对后的结论 → 单据账本栏的值（口径同 Cowork 推送记录的核对 `push.native.service.resolve_unknown`）：
    已入账 = 已写入 + 人填的 MR.ERP 单号（没填留空）；没有入账 = 停下、原因 :data:`CONFIRMED_NOT_ENTERED`（可以再推）。
    ``entered`` 必须是布尔，别的拒（同 Cowork）。"""
    if type(entered) is not bool:
        raise ValueError("entered must be true or false")
    if entered:
        return {"ledger_state": "written", "ledger_docnum": " ".join(str(docnum or "").split())[:DOCNUM_MAX], "ledger_reason": ""}
    return {"ledger_state": "held", "ledger_reason": CONFIRMED_NOT_ENTERED}


def needed(menu_view: dict, master_view: dict, direction: str, kinds: tuple = None) -> list:
    """此刻要人选的项（单据上停下等人选，同 `express` 的 ``ledger_needed`` 形状 ``{kind, subject, options}``）：
    ``mrerp_menu`` / 单据类型、``mrerp_default`` / 主档字段；只看这个方向会用到的（`pearnly_core.mrerp.needs`）。``kinds``：这张单
    用哪几类菜单（库存单：入库 / 按用途的出库）。"""
    from pearnly_core.mrerp import needs

    picked = needs.needed({**(menu_view or {}), "defaults": master_view or {}}, direction, kinds)
    out = []
    for kind in picked["menus"]:
        options = ((menu_view or {}).get("kinds") or {}).get(kind, {}).get("options") or []
        out.append({"kind": "mrerp_menu", "subject": kind,
                    "options": [{"code": str(o["idmenu"]), "name": o["label"]} for o in options]})
    for field in picked["defaults"]:
        options = ((master_view or {}).get("fields") or {}).get(field, {}).get("options") or []
        out.append({"kind": "mrerp_default", "subject": field,
                    "options": [{"code": o["code"], "name": o["name"]} for o in options]})
    return out


__all__ = ["ACCOUNT_BUSY", "CHOICE", "CONFIRMED_NOT_ENTERED", "DOCNUM_MAX", "IMPORTING", "LEDGER_MRERP", "MOVED_DURING_IMPORT",
           "NOT_CONFIGURED", "NO_LOGIN", "RETRY", "UNKNOWN", "checked", "history", "mark_expensed_vat", "history_id", "needed", "payload", "products", "queued_again", "retry_of", "settle"]
