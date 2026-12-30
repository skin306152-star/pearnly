# -*- coding: utf-8 -*-
"""代录开工前建主档（主会话 10-27 ③）：只建这张单要的对方档与商品档，单据仍由代录在 Express 界面里录。

直写的建档原样复用、一行不改，这里只是多一个调用方：
- 查找、疑似重复、建档、读回都是直写那几个函数（``master_create`` 的对方档、``product_master`` 的库存品 / 非库存品），
  口径一致：先按税号 / 名称找，找到就用；疑似重复不建、交人；人在预检里选了「新建」（``confirmed_new``）不走级联找档、不判疑似重复，
  只认「要建的这一条已经在了」（同税号同分店 / 无税号同名，``master_create.find_confirmed_new_*``，12-04）；
- 写前同直写三道闸（账套名、写盘目录、账套公司）；建档照直写的记录式写入（``shared_write``，12-03 照写）：要建的行先记成操作清单，
  一次交 runner 共享打开、按 Express 的锁规则追加 / 改行，索引随写随更；读回（码在、类型 / 税号对、按码索引恰好一条）不符按撤销日志
  撤回。表被独占（Express 重算、期末结账、重建索引）或写的同时别人刚改过这一行 / 也建了同一个码，按「等账套」回报；只碰主档表
  （APMAS / ARMAS / STMAS / ISACC），不碰交易表与 ISRUN；
- 账套锁由写账线拿着（与直写同一把 PEARNLY.LCK）。

照写之后 Express 开着也照建，不再先让宿主退出 Express。建好的码写回载荷（``supplier`` / ``customer`` 的 ``code``、明细行的 ``code``），代录照码录。直接科目行（``direct_account``，费用单的明细，
科目已定）：与直写同一个判定（``product_master.uses_account_item``，12-10 用户定「已定科目为准」）——用编码 = 这个科目码的物料，
没有就照直写同一个函数（``ensure_account_item``）建；不按品名另找同名服务品（12-05 以前代录按品名找、直写按科目码，同一行两种结果）。
开了「按商品记增值税」的账套，科目码品的税码与这一行对不上时照旧按品名找 / 按这一行的科目建对应税码的服务品（``ensure_item``）。
用到我们以前建的、形状不全的服务品（单位空、换算系数 0，Express 进货单按码查不到）时，在同一笔事务里只补空字段
（``product_master.shape_gaps`` / ``repair_shape``，10-28 主会话定）；不是我们建的主档不动。
"""
from __future__ import annotations

import copy
import datetime as _dt
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from ..express_entry import entry as _entry

PURCHASE_TYPES = ("RR", "HP")
SALES_TYPES = ("IV", "HS")
STOCK_MODES = ("stock_item", "stock_sale")
NON_STOCK_MODE = "non_stock_item"
# 没有明细行的票补的那一行（直写与代录同一个口径，见 ``companion.amount_only``）：带这个标记
AMOUNT_ONLY_LINE = "amount_only_line"
ACCOUNT_MODE = "account_item"
MASTER_TABLES = ("APMAS", "ARMAS", "STMAS", "ISACC")
# 没开「按商品记增值税」的账套里免税、应税混着的单：明细免税码录不进去，交人
ERR_EXEMPT_MIXED_CLOSED = "OPERATOR_EXEMPT_LINES_NEED_PER_ITEM_VAT"


@dataclass
class Prepared:
    """``ok``：可以交给代录（``payload`` 已带上找到 / 建好的码）；否则 ``error_code`` / ``error`` / ``outcome`` 照直写回执。"""
    ok: bool
    payload: Dict
    created: List[Dict] = field(default_factory=list)  # [{"kind": party / item, "code", "name"}]
    notes: Dict = field(default_factory=dict)  # 建档时要说明的（同直写回执 ``meta.notes``，例：地址放不下）
    error_code: str = ""
    error: str = ""
    outcome: Optional[str] = None
    choice: Optional[Dict] = None  # 要人选的候选（回执 ``meta.choice``，同直写）


