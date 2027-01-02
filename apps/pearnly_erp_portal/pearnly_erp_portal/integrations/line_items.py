"""LINE 识别后按行追问「这一行对哪件物料、动不动库存、放哪」（11-06 按行选物料与库存，评估
docs/work/2026-11-06-erp-line-item-stock-choice-评估.md 6.1）。

上传前不再整批问「服务 / 库存商品」和仓库。识别完每一行按 `products.line_memory` 预选（人记过的 → 认出的物料 → 识别给的类型），
预选结果存在这张票上（``ERP LINE Intake.line_choices``，不随会话过期），卡片每行标「入库 / 出库 / 只记账 / 新建 · 入库」。
只有定不了的才问，在卡片之前问（用户 11-19「所有问题问完 … 一气呵成」，`line_questions`）：

  <对方> · <单号> / 新物料：2. … 5. …   [全部新建并入库] [全部只记账] [逐项选择] [取消]

「逐项选择」一项一问 [新建并入库] [只记账] [选已有物料] [取消]，「选已有物料」：这家公司可用的物料不超过 12 件直接列序号按钮，
多于 12 件打名称、编码或条码找（12-18「超过 12 个才让输入匹配」，共用件 ``line_ui.pick``）。有入库行、单头仓定不下来才问仓库
（一张票问一次，同一批后面几张沿用；11-19 不再问仓位）。这几步问完交 `line_questions` 接着问写账前置判定剩下的项，全部问完才出卡。
一批几张票一次只问一张（排队在 `line_questions`）。取消 = 这张作废（同卡片「取消」），接着问下一张。

追问到哪张哪一步存在本人的 LINE 会话里（与上传前的选择同一个会话，键 ``ASKING``）；按钮只认当前这一张、这一次提问（:func:`_turn`），旧按钮
点了无效。
权限：只有发这张票的本人能答（会话按 LINE 用户分、记录再核 ``sent_by``），找物料 / 仓库只在这家公司可用的档里找。
"""
import json
import secrets
from urllib.parse import parse_qs, urlencode

import frappe
from frappe import _

from pearnly_core import line
from pearnly_core.line_ui import pick
from pearnly_core.line_ui.labels import fit_lines, typed_number

from pearnly_erp_portal.integrations import line_flow, line_out
from pearnly_erp_portal.products import line_memory, line_rules, rewritten

ACTION = "erp_item"
MORE = "more"  # 「还有 N 张」的「继续」按钮（a=erp_item&v=more，`line_questions._drive`）
ASKING = "items"
MAX_CHOICES = line_flow.MAX_CHOICES
STALE = "This option is no longer current"


def is_step(data) -> bool:
    return (parse_qs(data or "").get("a") or [""])[0] == ACTION


def _button(label, **params):
    label = str(label)[:20]
    return {"type": "action", "action": {"type": "postback", "label": label, "displayText": label,
                                         "data": urlencode({"a": "erp_item", **params})}}  # = ACTION（字面量：产品地图按它认入口）


def _message(text, items, asking):
    """一道题。按钮（含「取消」）都带票名 ``n`` 与这一次提问的号 ``q``（:func:`_turn`），:func:`_current` 只认对得上的。"""
    items = items[:MAX_CHOICES] + [_button(_("Cancel"), v="cancel", n=asking.get("intake") or "")]
    for item in items:
        item["action"]["data"] += "&" + urlencode({"q": asking.get("q") or ""})
    return {"type": "text", "text": text, "quickReply": {"items": items}}


def _turn(asking):
    """换一次提问（答了一步、又列了一组可选项）：之前发出去的按钮作废，列着的那一组也不留。D-42（12-23）：原来只带第几个，换了搜索词再点上一组
    的序号会选成别的物料。"""
    asking["q"] = secrets.token_hex(4)
    for key in ("offered", "listed"):
        asking.pop(key, None)


def _list(asking, text, value, keys, labels, **extra) -> dict:
    """列出一组带序号的可选项：值与整段文字记在 ``asking``，重出时照这一组原样出（重新查会与存着的次序对不上）。"""
    asking.update(offered=list(keys), listed={"text": text, "v": value, "labels": list(labels), "extra": extra})
    return _listed(asking)


def _listed(asking) -> dict:
    listed = asking["listed"]
    return _message(listed["text"], [_button(label, v=listed["v"], n=asking["intake"], k=index, **listed["extra"])
                                     for index, label in enumerate(listed["labels"])], asking)


def _text(text):
    return {"type": "text", "text": text}


def _reply(reply_token, messages):
    line_out.reply(reply_token, messages if isinstance(messages, list) else [messages])


# ── 这张票的选择 ──────────────────────────────────────────────────────────────


def choices_of(doc) -> dict | None:
    """这张票上存的每行选择 ``{"lines": [...], "warehouse"}``；改版前识别的票没有（照旧按 ``item_kind``）。"""
    try:
        value = json.loads(getattr(doc, "line_choices", None) or "null")
    except ValueError:
        return None
    return value if isinstance(value, dict) and isinstance(value.get("lines"), list) else None


def _save_choices(name, value):
    frappe.db.set_value("ERP LINE Intake", name, "line_choices", json.dumps(value, ensure_ascii=False))


def _party(doc, result):
    """记忆键里的对方：LINE 里选的档 → 一般供应商 / 散客（按名称）→ 票面读出的。"""
    direction = doc.direction
    if doc.party == line_flow.FALLBACK:
        from pearnly_erp_portal.integrations import intake

        return "", intake._fallback_name(direction)
    if doc.party and doc.party != line_flow.FROM_DOCUMENT:
        master, title = (("ERP Supplier", "supplier_name") if direction == "purchase" else ("ERP Customer", "customer_name"))
        row = frappe.db.get_value(master, doc.party, ["tax_id", title], as_dict=True) or {}
        return row.get("tax_id") or "", row.get(title) or ""
    if direction == "purchase":
        return result.get("supplier_tax_id") or "", result.get("supplier_name") or ""
    return result.get("buyer_tax_id") or "", result.get("buyer_name") or ""


def _goods(value) -> bool:
    return any(row and row.get("item_type") == line_rules.GOODS for row in value["lines"])


def _book(doc, result):
    """这张票提交后写进的那本 Express 账套（`express.book_match.book_for`：CC 对话收单按那段对话的本对话账套，LINE 按单据日期）。"""
    from pearnly_erp_portal.express import book_match

    return book_match.book_for(doc.company, (result or {}).get("doc_date"), getattr(doc, "session_id", None) or "")


PICKED = "picked"   # 票上存的行：物料、只记账或新建是人在题上答的（自动带出的没有），提交时才收（:func:`mark_chosen`）


