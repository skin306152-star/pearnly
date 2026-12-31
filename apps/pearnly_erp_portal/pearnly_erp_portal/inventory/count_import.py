"""盘点表导入的成批部分（12-31：线上 883 行逐行认码、逐行认仓等了 68 秒，带实盘数的更慢）。

行的取舍、先后与逐行进时相同，规则在 `count.apply_import`；这里只管一次取齐与成批写：

- :class:`Codes`：表里全部码一次认完（`products.codes.candidates_of`，口径同扫码 ``products_of_code``）；
- :class:`Places`：同一个仓名只认一次；
- :class:`Batch`：盘点里还没有的行，连同实盘记录成批写（`express.bulk`），落库的字段与逐条 ``_insert_item`` + ``add_entry`` 相同。
"""
import time

import frappe
from frappe import _
from frappe.utils import flt, now_datetime
from frappe.utils.background_jobs import is_job_enqueued

from pearnly_core.desk import scan_codes, text_search
from pearnly_core.transaction import conflicts
from pearnly_erp_portal.express import bulk
from pearnly_erp_portal.inventory import count_state, positions, stock as stock_service, warehouses
from pearnly_erp_portal.products import codes, gs1

ROWS = 200
# 不超过这么多行当场进，更多的排后台、显示进度。最慢的是全新物料（逐件建档）：本机约 0.016 秒一行，12-31 线上同类操作比本机慢 6–12 倍，
# 按 0.2 秒一行算 30 行约 6 秒。耗时随行数直线上升、没有拐点，这里定的是「当场最多等几秒」；它只决定在哪儿进，不限制能传多少行
INLINE_ROWS = 30
TIMEOUT = 1800
KEEP_SECONDS = 3600  # 进度与结果留多久
STARTING_SECONDS = 5  # 刚发起时请求可能还没提交、任务还没排上
QUIET_SECONDS = 180  # 开始后这么久没有新进度，就当后台进程已经没了（一段最多几秒）
IMPORTING = "The sheet is still being imported"
# 认一行商品的先后：内部编码、系统编码、条码
CODES = ("internal_code", "product_code", "barcode")
PRODUCT_FIELDS = ("name", "product_name", "code", "internal_code", "express_code", "barcode", "qr_payload", "unit", "base_unit",
                  "is_active", "track_serial", "origin", "origin_name")


def _codes(row) -> list:
    return [code for code in ((row.get(key) or "").strip() for key in CODES) if code]


def _forms(code) -> set:
    wanted = gs1.lookup(code)
    return {text_search.spelled(form) for form in wanted["exact"] + wanted["gtin"]}


class Codes:
    """表里的码 → 命中的商品。撞号的几件都在，由调用方决定（只有一件才认）。"""

    def __init__(self, rows, company):
        self.company = company
        wanted = {code for row in rows for code in _codes(row) if not scan_codes.web_address(code)}
        self.found = codes.candidates_of(wanted, company)
        # 停用商品的码照样认出这件（`count.products_of_code`）
        self.found.update(codes.candidates_of([code for code, hits in self.found.items() if not hits], company, active_only=False))
        names = sorted({hit["name"] for hits in self.found.values() for hit in hits})
        self.products = {}
        for start in range(0, len(names), codes.CHUNK):
            for product in frappe.get_all(codes.PRODUCT, filters={"name": ["in", names[start:start + codes.CHUNK]]},  # loop-query: 每 CHUNK 件取一次
                                          fields=list(PRODUCT_FIELDS), limit_page_length=codes.CHUNK):
                self.products[product.name] = product
        self.fresh = set()  # 这次导入当场新建的物料占的码：之后的行碰到这些码要现查

    def _hits(self, code) -> list:
        if self.fresh and self.fresh & _forms(code):
            from pearnly_erp_portal.inventory import count

            return count.products_of_code(code, self.company)
        return self.found.get(code, [])

    def product(self, row):
        """这一行是哪件商品：编码一列认不准（撞号几件）就当认不到，交回问题清单，不默认挑一件。"""
        for code in _codes(row):
            hits = self._hits(code)
            if len(hits) == 1:
                name = hits[0]["name"]
                if name not in self.products:
                    self.products[name] = frappe.db.get_value(codes.PRODUCT, name, list(PRODUCT_FIELDS), as_dict=True)  # loop-query: 只有这次当场新建过的码才会走到
                return self.products[name]
        return None

    def unused(self, row) -> bool:
        """这一行有码，而且每个码系统里都没有（才能当场建）。"""
        wanted = _codes(row)
        return bool(wanted) and not any(self._hits(code) for code in wanted)

    def created(self, product) -> None:
        self.products[product["name"]] = product
        for field in codes.FIELDS:
            if product.get(field):
                self.fresh |= _forms(product[field])