@dataclass
class _Plan:
    side: str
    entry: object
    party_code: str = ""
    party_create: bool = False
    lines: List[Dict] = field(default_factory=list)  # [{"index", "mode", "name", "unit", "account", "code"}]

    @property
    def creates(self) -> bool:
        return self.party_create or any(not line["code"] or line.get("repair") for line in self.lines)


def _side(payload: Dict) -> str:
    doc_type = str(payload.get("doctype") or "").strip().upper()
    return "purchase" if doc_type in PURCHASE_TYPES else "sales" if doc_type in SALES_TYPES else ""


def _per_item_vat(account_dir: Path) -> bool:
    """这本账套开没开「按商品记增值税」（同直写一个读法，``account_rules.per_item_vat``）。"""
    from .. import account_rules

    return account_rules.per_item_vat(account_dir)


def _plan(payload: Dict, account_dir: Path, side: str) -> _Plan:
    """只读：这张单的对方档与明细商品在不在、哪些要建。同税号多档定不出唯一抛 ``AmbiguousPartyMatch``；疑似重复回 None。"""
    from .. import master_create, product_master
    from ..purchase_adapter import build_purchase_entry
    from ..sales_adapter import build_sales_entry

    if side == "purchase":
        entry = build_purchase_entry(payload)
        table, column = "APMAS", "SUPCOD"
        code, name, tax, branch = entry.supplier_code, entry.supplier_name, entry.supplier_tax_id, entry.supplier_branch
        confirmed, find, dup = (entry.supplier_confirmed_new, master_create.find_supplier_code,
                                master_create.suspected_supplier_dup)
        confirmed_find, rejected = master_create.find_confirmed_new_supplier_code, entry.supplier_rejected_codes
    else:
        entry = build_sales_entry(payload)
        table, column = "ARMAS", "CUSCOD"
        code, name, tax, branch = entry.customer_code, entry.customer_name, entry.customer_tax_id, entry.customer_branch
        confirmed, find, dup = (entry.customer_confirmed_new, master_create.find_customer_code,
                                master_create.suspected_customer_dup)
        confirmed_find, rejected = master_create.find_confirmed_new_customer_code, entry.customer_rejected_codes
    plan = _Plan(side, entry)
    if code:
        plan.party_code = code
        # 现金客户：直写在账套里没有这个码时会认这套账自己的现金客户或新建（ensure_customer）；其余给了码的照码
        plan.party_create = (side == "sales" and code == master_create.CASH_CUSTOMER
                             and not master_create._code_exists(account_dir, table, column, code))
    elif name:
        # 人已确认新建（confirmed_new）：只认「要建的这一条已经在了」（同一对方连着两张都带 confirmed_new，第二张用第一张建的，
        # 12-04）；没有才建。worker 持着账套写者锁（PEARNLY.LCK）调 prepare，找与建之间别的电脑写不进来
        # 人选新建时账套里已有的同一身份候选（载荷 rejected_codes，12-05）一律不认；同一身份定不出唯一照建
        found = ((confirmed_find(account_dir, tax, name, branch=branch, rejected=rejected) if confirmed
                  else find(account_dir, tax, name, branch=branch)) or "")
        if found:
            plan.party_code = found
        elif not confirmed and dup(account_dir, entry):
            return None
        else:
            plan.party_create = True
    per_item_vat = _per_item_vat(account_dir)
    for index, item in enumerate(payload.get("items") or []):
        if item.get(AMOUNT_ONLY_LINE):
            # 没有明细的票补的那一行：编码 = 科目码的服务品（直写直接科目行同一个 ensure_account_item）。已有就用，没有就建；
            # 同码是库存品在 ``prepare`` 里已经整单交人
            account = str(item.get("account") or "").strip()
            kind = product_master.account_item_type(account_dir, account)
            plan.lines.append({"index": index, "mode": ACCOUNT_MODE, "name": "", "unit": "", "account": account,
                               "code": account if kind is not None else ""})
            continue
        raw_mode = str(item.get("item_mode") or "").strip()
        mode = raw_mode if raw_mode in STOCK_MODES else NON_STOCK_MODE
        given = str(item.get("code") or "").strip()
        choice = str(item.get("item_choice") or "").strip() if mode == NON_STOCK_MODE else ""
        other_vat = False  # 「同名那件」在，只是税码与这一行不同（开了「按商品记增值税」）：照旧建对应税码的，不停
        if choice == "code" and not product_master.nonstock_code(account_dir, given):
            # 销售服务行人选的物料已不在 / 不是非库存品（载荷 26）：同直写 ``dbf_detail.chosen_service_item`` 停下交人重选
            raise product_master.ServiceItemMissing(given)
        if choice == "name" and given:
            # 「同名那件」带来的码（12-19，同直写 ``chosen_service_item``）：那件还在、税码合这一行才照码取；不在了 / 开了「按商品记
            # 增值税」税码不同 → 不用这个码，照下面按名的口径（找不到停下、税码不同建对应税码的）
            vatcod = product_master.nonstock_vatcod(account_dir, given)
            exempt = product_master.line_exempt(item, per_item_vat)
            other_vat = vatcod is not None and exempt is not None and (vatcod == product_master.EXEMPT_VATCOD) != exempt
            if vatcod is None or other_vat:
                given = ""
        if given:
            gaps = product_master.shape_gaps(account_dir, given) if mode == NON_STOCK_MODE else {}
            if gaps:  # 人选的是我们以前建的、形状不全的服务品：照样只补空字段
                plan.lines.append({"index": index, "mode": mode, "name": "", "unit": "", "account": "", "code": given,
                                   "repair": gaps})
            continue
        item_name = str(item.get("name") or "").strip()
        # 免税行落到免税的商品（VATCOD '0'）：服务品、库存品都一样（10-29 语料）。开了「按商品记增值税」的账套，明细的
        # 税码由商品主档带出，应税行也不能落到同名的免税品上（10-29 TEST2 实测 RR0000088）；没开的账套商品税码不起作用，
        # 应税行照旧不看税码（不为它多建一份商品）
        exempt = product_master.line_exempt(item, per_item_vat)
        line_account = str(item.get("account") or entry.items_account or "")
        if product_master.uses_account_item(account_dir, raw_mode, line_account, exempt=exempt):
            # 已定科目的行（直接科目行）：编码 = 科目码的物料，同直写（``dbf_detail.resolve_line``）同一个判定（12-10 用户定
            # 「已定科目为准」）。不再按品名找同名服务品（12-05 69EXP\TEST：代录 PN00030、直写 51-03-01-00）。同码是库存品抛
            # ``AccountItemIsStock``，``prepare`` 照直写整单交人
            kind = product_master.account_item_type(account_dir, line_account)
            if kind is not None and kind not in product_master._NONSTOCK_TYPES:
                raise product_master.AccountItemIsStock(line_account)
            plan.lines.append({"index": index, "mode": ACCOUNT_MODE, "name": item_name,
                               "unit": str(item.get("unit") or ""), "account": line_account,
                               "code": line_account if kind is not None else "", "exempt": exempt,
                               "repair": product_master.shape_gaps(account_dir, line_account) if kind is not None else {}})
            continue
        if not item_name:
            continue
        found = (product_master.find_stock_item_code(account_dir, item_name, exempt=exempt) if mode in STOCK_MODES
                 else product_master.find_item_code(account_dir, item_name, exempt=exempt))
        account = line_account
        if choice == "name" and not found and not other_vat and not (exempt is not None
                                                                     and product_master.find_item_code(account_dir, item_name)):
            # 「账套里同名那件」已不在（载荷 26）：同直写停下交人重选，不按名新建；只是税码不同的照旧建对应税码的
            raise product_master.ServiceItemMissing(item_name)
        if mode == NON_STOCK_MODE and not account and not found:
            continue  # 没有科目可挂：不建，代录预检照旧报「商品主档没有」
        repair = product_master.shape_gaps(account_dir, found) if found and mode == NON_STOCK_MODE else {}
        plan.lines.append({"index": index, "mode": mode, "name": item_name, "unit": str(item.get("unit") or ""),
                           "account": account, "code": found or "", "repair": repair, "exempt": exempt,
                           # 载荷 21 的行键（版本 ≤ 20 的行上没有，guided.items 已去掉）：这一行自己的科目组盖过整单的，分类、允许负库存照给的
                           "acccod": str(item.get("acccod") or ""), "stkgrp": str(item.get("stkgrp") or ""),
                           "negallow": str(item.get("negallow") or ""), **({"unit_new": True} if item.get("unit_new") else {})})
    return plan