def chosen_line(found) -> dict:
    """一行的预选（`line_memory.suggest`）存到票上的样子。``namesake``、``was`` 只在记住的物料不作数时有：问这一行时推荐哪件、
    照样可以选的是哪件（`express.operator.hinted`、:func:`offered_before`）。"""
    return {"item_type": found["item_type"], "product": found.get("product"), "decided": bool(found["decided"]), "new": False,
            **{key: found[key] for key in ("namesake", "was") if key in found}}


def offered_before(line) -> tuple | None:
    """没有可推荐的时，把原来记住的那件列成普通选项 ``(物料, 它现在的名称)``：旧版期间正常改过名的货，免得人顺手新建出重复的。没有回 ``None``。"""
    line = line or {}
    name = frappe.db.get_value("ERP Product", line["was"], "product_name") if line.get("was") and not line.get("namesake") else None
    return (line["was"], name) if name else None


def mark_chosen(doc, lines) -> None:
    """要提交的行里，物料就是人在题上答的那件的，记上 `line_memory.CHOSEN`（改 ``lines``）。"""
    chosen = (choices_of(doc) or {}).get("lines") or []
    if not any(row and row.get(PICKED) and row.get("product") for row in chosen):
        return
    result = _result(doc)
    picked = {(_description(result, index), row["product"]) for index, row in enumerate(chosen) if row and row.get(PICKED) and row.get("product")}
    for line in lines or []:
        if isinstance(line, dict) and (str(line.get("description") or "").strip(), line.get("product")) in picked:
            line[line_memory.CHOSEN] = 1


def reopen(doc, value) -> bool:
    """换上新版以前识别、还没提交的票：自动带出的物料早被改写成另一件的行，改回没定，重新问（改 ``value``）。回改了没有。
    「修改」的在建那条记录时已经问过（`intake.receive_amend`）。"""
    if getattr(doc, "amends", None):
        return False
    result = _result(doc)
    rows = {index: (_description(result, index), row["product"]) for index, row in enumerate(value["lines"])
            if row and row.get("decided") and row.get("product") and not row.get(PICKED)}
    doubt = rewritten.in_old({"creation": getattr(doc, "creation", None)}, rows.values()) if rows else ()
    for index in [index for index, pair in rows.items() if pair in doubt]:
        value["lines"][index] = {**value["lines"][index], "product": None, "decided": False, "was": rows[index][1],
                                 "namesake": line_memory.namesake(rows[index][0], doc.company)}  # loop-query: 只有可疑的那几行
    return any(pair in doubt for pair in rows.values())


def prepare(doc, result, line_user_id=None) -> dict:
    """识别完一张：每行预选并存到票上；单头仓按「这一批 LINE 里选过的 → 同一对方同一品名上次的仓 → 唯一仓」定（:func:`_place`）。
    ERP 里认不出的行再按这张票写进的那本账套已读回的主档认（`express.book_match`，11-30），不押在主档同步已落库上。"""
    from pearnly_erp_portal.express import book_match

    tax, name = _party(doc, result)
    ledger = book_match.matcher(doc.company, _book(doc, result))
    rows = [row if isinstance(row, dict) and str(row.get("description") or "").strip() else None for row in result.get("lines") or []]
    found = line_memory.suggest_all(rows, company=doc.company, direction=doc.direction, party_tax=tax, party_name=name,
                                    expense=doc.direction == "purchase" and result.get("doc_kind") == "expense", ledger=ledger)
    lines = [chosen_line(row) if row else None for row in found]
    value = {"lines": lines, "warehouse": None}
    _place(doc, value, line_flow.choices(line_user_id) if line_user_id else {})
    _save_choices(doc.name, value)
    doc.line_choices = json.dumps(value, ensure_ascii=False)
    return value


def received(doc) -> str:
    """这张票收进来的时刻：人答「新建」以后、别的票在这之后已经建出的同一件接着用（`selection.made_since`）。"""
    return str(getattr(doc, "creation", None) or "")


def settle_new(doc, value) -> list:
    """答了「新建」还没提交的行：收票以后本公司别的票已经建出那一件 → 改成对到它（D-106）。先对上，单位和那件不一样才问得出来、答过的单位
    才套得上。拼单据（`intake.build_payload`）与写入前重判都经这里。只改 ``value``，回改了哪几行。"""
    rows = [index for index, row in enumerate(value["lines"]) if row and row.get("new") and not row.get("product")]
    since = received(doc)
    if not rows or not since:
        return []
    from pearnly_erp_portal.masters.selection import made_since, same_new_item

    made, changed = made_since(doc.company, since), []
    lines = _result(doc).get("lines") or [] if made else []
    for index in rows if made else ():
        line = lines[index] if index < len(lines) and isinstance(lines[index], dict) else {}
        found = same_new_item(made, line.get("description"), line.get("barcode"), line.get("unit"))
        if found:
            value["lines"][index] = {**value["lines"][index], "product": found, "new": False}
            changed.append(index)
    return changed


def _open(value) -> list:
    """还没人定、也没认出物料的行（识别时预选成「新建」那种）的序号：人点过的（``decided``）一律不碰。"""
    return [index for index, row in enumerate(value["lines"]) if row and not row.get("decided") and not row.get("product")]


def refresh(doc) -> str:
    """开始写入前现算（写账前置判定 `express.operator` 调，评估 2026-11-30 C2）：这张还没提交的票上没人定过的行，按这张票写进的那本
    账套此刻已读回的主档再认一次，认出就写回（同识别时的预选，``decided``）。主档还不能当准（在读、读失败、没读过，`book_match.settle`）
    时有认不出的行 → 回等待原因码（`book_match.masters_hold`；不当「账套里没有」、不提新建）；其余回空串。接 MR.ERP 的公司看主档整读做完没有。"""
    from pearnly_erp_portal.express import book_match

    value = choices_of(doc)
    if value and reopen(doc, value):
        from pearnly_core.write_precheck import peek

        doc.line_choices = json.dumps(value, ensure_ascii=False)
        if not peek.active():
            _reopened(doc.name, value)
    settled = settle_new(doc, value) if value else []
    if settled:
        _write_back(doc, value, settled)
    if not value or not _open(value):
        return ""
    if book_match.mrerp_waiting(doc.company):
        return book_match.MRERP_READING
    result = json.loads(doc.result or "{}")
    book = _book(doc, result)
    if not book:
        return ""
    # 先按此刻已有的资料认（在读的同步不挡认得出的行）；还有认不出的，才看资料能不能当准：在读、读失败、没读过、旧了 → 等读回
    changed = _rematch(doc, result, value, book_match.matcher(doc.company, book)) \
        if book_match.data_of(book) is not None else False
    if changed:
        _write_back(doc, value)
    if _open(value) and book_match.settle(doc.company, book, unresolved=True) != book_match.READY:
        # 读回成功仍没有才交回「新建」；等的是什么分开报（在读 / 电脑没开 / 要更新 / 读失败，12-03 B 下半截）
        return book_match.masters_hold(book)
    return ""


