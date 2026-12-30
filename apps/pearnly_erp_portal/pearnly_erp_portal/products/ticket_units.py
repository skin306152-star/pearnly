"""票面单位与 ERP 物料单位对不上时怎么办（D-38 / D-39，12-23）。程序不换算、不猜：人答过就照答的，没答过就问 / 拒。

- 已有物料、票面单位不是它的单位：收单自己出一题（`express.operator.intake_items`），选项是这件物料的各单位加两个方向的「填换算」
  （「1 กล่อง = ? ชิ้น」「1 ชิ้น = ? กล่อง」，由人填；原来不写方向，24 个按箱记的填 12 记成了 288 箱，D-97），按「物料 × 票面单位」记在公司的
  选择里（类别 ``unit``）。选了单位 = 按那个单位记、数量照票面；
  填了换算 = 单据行仍写票面单位，ERP 出入库与写账件都按它算（:func:`factor_of`）。
- 公司名下有几本账套的，答案还分「这件物料在要写的那本里按什么单位」（:func:`_where`，12-29 D-267）：在按个记的那本里答的「个」怎么记，换到按箱记的
  那本不能照用（票面 1 个写成了 1 箱）。各本单位都一样的（新年度整本复制）不重问，以前没分的答案也照用；不一样的，以前的不算，重新问。
- 随单自动建的物料：票面没写单位时，数据库给 ``base_unit`` 补了默认值，那不是谁写的。单位是谁给的凭来源记，不凭数值认（主会话 12-23）：
  · 单据行的「单位」空着 = 票面没写（:func:`line_unit` 不把默认单位抄上去）；物料的「单位」空着 = 没人写过；
  · 票面后来真写了那个默认单位的，当场记到物料的「单位」上，从此就是有人写过的；
  · 写账当作没写，用人选的单位，没选过就停下问；人选的写回物料与那一行。
  这以前提交的单，行上已抄了默认单位、分不清：物料的「单位」仍空着的一律当没写，多问一次，不猜（:func:`unstated`）。
"""
from decimal import Decimal

import frappe

from pearnly_core.express_rules.push import book_questions as unit_rules, desktop_units, pack_lines

PRODUCT = "ERP Product"
KIND = unit_rules.UNIT
PREFIX = "own|unit|"
VALUE_MAX = 60
SOURCE, OWN = "source", "erp"  # 单位表那一行是谁定的：ERP 里定的，账本没有，同步时留着；空 = 从账本来的（:func:`kept_packs`）
READ = "unit_read"  # 收单行上的记号：单位是票面读来的（不是物料带出来的默认值），提交时用完即去，不存


def default_unit() -> str:
    """数据库给「基本单位」补的默认值。"""
    field = frappe.get_meta(PRODUCT).get_field("base_unit")
    return str(getattr(field, "default", None) or "").strip()


def unstated(product, unit="") -> bool:
    """这件物料的单位没人写过：没有 Express 码、「单位」空着、基本单位还是系统默认的那个，行上的单位（``unit``）也只是抄了它。"""
    product = product or {}
    base, unit = str(product.get("base_unit") or "").strip(), str(unit or "").strip()
    return not product.get("express_code") and not str(product.get("unit") or "").strip() \
        and unit in ("", base) and (not base or base == default_unit())


def _ledger(company) -> bool:
    """这家公司接着账本（写账前会问单位）。没接的没有人来问，行上照旧显示物料的单位。"""
    row = frappe.db.get_value("ERP Company", company, ["express_enabled", "mrerp_enabled"], as_dict=True) if company else None
    return bool(row and (row.express_enabled or row.mrerp_enabled))


