# -*- coding: utf-8 -*-
"""Express 载荷映射的共享纯函数(进项/销项共用 · 不连库 · 不调 LLM)。

进项 mapper 与销项 sales_mapper 都依赖这里:金额自洽求 (base,vat,total)、佛历日期、
科目解析、法人前缀、付款判定。钱一律 decimal,借贷/税额由确定性代码算
(见 [[line-accounting-honest-status-boundary]])。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Dict, List, Mapping, Optional

# facade re-export(体积闸拆分 · 付款判据簇下沉 payment.py · common.X 单一对象不变)
from pearnly_core.express_rules.push.payment import (  # noqa: F401,E402
    SRC_BANK,
    SRC_DOC_TYPE,
    SRC_EXPLICIT,
    SRC_MANUAL,
    SRC_NONE,
    SRC_PROFILE,
    payment_is_paid,
    payment_verdict,
    payment_verdict_for,
)

from pearnly_core.express_rules.contracts import pos as pos_contract
from pearnly_core.express_rules.contracts.line_items import TOLERANCE as _ITEMS_TOL, matched_target
from pearnly_core.tax_documents.printed_parties import blank_line, without_blank_lines
from pearnly_core.express_rules.push import credit_days, pack_lines
from pearnly_core.express_rules.push.primitives import _d, parse_invoice_date
from pearnly_core.express_rules.push import address_cut, cost_recalc, ref_numbers
from pearnly_core.express_rules.push.written_check import clean as clean_verify


_CENT = Decimal("0.01")
_PRICE_STEP = Decimal("0.00000001")
_BALANCE_TOL = Decimal("0.02")  # 税前+税额 与 含税 容差
_VAT_RATE = Decimal("7")

# 泰国法人前缀(prename)· 按长度降序匹配(长的先,防 หจก. 被 ห้าง 短前缀截断)。
# 与 CC 桌面版 master_create._PRENAMES 逐项一致(跨边测试守住):CC 建对方档时按那份表把前缀从名称里拆掉、
# PRENAM 写这里给的值;少一项就丢字(11-15:「ร้านทดสอบ 1115」写成 CUSNAM「ทดสอบ 1115」、PRENAM 空)。
# Express 原生 PRENAM 放前缀、CUSNAM / SUPNAM 放核心名(70EXP\test:ARMAS ร้าน 10 行、APMAS 18 行)。
_PRENAMES = (
    "บริษัทจำกัด",
    "บริษัท",
    "ห้างหุ้นส่วนจำกัด",
    "ห้างหุ้นส่วนสามัญ",
    "หจก.",
    "หจก",
    "หสน.",
    "ร้าน",
)


@dataclass(frozen=True)
class ExpressMapResult:
    """映射结果。ok=True → payload 可入队;ok=False → reason 落 manual 留人工。"""

    ok: bool
    payload: Optional[Dict[str, Any]]
    reason: str
    # 失败时票上的商品行(name/stkcod)。库存类失败要靠它渲染「选存货科目组」卡:
    # 闸在载荷构造之前就退出,不带出来的话日志里只剩一个 reason,卡拿到空列表退化成一句话。
    items: Optional[List[Dict[str, Any]]] = None




def _q(v: Decimal) -> Decimal:
    return v.quantize(_CENT, rounding=ROUND_HALF_EVEN)


def _s(v: Decimal) -> str:
    """decimal → 定点字符串(钱不用 float · 保两位)。"""
    return format(_q(v), "f")


def _prices(price: Decimal) -> Dict[str, str]:
    """一行的单价：``unit_price`` 两位（一直这样）；票面价或反推的价两位放不下时另带 ``price_exact``（票面几位就几位，反推的
    留八位：只在写进账套时舍一次，先舍四位再舍三位会差末位）。
    留几位由 CC 桌面版照账套设置定（``price_digits``，ISINFO.DSIMLPRI 2–4 位，D-53 12-24）；旧版不认这一键，照旧写两位的。"""
    exact = price.quantize(_PRICE_STEP, rounding=ROUND_HALF_UP)
    return {"unit_price": _s(price), **({"price_exact": format(exact.normalize(), "f")} if exact != _q(price) else {})}


def _stock_qty(v: Decimal) -> str:
    """库存行的数量：两位以内照旧写成两位，更细的原样带——照金额取两位会把 1.234 悄悄写成 1.23、0.004 写成 0.00（D-50）。
    不动库存的行（加油票的升数常有三位）仍取两位：数量在那里只是照抄票面，不影响结存。"""
    return _s(v) if v == _q(v) else format(v.normalize(), "f")


def fail(reason: str, items: Optional[List[Dict[str, Any]]] = None) -> ExpressMapResult:
    return ExpressMapResult(False, None, reason, items)


def line_item_names(fields: Dict[str, Any]) -> List[Dict[str, Any]]:
    """票面商品行的名字(去重保序)· 给库存类失败卡当「这张票涉及哪些商品」用。

    直接取 OCR 行,不过对账闸 —— 卡只是让会计认出该补哪个商品,不参与记账金额。
    """
    out: List[Dict[str, Any]] = []
    seen = set()
    for it in fields.get("items") or []:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or it.get("description") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append({"name": name})
    return out


def detect_prename(name: str) -> str:
    s = (name or "").strip()
    for p in _PRENAMES:
        if s.startswith(p):
            return p
    return ""




def be_dates(invoice_date: Any) -> Optional[tuple[str, str]]:
    """公历日期 → (docdate_be, vat_period_be)。无法解析 → None(缺日期不建账)。"""
    d = parse_invoice_date(invoice_date)
    if d is None:
        return None
    yy = (d.year + 543) % 100
    return (f"{yy:02d}{d.month:02d}{d.day:02d}", f"{yy:02d}{d.month:02d}01")


# 科目来源标记(诚实状态 · 写进 push 日志 / 详情卡):
#   category_map  品类→科目映射命中(规则/学习·可信)
#   config_default 回落账套默认(ISINFO 默认)→ 标"默认·待核",提示人核一眼
#   ""            未解出(留人工)
SRC_CATEGORY = "category_map"
SRC_DEFAULT = "config_default"


def resolve_account_sourced(
    accounts: List[Dict[str, Any]], category: str, config_code: Optional[str]
) -> tuple[Optional[str], str]:
    """科目解析 + 来源。先查映射束(erp_type=express · pearnly_category 命中)→ category_map;
    否则 config 兜底码 → config_default(账套默认 · 待核);都无 → (None, '')。"""
    cat = (category or "").strip()
    if cat:
        for a in accounts or []:
            if (a.get("erp_type") or "").lower() == "express" and (
                a.get("pearnly_category") or ""
            ) == cat:
                code = (a.get("erp_code") or "").strip()
                if code:
                    return code, SRC_CATEGORY
    code = (config_code or "").strip()
    return (code, SRC_DEFAULT) if code else (None, "")


def resolve_account(
    accounts: List[Dict[str, Any]], category: str, config_code: Optional[str]
) -> Optional[str]:
    """科目码(来源见 resolve_account_sourced)。固定项(AR/AP/VAT)不关心来源 · 用此瘦封装。"""
    return resolve_account_sourced(accounts, category, config_code)[0]


# 明细行采信状态(诚实 · 写进 payload → 决定是否落 STCRD 明细 + posted_partial):
#   ok          逐行齐全 + 行合计≈税前额 → 可落明细
#   empty       OCR 无行项目 → 退回表头模式(非错误)
#   incomplete  有行但缺金额/品名 → 不可信,退回表头
#   mismatch    行合计 与税前额对不上 → 不可信,退回表头
ITEMS_OK = "ok"
ITEMS_EMPTY = "empty"
ITEMS_INCOMPLETE = "incomplete"
ITEMS_MISMATCH = "mismatch"



ITEM_MODE_NONSTOCK = "non_stock_item"  # V2 默认:非库存商品主档(不动库存/COGS)
ITEM_MODE_DIRECT = "direct_account"  # 兜底:直接科目行(V1)
ITEM_MODE_STOCK = "stock_item"  # V2-b(gated):真实进销存主档 STKTYP=0 · 本期 mapper 不发
ITEM_MODE_STOCK_SALE = "stock_sale"  # 销项库存行:真库存出库 + 结转成本(`sales_mapper` 发)
# 库存行(进、出两种):判「这张有没有库存行 / 要新建的库存品」一律认这一份,只认一种会漏掉另一方向(12-01 销售新建库存品不问组)
STOCK_ITEM_MODES = (ITEM_MODE_STOCK, ITEM_MODE_STOCK_SALE)

# 记账画像 posting_mode → 明细行 item_mode 的单一映射(两 mapper 共用,防口径漂移)。
# manual_review 不该走到这(调用方已 escalate 交人);未知 posting_mode 保守回落非库存。
_POSTING_ITEM_MODE = {
    "non_stock": ITEM_MODE_NONSTOCK,
    "direct_account": ITEM_MODE_DIRECT,
    "stock": ITEM_MODE_STOCK,
}


def item_mode_for(posting_mode: str) -> str:
    """记账画像 posting_mode → 明细行 item_mode。未知/manual_review → 非库存(安全兜底)。"""
    return _POSTING_ITEM_MODE.get(posting_mode, ITEM_MODE_NONSTOCK)


# OCR 偶把泰文声调符输出成 MS Thai 私用区浮动字形(U+F70A..F712),Express DBF=cp874 编不了 →
# 写盘崩(DBF_WRITE_FAILED 'charmap')。映回标准泰文(权威 8 项与 recon._norm_thai 同源 · 共享
# util 去重是后续项);仍编不了的残字兜底剔除。用 chr(码点) 写键避免私用区字符被编辑器吞掉。
_THAI_PUA_MAP = {
    chr(0xF70A): "\u0e48",  # MAI EK
    chr(0xF70B): "\u0e49",  # MAI THO
    chr(0xF70C): "\u0e4a",  # MAI TRI
    chr(0xF70D): "\u0e4b",  # MAI CHATTAWA
    chr(0xF70E): "\u0e4c",  # THANTHAKHAT
    chr(0xF710): "\u0e4d",  # NIKHAHIT
    chr(0xF711): "\u0e31",  # MAI HAN-AKAT
    chr(0xF712): "\u0e47",  # MAI TAIKHU
}


def thai_dbf_safe(s: str) -> str:
    """规整 DBF 写入文本:泰文私用区声调符 → 标准泰文;剩余非 cp874 字符剔除(写盘不崩)。"""
    if not s:
        return s
    out: List[str] = []
    for ch in s:
        ch = _THAI_PUA_MAP.get(ch, ch)
        try:
            ch.encode("cp874")
        except UnicodeEncodeError:
            continue
        out.append(ch)
    return "".join(out)


def sanitize_payload_cp874(obj: Any) -> Any:
    """写盘前唯一收口:递归把 payload 里每个字符串字段过 thai_dbf_safe,文本字段只此一处
    统一净化(不再逐字段散落 · 自动覆盖 desc/ref_no/prename 等现有及将来所有字段)。
    非字符串原样返回。"""
    if isinstance(obj, str):
        return thai_dbf_safe(obj)
    if isinstance(obj, dict):
        return {k: sanitize_payload_cp874(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitize_payload_cp874(v) for v in obj]
    return obj


# 载荷契约版本(与小助手协商 · preflight 拿 endpoint 上报的 max_payload_version 比对,
# 老客户端跟不上新字段就拦下而非推一份它解析不了的载荷)。加不兼容字段才需要 bump。
PAYLOAD_VERSION = 1


# 明细行带仓库码（``loccod``）的载荷：旧版小助手会静默写进主仓，用版本号让它诚实拒收（CC 桌面版按仓写入、维护 STLOC）
LOCATION_PAYLOAD_VERSION = 4
# 总账分录带角色（``role``，ERP 前台明细按行科目拆，费用 / 收入可以有几条）：旧版小助手按位置认分录会把第二条费用当进项税，
# 用版本号让它诚实拒收（CC 桌面版 1.12.0 起按角色写）
ROLE_PAYLOAD_VERSION = 5
# 明细行带来源自己的包装单位换算率 `factor`（CC 桌面版 1.12.4 起按 Express 主档的包装单位照原生记法写，`stock_units`）：
# 旧版按 1 写，所以带了它的载荷盖 7，旧版诚实拒收（1.12.3 测试包认 6 却没有换算，验收 10-25）。
FACTOR_PAYLOAD_VERSION = 7
# 明细行带按台号码 `remarks`（CC 桌面版写进 Express 单据行的附加说明 ARTRNRM）：旧版不认这一键、税票上没有号码，盖 17 让它诚实拒收
REMARKS_PAYLOAD_VERSION = 17
# 明细库存行与非库存行同在一张单（混行；ERP 按行选入库 / 只记账，11-06）：旧版 CC 桌面版整单拒收，盖 19 让派单只交给能写的电脑
MIXED_LINES_PAYLOAD_VERSION = 19
# 引导录入（人在 CC 对话里过了引导卡的单，约定 docs/work/2026-11-12-cc-guided-entry-express-coverage.md 第 8 节）：带了下面任一新键的
# 载荷盖 21，旧版 CC 桌面版诚实拒收、派单只交给报过支持 21 的电脑；不带新键的载荷版本不变（与以前逐字节相同）。
# 键名单与 CC 桌面版 ``companion/payload_contract.GUIDED_KEYS`` 逐个相同（tests/test_companion_contract.py 守着）。
GUIDED_PAYLOAD_VERSION = 21
# 这一批选了「不记部门」（``depcod_none``，Cowork 12-15 按批预选部门）：旧版 CC 桌面版不认、会取单据簿默认部门，盖 24 让它诚实拒收；
# 只带部门码（``depcod``，版本 2 起就有）不升
DEPARTMENT_NONE_PAYLOAD_VERSION = 24
# 销售服务行带「人怎么定的物料」（``item_choice``：code / name / new，12-18 用户定「非库存行对不上改出题」）：旧版 CC 桌面版不认、照名找不到
# 就按票面品名新建服务品，盖 26 让它诚实拒收（25 是允许负库存，库存单用）；不带的不升
SERVICE_CHOICE_PAYLOAD_VERSION = 26
SERVICE_CHOICES = ("code", "name", "new")
# 不是付现金的现购 / 现销带账套的付款方式（``pay_method``，12-24 D-56）：旧版 CC 桌面版不认、照旧记成付现金，盖 30 让它诚实拒收
# （27 代录到期日、28 数量超位、29 调拨带部门）；付现金的不带、不升
PAY_METHOD_PAYLOAD_VERSION = 30
# 随单新建的物料，票面单位这本账的单位表里没有（行键 ``unit_new``，用户 12-30「按票面新建，连单位一起建」）：CC 桌面版先在单位表里建一行。旧版不认、整单
# 停在「单位要人选」，盖 32 让它诚实拒收（31 是代录新对方的账期天数）
NEW_UNIT_PAYLOAD_VERSION = 32
UNIT_NEW = "unit_new"
UNIT_WIDTH = 10   # 载荷里单位的截法（:func:`extract_line_items`）：更长的截断了就不是那个单位，不建


def unit_creatable(text) -> bool:
    """这个票面单位能不能原样建进账套的单位表：放得下、写得进泰文码页、不是一串数字符号。"""
    text = str(text or "").strip()
    return 0 < len(text) <= UNIT_WIDTH and thai_dbf_safe(text) == text and any(char.isalpha() for char in text)


# 报到这个版本的 CC 桌面版自己写得对「主档没有的包装 + 换算」的行（换成库存单位后单价跟着换，D-45）；没报到的交单时先换成个数
# （`desktop_units.for_desktop`）。只看电脑报的最高版本，带换算的载荷不因此盖这个号：不挡旧版领单
PACK_LINES_VERSION = 28
# 库存行的数量（或换好的个数）小数超过两位的载荷盖它（`desktop_units.settle`，D-50）：报到 28 的桌面版直写前按账套的数量位数设置
# （ISINFO.DSIMLQTY，代录同一个判定）核，超过就停；旧版不看这个设置、会把超位的数写进账，所以不给它，显示「CC 桌面版版本过旧」
FINE_QTY_PAYLOAD_VERSION = 28
GUIDED_KEYS = {
    "header": ("guided", "due_date_be", "cash_account"),
    "line": ("unit_code", "acccod", "stkgrp", "cost_choice", "cost", "negallow"),
    "party": ("type", "payterm"),
}
GUIDED_PARTY_BLOCKS = ("supplier", "customer")
# CC 桌面版回的新原因码：三个 ``*_CHOICE`` 回执 ``meta.choice`` 带候选，服务端转成引导卡上的一题；其余直接转人工、不重试
GUIDED_CHOICE_CODES = ("UNIT_CHOICE", "COST_BASIS_CHOICE", "CASH_ACCOUNT_CHOICE")
GUIDED_REFUSAL_CODES = ("UNIT_CODE_NOT_FOUND", "ITEM_GROUP_NOT_FOUND", "INVALID_DUE_DATE", "PARTY_TYPE_NOT_FOUND")
_STOCK_MODES = STOCK_ITEM_MODES


def guided_keys_used(payload) -> bool:
    """载荷里出现了引导录入的任一新键（表头、明细行、对方块）。"""
    payload = payload if isinstance(payload, dict) else {}
    if any(key in payload for key in GUIDED_KEYS["header"]):
        return True
    if any(isinstance(item, dict) and any(key in item for key in GUIDED_KEYS["line"]) for item in payload.get("items") or []):
        return True
    return any(isinstance(payload.get(block), dict) and any(key in payload[block] for key in GUIDED_KEYS["party"])
               for block in GUIDED_PARTY_BLOCKS)


DUE_MAX_DAYS = 999  # Express 的账期栏（PAYTRM）只有 3 位


def _be_day(text: str) -> date:
    return date(1957 + int(text[:2]), int(text[2:4]), int(text[4:6]))  # 佛历两位年 25xx


def due_date_be(due, docdate_be: str) -> str:
    """赊账单（RR / IV）的到期日 → 佛历 ``YYMMDD``（载荷 21 的 ``due_date_be``，直写按它写 DUEDAT）。没给、不是日期、早于单据日期、
    晚过 :data:`DUE_MAX_DAYS` 天回空：不带键，CC 桌面版照旧用对方档的账期。"""
    base = str(docdate_be or "")
    try:
        parsed = date.fromisoformat(str(due or "")[:10])
        start = _be_day(base)
    except ValueError:
        return ""
    if not 0 <= (parsed - start).days <= DUE_MAX_DAYS:
        return ""
    return f"{(parsed.year + 543) % 100:02d}{parsed.month:02d}{parsed.day:02d}"


def with_new_party_terms(payload: Dict[str, Any], fields: Mapping[str, Any]) -> None:
    """新建的对方档带上票面写明的账期天数（对方块 ``payterm``，桌面端写进新档 PAYTRM）。只在天数与这张单的到期日对得上时带：只印到期日、
    月结、人改过到期日的说不准是不是这家的约定，不带，Express 照旧记 0；到期日只有赊单有，现购现销自然不带。给了编码的是现成的档，不带
    （没给编码、电脑上找到现成档的，桌面端也不改那个档）。随 ``due_date_be`` 一起走，直写不另升版本；代录带它是 31。"""
    block = payload.get("customer" if payload.get("direction") == "sales" else "supplier")
    due = payload.get("due_date_be")
    if not due or not isinstance(block, dict) or block.get("code"):
        return
    days = credit_days.for_new_party(fields, _be_day(str(payload.get("docdate_be") or "")), _be_day(due))
    if days:
        block["payterm"] = days


def mixed_lines(items) -> bool:
    """明细里库存行（``stock_item`` / ``stock_sale``）与非库存行都有。"""
    kinds = {str(item.get("item_mode") or "").strip() in _STOCK_MODES for item in items or [] if isinstance(item, dict)}
    return kinds == {True, False}


def finalize_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """进项/销项两个 mapper 共用的写盘前收口:盖版本号 + CP874 净化,单一落点不两处复制。

    带了选定存货码 / 部门码的载荷已被 `choices.apply_to_payload` 升到 2,这里不往回盖；明细行带了存货码的至少 2，
    带了仓库码的 4。"""
    lines = [item for item in payload.get("items") or [] if isinstance(item, dict)]
    floor = PAYLOAD_VERSION
    if any(item.get("code") for item in lines):
        floor = max(floor, 2)
    if any(item.get("loccod") for item in lines):
        floor = max(floor, LOCATION_PAYLOAD_VERSION)
    if any(item.get("factor") for item in lines):
        floor = max(floor, FACTOR_PAYLOAD_VERSION)  # 旧版 CC 桌面版按 1 写包装单位：诚实拒收
    if any(item.get("remarks") for item in lines):
        floor = max(floor, REMARKS_PAYLOAD_VERSION)  # 旧版不写按台号码：诚实拒收
    if mixed_lines(lines):
        floor = max(floor, MIXED_LINES_PAYLOAD_VERSION)  # 旧版混行整单拒收：只派给能写的电脑
    if any(item.get(UNIT_NEW) for item in lines):
        floor = max(floor, NEW_UNIT_PAYLOAD_VERSION)
    if any(item.get("item_choice") in SERVICE_CHOICES for item in lines):
        floor = max(floor, SERVICE_CHOICE_PAYLOAD_VERSION)  # 旧版照名找不到就新建服务品：诚实拒收
    if guided_keys_used(payload):
        floor = max(floor, GUIDED_PAYLOAD_VERSION)  # 旧版不认引导录入的新键（到期日、收款科目、单位码…）：诚实拒收
    if payload.get("direction") == "sales" and str(payload.get("srv_vattyp") or "") == "2":
        # 销项服务品税口径收付实现（11-12 与 CC 桌面版窗口对定：沿用 srv_vattyp、不进 GUIDED_KEYS）：旧版销项写死 1，盖 21 诚实拒收；
        # ``1`` 与旧写法相同，不盖
        floor = max(floor, GUIDED_PAYLOAD_VERSION)
    # 免税行标记（收银日汇总、混合税率的采购盖 11；整单免税的进货单盖 12）：旧版不认或照无税写，诚实拒收
    floor = max(floor, pos_contract.exempt_payload_version(payload))
    if any(isinstance(line, dict) and line.get("role") for line in payload.get("lines") or []):
        floor = max(floor, ROLE_PAYLOAD_VERSION)
    payload["payload_version"] = max(floor, int(payload.get("payload_version") or 0))
    if payload.get("pay_method"):
        # 旧版不认、照旧记成付现金：诚实拒收。不带它时该盖几留在里面，交代录时去掉这个键、退回那个数（`express_operator.contracts.for_operator`）
        payload["pay_method"]["otherwise"] = payload["payload_version"]
        payload["payload_version"] = max(PAY_METHOD_PAYLOAD_VERSION, payload["payload_version"])
    return sanitize_payload_cp874(payload)


def split_by_account(items, default_acc: str, base: Decimal, side: str, desc: str) -> Optional[List[Dict[str, str]]]:
    """总账里收入（贷）或费用（借）那一边按行科目拆（10-24 验收问题 24：按供应商记住的费用科目盖掉了明细里认出的 Express 物料，
    仓库维修记成了电费）：自带科目（`account`，ERP 前台给的）的行记到自己的科目，其余行记单据的科目；同科目合并、按出现顺序。
    明细合计与税前额的分位差（明细已过对账闸）落最后一个科目，合计恒等于税前额；差得多回 None。"""
    totals: Dict[str, Decimal] = {}
    for item in items:
        account = str(item.get("account") or "").strip() or default_acc
        totals[account] = totals.get(account, Decimal("0")) + (_d(item.get("amount")) or Decimal("0"))
    if not totals:
        return None
    gap = _q(base) - _q(sum(totals.values(), Decimal("0")))
    if abs(gap) > Decimal("1"):
        return None
    last = list(totals)[-1]
    totals[last] += gap
    return [{"acc": account, "side": side, "amount": _s(amount), "desc": desc} for account, amount in totals.items()]


def extract_line_items(
    fields: Dict[str, Any],
    base: Decimal,
    *,
    total: Optional[Decimal] = None,
    item_mode: Any = ITEM_MODE_NONSTOCK,
) -> Dict[str, Any]:
    """OCR 行项目 → 规整明细 + 对账闸。确定性纯函数,绝不为"好看"采信不自洽的明细。

    入:fields.items = [{name, qty, price, subtotal}](OCR · 数值为字符串/可空);base=税前额;
    item_mode=每行写入模式(V2 默认 non_stock_item·companion 据此匹配/建非库存主档)。
    出:{items, status, line_sum}。status 见上常量。仅 status==ok 时 items 应落 STCRD。
    每行 items: {name, qty, unit, unit_price, price_exact?, amount, item_mode}(amount=行净额,逐行求和须≈base)。
    """
    raw = fields.get("items")
    # 原件自带的全空行(无品名、数量单价金额都空或 0)跳过,不算缺项(`printed_parties.blank_line`,2026-12-14);
    # 有品名的 0 元行(赠品)不在此列。跳过后剩下的行照旧逐行核、合计照旧对税前额。行号 idx 仍是原行号
    # (每行的选择按原行号对应)。
    if not isinstance(raw, list) or not without_blank_lines(raw):
        return {"items": [], "status": ITEMS_EMPTY, "line_sum": _s(Decimal("0"))}

    items: List[Dict[str, str]] = []
    incomplete = False
    for idx, it in enumerate(raw):
        if not isinstance(it, dict):
            incomplete = True
            continue
        if blank_line(it):
            continue
        name = str(it.get("name") or "").strip()
        qty = _d(it.get("qty"))
        price = _d(it.get("price") or it.get("unit_price"))
        amount = _d(it.get("subtotal") or it.get("amount") or it.get("total"))
        if amount is None and qty is not None and price is not None:
            amount = _q(qty * price)
        # 品名是行的身份;金额是对账依据。任一缺 → 整组不可信(不静默吞行/补 0)。
        if not name or amount is None:
            incomplete = True
            continue
        if qty is None or qty == 0:
            qty = Decimal("1")
        if price is None:
            price = amount / qty if qty else amount
        mode = item_mode(idx, it) if callable(item_mode) else item_mode
        converted = bool(it.get("converted"))
        row = {
            "name": name[:50],
            # 已换成库存单位的行（``converted``，18 个 ÷ 16 = 1.125 箱）原样带：取两位就把数量改了（D-97）
            "qty": format(qty.normalize(), "f") if converted else _stock_qty(qty) if mode in _STOCK_MODES else _s(qty),
            "unit": str(it.get("unit") or it.get("uom") or "").strip()[:10],
            # 换成库存单位的行单价是按行金额反推的，``unit_price`` 给四位（同 `pack_lines.in_base`，旧版 CC 只看它）：取两位，3 × 33.33 就不是 100
            **(_prices(price) if not converted else
               {**_prices(amount / qty), "unit_price": format((amount / qty).quantize(Decimal("0.0001"), ROUND_HALF_UP), "f")}),
            "amount": _s(amount),
            "item_mode": mode,
        }
        if mode in _STOCK_MODES:
            # 来源已给出 Express 存货码 / 仓库码（ERP 前台的单，CC 桌面版直连 ERP，ADR-025）：照码写，不再按品名对；OCR 的票没有这两键
            code = str(it.get("code") or "").strip()
            if code:
                row["code"] = code[:20]
            loccod = str(it.get("loccod") or "").strip()
            if loccod:
                row["loccod"] = loccod[:4]
            factor = _d(it.get("factor"))
            if factor is not None and factor > 0 and factor != 1:
                # 来源（ERP）自己的包装单位换算率：CC 桌面版认不出 Express 主档的包装单位时按它换成库存单位（验收 10-25）
                # 换算率原样带，不照金额取两位（0.005 会变成 0.00、0.125 变成 0.12，D-48）；Express 存不下的由 `desktop_units.unfit` 停下
                row["factor"] = format(factor.normalize(), "f")
            if pack_lines.of(it):
                row[pack_lines.KEY] = dict(it[pack_lines.KEY])  # 随单新建时换成基本单位用（`choices.new_items_in_base_units` 用完去掉）
        if it.get("vat_exempt"):
            # 来源标的免税行（ERP 收银日汇总 / 退货单、混合税率采购单的 0 税率行）：CC 桌面版摊各行含税额时不摊税给它
            row["vat_exempt"] = True
        remarks = [str(text or "").strip() for text in it.get("remarks") or [] if str(text or "").strip()] \
            if isinstance(it.get("remarks"), list) else []
        if remarks:
            # 来源（ERP）拼好的按台号码：CC 桌面版写进 Express 这一行的附加说明 ARTRNRM（载荷 17）；OCR 的票没有这一键
            row["remarks"] = remarks
        account = str(it.get("account") or "").strip()
        if account:
            # 来源已给出这一行自己的费用科目（ERP 前台：明细认出的 Express 费用类物料，编码就是科目）：照它记；OCR 的票没有这一键
            row["account"] = account[:20]
        items.append(row)

    if incomplete or not items:
        return {
            "items": items,
            "status": ITEMS_INCOMPLETE if raw else ITEMS_EMPTY,
            "line_sum": _s(sum((_d(i["amount"]) for i in items), Decimal("0"))),
        }

    line_sum = sum((_d(i["amount"]) for i in items), Decimal("0"))
    # 对账判定与识别后的复核提示同一个(`contracts.line_items`,单一来源)。
    target = matched_target(line_sum, base, total)
    if target == "base":
        return {"items": items, "status": ITEMS_OK, "line_sum": _s(line_sum)}
    # 含税单价小票(泰国零售通例):逐行含税 · 合计≈含税总额 → 按比例摊回不含税(×base/total),
    # 余数(逐行四舍五入漂移)落末行,摊后逐行合计精确==税前额。这是多认一个【合法】对账目标,
    # 不放松容差、不跳过对账:真读错的明细两个目标都对不上,照旧 mismatch 转人工。
    if target == "total":
        ex = _rescale_items_exvat(items, base, total)
        if ex is not None:
            return {"items": ex, "status": ITEMS_OK, "line_sum": _s(base)}
    # 票面整单折扣（泰国进货票常见）：行合计 − 折扣 ≈ 税前额也是对得上的。小助手的明细没有折扣列（折扣固定写 0），
    # 折扣按金额比例摊进各行，余数落末行，摊后逐行合计 == 税前额（10-09 实测：读对了折扣 500 仍停在明细不符）。
    discount = _d(fields.get("discount"))
    if discount is not None and discount > 0 and line_sum > 0 and matched_target(line_sum - discount, base) == "base":
        spread = _rescale_items_exvat(items, base, line_sum)
        if spread is not None:
            return {"items": spread, "status": ITEMS_OK, "line_sum": _s(base)}
    return {"items": items, "status": ITEMS_MISMATCH, "line_sum": _s(line_sum)}


def _rescale_items_exvat(
    items: List[Dict[str, str]], base: Decimal, total: Decimal
) -> Optional[List[Dict[str, str]]]:
    """逐行含税额按比例摊成不含税(×base/total)· 余数落末行 · 摊后逐行合计精确==base。
    单价同步重算。摊后仍对不平(异常)→ None(退回 mismatch · 绝不硬采信)。"""
    if not items:
        return None
    factor = base / total
    scaled: List[tuple] = []
    running = Decimal("0")
    for it in items:
        amt = _q(_d(it["amount"]) * factor)
        running += amt
        scaled.append((it, amt))
    resid = _q(base) - _q(running)
    scaled[-1] = (scaled[-1][0], _q(scaled[-1][1] + resid))
    out: List[Dict[str, str]] = []
    tot = Decimal("0")
    for it, amt in scaled:
        tot += amt
        q = _d(it["qty"])
        up = amt / q if q and q != 0 else amt
        out.append({**{key: value for key, value in it.items() if key != "price_exact"}, "amount": _s(amt), **_prices(up)})
    if abs(_q(tot) - _q(base)) > _ITEMS_TOL:
        return None
    return out


# ── V3 推送阶段(细粒度状态)· 存 erp_push_logs.response_body.meta ────────────────
# erp_push_logs.status 仍粗粒度(pending/success/manual/failed),本组是其【细化】不替代:
# 前端据 meta.stage 显诚实状态。queued/leased/writing/indexing/verifying 是流转,
# 其余为落点。waiting_lock = Express 占用账套,稍后自动重领(不算失败、不烧重试次数)。
STAGE_QUEUED = "queued"
STAGE_LEASED = "leased"
STAGE_WRITING = "writing"
STAGE_INDEXING = "indexing"
STAGE_VERIFYING = "verifying"
STAGE_SUCCESS = "success"
STAGE_WAITING_LOCK = "waiting_lock"
STAGE_FAILED = "failed"
STAGE_ROLLED_BACK = "rolled_back"  # 写了一半已恢复账套备份
STAGE_NEEDS_MAPPING = "needs_mapping"  # 缺科目映射
STAGE_NEEDS_REVIEW = "needs_review"  # 对账失败/疑似重复

# Agent ack 上报的 outcome(覆盖 success 布尔 · 旧客户端不传则按布尔走,向后兼容)。
ACK_OUTCOMES = (
    STAGE_SUCCESS,
    STAGE_WAITING_LOCK,
    STAGE_FAILED,
    STAGE_ROLLED_BACK,
    STAGE_NEEDS_MAPPING,
    STAGE_NEEDS_REVIEW,
)

# 富元数据白名单(Agent 上报 · 落 response_body.meta · 供前端诚实展示)。限键限长防脏。
_META_STR_KEYS = (
    "companion_version",
    "account_dir",
    # 小助手实际落盘的绝对路径。只在与 account_dir 不一致时上报 —— 不一致=配置里的路径被系统
    # 重新解释过(典型:UNC 少写一个反斜杠 → 静默写进本机 C: 影子目录),这条能一眼看穿。
    "account_dir_resolved",
    "doc_type",
    "docnum",
    # ERP 里实际用的客户/供应商码。会计要清理误建的档、或核对配对对不对,都得知道码。
    "party_code",
    # MR.ERP 推送成功时进的导入菜单名（服务端执行器写，doc_type 同键记单据类型）
    "mrerp_menu",
    "stage",
    "error_code",
)
_META_BOOL_KEYS = (
    "created_customer",
    "created_supplier",
    "index_requery",
    "rolled_back",
    "written",
    "duplicate_skipped",
)
_META_LIST_KEYS = ("tables_written", "created_masters", "cdx_failed_tables")
_META_MAX_LIST = 40
# POS 日汇总票同一次写入的付款方式转账凭证号(小助手回执 ``notes.pos_vouchers``,载荷 3):留在 meta 顶层,
# Express 回读据此认出这几张凭证是 Pearnly 写的、并按 `pos.transfers` 比分录(2026-10 CC 闭环)。
POS_VOUCHERS = "pos_vouchers"
# 代录（CC 桌面版 1.12.15 起，``worker._ack_operator`` 把宿主 ``host._result`` 的 meta 放进 ``meta.operator``）：停在定制菜单的
# 子菜单（原因 menu_choice）时带这张单的单据种类与子菜单里的候选命令文字，站点据此问一次走哪个、记住（评估 2026-11-05 修法 D）。
# 只放行这两项，其余 operator 键照旧丢掉；可选：不带时净化结果与以前逐字节相同，超长 / 超条数截掉不报错。
OPERATOR_META = "operator"
OPERATOR_WROTE_BOOK = "account_dir"  # 单号是在哪本账套里读回来的（那台电脑的本机写法，CC 桌面版 1.12.79 起，`express_operator.written_book`，12-29）
OPERATOR_WRITTEN_IN = "written_in"  # 没录：这张在另一本里已经录过（``{account_dir, docnum}``，CC 桌面版 1.12.79 起）
OPERATOR_PATH_MAX = 500
OPERATOR_ID_MAX = 140  # 批次号、站点上的单据编号
# 销货单实际记的收入贷方（CC 桌面版 1.12.18 起，``companion dbf_sales.revenue_entries``）：收入照物料科目组记，科目可能与载荷不同；
# 读回比分录按它（`push.express.pushed`）。[{acc, amount}]，科目 ≤ 15 字、金额两位小数、≤ 40 条；有一条认不出就整项不留（照载荷比）。
REVENUE_META = "revenue"
REVENUE_ACC_MAX = 15
# 引导录入（载荷 21，CC 桌面版 ``guided``）：要人在引导卡上定一题时回执带的候选 ``meta.choice``——
# {code, line, name, stkcod, units: [{code, factor, role}], unit_table: [码], balance, cash_account, lines: [{line, name, stkcod, units, balance}]}，
# 按原因码只带相关项（第一行的各项在顶层，全部要定的行在 lines）。只放行 ``GUIDED_CHOICE_CODES`` 里的码与这些键，限长限量。
CHOICE_META = "choice"
# 库存不足（``STOCK_INSUFFICIENT``）的结构化明细 ``meta.shortages``：[{stkcod, loccod, need, have, name?, new?, item?}]；随单新建的物料
# 没有物料码，带品名与 new（两产品显示「{品名}：新物料，没有库存」）。回报原文的格式不变。
SHORTAGES_META = "shortages"
# 库存不足是因为账套「扣成负库存要批准」（Express ISINFO.NEGAUTH 非空，CC 桌面版 stock_guard.approval_needed）：meta.approval = true，
# 两产品据此把「账套不允许负库存」换成「账套扣成负库存需要批准」。只在是这个原因时有。
APPROVAL_META = "approval"
# 写成了、但有几格科目余额没标「待重算」（CC 桌面版 ``glbal_mark``：GLBAL 行不存在、下一年度、这一期还没算过等没有证据的情形）：
# ``meta.glbal_unmarked = ["科目|部门|期: 原因", …]``。这张单的金额要在 Express 里跑一次重算才进科目余额与试算表。
GLBAL_UNMARKED_META = "glbal_unmarked"
# 收款共享增量写（CC 桌面版 ``dbf_receipt``，12-03 照写）：写入时段内 Express 新存的凭证借贷不平，回执 ``notes.express_unbalanced =
# ["凭证号: Dr x Cr y", …]``，留作 ``meta.express_unbalanced``。我们这张单已读回核对；不平的单要人在 Express 里看。
EXPRESS_UNBALANCED_META = "express_unbalanced"
_CHOICE_TEXT = {"name": 200, "stkcod": 40, "balance": 30}
_CHOICE_UNIT_TABLE_MAX = 400
OPERATOR_DOC_TYPE_MAX = 10
# 代录保存途中停住（原因 partial_saved / 认不出的框，CC 桌面版 1.12.22 起）：``partial`` = 账套里留下的半截单 {docnum, missing}
# （missing ⊆ OPERATOR_PARTIAL_GAPS），``held`` = Express 原样留着等人答框的那台电脑与账套
# {computer, account_set}；排着的单被它挡住时另带 doc = 留着 Express 的那张单在站点上的编号。
OPERATOR_PARTIAL_GAPS = ("total", "lines", "journal", "vat", "payment")  # 末项：存成了付现金、付款方式还没改过去（12-24）
OPERATOR_DOCNUM_MAX = 20
OPERATOR_MAYBE_WRITTEN = "maybe_written"  # 回执 meta.operator 里：这张可能录到一半（:func:`operator_maybe_written`）
OPERATOR_HELD_TEXT = 60
OPERATOR_OPTIONS_MAX = 10
OPERATOR_HELD_DOC = 140
OPERATOR_OPTION_LEN = 120
# 中途配方外的业务选择框（原因 dialog_choice，CC 桌面版 1.12.23 起，``engine.dialog_info``）：``dialog`` = {digest（16 位十六进制指纹）,
# title, text, buttons, doc_type, stage: editing|saving}，对话里照原文出卡；答案按指纹记住、经载荷 operator.dialog_answers 下发。
OPERATOR_DIALOG_STAGES = ("editing", "saving")
OPERATOR_DIALOG_TEXT, OPERATOR_DIALOG_TITLE, OPERATOR_DIALOG_BUTTON, OPERATOR_DIALOG_BUTTONS = 600, 120, 60, 8
_DIGEST = re.compile(r"^[0-9a-f]{16}$")
# 有人在本批的 Express 里动过（原因 interrupted，1.12.23 ⑥）：``interrupt`` = {stage: editing|saving, where, what}
OPERATOR_INTERRUPT_WHERE, OPERATOR_INTERRUPT_WHAT = 60, 200


def operator_maybe_written(success: Any, meta: Any) -> bool:
    """没写成的代录回执说「这张可能录到一半」（``meta.operator.maybe_written`` 为真，CC 桌面版 2026-12-22 起）：录明细时服务器断了、
    还没读到账套里有没有它。只有这台电脑记着录到哪，放开给别的电脑会从头录出第二张：两产品都按「租约过期、结果不明」收
    （共用通道钉回原电脑，Cowork 只重发给原电脑）。还没开始录的不带；旧版不带这个键，照旧。"""
    operator = meta.get(OPERATOR_META) if isinstance(meta, dict) else None
    return success is not True and isinstance(operator, dict) and operator.get(OPERATOR_MAYBE_WRITTEN) is True


# 直写回执 meta 里：这件上一次留下的写入认不清、撤不掉，这一次没写（CC 桌面版 A14，2026-12-27，``worker._ack_maybe_written``）——
# ``maybe_written = {"docnum": 上次留的单号, "why": DIRECT_MAYBE_WRITTEN_WHYS 之一}``。与代录的 ``meta.operator.maybe_written``
# （真布尔）是两个键、两种形状，互不相干
DIRECT_MAYBE_WRITTEN = "maybe_written"
DIRECT_MAYBE_WRITTEN_WHYS = ("runner_running", "runner_missing", "rows_moved", "undo_failed", "not_read_back")
DIRECT_MAYBE_WRITTEN_DOCNUM_MAX, DIRECT_MAYBE_WRITTEN_WHY_MAX = 20, 40


def direct_maybe_written(success: Any, meta: Any) -> bool:
    """没写成的直写回执说「账套里可能已经有这张」（``meta.maybe_written`` 是一个对象）：同一件上一次写到一半或写成了没记下，本机认不清、
    撤不掉，这一次一个字节没写。只有那台电脑留着上一次的撤销日志，放开给别的电脑会再写一张：两产品都按「结果不明」收——只回原电脑、
    每次都计一次，满上限转人工问人（不像代录录到一半的在等账套时不计次）。原因认不出的也算（新版 CC 可能多报一种）。
    ``not_read_back``（12-28）：这一次写进去了，但 Express 一直占着、没读回成；放开后电脑补核，对了照常报成功。
    旧版 CC 不带这个键，照旧。"""
    found = meta.get(DIRECT_MAYBE_WRITTEN) if isinstance(meta, dict) else None
    return success is not True and isinstance(found, dict)


def clean_direct_maybe_written(meta: Any) -> Dict[str, str]:
    """``meta.maybe_written`` → 只留 ``docnum``、``why`` 两个短字符串（给人核对时看的单号）；不是这种回执回空。"""
    found = meta.get(DIRECT_MAYBE_WRITTEN) if isinstance(meta, dict) else None
    if not isinstance(found, dict):
        return {}
    return {"docnum": str(found.get("docnum") or "").strip()[:DIRECT_MAYBE_WRITTEN_DOCNUM_MAX],
            "why": str(found.get("why") or "").strip()[:DIRECT_MAYBE_WRITTEN_WHY_MAX]}


def clean_operator_meta(raw: Any) -> Dict[str, Any]:
    """``meta.operator`` → 只留 ``doc_type``（短字符串）、``menu_options``（字符串列表，空白归一、去空）、``partial``
    （半截单 {docnum, missing, empty?}）、``to_check``（与草稿不符、等人核对的那张的单号）、``voided``（这张作废掉的空单号）、``held``（{computer, account_set, doc}）、``masters``（随单新建的主档）、``account_dir``（实际录进了哪本）、``written_in``（在另一本里已经录过、这次没录的）与 ``dialog``（配方外业务选择框），认不出的回空。
    有这些的另留 ``batch``、``doc``（哪一批的哪张单）：Cowork 只存净化后的回执，少了它们就认不出留下的空单头、业务选择框是谁的（D-19）。"""
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Any] = {}
    doc_type = raw.get("doc_type")
    if isinstance(doc_type, str) and doc_type.strip():
        out["doc_type"] = doc_type.strip()[:OPERATOR_DOC_TYPE_MAX]
    options = raw.get("menu_options")
    if isinstance(options, list):
        kept = [" ".join(item.split())[:OPERATOR_OPTION_LEN].strip() for item in options[:_META_MAX_LIST] if isinstance(item, str)]
        kept = [item for item in kept if item][:OPERATOR_OPTIONS_MAX]
        if kept:
            out["menu_options"] = kept
    partial = raw.get("partial")
    if isinstance(partial, dict) and isinstance(partial.get("docnum"), str) and partial["docnum"].strip():
        missing = partial.get("missing") if isinstance(partial.get("missing"), list) else []
        out["partial"] = {"docnum": partial["docnum"].strip()[:OPERATOR_DOCNUM_MAX],
                          "missing": [gap for gap in OPERATOR_PARTIAL_GAPS if gap in missing],
                          # CC 桌面版 1.12.66 起：认准了是代录自己开的、一个字没录进去的空单头，才可以让人点【作废】（D-19）
                          **({"empty": True} if partial.get("empty") is True else {})}
    # 存进去的与草稿不符：那张完整留在账本里，单号在 ``docnum``（D-284）。净化后的再净化一遍也留得住
    check = raw.get("docnum") if raw.get("reason") == "readback_mismatch" else raw.get("to_check")
    if isinstance(check, str) and check.strip():
        out["to_check"] = check.strip()[:OPERATOR_DOCNUM_MAX]
    voided = raw.get("voided")
    if isinstance(voided, list):
        numbers = [n.strip()[:OPERATOR_DOCNUM_MAX] for n in voided[:_META_MAX_LIST] if isinstance(n, str) and n.strip()]
        if numbers:
            out["voided"] = numbers
    held = raw.get("held")
    if isinstance(held, dict):
        kept_held = {key: str(held[key]).strip()[:OPERATOR_HELD_TEXT] for key in ("computer", "account_set")
                     if isinstance(held.get(key), str) and held[key].strip()}
        if isinstance(held.get("doc"), str) and held["doc"].strip():
            kept_held["doc"] = held["doc"].strip()[:OPERATOR_HELD_DOC]
        if kept_held:
            out["held"] = kept_held
    masters = _clean_masters(raw.get("masters"))
    if masters:
        out["masters"] = masters  # 随单新建的主档（:func:`written_codes`）
    interrupt = raw.get("interrupt")
    if isinstance(interrupt, dict) and interrupt.get("stage") in OPERATOR_DIALOG_STAGES:
        out["interrupt"] = {"stage": interrupt["stage"], "where": _short(interrupt.get("where"), OPERATOR_INTERRUPT_WHERE),
                            "what": _short(interrupt.get("what"), OPERATOR_INTERRUPT_WHAT)}
    dialog = raw.get("dialog")
    if isinstance(dialog, dict) and isinstance(dialog.get("digest"), str) and _DIGEST.match(dialog["digest"]):
        buttons = [b.strip()[:OPERATOR_DIALOG_BUTTON] for b in (dialog.get("buttons") or [])[:_META_MAX_LIST]
                   if isinstance(b, str) and b.strip()][:OPERATOR_DIALOG_BUTTONS] if isinstance(dialog.get("buttons"), list) else []
        if buttons:
            stage = dialog.get("stage") if dialog.get("stage") in OPERATOR_DIALOG_STAGES else "editing"
            out["dialog"] = {"digest": dialog["digest"], "buttons": buttons, "stage": stage,
                             "title": _short(dialog.get("title"), OPERATOR_DIALOG_TITLE),
                             "text": _short(dialog.get("text"), OPERATOR_DIALOG_TEXT),
                             "doc_type": _short(dialog.get("doc_type"), OPERATOR_DOC_TYPE_MAX)}
    wrote = raw.get(OPERATOR_WROTE_BOOK)
    if isinstance(wrote, str) and wrote.strip():
        out[OPERATOR_WROTE_BOOK] = wrote.strip()[:OPERATOR_PATH_MAX]
    there = raw.get(OPERATOR_WRITTEN_IN)
    if isinstance(there, dict) and all(isinstance(there.get(key), str) and there[key].strip() for key in (OPERATOR_WROTE_BOOK, "docnum")):
        out[OPERATOR_WRITTEN_IN] = {OPERATOR_WROTE_BOOK: there[OPERATOR_WROTE_BOOK].strip()[:OPERATOR_PATH_MAX], "docnum": there["docnum"].strip()[:OPERATOR_DOCNUM_MAX],
                                    **({"unsure": True} if raw.get("maybe_written") is True else {})}   # 要写的那本里也留着没录完的、或读不准
    if out:
        out.update({key: raw[key].strip()[:OPERATOR_ID_MAX] for key in ("batch", "doc") if isinstance(raw.get(key), str) and raw[key].strip()})
    return out


OPERATOR_MASTER_KINDS = ("party", "item")
OPERATOR_CODE_MAX = 40
OPERATOR_NAME_MAX = 140


def _clean_masters(raw: Any) -> List[Dict[str, str]]:
    """代录在 Express 里随单新建的主档（CC 桌面版回执 ``meta.operator.masters``：``[{kind: party / item, code, name?}]``，1.12.x 起）：
    只留对方档与存货两类、带码的，限长限量；别的（``repaired`` 等）不放行。"""
    out: List[Dict[str, str]] = []
    for row in raw[:_META_MAX_LIST] if isinstance(raw, list) else ():
        if not isinstance(row, dict) or row.get("kind") not in OPERATOR_MASTER_KINDS:
            continue
        code = str(row.get("code") or "").strip()[:OPERATOR_CODE_MAX]
        if code:
            out.append({"kind": row["kind"], "code": code,
                        **({"name": str(row["name"]).strip()[:OPERATOR_NAME_MAX]} if str(row.get("name") or "").strip() else {})})
    return out


def written_codes(meta: Any) -> Dict[str, Any]:
    """电脑写这张单实际用的对方码与逐行存货码（产品据此把单上的对方档、随单新建的物料挂上 Express 码，10-24 link_party 修的那件）：
    ``{party_code, line_codes}``。直写回执在顶层（``party_code``；``line_codes`` 由逐行回执拼，带 ``seq``）；代录回执只在
    ``meta.operator.masters`` 里报随单新建的（11-16 验收：代录新建客户 เ001 写成 IV0000030，ERP 客户的码一直空、同步回来另建一条），
    顶层没有的照它补：对方档取第一条 party，存货按 ``{name, code}``（没有序号，产品按品名对行）。已发出去的版本照样认。"""
    meta = meta if isinstance(meta, dict) else {}
    masters = _clean_masters((meta.get(OPERATOR_META) or {}).get("masters") if isinstance(meta.get(OPERATOR_META), dict) else None)
    party = str(meta.get("party_code") or "").strip()[:OPERATOR_CODE_MAX] or next(
        (row["code"] for row in masters if row["kind"] == "party"), "")
    lines = meta.get("line_codes") if isinstance(meta.get("line_codes"), list) and meta.get("line_codes") else [
        {"name": row.get("name", ""), "code": row["code"]} for row in masters if row["kind"] == "item"]
    return {"party_code": party, "line_codes": lines}


def operator_held_by(meta: Any) -> str:
    """存下的回执 meta 里，这张在等哪张单（代录停在半路、Express 留着等人的那张，站点上的单据编号）；没有回空串。"""
    if not isinstance(meta, dict):
        return ""
    return str((clean_operator_meta(meta.get(OPERATOR_META)).get("held") or {}).get("doc") or "")


def operator_partial_docnum(meta: Any) -> str:
    """回执 meta 里代录留下的半截单号（``meta.operator.partial.docnum``，原因 partial_saved）；没有回空。两产品对未完成的单只据此
    多显示这个单号（不加说明、不加按钮）。读的是存下的原始 meta 也照样净化一遍。"""
    if not isinstance(meta, dict):
        return ""
    return str((clean_operator_meta(meta.get(OPERATOR_META)).get("partial") or {}).get("docnum") or "")


def operator_left_docnum(meta: Any) -> str:
    """没录成的这张留在账本里、要人去看的那一张的单号：半截单，或与草稿不符等人核对的那张；没有回空。只给人看，不据它收迟到的回执。"""
    clean = clean_operator_meta(meta.get(OPERATOR_META)) if isinstance(meta, dict) else {}
    return operator_partial_docnum(meta) or clean.get("to_check", "")


def late_partial_success(success: Any, status: Any, stored_meta: Any, docnum: Any) -> bool:
    """迟到的终态能不能收（代录 held，11-14）：这件已经按「未完成」收了回执（``status`` = manual），回执 meta 里记着 Express 留下的
    半截单号；人在 Express 里答完框、单存完后 CC 用同一件的回执补报「已写入」。只收：成功、状态还是未完成、带的单号与记下的半截单号
    一致。别的一律照旧（不是这一件、不是这个单号、要从别的状态改，都不收）。"""
    number = str(docnum or "").strip()
    return success is True and status == "manual" and bool(number) and operator_partial_docnum(stored_meta) == number


def clean_revenue_meta(raw: Any) -> List[Dict[str, str]]:
    """``meta.revenue`` → [{acc, amount}]；不是列表、空、超条数或有一条认不出（科目空 / 超长、金额不是非负数）回空列表。"""
    if not isinstance(raw, list) or not raw or len(raw) > _META_MAX_LIST:
        return []
    out = []
    for item in raw:
        if not isinstance(item, dict):
            return []
        acc = str(item.get("acc") or "").strip()
        try:
            amount = Decimal(str(item.get("amount")))
        except (InvalidOperation, ValueError):
            return []
        if not acc or len(acc) > REVENUE_ACC_MAX or not amount.is_finite() or amount < 0:
            return []
        out.append({"acc": acc, "amount": f"{amount.quantize(Decimal('0.01')):.2f}"})
    return out


def _short(value: Any, limit: int) -> str:
    return str(value).strip()[:limit] if isinstance(value, (str, int)) and not isinstance(value, bool) else ""


def _choice_line(raw: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if type(raw.get("line")) is int and raw["line"] > 0:
        out["line"] = raw["line"]
    for key, limit in _CHOICE_TEXT.items():
        if key in raw and isinstance(raw[key], str):
            out[key] = raw[key].strip()[:limit]
    if isinstance(raw.get("units"), list):
        out["units"] = [{"code": _short(unit.get("code"), 10), "factor": _short(unit.get("factor"), 20),
                         "role": _short(unit.get("role"), 10)}
                        for unit in raw["units"][:_META_MAX_LIST] if isinstance(unit, dict) and _short(unit.get("code"), 10)]
    return out


def clean_choice_meta(raw: Any) -> Dict[str, Any]:
    """``meta.choice`` → 只留认得的码与键（见 :data:`CHOICE_META`）；码不认得回空。"""
    if not isinstance(raw, dict) or raw.get("code") not in GUIDED_CHOICE_CODES:
        return {}
    out: Dict[str, Any] = {"code": raw["code"], **_choice_line(raw)}
    if isinstance(raw.get("unit_table"), list):
        out["unit_table"] = [code for code in (_short(item, 10) for item in raw["unit_table"][:_CHOICE_UNIT_TABLE_MAX]) if code]
    if isinstance(raw.get("cash_account"), str):
        out["cash_account"] = raw["cash_account"].strip()[:REVENUE_ACC_MAX]
    if isinstance(raw.get("lines"), list):
        lines = [line for line in (_choice_line(item) for item in raw["lines"][:_META_MAX_LIST] if isinstance(item, dict)) if line]
        if lines:
            out["lines"] = lines
    return out


# 库存不足回报原文里的一处缺货（CC 桌面版 ``stock_guard.message``：「物料@仓 need 要 have 有[ item 行][ new]」，几处用「, 」隔开；
# 随单新建的物料那一格是品名，可能带空格）
_SHORTAGE_TEXT = re.compile(r"^(?P<item>.+?)@(?P<loc>\S+) need (?P<need>\S+) have (?P<have>\S+)(?: item \S+)?(?P<new> new)?$")


def shortages_in_text(reason: Any) -> List[Dict[str, Any]]:
    """库存不足的原因原文 → [{item, loccod, need, have, new}]（按回报的顺序；认不出的段跳过）。两产品给人看的库存不足明细都从这里取，
    品名带空格的新物料整段保留（12-03 线上：ERP 单据页只显示了「1202C」）。纯函数。"""
    text = str(reason or "")
    body = text.split("): ", 1)[1] if "): " in text else text.split("] ", 1)[-1]
    out = []
    for part in body.split(", "):
        found = _SHORTAGE_TEXT.match(part.strip())
        if found:
            out.append({"item": found["item"].strip(), "loccod": found["loc"], "need": found["need"],
                        "have": found["have"], "new": bool(found["new"])})
    return out


def clean_shortages_meta(raw: Any) -> List[Dict[str, Any]]:
    """``meta.shortages`` → [{stkcod, loccod, need, have, name?, new?, item?}]；不是列表或有一条认不出（没有仓、数量不是数）回空列表。"""
    if not isinstance(raw, list) or not raw or len(raw) > _META_MAX_LIST:
        return []
    out = []
    for item in raw:
        if not isinstance(item, dict):
            return []
        row: Dict[str, Any] = {"stkcod": _short(item.get("stkcod"), 40), "loccod": _short(item.get("loccod"), 10)}
        for key in ("need", "have"):
            try:
                number = Decimal(str(item.get(key)))
            except (InvalidOperation, ValueError):
                return []
            if not number.is_finite():
                return []
            row[key] = _short(str(item.get(key)), 30)
        if not row["loccod"]:
            return []
        if item.get("new") is True:
            row["new"] = True
            row["name"] = _short(item.get("name"), 200)
        if isinstance(item.get("item"), str) and item["item"].strip():
            row["item"] = item["item"].strip()[:5]
        if not (row["stkcod"] or row.get("name")):
            return []
        out.append(row)
    return out


def sanitize_push_meta(raw: Any) -> Dict[str, Any]:
    """净化 Agent 上报的富元数据:只留白名单键、限长限量、布尔归一(防被塞脏 jsonb)。"""
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Any] = {}
    for k in _META_STR_KEYS:
        v = raw.get(k)
        if v is not None and str(v).strip() != "":
            out[k] = str(v).strip()[:200]
    for k in _META_BOOL_KEYS:
        if k in raw:
            out[k] = bool(raw.get(k))
    for k in _META_LIST_KEYS:
        v = raw.get(k)
        if isinstance(v, list):
            out[k] = [str(x).strip()[:60] for x in v[:_META_MAX_LIST] if str(x).strip()]
    # 写完顺手核对（数字会计员第 3 期第 6 条，CC 桌面版 1.8.0 起）：只留 state / fields / party 三个键的白名单
    verify = clean_verify(raw.get("verify"))
    if verify is not None:
        out["verify"] = verify
    notes = raw.get("notes")
    vouchers = notes.get(POS_VOUCHERS) if isinstance(notes, dict) else None
    if isinstance(vouchers, list):
        kept = [str(x).strip()[:60] for x in vouchers[:_META_MAX_LIST] if str(x).strip()]
        if kept:
            out[POS_VOUCHERS] = kept
    cut = address_cut.of(raw)
    if cut:
        out[address_cut.META] = cut
    refs = ref_numbers.of(raw)
    if refs:
        out[ref_numbers.META] = refs
    for rule in (cost_recalc.Done, cost_recalc.Left):   # 跟着重算了成本的旧单、没能重算的存货（12-26）
        found = rule.of(raw)
        if found:
            out[rule.META] = found
    operator = clean_operator_meta(raw.get(OPERATOR_META))
    if operator:
        out[OPERATOR_META] = operator
        if not out.get("party_code"):
            # 代录回执顶层没有对方码：照随单新建的那条补（:func:`written_codes`），读 ``party_code`` 的各处不用分直写 / 代录
            party = written_codes({OPERATOR_META: operator})["party_code"]
            if party:
                out["party_code"] = party
    revenue = clean_revenue_meta(raw.get(REVENUE_META))
    if revenue:
        out[REVENUE_META] = revenue
    choice = clean_choice_meta(raw.get(CHOICE_META))
    if choice:
        out[CHOICE_META] = choice
    shortages = clean_shortages_meta(raw.get(SHORTAGES_META))
    if shortages:
        out[SHORTAGES_META] = shortages
    if raw.get(APPROVAL_META) is True:
        out[APPROVAL_META] = True
    unbalanced = notes.get(EXPRESS_UNBALANCED_META) if isinstance(notes, dict) else None
    if isinstance(unbalanced, list):
        kept = [str(x).strip()[:80] for x in unbalanced[:_META_MAX_LIST] if isinstance(x, str) and x.strip()]
        if kept:
            out[EXPRESS_UNBALANCED_META] = kept
    unmarked = raw.get(GLBAL_UNMARKED_META)
    if isinstance(unmarked, list):
        kept = [str(x).strip()[:80] for x in unmarked[:_META_MAX_LIST] if isinstance(x, str) and x.strip()]
        if kept:
            out[GLBAL_UNMARKED_META] = kept
    return out


def amounts(fields: Dict[str, Any], history: Dict[str, Any]) -> Optional[tuple]:
    """从票面字段确定性求 (base, vat, total)。返回 None = 数不自洽/缺总额(留人工)。

    优先采信票面 税前+税额 自洽;缺 VAT 用 总额−税前;只有总额按 7% 含税反推。
    """
    from pearnly_core.express_rules.push.field_rules import vat_from_inclusive

    total = (
        _d(history.get("total_amount")) or _d(fields.get("total_amount")) or _d(fields.get("total"))
    )
    if total is None or total <= 0:
        return None
    base = _d(fields.get("subtotal"))
    vat = _d(fields.get("vat"))

    if base is not None and vat is not None and base > 0:
        pass
    elif base is not None and base > 0:
        vat = total - base
    elif vat is not None and vat >= 0:
        base = total - vat
    else:
        # 只有总额 → 按 7% 含税反推。
        vat = _q(vat_from_inclusive(total))
        base = total - vat

    base, vat, total = _q(base), _q(vat), _q(total)
    # 小计印的是折扣前的数：小计 − 折扣 + 税 ≈ 总额时，税前额取折后（与识别校验 `sanity.line_sum_mismatch` 同口径）。
    discount = _d(fields.get("discount"))
    if (discount is not None and discount > 0 and abs(base + vat - total) > _BALANCE_TOL
            and abs(base - discount + vat - total) <= _BALANCE_TOL):
        base = _q(base - discount)
    if base <= 0 or vat < 0:
        return None
    if abs(base + vat - total) > _BALANCE_TOL:
        return None
    return base, vat, total