class Places:
    """表里的仓名 → 这家公司启用着的仓；认不出回 None。空着的用盘点单的仓。

    整张表只写了一个仓名、系统里又没有它：那是对方自己的叫法，用建盘点时人选的仓（12-31；上传的是人家自己的表，不因叫法对不上整张丢）。
    写了几个仓名的不替人猜。名字是系统里已停用的仓，不算「没有它」，照旧不收。"""

    def __init__(self, rows, fallback, company):
        self.fallback, self.company, self.found = fallback, company, {}
        self.names = {name for name in (str(row.get("warehouse") or "").strip() for row in rows) if name}

    def find(self, value):
        value = str(value or "").strip()
        if value not in self.found:
            try:
                name = warehouses.resolve(value, create=False, company=self.company) if value else None
                if not name and (not value or self.names == {value}):
                    name = warehouses.required(self.fallback, company=self.company)
                self.found[value] = name
            except frappe.ValidationError:
                frappe.clear_last_message()  # 原因写进问题清单；不再另弹一次提示
                self.found[value] = None
        return self.found[value]


class Batch:
    """等着成批写的行 ``(物料, 仓, 表里那一行, 仓位)``。"""

    def __init__(self, task):
        self.task, self.waiting, self.spots = task, [], {}

    def refusal(self, warehouse, row) -> str:
        """带实盘数的行，仓位不在这个仓的清单里：回那句原因（这一行列进问题行，别的行照进）；没有就回空串。"""
        if row.get("counted_qty") is None:
            return ""
        try:
            self._location(warehouse, row.get("location"))
        except frappe.ValidationError as error:
            frappe.clear_last_message()
            return str(error)
        return ""

    def add(self, product, warehouse, row) -> None:
        location = self._location(warehouse, row.get("location")) if row.get("counted_qty") is not None else ""
        self.waiting.append((product, warehouse, row, location))

    def write(self) -> None:
        """盘点里还没有的「物料 × 仓」成批新建；已有的、同一段里重复的，照先后逐行进（后写的为准）。写完提交、重新锁住盘点。"""
        from pearnly_erp_portal.inventory import count

        rows, self.waiting = self.waiting, []
        if not rows:
            return
        # 预留编号会先提交（放开盘点锁）：在读任何东西之前做，锁回来之后再看盘点里有什么
        names = bulk.reserve(count.ITEM, len(rows))
        entry_names = bulk.reserve(count.ENTRY, sum(item[2].get("counted_qty") is not None for item in rows) or 1)
        # 撞上别人同时出入库（死锁）只重来这一段：前面的在预留编号时已提交
        conflicts.attempt(self._write, count, rows, names, entry_names)
        frappe.db.commit()
        count_state.lock_task(self.task.name)

    def _write(self, count, rows, names, entry_names) -> None:
        count_state.lock_task(self.task.name)
        stock_service.lock_products({item[0]["name"] for item in rows})  # 先物料后结存，与出入库同一个先后
        present = {(item.product, item.warehouse) for item in frappe.get_all(  # bounded: 这一段的物料在这份盘点里的行
            count.ITEM, filters={"count": self.task.name, "product": ["in", sorted({item[0]["name"] for item in rows})]},
            fields=["product", "warehouse"], limit_page_length=0)}
        fresh, again = [], []
        for item in rows:
            key = (item[0]["name"], item[1])
            (again if key in present else fresh).append(item)
            present.add(key)
        self._insert(count, fresh, names, entry_names)
        for product, warehouse, row, _location in again:
            count.import_row(self.task, product, warehouse, row)  # loop-query: 只有已在盘点里的、同表写了两次的行
        count._refresh_totals(self.task.name)  # 每段都算：中途停下时，列表上的数与已进的行对得上

    def _location(self, warehouse, value) -> str:
        """表里写的是仓位编码也认（11-07），换成这一行所在仓的仓位名称；仓建了清单就只能是清单里在用的。"""
        key = (warehouse, str(value or "").strip())
        if key not in self.spots:
            self.spots[key] = positions.check(warehouse, positions.resolve(warehouse, key[1]) or None) if key[1] else ""
        return self.spots[key]

    def _insert(self, count, rows, names, entry_names) -> None:
        if not rows:
            return
        task = self.task.name
        tokens = {}
        counted = sorted({item[0]["name"] for item in rows if item[2].get("counted_qty") is not None})
        if counted:
            tokens = count_state.stock_tokens(counted, for_update=True)
            for seen in frappe.get_all(count.ITEM, filters={"count": task, "counted": 1, "product": ["in", counted]},  # bounded: 这一段的物料
                                       fields=["product", "stock_token"], limit_page_length=0):
                if seen.stock_token and seen.stock_token != tokens[seen.product]:
                    frappe.throw(_("Stock changed during counting. Recount the affected products."))
        balances = stock_service.current_balances({(item[0]["name"], item[1]) for item in rows})
        spare = iter(entry_names)
        docs = []
        with count_state.bulk_rows(task):
            for (product, warehouse, row, location), name in zip(rows, names):
                balance = balances.get((product["name"], warehouse), stock_service.contracts.ZERO_BALANCE)
                book_qty = balance.qty if row.get("book_qty") is None else row["book_qty"]
                values = {**count._item_values(task, product, warehouse, book_qty), "difference": 0}
                if row.get("counted_qty") is not None:
                    quantity, moment = flt(row["counted_qty"], 3), now_datetime()
                    values.update(counted=1, counted_qty=quantity, last_counted_at=moment, last_counted_by=frappe.session.user,
                                  basis_qty=balance.qty, basis_set=1, basis_unit_cost=balance.unit or 0,
                                  basis_cost_known=int(balance.unit is not None), stock_token=tokens[product["name"]],
                                  difference=flt(quantity - flt(balance.qty, 3), 3))
                    docs.append(bulk.prepare(count.ENTRY, {
                        "count": task, "item": name, "product": product["name"], "warehouse": warehouse,
                        "location": location, "qty": quantity,
                        "request_id": f"import:{task}:{name}", "source": "Import", "counted_by": frappe.session.user,
                        "counted_at": moment, "version": 1}, next(spare), express_sync=False))
                docs.append(bulk.prepare(count.ITEM, values, name, express_sync=False))
        bulk.write(docs)