def line_unit(product_doc, unit, company, *, written=False):
    """提交时明细行写什么单位。写了的照写；没写的用物料的单位，物料的单位也没人写过、公司又接着账本时留空，等人选。
    ``written``：这个单位确实是票面 / 人写的（收单带 :data:`READ`，或行上没选物料）——写的正是没人写过的那个默认单位时记到物料上，
    从此算有人写过。网页选物料时单位框是带出来的默认值，不算写过。"""
    from pearnly_erp_portal.masters.selection import own_unit

    known = {"express_code": getattr(product_doc, "express_code", None), "unit": product_doc.unit, "base_unit": product_doc.base_unit}
    if str(unit or "").strip():
        unit = own_unit(product_doc, unit) if written else unit  # 「pcs」也是写了「ชิ้น」
        if written and unstated(known, unit) and unstated(frappe.db.get_value(
                PRODUCT, product_doc.name, ["express_code", "unit", "base_unit"], as_dict=True, for_update=True), unit):
            # 锁住重读仍没人写过才记：同时有人在别的单上选了单位（`express.push.adopt_units`）的不盖
            frappe.db.set_value(PRODUCT, product_doc.name, "unit", str(unit).strip(), update_modified=False)
        return unit
    if unstated(known) and _ledger(company):
        return ""
    return own_unit(product_doc, unit)


def mark_written(rows) -> None:
    """还没对到物料、写着单位的行：单位是票面 / 人写的。按记忆补上物料（`products.line_memory.fill`）之前记，补了就分不清是不是带出来的。"""
    for row in rows or []:
        if row.get("unit") and not row.get("product"):
            row[READ] = 1


def former_base(product, unit, document=None) -> bool:
    """系统默认的那个单位，这件物料以前按 1 个过过账（人选单位之前的单）：选的单位说的就是同一个数量，旧单写账照 1 算。
    ``document``：只看这张单自己过的账——别的单以前按 1 过过，不说明这张单上写着的这个单位也是 1（新单写 24 ชิ้น 曾被记成 24 กล่อง，12-24）。"""
    return bool(product and unit and unit == default_unit()
                and not frappe.db.exists("ERP Product Unit", {"parenttype": PRODUCT, "parent": product, "unit_name": unit})
                and frappe.db.exists("ERP Stock Movement", {"product": product, "unit": unit, "factor": 1,
                                                               **({"ref_id": document} if document else {})}))


def sent_unit(product, unit, name=None, document=None) -> str:
    """写账件里这一行的单位：没人写过的给空（要人选），没写而物料的单位有人写过的用物料的。``name``：物料——以前提交的单行上抄着
    默认单位，后来别的单替这件物料选了单位：这一行也用选的（:func:`former_base`）。
    ``document``：这张单的名字；不给是几张已过账的小票合起来的行（收银日汇总）。"""
    product, unit = product or {}, str(unit or "").strip()
    if unstated(product, unit):
        # 定过包装换算（1 กล่อง = 12）就是认了这个基本单位：没写单位的行按它交，不再问（同一张单另一行已按它换好，12-23 D-61）
        packed = name and frappe.db.exists("ERP Product Unit", {"parenttype": PRODUCT, "parent": name})
        return str(product.get("base_unit") or "").strip() if packed else ""
    base, sale = (str(product.get(key) or "").strip() for key in ("base_unit", "unit"))
    if unit and unit not in (base, sale) and former_base(name, unit, document):
        return base or sale
    return unit or base or sale


def spelled(units, unit) -> str:
    """票面单位是这几个单位里某一个的另一种写法 → 那一个；不是回空。"""
    return next((name for name in units if unit_rules.same_unit(name, unit)), "")


def subject(product, unit, base) -> str:
    """归类键带上物料的基本单位：填的换算是「几个基本单位」，基本单位改了旧答案就不算，重新问。答案记在哪一本名下见 :func:`answer_of`。"""
    return f"{PREFIX}{product}|{unit_rules.norm(unit)}|{unit_rules.norm(base)}"