def _dup_error(side: str) -> str:
    from .. import dbf_sales, dbf_writer

    return dbf_writer.ERR_SUPPLIER_DUP if side == "purchase" else dbf_sales.ERR_CUSTOMER_DUP


def _ambiguous_error(side: str) -> str:
    from .. import dbf_sales, dbf_writer

    return dbf_writer.ERR_SUPPLIER_AMBIGUOUS if side == "purchase" else dbf_sales.ERR_CUSTOMER_AMBIGUOUS


def _create(plan: _Plan, account_dir: Path, docdat: _dt.date, userid: str, rec) -> List[Dict]:
    """把要建的记进记录器 ``rec``：对方档 → 商品档（同一张单后建的看得见先建的）。不落盘；由调用方一次提交、读回。"""
    from .. import master_create, product_master, unit_code

    created = []
    unit_code.create_missing(account_dir, plan.lines, rec)
    if plan.party_create:
        if plan.side == "purchase":
            plan.party_code = master_create.ensure_supplier(account_dir, plan.entry, created_date=docdat, userid=userid,
                                                            rec=rec)
        else:
            plan.party_code = master_create.ensure_customer(account_dir, plan.entry, created_date=docdat, userid=userid,
                                                            rec=rec)
        created.append({"kind": "party", "code": plan.party_code})
    for line in plan.lines:
        if line["code"] and line.get("repair"):
            # 我们以前建的服务品单位空 / 换算系数 0（Express 进货单按码查不到）：只补空字段（10-28 主会话定）
            product_master.repair_shape(account_dir, line["code"], line["repair"], rec=rec)
            created.append({"kind": "repaired", "code": line["code"]})
            continue
        if line["code"]:
            continue
        if line["mode"] == ACCOUNT_MODE:
            # 编码 = 科目码的物料（没明细补的那一行、已定科目的行）：同直写 ``dbf_detail._account_line`` 的建法（单位、品名兜底照传）
            line["code"], _made = product_master.ensure_account_item(account_dir, line["account"], created_date=docdat,
                                                                     userid=userid, unit=line.get("unit", ""),
                                                                     name=line.get("name", ""),
                                                                     exempt=line.get("exempt"), rec=rec)
            created.append({"kind": "item", "code": line["code"], "name": ""})
            continue
        if line["mode"] in STOCK_MODES:
            made = product_master.ensure_stock_item(account_dir, line["name"], userid=userid, unit=line["unit"],
                                                    acccod=line.get("acccod") or getattr(plan.entry, "stock_acccod", ""),
                                                    exempt=line.get("exempt"), stkgrp=line.get("stkgrp", ""),
                                                    negallow=line.get("negallow", ""), rec=rec)
            line["code"] = made.stkcod
        else:
            line["code"] = product_master.ensure_item(account_dir, line["name"], line["account"], created_date=docdat,
                                                      userid=userid, unit=line["unit"], exempt=line.get("exempt"), rec=rec)
        created.append({"kind": "item", "code": line["code"], "name": line["name"]})
    return created


