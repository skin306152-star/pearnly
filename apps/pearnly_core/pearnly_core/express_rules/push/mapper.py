# -*- coding: utf-8 -*-
"""扁平化 history → Express 进项(采购)记账载荷(确定性纯函数 · 不连库 · 不调 LLM)。

Express 一张赊购/现购发票 = 一笔采购日记账(JNLTYP=04)+ 进项税(喂 ภ.พ.30)+
复式分录。金额/税额/借贷一律由确定性引擎算(铁律 · 见
[[line-accounting-honest-status-boundary]]),LLM 只负责更早的识别/抽取。共享纯函数在
`common.py`(进项/销项共用),这里只留采购特有(供应商身份 + 采购分录装配)。

输入对齐 erp_push.flatten_history_for_mrerp 的产物(源是 ocr_history,不是
purchase_docs):顶层 history 字段 + `fields`(主页 OCR 字段)。判脏/数不自洽/缺
关键映射 → 不产载荷,返回 ok=False + reason(调用方据此落 manual)。

载荷契约(写进 enqueue 的 request_body · Agent lease 后照此录入 Express):
  direction     "purchase"(方向第一类公民 · 见 09)
  doctype        RR(赊购/未付 · RECTYP=3)| HP(现购/已付 · RECTYP=1)
  account_set    目标账套(本期只允许 DATAT · 白名单在 enqueue/agent 再校验)
  docdate_be     佛历单据日 = (公历年+543) 末两位 + MMDD,例 581231
  vat_period_be  佛历税期 = 同年月 + "01",例 581201
  ref_no         供应商票号
  supplier       {code,name,tax_id,address,prename,supplier_new}
  vat_rate       7.00 | 0.00
  base_amount    税前(字符串化 decimal)
  vat_amount     进项税额
  total_amount   含税合计 = base + vat
  lines          复式分录 [{acc,side(D/C),amount,desc}] · 借贷必平
  doc_lane       "goods"(完整税票·可抵进项)| "expense"(费用票·进项税不可抵扣)
  stock_acccod   存货科目组(ISACC ACCCOD)· 仅库存路才带 · 小助手建新库存主档用。端点配过
                 用配的;没配且账套零库存主档时按合格候选数解析(见 stock_acc_group)

货/费分档(拍板口径):费用票(无完整税票/judge_direction=expense)进项税不可抵扣、VAT 计入
成本——doc_lane=expense 时 base_amount 改含税全额、vat_amount 清零、不产生进项税行,借方
直接落费用科目全额。小助手收到 vat=0 不写 ISVAT → 不进 ภ.พ.30,GL 全由 lines 驱动 → 老版本
小助手零改动天然兼容(见 [[mrerp-expense-453-and-import-honesty]] 453 费用档先例)。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List, Optional

from pearnly_core.tax_documents.printed_parties import fields_without_blank_lines
from pearnly_core.express_rules.contracts import pos as pos_contract
from pearnly_core.express_rules.push import desktop_units, line_basis
from pearnly_core.express_rules.push.prior_doc import attach_prior_docnum
from pearnly_core.express_rules.push.choices import (
    LocationUndecided, apply_to_payload, catalog_line_accounts, line_account_overrides, new_items_in_base_units, with_line_kinds)
from datetime import date
from pearnly_core.express_rules.push.posting_kind import (
    POSTING_KIND_SERVICE,
    POSTING_KIND_STOCK,
    VALID_POSTING_KINDS,
    item_posting_kinds,
)
from pearnly_core.express_rules.push.common import (
    ExpressMapResult,
    _d,
    _s,
    _q,
    _VAT_RATE,
    amounts,
    be_dates,
    detect_prename,
    extract_line_items,
    fail,
    finalize_payload,
    item_mode_for,
    ITEM_MODE_DIRECT,
    ITEM_MODE_NONSTOCK,
    ITEM_MODE_STOCK,
    ITEMS_OK,
    line_item_names,
    split_by_account,
    payment_verdict_for,
    resolve_account,
    resolve_account_sourced,
    SRC_DEFAULT,
    due_date_be,
    with_new_party_terms,
)
from pearnly_core.express_rules.push.account_rules import stock_lane_enabled
from pearnly_core.express_rules.push.posting_profile import (
    PostingProfile,
    account_set_has_no_stock_master,
    profile_from_config,
)
from pearnly_core.express_rules.push.stock_acc_group import remembered_group, resolve_stock_acc_group
from pearnly_core.express_rules.push.field_clean import (
    clean_address,
    clean_branch_no,
    clean_invoice_no,
    clean_seller,
    clean_tax_id,
)
from pearnly_core.express_rules.push.field_rules import lane_verdict



# 费用车道通用物料名(固定值):小助手对 ITEM_MODE_NONSTOCK 行按名 ensure_item 建非库存
# STMAS 主档,行名若吃卖方名会每个供应商长一个费用物料(主档污染)。全账套共用这一个,
# 镜像 MR.ERP 453 的通用 EXPENSE 物料先例(autocreate._provision_expense_item);
# 供应商名不丢——GL 借方行 desc 已带卖方名。
_EXPENSE_ITEM_NAME = "ค่าใช้จ่าย"


def _own_accounts(items) -> List[str]:
    """票面明细里每一行自带的费用科目（没有的是空串）；不是明细列表回空。"""
    if not isinstance(items, list):
        return []
    return [str(item.get("account") or "").strip() if isinstance(item, dict) else "" for item in items]


def _expense_detail(total: Decimal) -> Dict[str, Any]:
    """费用车道单行明细(镜像 MR.ERP 453「单行含税全额」精神)。

    extract_line_items 的对账闸拿"行合计 ≈ 税前额"当可信基准;费用车道的 base 已改成含税
    全额(进项税不可抵扣 · 计入成本),OCR 行本是净额,直接喂闸会误判 mismatch——费用票
    本就不做逐行进销存匹配(不动库存/COGS),没必要也不该假装逐行对账过关,诚实收成一行。
    """
    line = {
        "name": _EXPENSE_ITEM_NAME,
        "qty": "1",
        "unit": "",
        "unit_price": _s(total),
        "amount": _s(total),
        "item_mode": ITEM_MODE_NONSTOCK,
    }
    return {"items": [line], "status": ITEMS_OK, "line_sum": _s(total)}


def _goods_item_mode(posting_kind: Optional[str], profile: PostingProfile) -> str:
    """货票明细行的写入模式。本批显式声明优先,未声明 → 画像推断(=今日默认,行为不变)。

    声明「库存」发 ITEM_MODE_STOCK:小助手据此建/复用 STKTYP=0 库存品并真入库(移动均价),
    与销项 stock_sale 扣库存结转 COGS 合成闭环。
    """
    if posting_kind == POSTING_KIND_STOCK:
        return ITEM_MODE_STOCK
    if posting_kind == POSTING_KIND_SERVICE:
        return ITEM_MODE_NONSTOCK
    return item_mode_for(profile.posting_mode)


def _resolve_supplier(
    clients: List[Dict[str, Any]],
    history: Dict[str, Any],
    name: str,
    tax_id: str,
    address: str = "",
    branch: str = "",
) -> Dict[str, Any]:
    """供应商身份块。命中 erp_client_mappings(express)→ 带 code、supplier_new=False;
    否则 supplier_new=True 让 Agent 在 APMAS 建档(带 tax_id+address 落档)。
    branch=5 位分店号(空=未提供):连锁同税号多分店档,小助手靠它 + 名字定唯一档。"""
    code = ""
    client_id = history.get("client_id")
    if client_id is not None:
        for c in clients or []:
            if (
                str(c.get("client_id")) == str(client_id)
                and (c.get("erp_type") or "").lower() == "express"
            ):
                code = (c.get("erp_code") or "").strip()
                break
    return {
        "code": code,
        "name": name,
        "tax_id": tax_id,
        "address": address,
        "branch": branch,
        "prename": detect_prename(name),
        "supplier_new": not bool(code),
    }


def build_express_payload(
    history: Dict[str, Any],
    *,
    config: Dict[str, Any],
    today: date,
    prior_docnum: str | None = None,
    mappings: Optional[Dict[str, Any]] = None,
    category: str = "",
    posting_kind: Optional[str] = None,
) -> ExpressMapResult:
    """扁平化 history → Express 采购载荷。判脏/不自洽 → ok=False(留人工)。

    config 键:account_set(目标账套)· fallback_acc(兜底采购科目)·
    vat_input_acc(进项税科目)· ap_acc(应付科目)· default_doctype(RR/HP)。
    mappings:get_mrerp_mappings_bundle(tenant_id)(accounts/clients)。
    posting_kind:本批过账去向(录入向导 step① 的每批开关)。"stock"=货票明细按真实进货入库
    (item_mode=stock_item);"service"/缺省/其它 → 非库存路径,行为不变(SAFE 默认)。
    费用票不受此开关影响(进项税不可抵、VAT 计入成本,那条车道与库存无关)。
    """
    mappings = mappings or {}
    fields = history.get("fields") if isinstance(history.get("fields"), dict) else {}
    # 原件自带的全空明细行不算一行（`printed_parties`，12-14）：明细闸、过账类型、要人选的项看同一份明细
    fields = fields_without_blank_lines(fields or {})

    account_set = str(config.get("account_set") or "").strip()
    if not account_set:
        return fail("no_account_set")

    dates = be_dates(history.get("invoice_date") or fields.get("date"))
    if not dates:
        return fail("bad_or_missing_date")
    docdate_be, vat_period_be = dates

    amts = amounts(fields, history)
    if not amts:
        return fail("amounts_not_consistent")
    base, vat, total = amts

    accounts = mappings.get("accounts") or []
    # 会计在这份账套里选定的决定(`choices.resolve`,服务端解析好放进 config):费用科目 / 付款 / 抵进项 /
    # 对方档 / 存货码 / 部门码。没选过的项照旧由下面各自的规则定。
    choices = config.get("choices") if isinstance(config.get("choices"), dict) else {}
    purchase_acc, acc_source = resolve_account_sourced(
        accounts, category, config.get("fallback_acc")
    )
    if choices.get("account"):
        # 来源细分（人这次选的 / 记过的 / 任务默认 / Express 历史，`choices.resolve` 与推送服务定）；没给的照旧记 choice
        purchase_acc, acc_source = str(choices["account"]), str(choices.get("account_from") or "choice")
    own_accounts = _own_accounts(fields.get("items"))
    if not purchase_acc and own_accounts and all(own_accounts):
        # 每一行都自带费用科目（ERP 前台）：不用另找单据的费用科目
        purchase_acc, acc_source = own_accounts[0], "item"
    if not purchase_acc:
        return fail("no_purchase_account")
    ap_acc = resolve_account(accounts, "accounts_payable", config.get("ap_acc"))
    if not ap_acc:
        return fail("no_ap_account")

    # 存货对照逐行定下的过账类型（记费用 / 存货，11-06 按行选）写到行上，再按行定 item_mode
    fields = with_line_kinds(fields, choices.get("kinds"), posting_kind)
    line_kinds = item_posting_kinds(fields.get("items"))
    if line_kinds is not None and len(line_kinds) != len(fields.get("items") or []):
        return fail("posting_kind_needed", line_item_names(fields))
    # 货/费判据(单一事实源 · 与 MR.ERP routing.choose_doc_type 同判据,防两车道判据漂移)。
    # 小票 / 简易税票抵不抵进项:这家选过就照选的(2026-09-28 压测:6 张会计抵了进项,推送按不抵)。
    is_expense, item_src = lane_verdict(fields, today=today, vat_choice=choices.get("vat"))
    # 记账画像:这家客户的商品行该怎么落(非库存/直接科目/库存/交人)。指纹未上报→unknown→
    # 非库存(=今天默认,行为不变)。★永续客户库存路未开时,goods 行绝不静默按周期制落
    # (会与其既有永续账双重计成本)→ escalate 交会计;费用票不动库存,不受此闸约束。
    profile = profile_from_config(config, stock_enabled=stock_lane_enabled(config))
    # 本批显式声明优先于画像:声明「库存」→ 真入库(永续客户本该走的路),声明「服务」→ 不碰
    # 库存。自动 escalate 只兜「没人声明」的票 —— 系统拿不准就不硬落(镜像 sales_mapper 口径)。
    declared = posting_kind in VALID_POSTING_KINDS or line_kinds is not None
    if not is_expense and not declared and profile.blocks_auto_posting():
        # 带上票面商品行:补选卡靠它让会计看见这张票卖的是什么再判库存/服务(同科目组卡口径)。
        return fail(profile.escalate_reason(), line_item_names(fields))

    line_modes = (
        [_goods_item_mode(kind, profile) for kind in line_kinds] if line_kinds is not None else None
    )
    item_mode = line_modes[0] if line_modes else _goods_item_mode(posting_kind, profile)
    has_stock_mode = (
        (ITEM_MODE_STOCK in line_modes) if line_modes is not None else item_mode == ITEM_MODE_STOCK
    )
    stock_acccod = remembered_group(config)  # 记住的组已不合格当没记住（11-22）
    acc_group_auto = False
    # 采购建第一个库存品同样要一个存货科目组:零主档账套里小助手没有可克隆的 STMAS 模板行,
    # 只能靠 ISACC 从零建 STKTYP=0。此前这道闸只装在销项、采购一律放行,可放行的票到了小助手
    # 那儿照样建不出档 —— 只是把失败推迟到会计看不懂的地方。改成与销项同一个解析器后,合格组
    # 唯一的账套自动通过(零打扰),真拦下的只剩「Express 里压根没有存货科目组」,那必须人去建。
    if not is_expense and has_stock_mode and account_set_has_no_stock_master(config):
        choice = resolve_stock_acc_group(config)
        if choice.fail_reason:
            # 带上票面商品行:闸在载荷构造之前退出,不带出来补救卡就只剩一句话没有可填的行。
            return fail(choice.fail_reason, line_item_names(fields))
        stock_acccod, acc_group_auto = choice.acccod, choice.auto

    vat_capitalized = _s(vat) if is_expense else None
    if is_expense:
        # 费用票口径(拍板 · intake.py「费用类即便读到 vat 也归 0」同口径 / MR.ERP 453 先例):
        # 进项税不可抵扣、VAT 计入成本 —— base 改含税全额、vat 清零,不产生进项税行;
        # 小助手收到 vat=0 就不写 ISVAT、不进 ภ.พ.30(GL 全由 lines 驱动)——这是本方案
        # 零改动小助手的依据,别把这行改回票面税前额。
        base, vat = total, Decimal("0")

    has_vat = vat > 0
    if has_vat:
        vat_acc = resolve_account(accounts, "input_vat", config.get("vat_input_acc"))
        if not vat_acc:
            return fail("no_input_vat_account")

    # ③ 官方名核验 · 已核验则优先用税局 RD 官方抬头(进账更干净)·否则回落 AI 名
    official = history.get("seller_name_official") if history.get("seller_name_verified") else None
    name = clean_seller(official or fields.get("seller_name") or history.get("seller_name"))
    tax_id = clean_tax_id(fields.get("seller_tax") or fields.get("seller_tax_id"))
    address = clean_address(fields.get("seller_addr"))
    branch = clean_branch_no(fields.get("seller_branch"))
    supplier = _resolve_supplier(
        mappings.get("clients") or [], history, name, tax_id, address, branch
    )
    ref_no = clean_invoice_no(history.get("invoice_no") or fields.get("invoice_number"))

    lines: List[Dict[str, str]] = [
        {"acc": purchase_acc, "side": "D", "amount": _s(base), "desc": name or "ซื้อสินค้า/บริการ"}
    ]
    if has_vat:
        lines.append({"acc": vat_acc, "side": "D", "amount": _s(vat), "desc": "ภาษีซื้อ"})
    lines.append({"acc": ap_acc, "side": "C", "amount": _s(total), "desc": "เจ้าหนี้การค้า"})

    # 借贷必平(确定性闸):Σ借 == Σ贷,否则不产载荷。
    dr = sum((_d(ln["amount"]) for ln in lines if ln["side"] == "D"), Decimal("0"))
    cr = sum((_d(ln["amount"]) for ln in lines if ln["side"] == "C"), Decimal("0"))
    if _q(dr) != _q(cr):
        return fail("entry_not_balanced")

    # 明细行:OCR 行过对账闸(行合计≈税前额才采信),写入模式见 _goods_item_mode。
    # 费用车道另走单行收尾(_expense_detail·见函数注释,base 已改含税全额喂闸会误判),
    # 且恒非库存 —— 费用票的 VAT 已计入成本,进库存会把不可抵进项税混进货值。
    if is_expense:
        detail = _expense_detail(total)
    else:
        detail = extract_line_items(
            fields,
            base,
            total=total,
            item_mode=(lambda idx, _it: line_modes[idx]) if line_modes is not None else item_mode,
        )
    if detail["status"] == ITEMS_OK and choices.get("account"):
        # 按「对方 × 品名」记过的费用科目（12-10 用户定，`choices.resolve` 的 ``line_accounts``）：与单据科目不同的行记到自己的科目，
        # 总账按行拆（同 ERP 前台自带科目的行）。全都同单据科目时载荷与以前一样
        line_account_overrides(detail["items"], choices.get("line_accounts"), purchase_acc)
    by_catalog = set()
    if detail["status"] == ITEMS_OK and not is_expense and acc_source == SRC_DEFAULT:
        # 没定科目（落账套默认科目）：同名物料挂的科目为准（12-10 用户定），行仍是非库存行
        by_catalog = catalog_line_accounts(detail["items"], config.get("reported_products"), purchase_acc)
    if detail["status"] == ITEMS_OK and any(item.get("account") for item in detail["items"]):
        split = split_by_account(detail["items"], purchase_acc, base, "D", name or "ซื้อสินค้า/บริการ")
        if split is None:
            return fail("entry_not_balanced")
        # 采购分录可以有几条了：每条标上角色，小助手按角色写（没有 role 的旧载荷照旧按位置，1.12.0 起认 role）
        rest = [{**line, "role": "input_vat" if line["side"] == "D" else "ap"} for line in lines[1:]]
        lines = [{**line, "role": "purchase"} for line in split] + rest

    # 现购 HP / 赊购 RR:六级漏斗(common.payment_verdict)—— 人工裁决 > 票面显式字段 >
    # 票种语义(F3)> 供应商过账档案(F4)> 银行佐证(F6)> config 默认(B2B 缺省 RR)。
    # verdict_src 留痕排障用:现/赊哪层定的。
    chosen_payment = choices.get("payment") in ("cash", "credit") and not fields.get("posting_payment_manual")
    if chosen_payment:
        # 这家记过现购 / 赊购(会计第一次选的)· 票面没人工裁决时按它,仍低于本票人工裁决。
        fields = {**fields, "posting_payment_manual": choices["payment"]}
    paid, verdict_src = payment_verdict_for(
        history, fields, mappings, direction="purchase", total=total
    )
    if chosen_payment:
        # 留痕分清:这家记过的(remembered)/ 定时任务的默认(task_default),不与本票人工裁决(manual)混记。
        verdict_src = str(choices.get("payment_from") or "remembered")
    if paid is None:
        paid = str(config.get("default_doctype") or "RR").upper() == "HP"
    doctype = "HP" if paid else "RR"
    doc_lane = "expense" if is_expense else "goods"
    pass  # Diagnostic logging belongs to the calling service.

    payload = {
        "direction": "purchase",
        "doctype": doctype,
        "account_set": account_set,
        "docdate_be": docdate_be,
        "vat_period_be": vat_period_be,
        "ref_no": ref_no,
        "supplier": supplier,
        "vat_rate": pos_contract.payload_vat_rate(has_vat, detail["items"], _VAT_RATE),
        "base_amount": _s(base),
        "vat_amount": _s(vat),
        "total_amount": _s(total),
        "lines": lines,
        "items": detail["items"],
        "items_status": detail["status"],
        "items_account": purchase_acc,  # 明细行挂的采购科目(直接科目行)
        "items_line_sum": detail["line_sum"],
        # 变动科目(采购)的真实解析来源 · config_default=落账套默认→待核(诚实状态)。
        "account_source": acc_source,
        "account_review": acc_source == SRC_DEFAULT,
        "doctype_src": verdict_src or "config_default",  # 现/赊哪层定的(F2-F6 六级漏斗留痕)
        "doc_lane": doc_lane,  # goods=可抵进项 · expense=进项税不可抵扣(VAT 计入成本)
        "item_src": item_src,  # 货/费判据来源:manual | judge_direction=<kind>
        "source": {
            "history_id": str(history.get("id") or ""),
            "filename": history.get("filename"),
        },
    }
    due = due_date_be(fields.get("due_date"), docdate_be) if doctype == "RR" else ""
    if due:
        payload["due_date_be"] = due  # 票面的到期日 / 账期（12-22）；没有就不带，沿用供应商档的账期
    if is_expense:
        # 留痕:这张票原本会读到多少进项税,现改折进成本(VAT capitalized · 排障/对账用)。
        payload["vat_capitalized"] = vat_capitalized
    if has_stock_mode and stock_acccod:
        # 与销项同键同义:账套一件库存品都没有时,小助手靠它建 STKTYP=0(见 sales_mapper 同处)。
        # 按「有没有库存行」判,不按第一行(混行单第一行是运费等非库存行时也要带,11-06)。
        payload["stock_acccod"] = stock_acccod
    for item in payload["items"]:
        if item.get("item_mode") != ITEM_MODE_NONSTOCK or id(item) in by_catalog:
            continue  # 跟同名物料科目的行仍按品名落那件物料（不是直接科目行）
        if item.get("account"):
            # 行自带费用科目（ERP 前台认出的 Express 费用类物料）：直接科目行，STKCOD = 它自己的科目（小助手按行取 account）
            item["item_mode"] = ITEM_MODE_DIRECT
        elif choices.get("account"):
            # 选定了费用科目:照会计的记法写直接科目行(STKCOD=科目),不按行建服务存货
            # (2026-09-28 压测:85 张服务票按行建出 44 个服务存货、全落兜底科目)。
            item["item_mode"] = ITEM_MODE_DIRECT
    # 选了「新建」对方时带上人否掉的候选（rejected_codes，12-05）：按这份账套已上报的对方档目录算
    try:
        apply_to_payload(payload, choices, config.get("reported_suppliers"))
    except LocationUndecided:
        return fail("location_not_chosen")  # 多仓有库存行没定仓：不出载荷、不按主仓写（12-05 交单前兜底）
    except line_basis.QuantityUnfit as unfit:
        return fail(str(unfit))  # 按填的换算换成库存单位后 Express 存不下：不悄悄舍掉小数（D-97）
    with_new_party_terms(payload, fields)  # 选定对方之后：只有新建的才带
    new_items_in_base_units(payload, choices, config.get("reported_products"))
    payload = desktop_units.mark(attach_prior_docnum(payload, prior_docnum), config.get("book_facts"))
    too_fine = desktop_units.unfit(payload)
    if too_fine:
        return fail(too_fine, line_item_names(fields))  # 数量或换算率小数太多，Express 存不下：不悄悄舍掉（D-48、D-50）
    return ExpressMapResult(True, finalize_payload(desktop_units.settle(payload)), "ok")