def new_subject(description, unit, base) -> str:
    """同一张票上同名的两行、单位不同、都答了「新建」：第二行的换算在那件物料建出来以前就要问（12-30）。键里用品名代替物料，建成以后照名找得回
    （:func:`answer_of`、:func:`factor_of`）。"""
    from pearnly_core.express_rules.push.choices import item_norm

    return subject("new:" + item_norm(str(description or "")[:50]), unit, base)


def new_factor(company, description, unit, base, book):
    """:func:`new_subject` 那一题答过的换算（1 票面单位 = 几个 ``base``）；没答过回 None。"""
    from pearnly_erp_portal.express import choices

    told = unit_rules.told_factor(choices.chosen(company, KIND, new_subject(description, unit, base), book))
    return unit_rules.as_decimal(told) if told else None


def _new_subject_of(product, unit, base) -> str:
    return new_subject(frappe.db.get_value(PRODUCT, product, "product_name"), unit, base)


def allowed(company, product_doc, unit, day=None, session_id="") -> list:
    """能直接选「按这个单位记」的单位。票面写的正是要写的那本里这件物料的单位、与 ERP 的不同，或那本里认不出是哪一件（名称不同、有几件同名）：
    只能填换算——选了 ERP 的单位可能就是把 1 个当 1 箱。"""
    from pearnly_erp_portal.express import book_codes
    from pearnly_erp_portal.masters.selection import units_of

    here = book_codes.unit_in(company, day, product_doc.name, session_id)
    if here is None or here and not (unit_rules.same_unit(here, unit) and not unit_rules.same_unit(here, base_of(product_doc))):
        return units_of(product_doc)
    return []


def base_of(product) -> str:
    """物料的基本单位（没有回售卖单位，同 `inventory.stock.resolve_factor`）。``product``：文档或取出的那一行。"""
    return str(getattr(product, "base_unit", None) or getattr(product, "unit", None) or "").strip()


def options(units, unit="", base="") -> list:
    """这件物料的各单位 + 两个方向的「填换算」（同写账规则的单位题 `line_basis`）。``unit``：票面单位；``base``：物料的基本单位。"""
    return [*({"code": name, "name": name} for name in units), *unit_rules.conversion_options(unit, base)]


def problem(units, value) -> str:
    """答案能不能收。填的数超过 4 位小数的不收：Express 换算率那一栏只存 4 位（D-48），收了就和账本对不上。"""
    found = unit_rules.answer_problem({"options": options(units)}, value) or ("too_long" if len(str(value)) > VALUE_MAX else "")
    _code, sep, number = str(value or "").strip().partition(":")
    if not found and sep and not unit_rules.storable(Decimal(number.strip())):
        return "entry_out_of_range"
    return found


def answer_of(company, product, unit, base, day=None, session_id="") -> str:
    """这家公司在这张单（``day`` 单据日期、``session_id`` 收单那段对话）要写的那本账套里，对这件物料、这个票面单位答过的（单位名，或
    ``factor:<几个基本单位>`` / ``per:<1 个基本单位 = 几个票面单位>``）；没答过回空。"""
    from pearnly_erp_portal.express import book_match

    if not company or not product or not str(unit or "").strip():
        return ""
    return _answer_in(company, product, unit, base, book_match.answer_key(company, day, session_id))


def _answer_in(company, product, unit, base, book) -> str:
    want = (product, unit, base)
    return _answers_in(company, [want], book).get(want, "")


def _items(products, fields) -> dict:
    names = list(dict.fromkeys(products))
    rows = frappe.get_all(PRODUCT, filters={"name": ["in", names]}, fields=["name", *fields], order_by=None, limit_page_length=len(names)) if names else []
    return {row["name"]: row for row in rows}