def _reopened(name, value) -> None:
    """:func:`reopen` 改回没定的行写回：加锁重读，只改此刻仍挂着原来那件、人没答过的（卡上刚答的不盖）。"""
    current = json.loads(frappe.db.get_value("ERP LINE Intake", name, "line_choices", for_update=True) or "null") or value
    for index, row in enumerate(value["lines"]):
        mine = current["lines"][index] if index < len(current["lines"]) else None
        if row and row.get("was") and mine and mine.get("product") == row["was"] and not mine.get(PICKED):
            current["lines"][index] = row
    _save_choices(name, current)


def _write_back(doc, value, settled=()) -> None:
    from pearnly_core.write_precheck import peek

    if peek.active():
        doc.line_choices = json.dumps(value, ensure_ascii=False)  # CC 引导卡「只看」那一次：只在内存里认上，不写、不锁这一行
    else:
        _store(doc.name, value, settled)  # 加锁重读、只改仍没人定的行（人刚在卡上定的不盖）
        doc.line_choices = _stored(doc.name)


def _rematch(doc, result, value, ledger) -> bool:
    tax, name = _party(doc, result)
    rows = result.get("lines") or []
    changed, wanted = False, [index for index in _open(value) if index < len(rows) and isinstance(rows[index], dict)]
    every = line_memory.suggest_all([rows[index] for index in wanted], company=doc.company, direction=doc.direction, party_tax=tax, party_name=name,
                                    expense=doc.direction == "purchase" and result.get("doc_kind") == "expense", ledger=ledger)
    for index, found in zip(wanted, every):
        if found["decided"]:
            value["lines"][index] = {**value["lines"][index], "item_type": found["item_type"],
                                     "product": found.get("product"), "decided": True, "new": False}
            changed = True
    if changed:
        _place(doc, value, {})
    return changed


def _stored(name):
    return frappe.db.get_value("ERP LINE Intake", name, "line_choices")


def _store(name, value, settled=()):
    """写回认出的行：加锁重读、只改仍然没人定的那几行，和 ``settled``（:func:`settle_new` 改的）里仍然答着「新建」的（卡上别的答案可能刚提交，MariaDB 关了快照隔离，同 `apply_intake_answers`）。"""
    try:
        current = json.loads(frappe.db.get_value("ERP LINE Intake", name, "line_choices", for_update=True) or "null")
    except ValueError:
        current = None
    if not isinstance(current, dict) or not isinstance(current.get("lines"), list):
        current = value
    else:
        for index, row in enumerate(value["lines"]):
            mine = current["lines"][index] if index < len(current["lines"]) else None
            # 按主档自动认出的（:func:`_rematch`）不盖人刚答的「新建」
            still = mine and not mine.get("product") and (mine.get("new") if index in settled else not mine.get("decided"))
            if row and row.get("decided") and still:
                current["lines"][index] = row
        if value.get("warehouse") and not current.get("warehouse"):
            current["warehouse"] = value["warehouse"]
    _save_choices(name, current)


def _place(doc, value, payload):
    """有入库行、还没定仓：这一批 LINE 里人选过的照用；没有时单仓公司填那一个仓。多仓公司不再按「本人上次 / 卖货仓」这类
    不针对这件东西的推断预填（12-05 主会话：记住过的、单据自带的照用，其余多仓不替人定）——留空，卡上 / LINE 照出仓题、无预选。
    一张票问一次仓，各行同仓（11-19 只问仓库、不问仓位；要逐行不同仓在「编辑」里改）。"""
    if _goods(value) and not value.get("warehouse"):
        batch = (payload or {}).get("batch_warehouse")
        remembered = _remembered_place(doc, value)
        if _usable_warehouse(batch, doc.company):
            value["warehouse"] = batch
        elif remembered:
            value["warehouse"] = remembered
        elif len(_warehouses(doc.company)) <= 1:
            value["warehouse"] = _prefill(doc)


def place(doc, value) -> None:
    """开始前卡片答完行之后（`express.operator.apply_intake_answers`）：入库 / 出库行记过的仓（同一对方同一品名上次的仓）照用，同 LINE
    的 :func:`_place`；单仓、没记过的照旧由卡片的仓库题定（单仓预选那一个）。"""
    if _goods(value) and not value.get("warehouse"):
        value["warehouse"] = _remembered_place(doc, value)


def _remembered_place(doc, value):
    """这张票每条入库 / 出库行记过的仓（`line_memory.remembered_warehouse`，同一对方同一品名上次的仓，评估 12-10 第 15 节）：都记过、
    又是同一个仓才用（一张票一个仓）；有一行没记过或各行不同，回 None（照问，多仓不替人推断）。"""
    result = _result(doc)
    lines = result.get("lines") or []
    wanted = [str(((lines[index] if index < len(lines) else None) or {}).get("description") or "").strip()
              for index, row in enumerate(value["lines"]) if row and row.get("item_type") == line_rules.GOODS]
    if not wanted or not all(wanted):
        return None
    tax, name = _party(doc, result)
    found = {line_memory.remembered_warehouse(doc.company, doc.direction, tax, name, description)  # loop-query: 一张票的几条入库行
             for description in wanted}
    return next(iter(found)) if len(found) == 1 and None not in found else None


def _prefill(doc):
    from pearnly_erp_portal.inventory import warehouses

    # 公司在收单时已按发单人核过（`intake.receive`）：按这张票的公司取，不再按当前账号核（识别任务是系统路径）
    return warehouses.prefill_for(doc.direction, doc.company).get("warehouse") or None


def _usable_warehouse(name, company):
    if not name:
        return False
    row = frappe.db.get_value("ERP Warehouse", name, ["company", "is_active"], as_dict=True)
    return bool(row and row.company == company and row.is_active)


# 新建物料的「允许负库存」（12-17 用户定：新建的是否允许负库存由人定；是 = 写 Y，否 = 不写、跟账套）：行上 ``negallow`` 记 Y / N，
# 同一会话（同一批票）里同名的只问一次（会话 ``NEGALLOW_SEEN``：规范品名 → Y / N）
NEG_YES, NEG_NO = "ny", "nn"
NEGALLOW_SEEN = "negallow_seen"


def ledger_of(company) -> str:
    """这家公司的账本：``express`` / ``mrerp`` / ``none``（没接账本）。"""
    from pearnly_core.write_precheck import contracts as card

    row = frappe.db.get_value("ERP Company", company, ["express_enabled", "mrerp_enabled"], as_dict=True) if company else None
    return "express" if row and row.express_enabled else "mrerp" if row and row.mrerp_enabled else card.NO_LEDGER