def _verifier(account_dir: Path, rec, created: List[Dict]):
    """提交后的读回（:func:`shared_write.commit` 的 ``verify``）：新建的对方档、商品、科目映射都落了且按码索引恰好一条，补过形状的品
    补上了。不符抛错（``commit`` 按撤销日志撤回后原样再抛）。清单在提交前从记录器取（提交后记录器里的是已写的）。"""
    from .. import dbf_writer, master_create, product_master, unit_code

    parties = master_create.created_parties(rec)
    nonstock, stock = product_master.created_codes(rec)
    accounts, units = product_master.created_accounts(rec), unit_code.created_codes(rec)
    repaired = {item["code"]: item for item in created if item["kind"] == "repaired"}

    def verify(_applied) -> None:
        err = (master_create.verify_created(account_dir, parties)
               or product_master.verify_created(account_dir, nonstock, stock, accounts)
               or unit_code.verify_created(account_dir, units)
               or master_create.indexed_once(account_dir, "STMAS", "STKCOD", list(repaired)))
        if err:
            raise dbf_writer._WriteError(err, dbf_writer.ERR_INDEX if "index lookup missed" in err else dbf_writer.ERR_VERIFY)

    return verify


def amount_only_line(payload: Dict) -> Optional[Dict]:
    """没有明细行的买卖单要补的那一行：与直写同一个 ``amount_only.line``（按含税价录时单价含税）。"""
    from .. import amount_only

    from .draft import vat_included

    # 按含税价录不录与草稿同一条（现购 / 现销有税的录含税价，12-14 H）
    return amount_only.line(payload, vat_included=vat_included(payload))


