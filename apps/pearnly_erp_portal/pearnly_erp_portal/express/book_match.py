"""写入前按「这张单写进的那本账套」认主档（评估 docs/work/2026-11-30-masters-match-at-write.md）。

主档同步只把**现用账套**落进 ERP（`express.masters._land`，11-13 年度账套事故后的设计），而且有时间差；识别那一刻只查 ERP 的话，
账套里本来就有的商品 / 客户 / 供应商 / 仓库会被当成「没有」而提新建（11-30 云端真机）。这里是 A 类主档（ERP 有镜像、CC 的判断靠镜像）
统一的取数入口，判断不押在「同步已完成」上：

- 写进哪本：与写账准备同一个式子 `target.pick(公司, 单据日期, 本对话账套)`（CC 对话 / 代录里是本对话账套，网页 / LINE 按单据日期）。
  只认这一本：不在别的账套、别家公司、别的租户里找。接 MR.ERP 的公司不走这里（主档整读全落 ERP，见 :func:`mrerp_waiting`）。
- 这本账套已读回的整套主档（`express.facts`）：商品按编码 / 条码，其次规范化品名（同写账规则「Express 有同名就照名取」的
  ``item_norm``），**唯一才认**，几条都像不认（照现有选项交人选）；客户 / 供应商按税号 + 分店唯一才认；仓库按仓码、名称、唯一空白仓认主仓。
- 物料层（`products.line_memory`）不依赖这里：调用方把 :func:`matcher` 给的回调交进去（ERP 认不出时才调）。
- 认出就按「这家公司 + Express 编码」认领已有的 ERP 档、没有就照落库同一套字段补建（`express.masters.claim`），之后现用账套落库按码认它。
- 主档可信吗（:func:`settle`）：读请求在途、读好了还没取、最近一次读失败、还没读过 → 不可信（「正在读取 Express 账套」，`express.masters_reading`，
  并按需发起读取）；认不出而资料存下超过 :data:`FRESH` → 按需重读一次再定（非现用账套没有自动同步，靠这一条跟上；不加定时任务）。
  读回成功且确实没有，才交回「新建」。

不新增识别调用；读账套只在「认不出」且资料旧、或资料不可信时按需发起（同一份账套同时只一件）。同一请求内资料按「账套键 + 存下时刻」缓存。
"""
import time

import frappe

from pearnly_core.express_rules.push.choices import item_norm

READY, WAITING = "ready", "waiting"
READING = "express.masters_reading"   # = `express.contracts.READING`（复用既有原因码与文案）
MRERP_READING = "collection.mrerp_reading"  # MR.ERP 主档还在读（既有原因码与文案）
FRESH = 10 * 60  # 认不出时，资料存下超过这么久就按需重读一次再定（秒）
_CACHE = "pearnly_book_match"


# ── 写进哪本 ──────────────────────────────────────────────────────────────────


def _company_row(company):
    if not company:
        return None
    return frappe.db.get_value("ERP Company", company, ["name", "tax_id", "branch", "company_name", "express_enabled",
                                                        "mrerp_enabled"], as_dict=True)


def book_for(company, day=None, session_id="") -> dict | None:
    """这张单写进的那本 Express 账套（`books.for_company` 那一项）；不接 Express、接 MR.ERP、选不出账套回 None。
    ``session_id``：后台任务里代 CC 对话收单时带上那段对话（本对话账套），对话里调用时不用给。"""
    from frappe.utils import nowdate

    from pearnly_erp_portal.express import conversation, target

    row = _company_row(company)
    if not row or not row.get("express_enabled") or row.get("mrerp_enabled"):
        return None
    with conversation.for_session(session_id):
        picked = target.pick(row, str(day or nowdate())[:10], conversation.wanted(row))
    return picked.get("book") or None


