# -*- coding: utf-8 -*-
"""这张单会怎么写进 Express：写入前给人看的几项，从真正要写的那份写账件里取（12-24，评估 `docs/work/2026-12-23-prewrite-visible-评估.md`）。

ERP 与 Cowork 的写账件同一个形状，所以只有这一份；卡片、LINE、单据页都照它显示，不各算各的。纯函数：不依赖 Frappe、不读库、不做 IO。

**说不准的不给**，不写一个可能错的数：
- 对方、物料没有编码（电脑写的那一刻才按名称找，找不到就新建）：不给编码，也不说「新建」；
- 库存行的科目（电脑按物料的科目组记，销售收入、存货都是）：不给；
- 采购落到账套默认存货科目的（期末盘存制的账套电脑会换成购货科目）：不给；
- 没选过的部门（电脑取单据簿默认）、票面没写的到期日（对方档的账期不在主档里）：不给。
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from pearnly_core.express_rules.push import common, reuse, service_vat
from pearnly_core.express_rules.push.pay_method import CONFIG_KEYS
from pearnly_core.express_rules.push.primitives import _d

CASH, CREDIT = "cash", "credit"
# 单据类型 → 现 / 赊（同 `cowork.push.express.pushed.PAYMENT_OF`）
PAYMENT_OF = {("purchase", "HP"): CASH, ("purchase", "RR"): CREDIT, ("sales", "HS"): CASH, ("sales", "IV"): CREDIT}
SIDES = {"purchase": ("supplier", "reported_suppliers"), "sales": ("customer", "reported_customers")}
SERVICE_VAT = {value: code for code, value in service_vat.OPTIONS.items()}
NAME_MAX = 50  # 写账件里品名留多长（`extract_line_items`）
NO_COST = "none"  # 出库不结转成本（`line_basis` 的 ``cost_choice``）


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _named(reported: Mapping[str, Any], table: str, code: str, key: str = "code") -> Dict[str, str]:
    """``{"code", "name"?}``：编码与账套主档里的名称（没读过主档的只有编码）。"""
    rows = (reported or {}).get(table)
    names = reuse.derived(rows, f"effect:{key}", lambda: {_text(row.get(key)): _text(row.get("name")) for row in rows or () if isinstance(row, Mapping)})
    return {"code": code, **({"name": names[code]} if names.get(code) else {})}


def _whole_account(payload: Mapping[str, Any]) -> str:
    """整张单的科目；采购没人选过、落到账套默认存货科目的回空。"""
    if payload.get("direction") == "purchase" and payload.get("account_source") == common.SRC_DEFAULT:
        return ""
    return _text(payload.get("items_account"))


def _service_basis(payload: Mapping[str, Any], reported: Mapping[str, Any], lines) -> str:
    """服务品税额口径。采购照电脑写的那一刻同一个判法：这家供应商、这本账套的历史一贯就按历史，人选过的只在历史定不了时用
    （`service_vat.basis`）；没有服务行、没有税的不说。销售照写账件带的。"""
    chosen = _text(payload.get(service_vat.PAYLOAD_KEY))
    if payload.get("direction") != "purchase":
        return SERVICE_VAT.get(chosen, "")
    rows = reported.get("reported_suppliers")
    if rows is None or lines and all(_text(item.get("item_mode")) in common.STOCK_ITEM_MODES for item in lines if isinstance(item, Mapping)):
        return ""
    known = reuse.derived(rows, "effect:srv", lambda: {_text(row.get("code")): _text(row.get("srv")) for row in rows if isinstance(row, Mapping)})
    book = reuse.derived(rows, "effect:srv:book", lambda: service_vat.book_verdict(known.values()))
    code = _text((payload.get("supplier") or {}).get("code"))
    return SERVICE_VAT.get(service_vat.basis(has_vat=(_d(payload.get("vat_amount")) or 0) > 0, cash=False, service=True,
                                             supplier=known.get(code, ""), book=book, chosen=chosen) or "", "")


def _line(item: Mapping[str, Any], payload: Mapping[str, Any], reported: Mapping[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"name": _text(item.get("name"))}
    stock = _text(item.get("item_mode")) in common.STOCK_ITEM_MODES
    if _text(item.get("code")):
        out["item"] = _named(reported, "reported_products", _text(item["code"]))
    if not stock:
        account = _text(item.get("account")) or _whole_account(payload)
        if account and _text(item.get("item_mode")) == common.ITEM_MODE_DIRECT:
            out["account"] = _named(reported, "reported_accounts", account)
    elif _text(item.get("cost_choice")) == NO_COST:
        out["no_cost"] = True
    return out


def effect(payload: Any, reported: Optional[Mapping[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """写账件 → ``{direction, payment, pay_method?, party?, vat_expensed?, service_vat?, department?, due_date_be?, accounts?, lines}``；不是采购 / 销售的
    普通单（收银日汇总、退货、MR.ERP）回 ``None``。``reported``：账套主档（``reported_*``），只用来带名称。``lines`` 与写账件的明细同序，
    每行 ``{name, item?, account?, no_cost?}``，说不准的只有品名；``accounts`` 是整张单都记同一个科目时的那一个（这时行上不重复给）。"""
    payload = payload if isinstance(payload, Mapping) else {}
    direction = _text(payload.get("direction"))
    payment = PAYMENT_OF.get((direction, _text(payload.get("doctype")).upper()))
    if not payment or payload.get("pos") or payload.get("refund"):
        return None
    reported = reported or {}
    out: Dict[str, Any] = {"direction": direction, "payment": payment}
    method = payload.get("pay_method")
    if isinstance(method, Mapping) and _text(method.get("prefix")):
        out["pay_method"] = _named(reported, CONFIG_KEYS[direction], _text(method["prefix"]), "prefix")
    side, table = SIDES[direction]
    party = payload.get(side) if isinstance(payload.get(side), Mapping) else {}
    if _text(party.get("code")) and not party.get(f"{side}_new"):
        out["party"] = _named(reported, table, _text(party["code"]))
    expensed = _d(payload.get("vat_capitalized")) if payload.get("doc_lane") == "expense" else 0
    if expensed and expensed > 0:
        out["vat_expensed"] = _text(payload["vat_capitalized"])
    basis = _service_basis(payload, reported, payload.get("items") or ()) if payment == CREDIT else ""
    if basis:
        out["service_vat"] = basis
    if _text(payload.get("depcod")):
        out["department"] = _named(reported, "reported_departments", _text(payload["depcod"]))
    if payment == CREDIT and _text(payload.get("due_date_be")):
        out["due_date_be"] = _text(payload["due_date_be"])
    lines = [_line(item, payload, reported) if isinstance(item, Mapping) else {} for item in payload.get("items") or ()]
    accounts = {line["account"]["code"]: line["account"] for line in lines if line.get("account")}
    if len(accounts) == 1 and all(line.get("account") for line in lines):
        out["account"] = next(iter(accounts.values()))
        lines = [{key: value for key, value in line.items() if key != "account"} for line in lines]
    elif not lines and _whole_account(payload):
        out["account"] = _named(reported, "reported_accounts", _whole_account(payload))  # 没有明细的票：整张记一行这个科目
    out["lines"] = lines
    return out


def operated(found: Mapping[str, Any]) -> Dict[str, Any]:
    """代录时说得准的那几项：科目、成本由 Express 自己按主档记，不给；选了付款方式的代录还不会选，付款也不给。"""
    out = {key: value for key, value in found.items() if key in ("direction", "party", "department") or key == "payment" and not found.get("pay_method")}
    return {**out, "lines": [{key: line[key] for key in ("name", "item") if key in line} for line in found.get("lines") or ()]}


def _squeezed(value: Any) -> str:
    """品名按写账件同样的截短与净化再比：票面的品名可以比写账件里的长、带账套存不下的字。"""
    return "".join(common.thai_dbf_safe(_text(value)[:NAME_MAX]).split()).casefold()


def _shown(found: Mapping[str, Any]) -> str:
    code, name = _text(found.get("code")), _text(found.get("name"))
    return " · ".join(part for part in (code, "" if name == code else name) if part)


def rows(found: Optional[Mapping[str, Any]], direction: str, translate, printed=None) -> Dict[str, Any]:
    """:func:`effect` 的结果 → 页面与卡片直接显示的 ``{"head": [{key, label, value}], "lines": [文字…]}``（``translate`` 按本轮语言翻）。
    ``printed``：画面上各行的品名。写账件会丢掉空行、折扣行，对不齐就挂错行：行数相同、那一行品名也相同的才给，没传的一律不给行。"""
    if not found:
        return {}
    head: List[Dict[str, str]] = []

    def add(key: str, label: str, value: str) -> None:
        if value:
            head.append({"key": key, "label": str(translate(label)), "value": value})

    if found.get("payment"):
        add("payment", "guide.q.payment", _shown(found["pay_method"]) if found.get("pay_method")
            else str(translate(f"guide.option.payment.{found['payment']}")))
    if found.get("party"):
        add("party", "guide.q.supplier" if direction == "purchase" else "guide.q.customer", _shown(found["party"]))
    if found.get("vat_expensed"):
        add("vat_expensed", "guide.effect.vat_expensed", f"{_d(found['vat_expensed']):,.2f}")
    if found.get("account"):
        add("account", "guide.q.account", _shown(found["account"]))
    if found.get("service_vat"):
        add("service_vat", "guide.q.service_vat", str(translate(f"guide.option.service_vat.{found['service_vat']}")))
    if found.get("department"):
        add("department", "guide.q.department", _shown(found["department"]))
    lines, written = [], list(found.get("lines") or ())
    printed = [_squeezed(name) for name in printed or ()]
    for index, line in enumerate(written if len(written) == len(printed) else ()):
        if _squeezed(line.get("name")) != printed[index]:
            lines.append("")
            continue
        parts = [_shown(line[key]) for key in ("item", "account") if line.get(key)]
        if line.get("no_cost"):
            parts.append(f"{translate('guide.q.cost_basis')} · {translate('guide.option.cost_basis.none')}")
        lines.append(" · ".join(parts))
    return {"head": head, **({"lines": lines} if any(lines) else {})}


__all__ = ["effect", "operated", "rows"]