def _with_codes(payload: Dict, plan: _Plan) -> Dict:
    out = copy.deepcopy(payload)
    if plan.party_code:
        key = "supplier" if plan.side == "purchase" else "customer"
        out[key] = {**(out.get(key) or {}), "code": plan.party_code}
    for line in plan.lines:
        if line["code"]:
            out["items"][line["index"]]["code"] = line["code"]
    return out


def _decide(payload: Dict, account_dir: Path, side: str, plan) -> tuple:
    """直写在电脑上读账套才定的几样，用直写同一个函数先定好写回载荷，引擎照敲（12-22 对照直写的缺口）；直写会拒的这里同一个错误码先拒，
    不开 Express、不占号。回 ``(载荷, 拒收的 Prepared 或 None)``。

    - 会计期已关账（ERP 的单带 ``respect_period_lock``）→ 不录；
    - 销售票号超长不在这里拦：直写限 15 位是因为它把票面号写进税表 REFNUM；代录的税表票号由 Express 按单号写，票面号只进参考号栏，
      放不下的照采购的缩法缩短（``draft.from_payload``），单号由 Express 编（``precheck.before_open``）；
    - 赊购单有服务品的进项税口径：供应商历史 → 整本账历史 → 载荷里人选的，定不了 → 不录、让人选（原来没带就点默认钮）；
    - 没指定仓的库存行 → 主仓（原来用 Express 表单带出的）。只在这本账不止一个仓时写。"""
    from .. import account_rules, dbf_sales, dbf_schema, dbf_writer, fiscal_period, master_create, service_vat, stock_location, stock_units

    def refuse(code: str, detail: str) -> tuple:
        return payload, Prepared(False, payload, error_code=code, error=detail, outcome="needs_review")

    day = dbf_schema.be_yymmdd_to_greg(str(payload["docdate_be"]))
    if payload.get("respect_period_lock") and fiscal_period.locked(account_dir, day):
        return refuse(fiscal_period.ERR_PERIOD_LOCKED, f"accounting period of {day} is locked in Express")
    if plan.side == "sales" and master_create.cash_customer_unclear(account_dir, payload):
        return refuse(dbf_sales.ERR_NEW_CUSTOMER, "which customer keeps walk-in sales is not clear in Express, choose one")   # 同直写（``party_code_check``）：不另建，停下问人
    items = [it for it in payload.get("items") or [] if isinstance(it, dict)]
    if str(payload.get("doctype") or "").strip().upper() == "RR":
        has_vat = stock_units._dec(payload.get("vat_amount")) > 0 or bool(payload.get("vat_fields"))
        service = not items or any(str(it.get("item_mode") or "").strip() != "stock_item" for it in items)
        srv = service_vat.for_purchase(account_dir, has_vat=has_vat, cash=False, service=service, supplier_code=plan.party_code,
                                       chosen=payload.get(service_vat.PAYLOAD_KEY) or "")
        if srv is None:
            return refuse(dbf_writer.ERR_SERVICE_VAT, f"service input VAT basis of supplier {plan.party_code!r} not decided")
        if srv in service_vat.VALUES:
            payload = {**payload, service_vat.PAYLOAD_KEY: srv}
    if stock_location._file(account_dir, stock_location.TABLE) and len(stock_location.warehouses(account_dir)) > 1:
        main = account_rules.main_location(account_dir)
        header = str(payload.get("loccod") or "").strip()
        payload = {**payload, "items": [
            {**it, "loccod": header or main} if isinstance(it, dict) and str(it.get("item_mode") or "").strip() in STOCK_MODES
            and not str(it.get("loccod") or "").strip() else it for it in payload.get("items") or []]}
    return payload, None


