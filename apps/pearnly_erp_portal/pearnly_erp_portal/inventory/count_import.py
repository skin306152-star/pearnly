"""盘点表导入的成批部分（12-31：线上 883 行逐行认码、逐行认仓等了 68 秒，带实盘数的更慢）。

行的取舍、先后与逐行进时相同，规则在 `count.apply_import`；这里只管一次取齐与成批写：

- :class:`Codes`：表里全部码一次认完（`products.codes.candidates_of`，口径同扫码 ``products_of_code``）；
- :class:`Batch`：盘点里还没有的行，连同实盘记录成批写（`express.bulk`）。表就是账本：不读系统库存、不认系统的仓（用户 12-31）。
"""
import time

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

from pearnly_core.desk import scan_codes, sheet_import, text_search
from pearnly_core.transaction import conflicts
from pearnly_erp_portal.express import bulk
from pearnly_erp_portal.inventory import count_state
from pearnly_erp_portal.products import categories, codes, gs1

ROWS = 200
# 不超过这么多行当场进，更多的排后台、显示进度。最慢的是全新物料（逐件建档）：本机约 0.016 秒一行，12-31 线上同类操作比本机慢 6–12 倍，
# 按 0.2 秒一行算 30 行约 6 秒。耗时随行数直线上升、没有拐点，这里定的是「当场最多等几秒」；它只决定在哪儿进，不限制能传多少行
INLINE_ROWS = 30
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


def create_ahead(task, company, known, rows, first, tracking) -> dict:
    """这一段里系统没有的物料先成批建好（`products.batch`，01-02：线上 883 行全新物料逐件建等了 170 秒），回 ``{第几行: 物料}``。

    只拿 `count.apply_import` 走到那一行也会当场新建、而且没有疑问的；码被占着、同一段里重复、字段不合格的不在里面，走到那一行照旧
    `create_product_here`，由它认或由它报。会提交，做完重新锁住盘点。"""
    from pearnly_erp_portal.express import push as express_push
    from pearnly_erp_portal.inventory import count
    from pearnly_erp_portal.products import batch

    def wanted(row):
        return (row.get("product_name") and not (row.get("serial_no") and tracking) and known.unused(row)
                and not any(scan_codes.web_address(row.get(key)) for key in CODES))

    fresh, used = [], set()
    for number, row in enumerate(rows, start=first):
        if wanted(row):
            forms = set().union(*(_forms(code) for code in _codes(row)))
            if not forms & used:  # 同一个码换一种写法（UPC / EAN、带不带批号）前面已有：走到那一行再认，是同一件
                fresh.append((number, row))
            used |= forms
    if len(fresh) < 2:
        return {}
    owner, records, sorts = express_push.owner(company, task.creation) or "", [], {}
    for _number, row in fresh:
        given = count.sheet_record(row)
        try:
            text = given["category"]
            if text and text not in sorts:
                sorts[text] = categories.accept(text)  # loop-query: 一种分类只认一次
            records.append(count.here_record(task, company, owner=owner, **{**given, "category": sorts.get(text)}))  # loop-query: 归属已带进来，不查
        except Exception:  # noqa: BLE001 - 不合格的留给逐件那条路报；码照样占住先后
            frappe.clear_messages()
            records.append({"barcode": given["code"], "internal_code": given["internal_code"]})
    frappe.db.commit()  # 前面的行先落定：撞上别人的写（死锁）时只重来这一段，不连累已进的
    made = conflicts.attempt(batch.create, records, owner=owner or None)
    frappe.db.commit()
    count_state.lock_task(task.name)
    out = {}
    for index, doc in made.items():
        out[fresh[index][0]] = frappe._dict({field: doc.get(field) for field in doc.meta.get_valid_columns()})
    return out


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


# ── 后台导入：排队、进度与结果走共用的 `pearnly_core.desk.sheet_import` ──────────────


def refuse_while_importing(count, *, deleting=False) -> None:
    """表还在进时不许记数、结束、删除：会只锁住半张表。后台进程半路没了、表没进完的（单上 ``sheet_loading`` 还记着）只许删掉重传，
    不许拿半张表当账本接着盘。"""
    if not frappe.db.get_value("ERP Stock Count", count, "sheet_loading"):
        return
    job = sheet_import.read(count)
    # 小表当场进、没有后台任务：看它是不是刚开始进
    if sheet_import.live(job, sheet_import.read(job) or {}) if job else \
            time.time() - (sheet_import.read(f"{count}:since") or 0) < sheet_import.QUIET_SECONDS:
        frappe.throw(_(IMPORTING))
    if not deleting:
        frappe.throw(_(sheet_import.FAILED))


def loading(count, going) -> None:
    """单上记着「表还没进完」：进完才去掉，进程被掐断的就一直留着。"""
    frappe.db.set_value("ERP Stock Count", count, "sheet_loading", int(going), update_modified=False)
    sheet_import.put(f"{count}:since", time.time() if going else 0)


def discard(count) -> None:
    """表没进完就出错：把这份半截的盘点删掉（已单独提交的几段一起），人改好表再传一次就是新的一份。"""
    from pearnly_erp_portal.inventory import count as counts

    frappe.db.rollback()
    frappe.cache.delete_value(sheet_import.key(f"{count}:since"))
    if frappe.db.exists(counts.COUNT, count):
        counts.delete_count(count)
    frappe.db.commit()


def start(count, file_url, total) -> dict:
    made = sheet_import.start("pearnly_erp_portal.inventory.count_import.run", total=total, held={"name": count}, count=count, file_url=file_url)
    sheet_import.put(count, made["job"])
    loading(count, True)
    return made


def run(job, count, file_url, lang=None) -> None:
    """后台任务：把表并进盘点。没进完就出错的，把半截的盘点删掉。"""
    from pearnly_erp_portal.inventory import api, count as counts

    def doing(progress):
        rows, problems = api._stock_rows(file_url)
        done = counts.apply_import(count=count, rows=rows, progress=progress)
        loading(count, False)
        return {"done": len(rows), "rows": done["rows"], "counted": done["counted"], "problems": done["problems"] + problems}

    sheet_import.work(job, lang, doing, title="Stock count import failed",
                      reference={"reference_doctype": counts.COUNT, "reference_name": count}, undo=lambda: discard(count))