def asks_negallow(company) -> bool:
    """这家公司的新建物料问不问「允许负库存」：只有写进 Express 的问（接 MR.ERP、没接账本的物料上没有这一项，评估第 2 节，12-18）。"""
    row = frappe.db.get_value("ERP Company", company, ["express_enabled", "mrerp_enabled"], as_dict=True) if company else None
    return bool(row and row.express_enabled and not row.mrerp_enabled)


def _negallow_rows(value, company) -> list:
    """选了新建并动库存、还没答「允许负库存」的行；公司不写 Express（:func:`asks_negallow`）不问。"""
    if not asks_negallow(company):
        return []
    return [index for index, row in enumerate(value["lines"])
            if row and row.get("decided") and row.get("new") and row.get("item_type") == line_rules.GOODS
            and row.get("negallow") not in ("Y", "N")]


def _pending(value, company) -> str:
    """这张还差哪一步：``rows`` 有定不了的行 / ``negallow`` 新建的物料没答允许负库存 / ``warehouse`` 有入库行、仓定不下来 / 空 = 不问。"""
    if any(row and not row.get("decided") for row in value["lines"]):
        return "rows"
    if _negallow_rows(value, company):
        return "negallow"
    if not _goods(value):
        return ""
    if not value.get("warehouse"):
        return "warehouse"
    return ""


# ── 提问 ─────────────────────────────────────────────────────────────────────


def _doc(name):
    return frappe.get_doc("ERP LINE Intake", name)


def _locked_doc(name):
    """加锁读这张（拿最新的、锁到本事务提交）。"""
    return frappe.get_doc("ERP LINE Intake", name, for_update=True)


def _result(doc) -> dict:
    return json.loads(doc.result or "{}")


def _title(doc, result) -> str:
    """提问开头「对方 · 单号」：分得清问的是哪张。"""
    tax, party = _party(doc, result)
    return " · ".join(part for part in (party or tax, result.get("doc_no")) if part)


def _undecided(value):
    return [index for index, row in enumerate(value["lines"]) if row and not row.get("decided")]


def _description(result, index) -> str:
    """这一行的品名（去首尾空白；记忆键用，同 `remember_express_items`）。"""
    rows = result.get("lines") or []
    return str(((rows[index] if index < len(rows) else None) or {}).get("description") or "").strip()


def _label(result, index) -> str:
    """这一行：品名 · 数量 单位 × 单价（提问重做 12-16：分得清问的是哪一行；写法同预览卡 `line_cards._items`）。"""
    from pearnly_erp_portal.integrations.line_cards import _money, _number

    rows = result.get("lines") or []
    if index >= len(rows):
        return "-"
    row = rows[index]
    detail = " ".join(part for part in (_number(row.get("qty") or 1), str(row.get("unit") or ""), "×",
                                        _money(row.get("unit_price"))) if part) if row.get("unit_price") not in (None, "") else ""
    return " · ".join(part for part in (str(row.get("description") or "-"), detail) if part)


def _ask(doc) -> str:
    """问什么 · 管多久：「选择物料 · 此客户 / 此供应商」（物料对照按这家对方 × 品名记，`products.line_memory`）。"""
    return " · ".join((_("choice.ask.erp_item"),
                       _("choice.scope.customer") if doc.direction == "sales" else _("choice.scope.supplier")))


# 仓库题的描述句（为什么问 + 请做什么，同各题的 ``choice.why.*``，12-19）：采购问入哪个仓、销售问从哪个仓出。LINE 这一步与
# CC 开始前卡片 / 代录卡上收单记录自己的仓库题（`express.operator.intake_items`）同一句
WAREHOUSE_WHY = {"purchase": "choice.why.erp_location_in", "sales": "choice.why.erp_location_out"}


def warehouse_why(direction) -> str:
    return WAREHOUSE_WHY["sales" if direction == "sales" else "purchase"]


def _moved(direction, new=False) -> str:
    if direction == "purchase":
        return _("erp.line.items.allNewIn") if new == "all" else _("erp.line.items.newIn")
    return _("erp.line.items.allNewOut") if new == "all" else _("erp.line.items.newOut")


# 行推荐（共用分派 `preselect.propose`，同卡片「ERP 物料」题）→ 这里的按钮值
BUTTON_OF = {"__new__": "new", "@record": "none"}


def _recommended(doc, result, value, indexes) -> dict:
    """这几行的推荐按钮值 ``{序号: new / none / pick}``（推荐已有物料的按「选已有物料」）。"""
    from pearnly_erp_portal.express import operator

    lines = result.get("lines") or []
    rows = [(index, str((lines[index] if index < len(lines) else {}).get("description") or ""), value["lines"][index] or {})
            for index in indexes]
    found = operator.line_choice(doc.company, doc.direction, result, rows)
    return {index: BUTTON_OF.get(proposal[0], "pick") for index, proposal in found.items() if proposal[0]}


def _first(buttons, value) -> list:
    """推荐的那个按钮排第一（按 postback 里的 ``v``）；没有推荐照原顺序。"""
    if not value:
        return buttons
    wanted = [button for button in buttons if parse_qs(button["action"]["data"]).get("v") == [value]]
    return wanted + [button for button in buttons if button not in wanted]