ENTRY_NAME = "entry_name"  # 明细行键：非库存行品名格要填的字
ENTRY_UNIT = "entry_unit"  # 明细行键：单位框里要填的 {"code", "factor"}（只在本机，开工前算好写进载荷）


def _with_units(account_dir, payload: Dict) -> Dict:
    """库存行按哪个单位录：与直写同一个 ``stock_units.resolve``（库存单位、主档的包装单位与系数、来源自己的换算率）定好写回载荷，
    录单照填、读回照比。主档没有、单位表里有的单位照票面录（单位框填它与换算率）；折成库存单位的行，数量换成折好的、单价按行金额反推。主档没有单位的不写（开工前另有一道拦）。"""
    from decimal import ROUND_HALF_UP, Decimal

    from .. import stock_lookup, stock_units

    rows = []
    for item in payload.get("items") or []:
        code = str(item.get("code") or "").strip() if isinstance(item, dict) else ""
        name = str(item.get("name") or "").strip() if code else ""
        if name and str(item.get("item_mode") or "").strip() not in STOCK_MODES:
            # 非库存行的品名写票面的（同直写 ``account_rules.localize_stcrd``）；账套设了录单时品名可改才敲得进去
            rows.append({**item, ENTRY_NAME: stock_lookup.storage_des(account_dir, name)})
            continue
        if not code or str(item.get("item_mode") or "").strip() not in STOCK_MODES or stock_units._master(account_dir, code) is None:
            rows.append(item)
            continue
        qty = stock_units._dec(item.get("qty")) or Decimal(1)
        units = stock_units.resolve(account_dir, code, str(item.get("unit") or ""), qty, item.get("factor"), printed=True)
        if not units.unit:
            rows.append(item)
            continue
        row = {**item, "unit": units.unit, ENTRY_UNIT: {"code": units.unit, "factor": f"{units.factor.normalize():f}"}}
        row.pop("factor", None)
        if units.qty != qty:
            row["qty"] = f"{units.qty.normalize():f}"
            amount = stock_units._dec(item.get("amount")) or qty * stock_units._dec(item.get("unit_price"))
            row.pop("price_exact", None)
            row["unit_price"] = str((amount / units.qty).quantize(Decimal("0.0001"), ROUND_HALF_UP))
        rows.append(row)
    return {**payload, "items": rows}


def written_codes(payload: Dict) -> Dict:
    """这张单交给 Express 时实际用的对方码与逐行存货码（随单新建的、按名字认到的现有档都算）：回执顶层同直写的 ``party_code`` /
    ``line_codes``（``{seq, name, code}``），服务端据此把单上的对方档、随单建的本地物料挂上 Express 码（11-16 验收：以前只在
    ``meta.operator.masters`` 里报新建的，认到的现有档挂不上）。没有的键不带。"""
    side = _side(payload)
    party = (payload.get("supplier" if side == "purchase" else "customer") or {}) if side else {}
    out: Dict = {}
    code = str(party.get("code") or "").strip() if isinstance(party, dict) else ""
    if code:
        out["party_code"] = code
    lines = [{"seq": index, "name": str(item.get("name") or "").strip(), "code": str(item.get("code") or "").strip()}
             for index, item in enumerate(payload.get("items") or [], start=1)
             if isinstance(item, dict) and str(item.get("code") or "").strip() and not item.get(AMOUNT_ONLY_LINE)]
    if lines:
        out["line_codes"] = lines
    return out