def answer_key(company, day=None, session_id="", recorded="") -> str:
    """这张单（``day``）要人定的答案记在哪一本名下（`choices` 的 ``book``，12-29）：就是它写进的那一本的账套键，Express、MR.ERP 同一个取法——
    CC 对话 / 代录里是本对话账套，单上记过的（``recorded``）照它，其余按单据日期。没接账本、还没定写哪本的回空串。选过的那本此刻不在名单里的
    （位置去掉、电脑没报上来）仍是那一本：单停着等它回来、写进它（D-213），答案记在它名下，回来不再问一遍（D-289）。"""
    return answer_book(company, day, session_id, recorded)[0]


def answer_book(company, day=None, session_id="", recorded="") -> tuple:
    """:func:`answer_key` 与那本此刻在不在 ``(账套键, 在不在)``。不在的那本里有什么编码核不了：记编码的答案（选了已有的物料、对方）先看这一项，
    不在就不记、等它回来再问——ERP 档上的编码可能是别的那本里的（D-257）。"""
    row = _company_row(company)
    if not row or not (row.get("express_enabled") or row.get("mrerp_enabled")):
        return "", False
    from frappe.utils import nowdate

    from pearnly_erp_portal.express import conversation, target

    day = str(day or nowdate())[:10]
    with conversation.for_session(session_id):
        if row.get("mrerp_enabled"):
            from pearnly_erp_portal.mrerp import push as mrerp_push

            picked = mrerp_push.picked_for(company, day, recorded or None)
        else:
            picked = target.pick(row, day, conversation.wanted_for(row, recorded))
    key = str((picked.get("book") or {}).get("key") or "")
    return (key, True) if key else (str(picked.get("away") or ""), False)


# ── 资料与可信 ────────────────────────────────────────────────────────────────


def _cache() -> dict:
    found = getattr(frappe.local, _CACHE, None)
    if found is None:
        found = {}
        setattr(frappe.local, _CACHE, found)
    return found


def data_of(book) -> dict | None:
    """这本账套已读回的整套主档（带检索表，同一请求内按存下时刻缓存）；没读过回 None。"""
    from pearnly_erp_portal.express import facts

    key = (book or {}).get("key")
    if not key:
        return None
    stamp = facts.saved_at(key)
    if stamp is None:
        return None
    cached = _cache().get(key)
    if cached and cached[0] == stamp:
        return cached[1]
    data = facts.load(key)
    if not isinstance(data, dict):
        return None
    _cache()[key] = (stamp, data)
    return data


def settle(company, book, unresolved=False) -> str:
    """这本账套的主档此刻能不能当准（:data:`READY`），还是要等读回（:data:`WAITING`）。读好了没取的在这里存下（`masters.ensure`）；
    在读、最近一次读失败、还没读过 → 等（并按需发起读取：同一份账套同时只一件，没有电脑能读不建）。``unresolved``：有认不出的，
    资料存下超过 :data:`FRESH` 就再读一次（非现用账套没有自动同步）；没有电脑能读时照现有资料定。"""
    from pearnly_core.cc_desktop import requests
    from pearnly_erp_portal.express import facts, masters

    key = masters._request_key(book)
    made = requests.find(masters.KIND, key)
    if made is not None and made["status"] == "done":
        masters.ensure(company, book)  # 存成资料（现用账套另排落库）
        made = requests.find(masters.KIND, key)
    if made is not None:
        requests.wanted(made)  # 自动排着的那件：有人等着录这张了，提到前面读（D-190）
        return WAITING
    last = requests.latest(masters.KIND, key)
    stamp = facts.saved_at(book["key"])
    reachable = requests.waiting(masters.KIND, book["key"]) is None
    failed = last is not None and last.get("status") == "failed"
    if stamp is None or failed:
        if reachable and not _recently(last):
            masters.ensure(company, book)  # 读失败的隔 :data:`RETRY_AFTER_FAILURE` 再请（同 Cowork），这期间照实等
        return WAITING
    if unresolved and time.time() - stamp > FRESH and reachable:
        masters.ensure(company, book)  # 没在读就请电脑再读一次（读回一律刷新这份资料，非现用账套也是，`masters._land`）
        return WAITING
    return READY