def _question(doc, asking) -> dict | None:
    """这张票当前这一步的提问（没什么要问回 None）。"""
    value, result = choices_of(doc) or {"lines": []}, _result(doc)
    step = asking.get("step")
    name = doc.name
    if asking.get("listed"):
        return _listed(asking)
    if step == "rows":
        rows = _undecided(value)
        # 文案第一行是描述句（用户 12-17，同网页弹窗标题、CC 卡左上角）
        # 行数没有上限、一条消息的字数有：装不下的写「另有 N 项」（选「逐项选择」时照样一行一行问到）
        text = fit_lines([_("choice.why.erp_intake"), _title(doc, result), _ask(doc), _("erp.line.items.new")],
                         [f"{index + 1}. {_label(result, index)}" for index in rows])
        # 推荐排第一个按钮（同 `write_precheck.line_ask`：只是推荐，点了才算）：每行推荐一样标那个「全部…」，不一样推荐「逐项选择」
        from pearnly_core.write_precheck import preselect

        found = _recommended(doc, result, value, rows)
        each = preselect.common(found.get(index, "") for index in rows)
        first = {"new": "all_new", "none": "all_none", preselect.MIXED: "each"}.get(each, "")
        return _message(text, _first([_button(_moved(doc.direction, "all"), v="all_new", n=name),
                                      _button(_("erp.line.items.allNone"), v="all_none", n=name),
                                      _button(_("erp.line.items.each"), v="each", n=name)], first), asking)
    if step == "row":
        index = asking["i"]
        before = offered_before(value["lines"][index])
        first = _recommended(doc, result, value, [index]).get(index, "")
        return _message(f"{_('choice.why.erp_intake')}\n{_title(doc, result)}\n{_ask(doc)}\n{index + 1}. {_label(result, index)}", _first([
            _button(_moved(doc.direction), v="new", n=name, i=index),
            _button(_("erp.line.tag.none"), v="none", n=name, i=index),
            _button(_("erp.line.items.pick"), v="pick", n=name, i=index),
            *([_button(before[1], v="was", n=name, i=index)] if before else [])], first), asking)
    if step == "negallow":
        index = _negallow_rows(value, doc.company)[0]
        # 同提问重做（12-16）的排法：哪张票、问什么、哪一行
        return _message(f"{_title(doc, result)}\n{_('express.item.negallow')}\n{index + 1}. {_label(result, index)}", [
            _button(_("express.item.negallow.yes"), v=NEG_YES, n=name, i=index),
            _button(_("express.item.negallow.no"), v=NEG_NO, n=name, i=index)], asking)
    if step == "pick":
        # 先取这家公司可用的物料 13 件判多少：不超过 12 件直接列序号按钮，多于 12 件请打字找（:func:`search`）
        first, second = _("Choose the item"), _("Type the item name, code or barcode to find it")
        rows = _product_list(doc)
        if not rows or not pick.listable(len(rows)):
            asking.pop("offered", None)
            return _message(pick.ask(first, second, count=pick.LIMIT + 1), [], asking)
        return _list(asking, pick.ask(first, second, [row[1] for row in rows]), "o", [row[0] for row in rows],
                     [str(index) for index in range(1, len(rows) + 1)], i=asking.get("i"))
    if step == "warehouse":
        options = _warehouses(doc.company)
        # 第二行照打字找实际认的字段（`line_flow.find("warehouse")`：仓库名、编号、Express 仓库码）
        # 第一行描述句，第二行「对方 · 单号」（同物料那一步，12-19 真机：仓库题第一行没有描述句）
        text = pick.ask(_("Choose the warehouse"), _("Type the warehouse name or code to find it"),
                        [label for _key, label in options],
                        note="\n".join((_(warehouse_why(doc.direction)), _title(doc, result))))
        if not pick.listable(len(options)):
            return _message(text, [], asking)
        return _list(asking, text, "w", [key for key, _label_text in options],
                     [f"{index}. {label}" for index, (_key, label) in enumerate(options, 1)])
    return None


def _warehouses(company):
    rows = frappe.get_all("ERP Warehouse", filters={"company": company, "is_active": 1},
                          fields=["name", "warehouse_name"], order_by="warehouse_name asc", limit_page_length=pick.LIMIT + 1)
    return [(row.name, row.warehouse_name or row.name) for row in rows]


def adopt(doc, payload) -> bool:
    """排着的这张轮到时，沿用这一批刚在 LINE 里答过的（回 True = 选择变了）：同一对方同一件物料照答过的定（:data:`BATCH_ITEMS`），
    还没定仓的沿用这一批选过的仓。人在这张上定过的行不碰。"""
    value = choices_of(doc)
    if not value:
        return False
    changed = False
    answered = payload.get(BATCH_ITEMS) or {}
    if answered:
        keys = _subjects(doc)
        for index, row in enumerate(value["lines"]):
            found = answered.get(keys[index]) if index < len(keys) and keys[index] else None
            if row and not row.get("decided") and found and (not found.get("product") or frappe.db.exists("ERP Product", found["product"])):
                row.update({**found, "decided": True, PICKED: True})  # loop-query: 一张票的几行，选了已有物料的才核一次在不在
                changed = True
    batch = payload.get("batch_warehouse")
    if batch and not value.get("warehouse") and _goods(value) and _usable_warehouse(batch, doc.company):
        value["warehouse"] = batch
        changed = True
    if changed:
        _save_choices(doc.name, value)
        doc.line_choices = json.dumps(value, ensure_ascii=False)
    return changed


def _seen_negallow(doc, payload) -> None:
    """这一会话里答过同名新建物料的「允许负库存」：照记、不再问。"""
    seen = payload.get(NEGALLOW_SEEN) or {}
    value = choices_of(doc)
    if not seen or not value:
        return
    result = _result(doc)
    known = [(index, seen.get(_norm(_description(result, index)))) for index in _negallow_rows(value, doc.company)]
    known = [(index, answer) for index, answer in known if answer]
    if not known:
        return
    # 要写回行选择：加锁重读这张（同 `_current`），与网页编辑、CC 代录写同一列时不盖掉别人刚写的
    fresh = _locked_doc(doc.name)
    for index, answer in known:
        if index in _negallow_rows(choices_of(fresh) or {"lines": []}, doc.company):
            _set_negallow(fresh, payload, index, answer)  # loop-query: 一张票的几行新建物料，答过才写
    doc.line_choices = fresh.line_choices


def _norm(label) -> str:
    from pearnly_core.express_rules.push.choices import item_norm

    return item_norm(label)


def _set_negallow(doc, payload, index, answer) -> None:
    """记下这一行新建物料的「允许负库存」：这张收单的行选择，加 Express 物料记忆（:func:`remember_express_negallow`）。"""
    value = choices_of(doc)
    value["lines"][index]["negallow"] = answer
    _save_choices(doc.name, value)
    doc.line_choices = json.dumps(value, ensure_ascii=False)
    label = remember_express_negallow(doc, index, answer)
    if label:
        payload.setdefault(NEGALLOW_SEEN, {})[_norm(label)] = answer


def remember_express_negallow(doc, index, answer) -> str:
    """这张收单第 ``index`` 行新建物料的「允许负库存」记进 Express 物料记忆（同存货题归类键：方向 + 对方 + 品名前 50 字，答一次两份都写；
    只有 Y 进载荷）。LINE 按行追问与开始前卡片两处同调。回品名（没有品名不记、回空）。"""
    from pearnly_core.express_rules.push import choices as choice_rules
    from pearnly_core.express_rules.push.new_item_negallow import KIND
    from pearnly_erp_portal.express import book_match, choices

    result = _result(doc)
    label = _description(result, index)  # 同存货记忆 `remember_express_items`：品名去首尾空白再截 50 字
    if not label:
        return ""
    tax, party = _party(doc, result)
    choices.remember(doc.company, KIND, choice_rules.item_subject(doc.direction, tax, party, label[:50]), answer,
                     book=book_match.answer_key(doc.company, result.get("doc_date"), str(getattr(doc, "session_id", None) or "")))
    return label