@_entry("operator_prepare", write=True)   # 代录开工前读 / 建主档（ADR-029）
def prepare(payload: Dict, settings) -> Prepared:
    """代录前把这张单要的主档备齐。``settings`` 是写账线选好的账套（目录、账套名、公司）。照写之后 Express 开着也照建，
    不再先让宿主退出 Express。不认识的单种、什么都不用建：原样或只补上找到的码，不碰账套。"""
    from .. import dbf_writer
    from .. import dbf_schema as S
    from .. import master_create
    from ..consistency import account_company_matches
    from ..purchase_adapter import allowed_account_sets, validate_purchase_payload
    from ..sales_adapter import validate_sales_payload

    side = _side(payload)
    if not side:
        return Prepared(True, payload)
    account_dir = Path(settings.account_dir)
    from . import payment
    from .. import guided

    payload, refused = payment.settle(account_dir, payload)   # 选了付款方式的：先按这本账套重新认，认不出就一张都不开、不建主档
    if refused:
        return Prepared(False, payload, error_code=refused[0], error=refused[1], outcome="waiting_lock" if refused[0] == guided.ERR_ACCOUNT_BUSY else "needs_review")

    if guided.uses(payload):
        # 载荷 21 的四个行键（单位码、科目组、分类、允许负库存；写账线只放这四个进来，11-12 晚）：值先照直写同一套核
        #（不在这本账套里 → 整单交人，不回落众数），再照直写把 unit_code 换进 unit（建档、录单都按这个码）
        refusal = guided.invalid_values(account_dir, payload, guided.STOCK_IN if side == "purchase" else guided.STOCK_OUT,
                                        "supplier" if side == "purchase" else "customer")
        if refusal is not None:
            return Prepared(False, payload, error_code=refusal.code, error=refusal.detail, outcome="needs_review")
        payload = {**payload, "items": guided.items(payload)}
    line = amount_only_line(payload)
    if line is not None:
        from .. import product_master

        kind = product_master.account_item_type(account_dir, line["account"])
        if kind is not None and kind not in product_master._NONSTOCK_TYPES:
            # 科目码同时是库存品的编码：照直写（``AccountItemIsStock``）整单交人，不开 Express、不录一行空码
            return Prepared(False, payload, error_code=product_master.ERR_ACCOUNT_ITEM_STOCK,
                            error=f"account {line['account']} is a stock item code", outcome="needs_review")
        payload = {**payload, "items": [line]}
    items = [it for it in payload.get("items") or [] if isinstance(it, dict)]
    exempt = [it for it in items if it.get("vat_exempt") is True]
    if exempt and not _per_item_vat(account_dir):
        # 没开「按商品记增值税」的账套：明细的免税码 F 栏在界面上录不进去（10-30 实机：右键「แก้ไข」、Tab、点格都进不了，
        # 价格类型 2 下免税商品的明细税码也是空的）。整单免税照语料另一种原生记法「0 - ไม่มี VAT」录（明细不标免税、税额 0）；
        # 免税、应税混着的交人（主会话 10-30：关闭模式免税行只能整单处理或交人）
        if len(exempt) < len(items):
            return Prepared(False, payload, error_code=ERR_EXEMPT_MIXED_CLOSED,
                            error="exempt and taxable lines in a book without per-item VAT", outcome="needs_review")
        payload = {**payload, "items": [{**it, "vat_exempt": False} for it in items]}
        if side == "purchase":  # 连 ``vat_fields`` 一起去掉（同直写换成的写法）：留着就被当成有税单，多问一次服务品进项税口径
            from ..dbf_fields import exempt_as_untaxed

            payload = exempt_as_untaxed(payload)
    from .. import product_master

    try:
        plan = _plan(payload, account_dir, side)
    except master_create.AmbiguousPartyMatch as exc:
        return Prepared(False, payload, error_code=_ambiguous_error(side), error=str(exc), outcome="needs_review")
    except product_master.AccountItemIsStock as exc:
        # 已定科目的行，科目码同时是库存品的编码：照直写（``AccountItemIsStock``）整单交人，不开 Express
        return Prepared(False, payload, error_code=product_master.ERR_ACCOUNT_ITEM_STOCK, error=str(exc),
                        outcome="needs_review")
    except product_master.ServiceItemMissing as exc:
        # 销售服务行人选的物料已不在（载荷 26）：同直写整单交人重选，不开 Express
        return Prepared(False, payload, error_code=product_master.ERR_SERVICE_ITEM_NOT_FOUND, error=str(exc),
                        outcome="needs_review")
    if plan is None:
        return Prepared(False, payload, error_code=_dup_error(side), error="dup", outcome="needs_review")
    refusal = guided.new_item_units(account_dir, [(line["index"] + 1, line) for line in plan.lines
                                                  if line["mode"] in STOCK_MODES and not line["code"]])
    if refusal is not None:  # 新物料定不出单位：不开 Express、不占号，等人选
        return Prepared(False, payload, error_code=refusal.code, error=refusal.detail, outcome="needs_review",
                        choice=refusal.choice)
    payload, refused = _decide(payload, account_dir, side, plan)
    if refused is not None:
        return refused
    if not plan.creates:
        return Prepared(True, _with_units(account_dir, _with_codes(payload, plan)))
    # 同直写的三道闸：账套名在这台电脑选的账套里、写盘目录就是选的那个、目录里的公司就是选的公司
    validate = validate_purchase_payload if side == "purchase" else validate_sales_payload
    checked = validate(payload, allowed=allowed_account_sets(settings.account_set))
    if not checked.ok:
        return Prepared(False, payload, error_code=dbf_writer.ERR_VALIDATION,
                        error=f"{checked.error_code}: {checked.detail}", outcome="needs_review")
    if S.path_ambiguity(account_dir) or not S.account_dir_allowed(account_dir, settings.account_dir):
        return Prepared(False, payload, error_code=dbf_writer.ERR_ACCOUNT_DIR, error=str(account_dir),
                        outcome="needs_review")
    ok, reason = account_company_matches(account_dir, settings.account_company)
    if not ok:
        return Prepared(False, payload, error_code=dbf_writer.ERR_COMPANY, error=reason, outcome="needs_review")
    docdat = S.be_yymmdd_to_greg(str(payload["docdate_be"]))
    from .. import shared_write as W
    from .. import writer_id

    rec = W.Recorder(account_dir)
    try:
        with W.recording(rec):   # 算清单期间读函数（live_rows）看得见本单刚记下的新档；提交与读回不包（读回要看真行号）
            created = _create(plan, account_dir, docdat, writer_id.resolve(account_dir), rec)  # 建档人同直写：授权的 Express 账户名
        W.commit(rec, verify=_verifier(account_dir, rec, created))
    except Exception as exc:  # noqa: BLE001 — 任一步失败：没写或已按撤销日志撤回，照直写的错误码回执
        code = _failure_code(exc)
        outcome = "waiting_lock" if code == dbf_writer.ERR_WAITING_LOCK else "needs_review"
        return Prepared(False, payload, error_code=code, error=str(exc)[:300], outcome=outcome)
    return Prepared(True, _with_units(account_dir, _with_codes(payload, plan)), created=created, notes=dict(rec.notes))