def _answers_in(company, wants, book) -> dict:
    """``{(物料, 票面单位, 基本单位): 答过的}``，没答过的不在里面。一张单几百行一起找，查库的次数不随行数变（12-31）。先后：

    1. 这件物料自己名下的（:func:`subject`）、建出来以前按品名答的（:func:`new_subject`）：什么答案都算；以下只取填的换算；
    2. 提交前弹窗、写账那一步对「同名两行、单位不同的新物料」问的那一题（`choices._other_units`，键里是品名）；
    3. 换现用账套时另建、停用过的同名的那几条（同一件货、同一个库存单位），在这一本里答过的；
    4. 写账那一步对账本里同一件答过的（:func:`_ledger_answers`）。"""
    from pearnly_core.desk import equal_rows
    from pearnly_core.express_rules.push import line_basis
    from pearnly_core.express_rules.push.choices import item_norm
    from pearnly_erp_portal.express import choices
    from pearnly_erp_portal.masters import access as master_access

    found, wants = {}, list(dict.fromkeys(wants))

    def left() -> list:
        return [want for want in wants if want not in found]

    def take(keys, any_value=False) -> None:
        """``keys``：``{(物料, 票面单位, 基本单位): [归类键, …]}``，前面的优先。"""
        told = choices.chosen_each(company, KIND, [key for mine in keys.values() for key in mine], book)
        for want, mine in keys.items():
            value = next((told[key] for key in mine if told.get(key) and (any_value or unit_rules.told_factor(told[key]))), "")
            if value:
                found[want] = value

    take({want: [subject(*want)] for want in wants}, any_value=True)
    if not left():
        return found
    items = _items([want[0] for want in left()], ["product_name", "express_code", master_access.OWNER])
    name_of = lambda product: str((items.get(product) or {}).get("product_name") or "")  # noqa: E731
    take({(product, unit, base): [new_subject(name_of(product), unit, base)] for product, unit, base in left()}, any_value=True)
    if not book:
        return found
    norms = {want: item_norm(name_of(want[0])[:50]) for want in left()}
    take({want: ["|".join((book, unit_rules.unit_subject(direction, {"key": line_basis.NEW_ITEM + norm, "name": norm, "unit": want[1]}))) for direction in ("purchase", "sales")]
          for want, norm in norms.items() if norm})
    owned = [want for want in left() if (items.get(want[0]) or {}).get(master_access.OWNER)]
    alike = equal_rows.many(PRODUCT, "product_name", [name_of(want[0]) for want in owned], {master_access.OWNER: company})
    take({(product, unit, base): [subject(row["name"], unit, base) for row in alike.get(name_of(product), ()) if row["name"] != product] for product, unit, base in owned})
    _ledger_answers(company, left(), items, book, found, take)
    return found


def own_pack(row, unit, data) -> str:
    """账本这一行自己的包装 1 ``unit`` = 几个库存单位；不是它的包装、没填倍数的回空。"""
    from pearnly_erp_portal.express import contracts

    names = contracts.unit_names(data)
    for role in ("sale", "purchase", "count"):
        code, factor = str(row.get(role + "_unit") or "").strip(), contracts.d(row.get(role + "_factor"))
        if code and factor not in (0, 1) and any(unit_rules.same_unit(unit, name) for name in (code, names.get(code) or code)):
            return format(factor.normalize(), "f")
    return ""


def _ledger_answers(company, wants, items, book, found, take) -> None:
    """写账那一步对同一件答过的换算（`line_basis`：「账套 × 方向 × 编码 × 票面单位」）：网页没认出叫法、写账时才答是哪一件的，答的就是账本里那件，
    下一张不再问。那本里的库存单位与 ERP 这件相同才能照用；只取填的换算，「按某个单位记」存的是账本的单位码，不照用。
    ``found``、``take``：:func:`_answers_in` 的，找到的记进 ``found``。"""
    from pearnly_core.mrerp import item_units
    from pearnly_erp_portal.express import book_codes, choices, facts, item_codes

    told = choices.chosen_each(company, "item", [item_codes.subject(want[0]) for want in wants], book)
    codes = {want: code for want in wants if (code := told.get(item_codes.subject(want[0])) or (items.get(want[0]) or {}).get("express_code"))}
    take({want: [item_units.subject(code, want[1], item_units.uniform(want[2]))] for want, code in codes.items()})   # 账本是 MR.ERP 的：同一题在那边的键
    open_ = {want: code for want, code in codes.items() if want not in found}
    data = facts.load(book) if open_ else None
    if not data:
        return
    rows, keys = book_codes.stock_rows(data), {}
    for want, code in open_.items():
        row = rows.get(code)
        if not row or not book_codes.same_base(want[2], row, data):
            continue
        known = own_pack(row, want[1], data)   # 那本里这件自己的包装
        if known:
            found[want] = f"factor:{known}"
        else:
            keys[want] = ["|".join((book, unit_rules.unit_subject(direction, {"key": code, "name": "", "unit": want[1]}))) for direction in ("purchase", "sales")]
    take(keys)