def start(doc, payload) -> dict | None:
    """这张从头问（`line_questions` 一次只交一张）：返回提问（并把进度记进会话 ``payload``），没什么要问回 None。"""
    _seen_negallow(doc, payload)
    value = choices_of(doc)
    step = _pending(value, doc.company) if value else ""
    if not step:
        return None
    payload[ASKING] = {"intake": doc.name, "step": step, "i": None}
    _turn(payload[ASKING])
    return _question(doc, payload[ASKING])


def current(doc, asking) -> dict | None:
    """在问的这一步原样再出一次（`line_questions`：排队回「排队中」后、答题中打了无关的字）；按钮认这一张、这一步，照样能点。"""
    return _question(doc, asking)


def heading(doc) -> str:
    """提问开头那行「对方 · 单号」（写前判定的题同样用它）。"""
    return _title(doc, _result(doc))


def _finish(line_user_id, payload, reply_token, doc=None, cancelled=None):
    """这张的物料与仓库问完（``doc``）或在这几步点了「取消」（``cancelled``）：交 `line_questions` 接着问写前判定、出卡或作废，
    再接排着的下一张。"""
    from pearnly_erp_portal.integrations import line_questions

    payload.pop(ASKING, None)
    return line_questions.after_items(line_user_id, payload, reply_token, doc=doc, cancelled=cancelled)


def _advance(line_user_id, payload, reply_token, doc):
    """这张的选择改了：还有要问的接着问，问完回卡片。"""
    _seen_negallow(doc, payload)
    value = choices_of(doc)
    step = _pending(value, doc.company)
    if not step:
        return _finish(line_user_id, payload, reply_token, doc)
    payload[ASKING].update(step=step, i=None)
    _turn(payload[ASKING])
    question = _question(doc, payload[ASKING])
    line_flow.keep(line_user_id, payload)
    return _reply(reply_token, question)


# 这一批 LINE 里答过的物料（会话里 ``batch_items``：{同对方同品名的记忆键: {item_type, product, new}}）：同一批排着的票轮到时，
# 同一对方的同一件物料照这个答案定下、不再问（「问一次记住」，12-03 拼车 E9：5 张一起发，同一道题问了 5 遍）
BATCH_ITEMS = "batch_items"
BATCH_ITEMS_MAX = 200


def _subjects(doc) -> list:
    """这张票每一行的记忆键（同 `line_memory.subject`：方向 + 对方 + 品名）；没有品名的行回空串。"""
    result = _result(doc)
    tax, name = _party(doc, result)
    lines = result.get("lines") or []
    return [line_memory.subject(doc.direction, tax, name, str((row or {}).get("description") or "")).strip()
            if isinstance(row, dict) and str(row.get("description") or "").strip() else "" for row in lines]


def remember_express_items(doc, indexes) -> int:
    """ERP 物料题答了的几行（这张收单上 ``line_choices`` 已写好）：同一行的 Express 物料记忆一并写上，账本那边的「物料」题不再问同一行
    （评估 ~/pearnly-devtools/评估-直写代录同行判定共用-1210.md 第 13 节 ④，12-10 用户定「答一次两份都写」）。归类键同共用写账规则的存货对照
    （`choices.item_subject`，方向 + 对方 + 品名前 50 字）；值：只记账 → 记费用、新建并入库 / 出库 → 新建、选了已有物料 → 它挂的 Express 码
    （没挂码的不写，账本那边照问对应哪件）。LINE 按行追问与开始前卡片两处同调。回写了几条。"""
    from pearnly_core.express_rules.push import choices as choice_rules
    from pearnly_erp_portal.express import book_match, choices, item_codes

    found, written, rows = express_item_codes(doc, indexes), 0, (choices_of(doc) or {}).get("lines") or []
    # 同 :func:`express_item_codes` 换编码的那一本
    book, here = book_match.answer_book(doc.company, _result(doc).get("doc_date"), str(getattr(doc, "session_id", None) or "")) if found else ("", True)
    for index, subject, code, description in found:
        if book and not here and code not in (choice_rules.NEW, choice_rules.EXPENSE):
            continue  # 那本此刻不在：ERP 档上的编码是不是它里面的核不了，等它回来再问（D-289）
        if choices.chosen(doc.company, "item", subject, book) != code:  # loop-query: 一张票的几行
            choices.remember(doc.company, "item", subject, code, description[:200], book=book)  # loop-query: 同上
            written += 1
        product = (rows[index] or {}).get("product")
        if product and code not in (choice_rules.NEW, choice_rules.EXPENSE):
            item_codes.written(doc.company, product, code, description[:200], book)  # loop-query: 同上：同叫法的别的行不能拿它的编码
    return written


def express_item_codes(doc, indexes) -> list:
    """ERP 物料题定了的几行（``doc.line_choices``，可以是只放在内存里的暂答）在账本那边「物料」题上等于哪个值（:func:`remember_express_items`
    记的就是它）：``[(行号, 归类键, 值, 品名)]``。只记账 → 记费用、新建并入库 / 出库 → 新建、选了已有物料 → 它挂的 Express 码；没挂码的
    已有物料定不了（不回，账本那边照问对应哪件）。只读。"""
    from pearnly_core.express_rules.push import choices as choice_rules
    from pearnly_erp_portal.express import book_codes

    result = _result(doc)
    rows = (choices_of(doc) or {}).get("lines") or []
    lines = result.get("lines") or []
    out, party = [], None
    for index in indexes:
        row = rows[index] if index < len(rows) else None
        description = str(((lines[index] if index < len(lines) else None) or {}).get("description") or "").strip()
        if not row or not row.get("decided") or not description:
            continue
        if row.get("item_type") == "service":
            code = choice_rules.EXPENSE
        elif row.get("new"):
            code = choice_rules.NEW
        else:
            product = frappe.db.get_value("ERP Product", row.get("product"), ["express_code", "product_name", "barcode", "base_unit", "unit", "express_stock"],
                                          as_dict=True) if row.get("product") else None  # loop-query: 一张票的几行，选了已有物料的才查一次
            # 几本账套的公司：换成要写的那本里的编码，那本里没有的不回（D-257）
            code = book_codes.code_in(doc.company, result.get("doc_date"), product) if product else ""  # loop-query: 同上
        if not code:
            continue
        party = party or _party(doc, result)
        out.append((index, choice_rules.item_subject(doc.direction, party[0], party[1], description[:50]), code, description))
    return out


