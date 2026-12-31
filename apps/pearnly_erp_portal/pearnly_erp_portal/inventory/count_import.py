"""盘点表导入的成批部分（12-31：线上 883 行逐行认码、逐行认仓等了 68 秒，带实盘数的更慢）。

行的取舍、先后与逐行进时相同，规则在 `count.apply_import`；这里只管一次取齐与成批写：

- :class:`Codes`：表里全部码一次认完（`products.codes.candidates_of`，口径同扫码 ``products_of_code``）；
- :class:`Batch`：盘点里还没有的行，连同实盘记录成批写（`express.bulk`）。表就是账本：不读系统库存、不认系统的仓（用户 12-31）。
"""
import time

import frappe
from frappe import _
from frappe.utils import flt, now_datetime
from frappe.utils.background_jobs import is_job_enqueued

from pearnly_core.desk import scan_codes, text_search
from pearnly_core.transaction import conflicts
from pearnly_erp_portal.express import bulk
from pearnly_erp_portal.inventory import count_state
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


class Batch:
    """等着成批写的行 ``(物料, 表里那一行)``。"""

    def __init__(self, task):
        self.task, self.waiting = task, []

    def add(self, product, row) -> None:
        self.waiting.append((product, row))

    def write(self) -> None:
        """盘点里还没有的「物料 × 表里的仓名 × 单位」成批新建；前面几段已经有的加上去。写完提交、重新锁住盘点。"""
        from pearnly_erp_portal.inventory import count

        rows, self.waiting = self.waiting, []
        if not rows:
            return
        # 预留编号会先提交（放开盘点锁）：在读任何东西之前做，锁回来之后再看盘点里有什么
        names = bulk.reserve(count.ITEM, len(rows))
        entry_names = bulk.reserve(count.ENTRY, sum(row.get("counted_qty") is not None for _product, row in rows) or 1)
        # 撞上数据库冲突只重来这一段：前面的在预留编号时已提交
        conflicts.attempt(self._write, count, rows, names, entry_names)
        frappe.db.commit()
        count_state.lock_task(self.task.name)

    def _write(self, count, rows, names, entry_names) -> None:
        count_state.lock_task(self.task.name)
        present = {(item.product, item.sheet_warehouse or "", item.unit or ""): item.name for item in frappe.get_all(  # bounded: 这一段的物料在这份盘点里的行
            count.ITEM, filters={"count": self.task.name, "product": ["in", sorted({product["name"] for product, _row in rows})]},
            fields=["name", "product", "sheet_warehouse", "unit"], limit_page_length=0)}
        groups = {}  # 同一件货、同一个仓名、同一个单位写了几行的并在一起
        for product, row in rows:
            groups.setdefault(count.sheet_key(product, row), []).append((product, row))
        task, spare, unused, docs, moment = self.task, iter(entry_names), iter(names), [], now_datetime()
        with count_state.bulk_rows(task.name):
            for key, group in groups.items():
                product, first = group[0]
                book = flt(sum(flt(row.get("book_qty") or 0, 3) for _product, row in group), 3)
                found = [row for _product, row in group if row.get("counted_qty") is not None]
                quantity = flt(sum(flt(row["counted_qty"], 3) for row in found), 3)
                name = present.get(key)
                if name:
                    self._add(name, book, len(found), quantity, moment)
                else:
                    name = next(unused)
                    values = {**count._item_values(task.name, product, task.warehouse, 0, sheet=first), "book_qty": book, "difference": 0}
                    if found:
                        values.update(counted=1, counted_qty=quantity, last_counted_at=moment, last_counted_by=frappe.session.user,
                                      basis_qty=book, basis_set=1, basis_unit_cost=0, basis_cost_known=0, difference=flt(quantity - book, 3))
                    docs.append(bulk.prepare(count.ITEM, values, name, express_sync=False))
                for row in found:
                    entry = next(spare)
                    docs.append(bulk.prepare(count.ENTRY, {
                        "count": task.name, "item": name, "product": product["name"], "warehouse": task.warehouse,
                        "location": count._sheet_text(row.get("location")), "qty": flt(row["counted_qty"], 3),
                        "request_id": f"import:{task.name}:{entry}", "source": "Import", "counted_by": frappe.session.user,
                        "counted_at": moment, "version": 1}, entry, express_sync=False))
        if docs:
            bulk.write(docs)
        count._refresh_totals(task.name)  # 每段都算：中途停下时，列表上的数与已进的行对得上

    @staticmethod
    def _add(name, book, found, quantity, moment) -> None:
        """前面几段已经进过的行：账面与实盘加上去（盘点单行锁内的相对更新，各列照先后用新值算）。"""
        frappe.db.sql("""update `tabERP Stock Count Item` set book_qty = book_qty + %(book)s,
            counted_qty = if(counted = 1, counted_qty, 0) + %(quantity)s, counted = if(%(found)s > 0, 1, counted), basis_set = counted,
            basis_qty = if(counted = 1, book_qty, 0), difference = if(counted = 1, counted_qty - book_qty, 0),
            last_counted_at = if(%(found)s > 0, %(moment)s, last_counted_at), last_counted_by = if(%(found)s > 0, %(user)s, last_counted_by)
            where name = %(name)s""", {"name": name, "book": book, "found": found, "quantity": quantity, "moment": moment,
                                       "user": frappe.session.user})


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