def _failure_code(exc: Exception) -> str:
    """建档失败 → 回执错误码（同直写收款的口径）：被独占 / 写时别人刚改过 / 同一刻也建了同一个码 → 等账套（稍后重写）；缺 runner →
    不写转人工；写失败按撤干净没有分；存货科目组不合格单独给码；读回不符照直写。"""
    from .. import dbf_writer, master_create, stock_template
    from .. import shared_write as W

    if getattr(exc, "undone", True) is False:
        # 按撤销日志没撤干净（``commit`` 标在原异常上，含读回里发现同码）：不再重试，转人工核对（code review 1204 第 2 条：
        # 以前同码先判「等账套」，半张留在账套里还会被重写一张）
        return dbf_writer.ERR_UNDO_INCOMPLETE
    if isinstance(exc, (W.Busy, W.Conflict, master_create.CodeTakenMeanwhile)):
        return dbf_writer.ERR_WAITING_LOCK
    if isinstance(exc, W.RunnerMissing):
        return dbf_writer.ERR_REINDEX_UNAVAILABLE
    if isinstance(exc, W.ApplyError):
        return dbf_writer.ERR_WRITE
    if isinstance(exc, stock_template.InventoryAccountUnfit):
        return stock_template.ERR_STOCK_GROUP
    return dbf_writer._error_code(exc)