# ── 后台导入：进度放缓存，页面按任务号来问 ─────────────────────────────────────


def _key(job) -> str:
    return f"erp-count-import:{job}"


def _read(name):
    return frappe.cache.get_value(_key(name), expires=True, use_local_cache=False)  # 直读 Redis，不用本次请求里读过的旧值


def _save(job, **values) -> None:
    held = _read(job) or {}
    frappe.cache.set_value(_key(job), {**held, **values, "at": time.time()}, expires_in_sec=KEEP_SECONDS)


def _live(job, held) -> bool:
    """还在排队或在跑。进程被杀（重启、内存不够）时缓存里还写着在跑：再看任务本身在不在、多久没动静。"""
    return held.get("status") in ("queued", "running") and is_job_enqueued(_key(job)) and (
        held["status"] == "queued" or time.time() - held["at"] < QUIET_SECONDS)


def refuse_while_importing(count) -> None:
    """表还在进时不许结束、删除这份盘点：会只锁住半张表。"""
    job = _read(count)
    if job and _live(job, _read(job) or {}):
        frappe.throw(_(IMPORTING))


def start(count, file_url, total) -> dict:
    job = frappe.generate_hash(length=32)
    _save(job, user=frappe.session.user, status="queued", done=0, total=total, name=count)
    frappe.cache.set_value(_key(count), job, expires_in_sec=KEEP_SECONDS)
    frappe.enqueue("pearnly_erp_portal.inventory.count_import.run", queue="default", timeout=TIMEOUT, enqueue_after_commit=True,
                   job_id=_key(job), job=job, count=count, file_url=file_url, lang=frappe.local.lang)
    return {"job": job, "total": total}


def state(job) -> dict:
    held = _read(str(job or "")) or {}
    if not held or held["user"] != frappe.session.user:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    if held["status"] in ("queued", "running") and time.time() - held["at"] > STARTING_SECONDS and not _live(job, held):
        held = _read(job) or held  # 任务可能就在刚才这一下做完了
        if held["status"] in ("queued", "running"):
            held = {**held, "status": "failed", "error": _("Import failed")}
    return {key: value for key, value in held.items() if key not in ("user", "at")}


def run(job, count, file_url, lang=None) -> None:
    """后台任务：以发起人的身份（``frappe.enqueue`` 带着）把表并进盘点。业务上的拒绝照原话给页面，程序错误只给一句、细节进错误日志。"""
    from pearnly_core.execution import language
    from pearnly_erp_portal.inventory import api, count as counts

    language.settle(lang)
    try:
        rows, problems = api._stock_rows(file_url)
        _save(job, status="running")
        done = counts.apply_import(count=count, rows=rows, progress=lambda at: _save(job, done=at))
        frappe.db.commit()
    except Exception as error:  # noqa: BLE001 - 收尾：结果一定写给页面，不让进度条一直等
        frappe.db.rollback()
        refused = isinstance(error, frappe.ValidationError)
        if not refused:
            frappe.log_error(title="Stock count import failed", reference_doctype=counts.COUNT, reference_name=count)
            frappe.db.commit()
        _save(job, status="failed", error=str(error) if refused and str(error) else _("Import failed"))
        return
    _save(job, status="done", done=len(rows), rows=done["rows"], counted=done["counted"], problems=done["problems"] + problems)