def factor_of(company, product, unit, base, day=None):
    """人填的换算（1 票面单位 = 几个基本单位）；没填过回 None。过账、写账取数用：先看这张单要写的那本里答的；那本里没答过的，用别的那本里最近填的
    ——换算说的是 ERP 这件物料自己的单位，与写进哪本无关，这里又没有地方再问（改已入账的单、网页改日期落到另一本）。问不问人只看那一本
    （:func:`settle`）；那本里答的是「按某个单位记」的不找别的。"""
    return _told(company, product, unit, base, answer_of(company, product, unit, base, day))


def factors_in(company, wants, book) -> dict:
    """``{(物料, 票面单位, 基本单位): 换算}``：同 :func:`factor_of`，已经知道写进哪一本的（写账准备），一张单的几行一起；没填过的不在里面。"""
    from pearnly_erp_portal.express import choices

    answers = _answers_in(company, wants, book)
    open_ = [want for want in wants if want not in answers]
    items = _items([want[0] for want in open_], ["product_name"])
    keys = {(product, unit, base): (subject(product, unit, base), new_subject((items.get(product) or {}).get("product_name"), unit, base)) for product, unit, base in open_}
    given = choices.given_anywhere_many(company, KIND, [key for pair in keys.values() for key in pair])
    answers.update({want: value for want, pair in keys.items() if (value := next((one for key in pair for one in given[key] if unit_rules.told_factor(one)), ""))})
    return {want: unit_rules.as_decimal(told) for want, answer in answers.items() if (told := unit_rules.told_factor(answer))}


def _told(company, product, unit, base, answer):
    if not answer and company and product and str(unit or "").strip():
        from pearnly_erp_portal.express import choices

        answer = next((value for key in (subject(product, unit, base), _new_subject_of(product, unit, base))  # loop-query: 固定两个键
                       for value in choices.given_anywhere(company, KIND, key) if unit_rules.told_factor(value)), "")  # loop-query: 固定两个键
    told = unit_rules.told_factor(answer)
    return unit_rules.as_decimal(told) if told else None


def book_pack(product, unit) -> bool:
    """这个单位是这件物料在账本里就有的包装（不是 ERP 自己定的）：电脑按账本的系数写，用不到行上的换算率。"""
    return bool(frappe.db.exists("ERP Product Unit", {"parenttype": PRODUCT, "parent": product, "unit_name": unit, SOURCE: ["is", "not set"]}))


def told(company, product, unit, base, document=None, day=None) -> bool:
    """人答过这件物料的这个票面单位怎么换（含 1 个对 1 个）。"""
    return bool(product and (posted_factor(document, product, unit) or factor_of(company, product, unit, base, day)))


def posted_factor(document, product, unit):
    """这张单过账时库存流水按几个基本单位动的（流水上留着基本单位数量）：写账晚于过账，这期间答案被删被改也按过账那次写。没有回 None。"""
    rows = frappe.get_all("ERP Stock Movement", filters={"ref_id": document, "product": product, "unit": unit},
                          fields=["qty", "qty_base"], order_by="creation asc", limit_page_length=1) if document else []
    qty, base = (unit_rules._dec(rows[0].qty), unit_rules._dec(rows[0].qty_base)) if rows else (Decimal(0), Decimal(0))
    return abs(base / qty) if qty and base else None


