"""开始前按行问的两件事（12-22 主会话定范围）：已有物料的票面单位对不上、出库没有成本。纯计算，不连库；由 `choices.resolve` 调。

判法全在 `book_questions`（与 CC 桌面版写单时同一判法），这里只管：哪几行要问、答案按什么键记、记过的怎么用。

- **单位**：行对到已有物料，票面单位不是它的任何一个单位、来源也没带换算 → 选它的一个单位，或「填换算」（两个方向都写明谁等于几个谁）。
  不预选。按「账套 × 方向 × 物料 × 票面单位」记住。新物料的单位是另一题（`choices._new_item_units`）。
- **出库成本**：销货行没有成本基础（新物料；结存 ≤ 0 又没有标准成本）→ 不结转 / 填单位成本。不预选，只管这一张（归类键带单据）。
  账套或物料不许负库存的不问：那张单本来就写不进。
- **只在调用方说可以问时才问**（``asking``：CC 对话里开始前判定）；答过的写单时照用，没答的照旧写，不新增停下。行上带
  :data:`ASK` 的单位题除外：哪个入口都问，资料不够、出不了题的回 :data:`UNREAD`，由调用方停下（12-30 D-276）。
- 存货题还没答的行：成本题带 ``when``（答「新建」才成立）；答成已有物料的，两题都带「答的就是这一件」，换选别的就不成立。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional

from pearnly_core.express_rules.push import book_questions as rules, pack_lines

UNIT, COST = rules.UNIT, rules.COST
ASK = "ask_unit"  # 行上的记号：来源的换算作废了，单位认不出时电脑会照数写（2 打写成 2 个），所以不分入口都要问
KNOWN = "known"  # :data:`ASK` 的值：来源的换算没作废，只是哪个入口都要问（用户 12-30）
UNREAD = "unit_unread"
FRESH = "fresh_units"  # 随单新建的行（:data:`apply` 的键）：电脑建档时不看换算率，一律换成库存单位的数量
NEW_ITEM = "new:"  # 单位题归类键里代替物料码：同名几行都新建、单位不同的那一题（`choices._second_units`），后面是规范品名，只能填换算
COST_OFF, COST_ASK = "", "ask"  # 出库成本：不碰（代录、收银）/ 问（写单时用答过的）


def unit_text(line: Mapping[str, Any]) -> str:
    """行上的单位文字，与载荷同一截法（`common.extract_line_items`）。"""
    return str(line.get("unit") or line.get("uom") or "").strip()[:10]


def line_key(code, name: str) -> str:
    """定下的值对回载荷行：行带 Express 码的按码（同名几件各管各的），没带的按规范品名（CC 桌面版照名找）。"""
    return f"code:{code}" if code else name


def unit_key(line: str, unit: str) -> str:
    """单位再加上票面单位（同一件不同单位的行各管各的）。``line``：:func:`line_key`。"""
    return f"{line}|{rules.norm(unit)}"


def cost_prefix(document) -> str:
    """出库成本答案的归类键前半：只管这一张（``document``：收单记录名，提交后是单据自己的记号）。"""
    return f"cost|{document}|"


class QuantityUnfit(ValueError):
    """按人填的换算换成库存单位后，小数多到 Express 存不下（1 个 ÷ 12）：这张不写，由人改单位或数量。内容是停下原因
    （`book_questions.unfit_reason`：哪一行、哪个数）。"""


def _unit_options(facts, product, unit: str) -> List[Dict[str, Any]]:
    names = {row["code"]: row["name"] or row["short"] for row in facts.get("units") or []}
    out, seen = [], set()
    for row in rules.item_units(product):
        if row["code"] in seen:
            continue  # 包装单位与库存单位同码：电脑按库存单位写，只列一个
        seen.add(row["code"])
        name = names.get(row["code"]) or row["code"]
        out.append({"code": row["code"], "name": name if row["factor"] in ("0", "1") else f"{name} × {row['factor']}"})
    return [*out, *rules.conversion_options(unit, _stock_unit(facts, product))]


def same_named(facts, line, label: str, direction: str = "") -> Optional[Dict[str, Any]]:
    """答了「新建」的行，电脑写单时照名先找：账本里已有同名的就写进那一件、不再新建（几件同名：卖的有存货的优先，进的取第一件，同
    CC ``product_master``）。带 :data:`ASK` 的行按那一件问单位；别的行照旧当新建。"""
    from pearnly_core.express_rules.push import common  # 它经 `written_check` 引 `choices`，`choices` 引这里

    if not facts or not line.get(ASK):
        return None
    name = common.thai_dbf_safe(label)
    if direction == "purchase":
        return next((facts["products"][code] for code in facts["by_name"].get(rules.norm(name), ())), None)
    return rules._found(facts, {"name": name})[0]


def unit_answer(facts, subject: str, value: str) -> Optional[str]:
    """人对「已有物料按哪个单位记」的答案（归类键 ``[账套|]unit|方向|物料码|票面单位``）→ 存的值；不合这件物料的选项回空串。
    不是这一题的归类键（新物料的单位，键是存货题那一个）回 None，由调用方照单位表核。"""
    parts = str(subject or "").split("|")
    at = next((index for index in range(min(2, len(parts))) if parts[index] == UNIT and parts[index + 1:index + 2] in (["sales"], ["purchase"])), None)
    if at is None or len(parts) < at + 4:
        return None
    product = ((facts or {}).get("products") or {}).get(parts[at + 2])
    code, sep, number = str(value or "").strip().partition(":")
    kept = f"{code}:{rules._num(rules._dec(number))}" if sep else code
    if parts[at + 2].startswith(NEW_ITEM):
        return kept if sep and not rules.answer_problem({"options": rules.conversion_options(parts[at + 3], "")}, kept) else ""
    if product is None:
        return ""
    return "" if rules.answer_problem({"options": _unit_options(facts, product, parts[at + 3])}, kept) else kept


def _stock_unit(facts, product) -> str:
    """这件物料库存单位的名称；新物料的单位还没定，回空。"""
    code = product["unit"] if product else ""
    return next((row["name"] or row["short"] or code for row in facts.get("units") or [] if row["code"] == code), code)


def _no_negative(facts, product, ticked: bool) -> bool:
    """确知这一行会因负库存写不进（同 `book_questions.shortages` 的规则）；资料不全回 False（照问，多问无害）。"""
    flag = product["negallow"] if product else ("Y" if ticked else "")
    if flag == "Y":
        return False
    return flag == "N" or rules._negative_allowed_book(facts["settings"]) is False


def decide(rows: Iterable[tuple], *, facts: Optional[Mapping[str, Any]], direction: str, picked: Mapping[str, str],
           item_asked: Iterable[str], allowed: Mapping[str, str], subject_of: Callable, norm_of: Callable, chosen: Callable,
           used: Callable, needed: List[Dict[str, Any]], asking: bool, cost: str, document: str, book: str, new: str) -> Dict[str, Any]:
    """→ 放进 ``applied`` 的 ``{"line_units"?, "costs"?}``，要问的加进 ``needed``。``rows``：``[(行, 过账类型)]``；``picked``：存货
    对照 ``{规范品名: 存货码 / 新建}``；``item_asked``：这一轮还在问的存货题的归类键；``allowed``：新物料勾了允许负库存的。"""
    if not facts or not facts.get("has_products"):
        return {}
    units: Dict[str, str] = {}
    bases: Dict[str, str] = {}  # 填「1 库存单位 = 几票面单位」的行：换成哪个库存单位交
    costs: Dict[str, str] = {}
    asked, done, unread = set(item_asked), set(), False
    for line, kind in rows:
        label = str(line.get("name") or "").strip()[:50]
        norm, key = norm_of(label), subject_of(label)
        if kind != "stock" or not (norm or line.get(ASK) and line.get("code")):
            continue
        own = str(line.get("code") or "").strip()
        choice = "" if own else str(picked.get(norm) or "").strip()
        waiting = not own and key in asked
        if waiting or choice == new:
            product, sure = (None if waiting else same_named(facts, line, label, direction)), True
        else:
            product, sure = rules._found(facts, {"code": own or choice, "name": label})
        text = unit_text(line)
        # 单位表没读回：对到已有物料的（答「新建」而有同名的也算）出不了题。真正新建的不停；编码在这本里是非库存品的照旧交电脑核
        if line.get(ASK) and text and not (waiting or rules._has_factor(line) or facts.get("units")) and (product or not sure):
            # :data:`KNOWN` 的行只在看得出对不上时停：账本那件报了单位、单位表却没有。物料没报单位的（老资料）判不了，照旧
            if line[ASK] != KNOWN or product and product["unit"]:
                unread = unread or not (product and rules.same_unit(text, product["unit"]))
        if not sure:
            continue  # 码不在这份资料里：交电脑照旧核
        when = {"when": {"kind": "item", "subject": key, "value": choice or new}} if choice or waiting else {}
        at = line_key(own or (choice if choice != new else ""), norm)
        if product and text and facts.get("units") and not rules._has_factor(line):
            options = _unit_options(facts, product, text)
            code = rules.resolve_unit(facts, text)
            subject = "|".join(part for part in (book, rules.unit_subject(direction, {"key": product["code"], "name": label, "unit": text})) if part)
            # 包装单位没填倍数（0 / 1）的，电脑不当它是包装、照数写：带记号的行照样问
            known = {row["code"] for row in rules.item_units(product) if not line.get(ASK) or row["role"] == "stock" or row["factor"] not in ("0", "1")}
            if line.get(ASK):  # 没填倍数的包装也不给选：选了照样按 1 写
                options = [row for row in options if row.get("entry") or row["code"] in known]
            if code not in known:
                value = chosen(UNIT, subject)
                if value and not rules.answer_problem({"options": options}, value):
                    units[unit_key(at, text)] = value  # 同一件的每一行都记上，只是不重复出题
                    if value.startswith((rules.PER + ":", rules.FACTOR_PREFIX)):
                        bases[unit_key(at, text)] = product["unit"]
                    used(UNIT, subject)
                elif (asking or line.get(ASK) and (line[ASK] != KNOWN or product["unit"])) and (UNIT, subject) not in done:
                    done.add((UNIT, subject))
                    needed.append({"kind": UNIT, "subject": subject, "label": label, "current": "", "options": options, "existing": True, **when})
        if direction != "sales" or cost == COST_OFF:
            continue
        if product and (product["balance"] > 0 or (product["std_cost"] or 0) > 0):
            continue
        if _no_negative(facts, product, not product and allowed.get(norm) == "Y"):
            continue
        subject = f"{cost_prefix(document)}{norm}|{product['code'] if product else new}"
        per = _stock_unit(facts, product)  # 填的是每个库存单位的成本：写在选项旁，按箱卖的不会填成一箱的
        options = [{"code": rules.COST_NONE}, {"code": rules.COST_GIVEN, "entry": dict(rules.NUMBER_ENTRY), **({"note": f"/ {per}"} if per else {})}]
        value = chosen(COST, subject)
        if value and not waiting and not rules.answer_problem({"options": options}, value):
            costs[at] = value
            used(COST, subject)
        elif asking and cost == COST_ASK and (COST, subject) not in done:
            done.add((COST, subject))
            needed.append({"kind": COST, "subject": subject, "label": label, "current": "", "options": options, **when})
    return {**({"line_units": units} if units else {}), **({"unit_bases": bases} if bases else {}), **({"costs": costs} if costs else {}),
            **({UNREAD: True} if unread else {})}


def apply(items: Iterable[Dict[str, Any]], applied: Mapping[str, Any], norm_of: Callable, stock_modes: Iterable[str]) -> None:
    """把定下的写进载荷行：单位 → ``unit_code`` 或 ``factor``；成本 → ``cost_choice`` / ``cost``（只给销货出库行）。填的是「1 库存单位 = 几票面
    单位」的一律换成库存单位的数量、单价照行金额反推：代录照数量输入、不看换算率，换算率也多半除不尽。换成的数 Express 放不下的抛
    :class:`QuantityUnfit`（填「1 票面单位 = 几库存单位」的，电脑换出来的数也一样核）。"""
    units, bases, costs = applied.get("line_units") or {}, applied.get("unit_bases") or {}, applied.get("costs") or {}
    for row, item in enumerate(items or () if units or costs else (), start=1):
        if str(item.get("item_mode") or "") not in stock_modes:
            continue
        at = line_key(str(item.get("code") or "").strip(), norm_of(item.get("name")))
        packed = {} if item.get("code") else pack_lines.of(item)
        if packed and unit_key(at, str(packed["unit"])[:10]) in (applied.get(FRESH) or ()):   # 来源定好包装的新物料：先换成它的基本单位，再照人填的换
            base = pack_lines.in_base(item, str(packed["unit"])[:10], packed["factor"])
            item.clear()
            item.update(base)
        key = unit_key(at, str(item.get("unit") or ""))
        code, _sep, number = str(units.get(key) or "").partition(":")
        if code in (rules.PER, rules.FACTOR) and not item.get("factor"):
            factor = rules.as_decimal(rules.told_factor(units[key]))
            converted = pack_lines.in_base(item, bases.get(key) or "", factor)
            if not rules.storable(rules._dec(converted["qty"])):
                raise QuantityUnfit(rules.unfit_reason(rules.UNFIT, row, item.get("qty"), item.get("unit"), converted["qty"], converted["unit"], item.get("name")))
            if code == rules.PER or not rules.storable(factor) or key in (applied.get(FRESH) or ()):
                item.clear()
                item.update(converted)
            else:
                item["factor"] = number
                if rules._has_factor(item):  # 人按这件答的换算：交单前不再按 ERP 那件的改（`ticket_units.in_base_units`）
                    item[rules.BASE_UNIT] = bases.get(key) or ""
        elif code and not item.get("factor"):
            item["unit_code"] = code
        code, _sep, number = str(costs.get(at) or "").partition(":")
        if code and item.get("item_mode") == rules.STOCK_OUT:
            item.update({"cost_choice": code, **({"cost": number} if code == rules.COST_GIVEN else {})})


__all__ = ["ASK", "COST", "COST_ASK", "COST_OFF", "FRESH", "KNOWN", "NEW_ITEM", "QuantityUnfit", "UNIT", "UNREAD", "apply", "cost_prefix", "decide", "line_key", "same_named", "unit_answer", "unit_key", "unit_text"]