def masters_hold(book) -> str:
    """这份账套的主档还没能当准时，此刻在等什么（`express.contracts` 的原因码；12-03 B 下半截，判法同公司页主档同步
    `masters._request`）：有电脑在读、或马上会请电脑读 → :data:`READING`（会自己好）；没有一台够得到 → 没有能写的电脑；够得到的
    都关着 / 没有登录 CC 的电脑 → 电脑离线；都太旧 → 要更新 CC 桌面版；最近一次读失败、还没到再读的时候 → 读失败。"""
    from pearnly_core.cc_desktop import requests
    from pearnly_erp_portal.express import contracts

    if not book or not book.get("key"):
        return READING
    kind, key = contracts.MASTERS_KIND, contracts.MASTERS_REQUEST + book["key"]  # = `masters._request_key`
    if requests.find(kind, key) is not None:
        return READING
    waiting = (requests.waiting(kind, book["key"]) or {}).get("reason")
    if waiting == "unreachable":
        return contracts.NO_WRITER
    if waiting == "update_needed":
        return contracts.MASTERS_UPDATE
    if waiting:
        return contracts.MASTERS_OFFLINE
    if _recently(requests.latest(kind, key)):
        return contracts.MASTERS_FAILED
    return READING


RETRY_AFTER_FAILURE = 10 * 60  # 读失败后多久再请电脑读（秒，同 Cowork `account_masters.RETRY_AFTER_FAILURE`）


def _recently(last) -> bool:
    """最近一次读是不是刚失败（不到 :data:`RETRY_AFTER_FAILURE`）。"""
    if not last or last.get("status") != "failed" or not last.get("requested_at"):
        return False
    from frappe.utils import get_datetime, now_datetime

    return (now_datetime() - get_datetime(last["requested_at"])).total_seconds() < RETRY_AFTER_FAILURE


def mrerp_waiting(company) -> bool:
    """接 MR.ERP 的公司：主档整读还没做完（排队 / 读取中 / 落库中），这时认不出不能当「没有」。"""
    from pearnly_erp_portal.express import masters

    row = frappe.db.get_value("ERP Company", company, ["mrerp_enabled", "express_sync_state"], as_dict=True) if company else None
    return bool(row and row.mrerp_enabled and row.express_sync_state in (masters.QUEUED, masters.READING, masters.SYNCING))


# ── 认 ───────────────────────────────────────────────────────────────────────


def _index(data, name):
    """检索表（同一份资料只建一次）。"""
    from pearnly_erp_portal.express import contracts

    built = data.setdefault("__index__", {})
    if name in built:
        return built[name]
    if name == "products":
        rows = contracts.rows(data.get("products"))
        by_code, by_barcode, by_name = {}, {}, {}
        for row in rows:
            code = str(row["code"]).strip()
            by_code.setdefault(code, row)
            by_code.setdefault(code.replace("\xa0", " "), row)
            barcode = str(row.get("barcode") or "").strip()
            if barcode:
                by_barcode.setdefault(barcode, []).append(row)
            label = item_norm(row.get("name"))
            if label:
                by_name.setdefault(label, []).append(row)
        built[name] = (by_code, by_barcode, by_name)
    else:
        by_tax = {}
        for raw in contracts.rows(data.get(name)):
            item = contracts.party(raw)
            if item["tax_id"]:
                by_tax.setdefault((item["tax_id"], item["branch"]), []).append(item)
        built[name] = by_tax
    return built[name]