def kept_packs(row, item, raw, table) -> list:
    """主档同步按账本重写单位表时，ERP 里定的、账本没有的包装留下（12-23 D-61；只在账本那边有意义的照账本增删）。
    ``row``：ERP 现有的那一行（带 ``units``）；``item``：`express.contracts.product` 出的样子；``raw``：账本那一行；``table``：账本单位表。
    ERP 定的 = 记着 :data:`OWN` 的，或还没同步过的物料自己的单位表（随单新建后挂上码、第一次落库）且基本单位与账本是同一个。
    账本有同名（同码）的单位时照账本。"""
    mine = [unit for unit in row.get("units") or [] if unit.get(SOURCE) == OWN or not row.get("ledger")]
    if not mine:
        return []

    def code_of(name) -> str:
        return unit_rules.resolve_unit({"units": table}, name)

    base = str(raw.get("unit") or "").strip()
    same = unit_rules.same_unit(row.get("base_unit"), item["base_unit"]) or bool(base and code_of(row.get("base_unit")) == base)
    names = [item["base_unit"], item["unit"], *(unit["unit_name"] for unit in item["units"])]
    codes = {str(raw.get(key) or "").strip() for key in ("unit", "sale_unit", "purchase_unit")} - {""}
    return [{**unit, SOURCE: OWN} for unit in mine
            if (unit.get(SOURCE) == OWN or same) and not spelled(names, unit["unit_name"]) and code_of(unit["unit_name"]) not in codes]


def in_base_units(payload, told) -> dict:
    """人填了换算的行（``told``：``{行序号: (基本单位, 换算率)}``）交给电脑前换成基本单位的数量，单价按行金额反推，不带换算率：Express 里没有这个单位，
    电脑本来就按库存单位写；代录照数量输入、不看换算率，赊销直写换了数量却不换单价（缺陷 D-45）。金额不变。

    写账规则记了 ``base_unit`` 的行（Express 已有的物料，`desktop_units.mark`）不在这里换：交单时按领单那台电脑的版本定。
    换完的数量再按 D-50 定版本号（`desktop_units.settle`）；多到 Express 存不下由调用方停下。"""
    if not told:
        return payload
    items = [dict(item) for item in payload.get("items") or []]
    for index, (base, factor) in told.items():
        item = items[index] if index < len(items) else {}
        if desktop_units.BASE_UNIT not in item and factor > 0 and factor != 1 and unit_rules._dec(item.get("qty")) and item.get("amount") not in (None, ""):
            items[index] = pack_lines.in_base(item, base, factor)
    return desktop_units.settle({**payload, "items": items})


def settle(company, product_doc, unit, day=None, session_id="") -> tuple:
    """收单行的票面单位 → ``(行上写的单位, 要不要问)``。物料的单位、同一个单位的另一种写法、答过的都不问；没答过照票面留着、要问。"""
    from pearnly_erp_portal.masters.selection import units_of

    unit, units = str(unit or "").strip(), units_of(product_doc)
    if not unit or not units or unit in units:
        return unit, False
    known = spelled(units, unit)
    if known:
        return known, False
    answer = answer_of(company, product_doc.name, unit, base_of(product_doc), day, session_id)
    if answer and not problem(allowed(company, product_doc, unit, day, session_id), answer):
        return (unit if unit_rules.told_factor(answer) else answer), False
    return unit, True


__all__ = ["KIND", "OWN", "PREFIX", "READ", "SOURCE", "allowed", "answer_of", "base_of", "book_pack", "default_unit", "factor_of", "factors_in", "former_base", "in_base_units", "kept_packs", "line_unit", "mark_written", "new_subject", "options", "own_pack", "posted_factor", "problem", "sent_unit", "settle", "spelled", "subject", "told", "unstated"]