def _set_rows(doc, payload, indexes, **values):
    value = choices_of(doc)
    for index in indexes:
        row = value["lines"][index]
        row.update(values, decided=True, **{PICKED: True})
    if payload is not None:
        keys, kept = _subjects(doc), payload.setdefault(BATCH_ITEMS, {})
        for index in indexes:
            if index < len(keys) and keys[index] and len(kept) < BATCH_ITEMS_MAX:
                kept[keys[index]] = {key: values.get(key) for key in ("item_type", "product", "new")}
    _place(doc, value, payload)
    _save_choices(doc.name, value)
    doc.line_choices = json.dumps(value, ensure_ascii=False)
    remember_express_items(doc, indexes)  # 答一次两份都写（评估 ④）


def _current(line_user_id, user, params):
    """按钮点回来：只认当前在问的这一张（还没提交、是本人的）、这一次提问（号对得上，打字的由 :func:`search` 带此刻的号）。"""
    payload = line_flow.choices(line_user_id)
    asking = payload.get(ASKING) or {}
    name = params.get("n") or ""
    if asking.get("intake") and not asking.get("q"):  # 这版上线时正答到一半的：先给号，后面重带的那道题按钮才点得动
        _turn(asking)
        line_flow.keep(line_user_id, payload)  # overwrite-ok: LINE 事件按人串行（line_lane），上面刚读出的就是最新的一份，只添一个号
        return payload, None
    if not asking.get("q") or params.get("q") != asking["q"]:
        return payload, None
    if not asking.get("intake") or name != asking["intake"] or not frappe.db.exists("ERP LINE Intake", name):
        return payload, None
    # 加锁读这张（④ 第二期 L7）：每行选择整列写回（`_save_choices`），与网页编辑、CC 代录记付款写同一列，读的必须是最新的
    doc = _locked_doc(name)
    if doc.sent_by != user or doc.status != "ready" or not choices_of(doc):
        return payload, None
    return payload, doc


def answer(line_user_id, user, data, reply_token):
    """快捷回复点回来的一步。"""
    params = {key: values[0] for key, values in parse_qs(data or "").items()}
    value = params.get("v") or ""
    if value == MORE:
        # 排着的卡一次回复放不下（答完题一次放出超过 5 张）：点「继续」用这次的回复令牌放下一批（`line_questions.more`）
        from pearnly_erp_portal.integrations import line_questions

        return line_questions.more(line_user_id, reply_token)
    payload, doc = _current(line_user_id, user, params)
    if not payload:
        # 会话过期了：没出卡的从头接着问（`line_questions.more`），一张都没有回「此选项已失效」
        from pearnly_erp_portal.integrations import line_questions

        return line_questions.more(line_user_id, reply_token)
    if not doc:
        from pearnly_erp_portal.integrations import line_questions

        # 在问的这张已在网页答完存成单：回它此刻的结果，不说「已失效」（D-186）
        if params.get("n") == (payload.get(ASKING) or {}).get("intake") and line_questions.told_elsewhere(line_user_id, reply_token):
            return None
        return _reply(reply_token, _text(_(STALE)))
    asking = payload[ASKING]
    if value == "cancel":
        return _finish(line_user_id, payload, reply_token, cancelled=doc)
    step = asking.get("step")
    if step == "rows" and value in ("all_new", "all_none", "each"):
        rows = _undecided(choices_of(doc))
        if value == "each":
            asking.update(step="row", i=rows[0] if rows else None)
            _turn(asking)
            line_flow.keep(line_user_id, payload)
            return _reply(reply_token, _question(doc, asking))
        if value == "all_new":
            _set_rows(doc, payload, rows, item_type=line_rules.GOODS, product=None, new=True)
        else:
            _set_rows(doc, payload, rows, item_type=line_rules.SERVICE, product=None, new=False)
        return _advance(line_user_id, payload, reply_token, doc)
    if step in ("row", "pick") and str(params.get("i", "")) == str(asking.get("i")):
        if value == "pick":
            asking["step"] = "pick"
            _turn(asking)
            message = _question(doc, asking)  # 列出的物料（不超过 12 件时）记进会话再存
            line_flow.keep(line_user_id, payload)
            return _reply(reply_token, message)
        if value in ("new", "none"):
            return _row_done(line_user_id, payload, reply_token, doc, item_type=line_rules.GOODS if value == "new"
                             else line_rules.SERVICE, product=None, new=value == "new")
        if value == "was" and offered_before(choices_of(doc)["lines"][asking["i"]]):
            return _picked(line_user_id, payload, reply_token, doc, choices_of(doc)["lines"][asking["i"]]["was"])
        if value == "o":
            product = _offered(asking, params)
            if product:
                return _picked(line_user_id, payload, reply_token, doc, product)
    if step == "negallow" and value in (NEG_YES, NEG_NO):
        rows = _negallow_rows(choices_of(doc), doc.company)
        if rows and str(params.get("i", "")) == str(rows[0]):
            _set_negallow(doc, payload, rows[0], "Y" if value == NEG_YES else "N")
            return _advance(line_user_id, payload, reply_token, doc)
    if step == "warehouse" and value == "w":
        warehouse = _offered(asking, params)
        if warehouse and _usable_warehouse(warehouse, doc.company):
            return _chose_warehouse(line_user_id, payload, reply_token, doc, warehouse)
    return _reply(reply_token, _text(_(STALE)))


def _offered(asking, params):
    try:
        return (asking.get("offered") or [])[int(params.get("k", ""))]
    except (ValueError, IndexError):
        return None


def _picked(line_user_id, payload, reply_token, doc, product):
    """选了已有物料：Express 非库存品（运费、服务费类主档）只记账，其余入库 / 出库。"""
    from pearnly_erp_portal.express import book_match

    if product.startswith(book_match.SHELF):
        product = book_match.take(doc.company, _book(doc, _result(doc)), product)
        if not product:   # 账套刚重读，那一件没有了
            return _reply(reply_token, [_text(_(STALE)), _question(doc, payload[ASKING])])
    row = frappe.db.get_value("ERP Product", product, ["express_code", "express_stock"], as_dict=True) or {}
    service = bool(row.get("express_code")) and not row.get("express_stock")
    return _row_done(line_user_id, payload, reply_token, doc, product=product, new=False,
                     item_type=line_rules.SERVICE if service else line_rules.GOODS)


def _row_done(line_user_id, payload, reply_token, doc, **values):
    asking = payload[ASKING]
    _set_rows(doc, payload, [asking["i"]], **values)
    rows = _undecided(choices_of(doc))
    _turn(asking)
    if rows:
        asking.update(step="row", i=rows[0])
        line_flow.keep(line_user_id, payload)
        return _reply(reply_token, _question(doc, asking))
    return _advance(line_user_id, payload, reply_token, doc)