def refuse_while_importing(count, *, deleting=False) -> None:
    """表还在进时不许记数、结束、删除：会只锁住半张表。后台进程半路没了、表没进完的（单上 ``sheet_loading`` 还记着）只许删掉重传，
    不许拿半张表当账本接着盘。"""
    if not frappe.db.get_value("ERP Stock Count", count, "sheet_loading"):
        return
    job = _read(count)
    # 小表当场进、没有后台任务：看它是不是刚开始进
    if _live(job, _read(job) or {}) if job else time.time() - (_read(f"{count}:since") or 0) < QUIET_SECONDS:
        frappe.throw(_(IMPORTING))
    if not deleting:
        frappe.throw(_("Import failed"))


def loading(count, going) -> None:
    """单上记着「表还没进完」：进完才去掉，进程被掐断的就一直留着。"""
    frappe.db.set_value("ERP Stock Count", count, "sheet_loading", int(going), update_modified=False)
    frappe.cache.set_value(_key(f"{count}:since"), time.time() if going else 0, expires_in_sec=KEEP_SECONDS)


def discard(count) -> None:
    """表没进完就出错：把这份半截的盘点删掉（已单独提交的几段一起），人改好表再传一次就是新的一份。"""
    from pearnly_erp_portal.inventory import count as counts

    frappe.db.rollback()
    frappe.cache.delete_value(_key(f"{count}:since"))
    if frappe.db.exists(counts.COUNT, count):
        counts.delete_count(count)
    frappe.db.commit()


def start(count, file_url, total) -> dict:
    job = frappe.generate_hash(length=32)
    _save(job, user=frappe.session.user, status="queued", done=0, total=total, name=count)
    frappe.cache.set_value(_key(count), job, expires_in_sec=KEEP_SECONDS)
    loading(count, True)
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
        loading(count, False)
        frappe.db.commit()
    except Exception as error:  # noqa: BLE001 - 收尾：结果一定写给页面，不让进度条一直等
        frappe.db.rollback()
        refused = isinstance(error, frappe.ValidationError)
        if not refused:
            frappe.log_error(title="Stock count import failed", reference_doctype=counts.COUNT, reference_name=count)
            frappe.db.commit()
        text = str(error) if refused and str(error) else _("Import failed")
        _save(job, status="failed", error=text)  # 先标失败：在跑的盘点不许删
        discard(count)
        return
    _save(job, status="done", done=len(rows), rows=done["rows"], counted=done["counted"], problems=done["problems"] + problems)