def product_row(line, data) -> tuple:
    """票上这一行在账套存货表里是哪一件：``(那一行或 None, 像的有几件)``。编码 / 条码优先（唯一），其次规范化品名（唯一）。"""
    if not data:
        return None, 0
    by_code, by_barcode, by_name = _index(data, "products")
    for field in ("code", "barcode"):
        value = str((line or {}).get(field) or "").strip()
        if not value:
            continue
        if value in by_code:
            return by_code[value], 1
        found = by_barcode.get(value) or []
        if len(found) == 1:
            return found[0], 1
    found = by_name.get(item_norm((line or {}).get("description"))) or []
    return (found[0], 1) if len(found) == 1 else (None, len(found))


def product(line, company, book) -> tuple:
    """这一行按本单账套认出的 ERP 商品：``({product, express_non_stock} 或 None, 像的有几件)``；认出的在 ERP 里认领或补建。"""
    from pearnly_erp_portal.express import contracts, masters
    from pearnly_erp_portal.products import service

    data = data_of(book)
    raw, count = product_row(line, data)
    if raw is None:
        return None, count
    item = contracts.product(raw, contracts.unit_names(data))
    values = masters.product_values(company, item)
    if not service.taken("code", item["code"], owner=company):
        values["code"] = item["code"]
    if item["barcode"] and not service.taken("barcode", item["barcode"], owner=company):
        values["barcode"] = item["barcode"]
    name = masters.claim(masters.PRODUCT, company, book, values)
    if not name:
        return None, count
    return {"product": name, "express_non_stock": not item["stock"]}, 1


SHELF = "ledger:"   # 物料题的选项值：要写的那本里有、ERP 里没有在用档的那一件，后面是它在那本里的编码


def shelf(company, book, text="", limit=20) -> list:
    """要写的那本不是现用的：那本里有、ERP 里没有同名在用档的库存品 ``[{"code", "ref", "name"}]``，按打的字找（名称、编码）。选不到它们，人就只能点「新建」，
    账本里会多建一件。现用的那本里的都在 ERP 里，不用列。"""
    from pearnly_core.desk import text_search
    from pearnly_erp_portal.express import book_codes, book_switch
    from pearnly_erp_portal.masters import access as master_access

    if not book or book["key"] == book_switch.last_landed(company):
        return []
    found = [row for code, row in book_codes.stock_rows(data_of(book) or {}).items() if not text or text_search.matches([code, row.get("name") or ""], text)][:limit * 5]
    names = [str(row.get("name") or "") for row in found]
    used = {book_codes.item_key(row.product_name) for row in frappe.get_all("ERP Product", filters={master_access.OWNER: company, "is_active": 1, "product_name": ["in", names]},  # bounded: 只查上面取出的那几件（最多 100 个名称）
                                                                             fields=["product_name"], limit_page_length=0)} if names else set()  # bounded: 上面那几件
    return [{"code": f"{SHELF}{row['code']}", "ref": "", "name": f"{row['code']} {row.get('name') or ''}".strip()} for row in found if book_codes.item_key(row.get("name")) not in used][:limit]


def take(company, book, value) -> str | None:
    """物料题上选的：ERP 物料原样回；:func:`shelf` 里的在 ERP 里启用或补建一条，回它的档名；都不是回 None。"""
    value = str(value or "")
    if not value.startswith(SHELF):
        return value if value and frappe.db.exists("ERP Product", value) else None
    if value[len(SHELF):] not in _index(data_of(book) or {}, "products")[0]:
        return None
    return (product({"code": value[len(SHELF):]}, company, book)[0] or {}).get("product")


def matcher(company, book):
    """交给 `products.line_memory` 的「按本单账套认」回调；没有账套回 None（照旧只认 ERP）。"""
    if not book:
        return None
    return lambda line: product(line, company, book)


def parties(kind, company, day=None) -> list | None:
    """本单账套已读回的客户 / 供应商表（``customers`` / ``suppliers``，`contracts.party` 的样子，按编码排）：收款选客户等「从账本档里挑」
    的地方按它列，不等主档同步落进 ERP（11-30 收款选客户为空：ERP 里只有现用账套落的档）。没有账套、没读过回 None（调用方照旧查 ERP）。"""
    from pearnly_erp_portal.express import contracts

    book = book_for(company, day)
    data = data_of(book) if book else None
    if data is None:
        return None
    built = data.setdefault("__index__", {})
    key = "list:" + kind
    if key not in built:
        built[key] = sorted((contracts.party(raw) for raw in contracts.rows(data.get(kind))), key=lambda item: item["code"])
    return built[key]