def _chose_warehouse(line_user_id, payload, reply_token, doc, warehouse):
    value = choices_of(doc)
    value["warehouse"] = warehouse
    _save_choices(doc.name, value)
    doc.line_choices = json.dumps(value, ensure_ascii=False)
    payload["batch_warehouse"] = warehouse  # 同一批后面几张沿用，不再问
    return _advance(line_user_id, payload, reply_token, doc)


# ── 打字找 ───────────────────────────────────────────────────────────────────


def search(line_user_id, user, text, reply_token) -> bool:
    """停在「选已有物料」「仓库」（选项放不下按钮时）这一步收到的文字＝名称或编码。不在这几步返回 False。"""
    payload = line_flow.choices(line_user_id)
    asking = payload.get(ASKING) or {}
    step, wanted = asking.get("step"), str(text or "").strip()
    if step not in ("pick", "warehouse") or not wanted or not asking.get("intake"):
        return False
    if not asking.get("q"):  # 这版上线时正答到一半的：打的字照常认
        _turn(asking)
        line_flow.keep(line_user_id, payload)
    payload, doc = _current(line_user_id, user, {"n": asking["intake"], "q": asking["q"]})
    if not doc:
        return False
    # `_current` 重读了会话：下面记「列出的是哪几件」要记在重读的这份上，否则存回去的没有、打序号 / 点按钮都认不出
    # （12-03 拼车真机 #9：列出 12 件后打 4、点 4 都回「此选项已失效」）
    asking = payload.get(ASKING) or {}
    offered = list(asking.get("offered") or [])
    coded = step == "warehouse" and line_flow.by_code("warehouse", {"company": doc.company}, user, wanted)  # 打的是仓库编码「01」
    index = None if coded else typed_number(wanted, len(offered))
    if index is not None:
        # 列着序号（找到的物料、仓库）时打数字＝点第几个按钮（同 `line_flow.typed_number`）
        if step == "pick":
            return _picked(line_user_id, payload, reply_token, doc, offered[index]) or True
        if _usable_warehouse(offered[index], doc.company):
            return _chose_warehouse(line_user_id, payload, reply_token, doc, offered[index]) or True
    if step == "pick":
        found = _products(doc, wanted)
        similar = bool(found) and all(row[3] for row in found)
    else:
        exact, found = line_flow.find("warehouse", {"company": doc.company}, user, wanted)
        similar = bool(not exact and found) and line_flow.similar_to("warehouse", {"company": doc.company}, user, wanted)
        if exact:
            return _chose_warehouse(line_user_id, payload, reply_token, doc, exact) or True
    if not found:
        _turn(asking)  # 上一组已不在眼前：接着打的数字、点的按钮不再认它
        _reply(reply_token, [_text(_("No match for “{0}”").format(wanted[:40])), _question(doc, asking)])
        line_flow.keep(line_user_id, payload)
        return True
    # 结果太多：先列前 12 个可点，末行再请多打几个字（同共用层 `write_precheck.line_ask`，NLT 12-03 #11）
    more, found = len(found) > MAX_CHOICES, found[:MAX_CHOICES]
    if step == "pick" and len(found) == 1 and found[0][2]:
        return _picked(line_user_id, payload, reply_token, doc, found[0][0]) or True  # 编码准确命中
    _turn(asking)
    # 抬头写找到的总数：只多取了一件（`_products` 12 + 1）、不知道总数时写「12+」
    text = pick.results(_("Found {0}. Tap the number to choose:").format(f"{len(found)}+" if more else len(found)),
                        [row[1] for row in found], more, _("Too many matches; type a few more letters to narrow it down"),
                        note=_(pick.SIMILAR) if similar else "")
    extra = {"i": asking.get("i")} if step == "pick" else {}
    question = _list(asking, text, {"pick": "o", "warehouse": "w"}[step], [row[0] for row in found],
                     [str(index) for index in range(1, len(found) + 1)], **extra)
    line_flow.keep(line_user_id, payload)
    _reply(reply_token, question)
    return True


def _product_list(doc):
    """点「选已有物料」时：这张票的公司可用的启用物料前 13 件（判多少用，服务端带上限）→ ``[(物料, 编码 名称)]``。范围同打字找
    （`masters.selection.api_choices`：启用的、这家 Express 同步来的与本地档，别家同步来的不列），公司按这张票定、不读当前账号的公司
    （出题也会在后台重出，`current`）。"""
    from pearnly_erp_portal.masters import access as master_access

    rows = frappe.get_all("ERP Product", filters={"is_active": 1, master_access.OWNER: ["in", [doc.company, ""]]},
                          fields=["name", "code", "product_name"], order_by="product_name asc, name asc",
                          limit_page_length=pick.LIMIT + 1)
    more = [(row["code"], row["name"]) for row in _shelf(doc, "", pick.LIMIT + 1 - len(rows))]
    return [*((row.name, " ".join(part for part in (row.get("code"), row.get("product_name")) if part)) for row in rows), *more]


def _shelf(doc, text, limit) -> list:
    from pearnly_erp_portal.express import book_match

    return book_match.shelf(doc.company, _book(doc, _result(doc)), text, limit) if limit > 0 else []


def _products(doc, text):
    """这家公司可用的物料里按打的字找（同全部物料搜索框，`masters.search_rules`）→ ``[(物料, 名称 编码, 编码准确命中, 靠容错字)]``。
    「编码准确命中」同扫码认物料（`codes.candidates`：系统编码、内部编码、Express 编码、条码、二维码、售卖单位条码完全相同）。"""
    from pearnly_erp_portal.masters.selection import api_choices
    from pearnly_erp_portal.products import codes as product_codes

    rows = api_choices("product", doc.direction, txt=text, company=doc.company)
    try:
        coded = {row["name"] for row in product_codes.candidates(text, doc.company)}
    except product_codes.NotProductCode:
        coded = set()  # 打的是网址：不当码，只按打字找
    exact = [row for row in rows if row.name in coded]
    rows = exact if len(exact) == 1 else rows
    # 要写的那本里有、ERP 里选不到的列在最前（几件都是它们时也留位置给 ERP 的）：看不到它，人只能点「新建」，账本里就多一件
    there = [] if len(exact) == 1 else [(row["code"], row["name"], False, False) for row in _shelf(doc, text, MAX_CHOICES + 1)]
    found = [(row.name, " ".join(part for part in (row.get("code"), row.get("product_name")) if part), len(exact) == 1, bool(row.get("similar"))) for row in rows]
    return [*there[:max(MAX_CHOICES // 2, MAX_CHOICES + 1 - len(found))], *found][:MAX_CHOICES + 1]


__all__ = ["ACTION", "ASKING", "adopt", "answer", "choices_of", "current", "heading", "is_step", "prepare", "refresh", "search", "start"]