def party_values(kind, company, tax_id, branch="", day=None):
    """本单账套里同税号 + 分店唯一的那条对方（``supplier`` / ``customer``）→ ``(账套, ERP 档要写的字段)``；认不出回 None。只读：
    提交时 :func:`party` 按它认领或补建，提交前的写账判定按它算「提交时会挂上的档」（`push.form_document`）。"""
    from pearnly_erp_portal.express import contracts, masters

    tax = contracts.tax13(tax_id)
    if not tax:
        return None
    book = book_for(company, day)
    data = data_of(book) if book else None
    if not data:
        return None
    found = _index(data, "suppliers" if kind == "supplier" else "customers").get((tax, contracts.branch5(branch))) or []
    if len(found) != 1:
        return None
    doctype = masters.SUPPLIER if kind == "supplier" else masters.CUSTOMER
    return book, masters.party_values(doctype, company, found[0])


def party(kind, company, tax_id, branch="", day=None) -> str | None:
    """提交时 ERP 认不出的对方（``supplier`` / ``customer``）：按本单账套同税号 + 分店唯一的那条认领或补建 ERP 档；认不出回 None。"""
    from pearnly_erp_portal.express import masters

    found = party_values(kind, company, tax_id, branch, day)
    if not found:
        return None
    doctype = masters.SUPPLIER if kind == "supplier" else masters.CUSTOMER
    return masters.claim(doctype, company, found[0], found[1])


def warehouse_code(warehouse, day=None) -> str:
    """ERP 仓库在 Express 里的仓码；还没挂码时按本单账套的仓库表认一次并挂上（同落库口径：按名称；这家公司唯一一个没码的仓认作主仓），
    认不出回空串（照旧停在「仓库在 Express 里没有对应」）。"""
    from pearnly_erp_portal.express import contracts

    if not warehouse:
        return ""
    code = frappe.db.get_value("ERP Warehouse", warehouse, "express_code")
    if code:
        return code
    row = frappe.db.get_value("ERP Warehouse", warehouse, ["name", "company", "warehouse_name"], as_dict=True)
    if not row or not row.company:
        return ""
    book = book_for(row.company, day)
    data = data_of(book) if book else None
    if not data:
        return ""
    rows = frappe.get_all("ERP Warehouse", filters={"company": row.company},  # bounded: 一家公司的仓
                          fields=["name", "warehouse_name", "express_code"], limit_page_length=0)
    used = {str(item.express_code) for item in rows if item.express_code}
    codes = {str(raw["code"]).strip()[:4]: str(raw.get("name") or raw["code"]).strip()
             for raw in contracts.rows(data.get("warehouses"))}
    label = str(row.warehouse_name or "").strip().casefold()
    named = [code for code, name in codes.items() if name.casefold() == label and code not in used]
    main = str((data.get("settings") or {}).get("mainloc") or "").strip()
    free = [item for item in rows if not item.express_code]
    code = named[0] if len(named) == 1 else (main if main in codes and main not in used and len(free) == 1 else "")
    if code:
        # 只在这个仓还没挂码时写一次（同落库 `_warehouses` 认领）；同一本账套同一个仓认出的码相同
        frappe.db.set_value("ERP Warehouse", warehouse, {"express_code": code,
                                                         "express_book": str(book.get("label") or "")[:140]},
                            update_modified=False)
    return code


__all__ = ["FRESH", "MRERP_READING", "READING", "READY", "WAITING", "book_for", "data_of", "masters_hold", "matcher", "mrerp_waiting",
           "parties", "party", "product", "product_row", "settle", "warehouse_code"]
