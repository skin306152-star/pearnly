"""实验栈真库核对：ERP 结存跟着现用账套（`express/stock_keep.py`、`express/own_book.py`、`express/masters.py` 的 `_stock`；D-270、D-272、D-273、D-275、D-277）。

只在任务自己的回归实验室里跑（``PEARNLY_REGRESSION_LAB=1``），合成数据，每次自建新公司。单据走真的提交 / 作废入口，写账件走真的 `cc_desktop.jobs`，
落库走真的 `masters.apply`；只有「电脑」是假的：回执由脚本照机器通道的样子交，提交后的后台任务不跑（免得和脚本抢）。

每一步核三件事：当场的结存；拿同一份账本再落一次，一笔都不用补（当场已对）；结存表 = 流水合计。

    docker compose -p <栈名> -f infrastructure/compose/regression-lab.yml exec -T bench \\
        bash -c "cd sites && ../env/bin/python /workspace/scripts/erp-stock-ledger-lab-verify.py [--only 名字里的字]"
"""
import argparse
import os
import random
import threading
import traceback
from contextlib import contextmanager
from unittest import mock

SITE = "erp.regression.localhost"
frappe = None
OPEN = 100
MADE = []   # 这次建的 MR.ERP 连接：用完停掉，一个站点只看最早的 20 条


def tax():
    body = "01055" + "".join(str(random.randint(0, 9)) for _ in range(7))
    return body + str((11 - sum(int(d) * (13 - i) for i, d in enumerate(body)) % 11) % 10)


def connect():
    global frappe
    import frappe as module

    frappe = module
    frappe.init(site=SITE, sites_path="/home/frappe/frappe-bench/sites")
    frappe.connect()
    frappe.set_user("Administrator")


class Lab:
    """一家公司、三本账套：今年的 A（现用）与 B，去年的 Z。``led``：Express 或 MR.ERP（今年 A、去年 Z）。"""

    def __init__(self, led="Express", keep_stock=True):
        from pearnly_core.cc_desktop import documents
        from pearnly_erp_portal.express import choices

        self.led, self.tag, self.tax = led, frappe.generate_hash(length=6), tax()
        year = int(frappe.utils.nowdate()[:4])
        self.year = year
        self.keys = {one: (one.lower() + frappe.generate_hash(length=40))[:40] if led != "Express" else frappe.generate_hash(length=40) for one in "ABZ"}
        if led == "Express":
            import hashlib

            self.keys = {one: hashlib.sha1((self.tag + one).encode()).hexdigest() for one in "ABZ"}
            device = documents.new(documents.DEVICE, "PCD-" + self.tag, {"device_label": "LAB " + self.tag, "token_digest": "lab-" + self.tag, "companion_version": "1.12.80"})
            for one, at in (("A", year), ("B", year), ("Z", year - 1)):
                documents.new(documents.BOOK, frappe.generate_hash(length=20), {
                    "device": device.name, "book_key": self.keys[one], "label": f"LAB {self.tag} {one}", "company": "LAB " + self.tag, "tax_id": self.tax, "branch": "00000",
                    "path": f"C:/LAB/{self.tag}{one}", "root": "C:/LAB", "period_start": f"{at}-01-01", "period_end": f"{at}-12-31",
                    "next_end": f"{at}-12-31" if one == "Z" else f"{at + 1}-12-31", "writable": 1})
            values = {"express_enabled": 1, "mrerp_enabled": 0}
        else:
            from pearnly_core.mrerp import catalog as core_catalog
            from pearnly_erp_portal.mrerp import catalog

            rows = [{"comidyear": self.tag + one, "seldb": "db" + self.tag + one, "name": self.tag + one, "company": self.tag, "company_name": "LAB " + self.tag, "tax_id": self.tax,
                     "period_start": f"{at}-01-01", "period_end": f"{at}-12-31"} for one, at in (("A", year), ("Z", year - 1))]
            conn = frappe.get_doc({"doctype": "ERP MRERP Connection", "system_url": f"https://lab-{self.tag}.mrerp.test", "enabled": 1,
                                   "catalog_json": frappe.as_json(core_catalog.account_sets(rows))}).insert(ignore_permissions=True)
            MADE.append(conn.name)
            self.keys = {one: f"{self.tag}{one}:db{self.tag}{one}" for one in "AZ"}
            values = {"express_enabled": 0, "mrerp_enabled": 1, "mrerp_connection": conn.name, "mrerp_account_set": self.keys["A"], "mrerp_linked_at": frappe.utils.now_datetime(),
                      "mrerp_company": catalog.identity(conn.name, {"tax_id": self.tax})}
        self.company = frappe.get_doc({"doctype": "ERP Company", "company_name": "LAB " + self.tag, "tax_id": self.tax, "branch": "00000", "is_active": 1, **values}).insert(ignore_permissions=True).name
        if led == "Express":
            choices.remember(self.company, choices.ACCOUNT_SET, f"year:{year}-01-01", self.keys["A"], "A")
        from pearnly_erp_portal.masters import company as companies

        setattr(frappe.local, companies._ACTING, (frappe.session.user, self.company))   # 只在这个进程里当前公司是它：几条用例并行时不互相改
        self.ledger = {(code, place): OPEN for code in ("C", "D") for place in ("01", "02")}
        self.land()
        frappe.db.commit()
        self.place = {row.express_code: row.name for row in frappe.get_all("ERP Warehouse", filters={"company": self.company}, fields=["name", "express_code"])}
        from pearnly_erp_portal.purchasing import suppliers

        self.supplier = suppliers.create_supplier(supplier_name="LAB SUP " + self.tag, tax_id=tax())["name"]
        frappe.db.commit()
        self.item = {row.express_code: row.name for row in frappe.get_all("ERP Product", filters={"express_company": self.company}, fields=["name", "express_code"])}

    def data(self, names=("soap", "comb")):
        products = [{"code": code, "name": f"{name} {self.tag}", "unit": "01", "sale_unit": "01", "sale_factor": "1", "purchase_unit": "01", "purchase_factor": "1", "prices": ["10"], "kind": "stock",
                     "barcode": ""} for code, name in zip(("C", "D"), names)]
        return {"customers": [], "suppliers": [], "products": products, "units": [{"code": "01", "name": "PCS"}], "warehouses": [{"code": "01", "name": "W1 " + self.tag}, {"code": "02", "name": "W2 " + self.tag}],
                "settings": {"mainloc": "01"}, "stock": [{"code": code, "loccod": place, "qty": str(qty)} for (code, place), qty in self.ledger.items()], "mark": "m"}

    def land(self, book="A", data=None, **more):
        from pearnly_erp_portal.express import facts, masters

        data = data or self.data()
        if self.led == "Express":
            facts.save(self.keys[book], data)
        counts = masters.apply(self.company, f"LAB {self.tag} {book}", data, ledger="express" if self.led == "Express" else "mrerp", book_key=self.keys[book], **more)
        return counts["stock"]

    # ── 单据 ──
    def line(self, qty):
        return {"product": self.item["C"], "item_type": "goods", "description": "soap " + self.tag, "qty": qty, "unit": "PCS", "unit_price": 10, "vat_rate": 7, "vat_applicable": 1, "warehouse": self.place["01"]}

    def purchase(self, day=None, qty=10):
        from pearnly_erp_portal.purchasing import entry

        payload = {"company": self.company, "supplier": self.supplier, "doc_date": day or frappe.utils.nowdate(), "currency": "THB", "fx_rate": 1, "has_vat": 1, "price_mode": "exclusive",
                   "doc_kind": "purchase_invoice", "update_stock": 1, "doc_no": "T" + frappe.generate_hash(length=8), "warehouse": self.place["01"], "lines": [self.line(qty)]}
        return "Purchase Document", entry.post(payload, request_id=frappe.generate_hash(length=20))["name"], {("C", "01"): qty}

    def sale(self, day=None, qty=10):
        from pearnly_erp_portal.sales import entry

        payload = {"company": self.company, "doc_date": day or frappe.utils.nowdate(), "has_vat": 1, "vat_rate": 7, "source": "manual", "doc_kind": "receipt", "buyer_name": "LAB " + self.tag,
                   "warehouse": self.place["01"], "paid_amount": qty * 10 * 1.07, "payment_method": "cash", "payment_date": frappe.utils.nowdate(), "lines": [self.line(qty)]}
        return "ERP Sales Document", entry.post(payload, request_id=frappe.generate_hash(length=20))["name"], {("C", "01"): -qty}

    def entry(self, direction="in", day=None, qty=10):
        from pearnly_erp_portal.inventory import documents

        line = {"product": self.item["C"], "qty": qty, "unit": "PCS"}
        more = {"to_warehouse": self.place["02"]} if direction == "transfer" else {}
        if direction == "adjust":
            line = {**line, "qty": OPEN + qty, "counted_qty": OPEN + qty}
        name = documents.create_entry(direction=direction, posting_date=day or frappe.utils.nowdate(), warehouse=self.place["01"], lines=[line], submit=True, **more)["name"]
        moved = {"in": {("C", "01"): qty}, "out": {("C", "01"): -qty}, "transfer": {("C", "01"): -qty, ("C", "02"): qty}, "adjust": {("C", "01"): qty}}[direction]
        return "ERP Stock Entry", name, moved

    def make(self, kind, **more):
        return {"采购": self.purchase, "销售": self.sale, "入库单": lambda **k: self.entry("in", **k), "出库单": lambda **k: self.entry("out", **k), "调拨": lambda **k: self.entry("transfer", **k)}[kind](**more)

    def void(self, doctype, name, ledger_voided=True):
        if doctype == "ERP Stock Entry":
            from pearnly_erp_portal.inventory import documents

            return documents.void_entry(name)
        module = __import__("pearnly_erp_portal.purchasing.entry" if doctype == "Purchase Document" else "pearnly_erp_portal.sales.entry", fromlist=["entry"])
        from pearnly_erp_portal.express import written

        doc = frappe.get_doc(doctype, name)
        with mock.patch.object(written, "require", lambda *a, **k: None):   # 人已确认「账本里也作废了」
            out = module.cancel(doc.name)
        frappe.db.commit()
        return out

    # ── 写账件 ──
    def handed(self, doctype, name, book="A"):
        """电脑领走一件：真的写账件，载荷不看。"""
        from pearnly_core.cc_desktop import jobs
        from pearnly_erp_portal.express import push

        push._set(doctype, name, {"ledger_state": "queued", "ledger_book": self.keys[book]})
        job = jobs.enqueue(source_doctype=doctype, source_name=name, request_key="erp:lab:" + frappe.generate_hash(length=12), actor="Administrator", book_key=self.keys[book], payload={"payload_version": 1})
        frappe.db.commit()
        return job["job"]

    def receipt(self, job, status="success", docnum="N1", reason=""):
        from pearnly_core.cc_desktop import jobs

        frappe.db.set_value(jobs.JOB, job, {"status": status, "docnum": docnum if status == "success" else "", "reason": reason}, update_modified=False)
        jobs.products.job_changed(jobs.find_by_name(job))
        frappe.db.commit()

    def mrerp_written(self, doctype, name, book="A"):
        from pearnly_erp_portal.express import stock_keep
        from pearnly_erp_portal.mrerp import push

        values = {"ledger_reason": "importing", "ledger_book": self.keys[book]}
        with stock_keep.booked(doctype, name, values):
            push._set(doctype, name, values)
        push._set(doctype, name, {"ledger_state": "written", "ledger_reason": "", "ledger_docnum": "N1"})
        frappe.db.commit()

    def wrote(self, doctype, name, moved, read=True):
        """写进现用这本；``read``：账本读回来了。"""
        if self.led == "Express":
            self.receipt(self.handed(doctype, name))
        else:
            self.mrerp_written(doctype, name)
        self.booked(moved)
        if read:
            self.land()

    def booked(self, moved, sign=1):
        for key, qty in moved.items():
            self.ledger[key] += sign * qty

    # ── 核 ──
    def stock(self):
        codes, places = {name: code for code, name in self.item.items()}, {name: code for code, name in self.place.items()}
        found = {}
        for row in frappe.get_all("ERP Stock Balance", filters={"product": ["in", list(codes)]}, fields=["product", "warehouse", "qty_on_hand"], limit_page_length=0):
            found[codes[row.product], places.get(row.warehouse, row.warehouse)] = float(row.qty_on_hand)
        moves = {}
        for row in frappe.db.sql("SELECT product, warehouse, SUM(qty_base) AS qty FROM `tabERP Stock Movement` WHERE product IN %s GROUP BY product, warehouse", (tuple(codes),), as_dict=True):
            moves[codes[row.product], places.get(row.warehouse, row.warehouse)] = float(row.qty)
        assert {k: v for k, v in moves.items() if v} == {k: v for k, v in found.items() if v}, ("结存 ≠ 流水合计", found, moves)
        return found

    def check(self, what, moved, copies):
        """此刻结存 = 开账 + ``copies`` 份这张单；拿同一份账本再落一次一笔不补。"""
        want = {key: float(OPEN + copies * moved.get(key, 0)) for key in self.ledger}
        got = self.stock()
        assert got == want, (what, "应为", want, "实际", got)
        again = self.land()
        assert again == 0 and self.stock() == want, (what, "再落一次补了", again, self.stock())


KINDS = ("采购", "销售", "入库单", "出库单", "调拨")
CASES = []


def case(function):
    CASES.append(function)
    return function


@contextmanager
def pinned(key):
    """对话里定了写哪本。"""
    from pearnly_erp_portal.express import conversation

    with mock.patch.object(conversation, "pinned", lambda *a, **k: {"status": "set", "key": key}):
        yield


@case
def 正常作废一次只算一次():
    for led in ("Express", "MR.ERP"):
        for kind in KINDS:
            if led == "MR.ERP" and kind == "调拨":
                continue
            lab = Lab(led)
            doctype, name, moved = lab.make(kind)
            lab.check(f"{led} {kind} 刚交", moved, 1)
            lab.wrote(doctype, name, moved)
            lab.check(f"{led} {kind} 已写入", moved, 1)
            stock = doctype == "ERP Stock Entry"
            if not stock:   # 采购 / 销售：人先在账本里作废、读回，再在 ERP 作废
                lab.booked(moved, -1)
                lab.land()
            lab.void(doctype, name)
            state = frappe.db.get_value(doctype, name, "ledger_void_state") if stock else None
            lab.check(f"{led} {kind} 作废", moved, 1 if stock and led == "MR.ERP" else 0)
            assert state == ({"Express": "queued", "MR.ERP": "held"}[led] if stock else None), (kind, led, state)
            if stock and led == "Express":   # 电脑作废做成
                lab.receipt(frappe.db.get_value(doctype, name, "ledger_void_job"))
                lab.booked(moved, -1)
                lab.land()
                lab.check(f"{kind} 账本也作废", moved, 0)


@case
def 作废没做成再重试():
    lab = Lab()
    doctype, name, moved = lab.entry("in")
    lab.wrote(doctype, name, moved)
    lab.void(doctype, name)
    job = frappe.db.get_value(doctype, name, "ledger_void_job")
    for status, copies in (("manual", 1), ("queued", 0), ("manual", 1)):
        lab.receipt(job, status, reason="ERR_LAB")
        lab.check("作废 " + status, moved, copies)


@case
def 写的时候已作废_不明后答已入账():
    from pearnly_core.cc_desktop import jobs
    from pearnly_erp_portal.express import push

    for answered in (False, True):
        lab = Lab()
        doctype, name, moved = lab.entry("in")
        job = lab.handed(doctype, name)
        frappe.db.set_value(jobs.JOB, job, {"status": "leased", "last_device": "PCD-" + lab.tag}, update_modified=False)
        if answered:
            frappe.db.set_value(jobs.JOB, job, {"status": "manual", "reason": jobs.LOST}, update_modified=False)
            jobs.products.job_changed(jobs.find_by_name(job))
        lab.void(doctype, name)
        lab.check("作废时还没结论", moved, 0)
        lab.booked(moved)
        if answered:
            lab.land()
            assert lab.stock()["C", "01"] == OPEN + 10
            assert push.resolve_unknown(doctype, name, True, "N7")
            frappe.db.commit()
        else:
            lab.receipt(job)
        assert frappe.db.get_value(doctype, name, "ledger_void_state") == "queued"
        lab.check(f"写成了 answered={answered}", moved, 0)


@case
def 写进另一本的不算():
    for kind in KINDS:
        lab = Lab()
        with pinned(lab.keys["B"]):
            doctype, name, moved = lab.make(kind)
        assert frappe.db.get_value(doctype, name, ["ledger_state", "ledger_book"]) == ("queued", lab.keys["B"])
        lab.check(f"{kind} 刚交，写另一本", moved, 0)
        job = lab.handed(doctype, name, "B")
        lab.receipt(job)
        lab.check(f"{kind} 写进了另一本", moved, 0)
        lab.void(doctype, name)
        lab.check(f"{kind} 作废", moved, 0)
        with pinned(lab.keys["B"]):
            doctype, name, moved = lab.make(kind)
        lab.void(doctype, name)
        lab.check(f"{kind} 没写就作废", moved, 0)


@case
def 去年的单不算今年这本():
    for led in ("Express", "MR.ERP"):
        for kind in ("采购", "入库单"):
            lab = Lab(led)
            doctype, name, moved = lab.make(kind, day=f"{lab.year - 1}-12-30")
            lab.check(f"{led} {kind} 日期在去年", moved, 0)
            lab.void(doctype, name)
            lab.check(f"{led} {kind} 日期在去年，作废", moved, 0)


@case
def 准备时选定了哪本():
    from pearnly_erp_portal.express import push

    for kind in ("采购", "入库单"):
        lab = Lab()
        doctype, name, moved = lab.make(kind)
        lab.check("刚交", moved, 1)
        for book, copies in (("B", 0), ("A", 1), ("B", 0)):
            result = {"hold": "choice_needed:item", "book": {"key": lab.keys[book]}}
            with mock.patch.object(push, "_prepare_body", lambda *a: (result, None, None)):
                out = push.send(doctype, name)
            assert out["status"] == "held", out
            lab.check(f"{kind} 停在 {book}", moved, copies)
    lab = Lab("MR.ERP")
    from pearnly_erp_portal.mrerp import push as mrerp_push

    doctype, name, moved = lab.purchase()
    for book, copies in (("Z", 0), ("A", 1)):
        frappe.db.set_value(doctype, name, "ledger_state", "queued", update_modified=False)
        frappe.db.commit()
        with mock.patch.object(mrerp_push, "prepare", lambda *a: {"hold": "choice_needed", "needed": [], "book": {"key": lab.keys[book]}}):
            mrerp_push.run(doctype, name, None)
        assert frappe.db.get_value(doctype, name, "ledger_book") == lab.keys[book]
        lab.check(f"MR.ERP 停在 {book}", moved, copies)


@case
def 换到另一本():
    lab = Lab()
    doctype, name, moved = lab.purchase()
    from pearnly_erp_portal.express import push

    push._set(doctype, name, {"ledger_book": lab.keys["A"]})
    frappe.db.commit()
    lab.check("还在 A", moved, 1)
    before = lab.item["C"]
    lab.land("B")
    assert lab.stock()["C", "01"] == OPEN, ("换到 B：写 A 的单不算", lab.stock())
    lab.void(doctype, name)
    assert lab.stock()["C", "01"] == OPEN and lab.land("B") == 0, lab.stock()
    # 另一件货占了编码：原来那件让出编码、停用；它身上写现用这本的单，作废当场就对
    lab = Lab()
    doctype, name, moved = lab.purchase()
    push._set(doctype, name, {"ledger_book": lab.keys["A"]})
    frappe.db.commit()
    before = lab.item["C"]
    lab.land("B", lab.data(("brush", "comb")))
    row = frappe.db.get_value("ERP Product", before, ["is_active", "express_code", "express_claimed_from"], as_dict=True)
    assert not row.is_active and not row.express_code and str(row.express_claimed_from).startswith("away:"), row
    held = lambda product: float(frappe.db.get_value("ERP Stock Balance", {"product": product, "warehouse": lab.place["01"]}, "qty_on_hand") or 0)  # noqa: E731
    now = frappe.db.get_value("ERP Product", {"express_company": lab.company, "express_code": "C", "is_active": 1}, "name")
    assert (held(before), held(now)) == (0, OPEN), (held(before), held(now))
    lab.void(doctype, name)
    assert (held(before), held(now), lab.land("B", lab.data(("brush", "comb")))) == (0, OPEN, 0), (held(before), held(now))


@case
def 没排过写账的作废():
    """接上以后、对齐以后才记的手工旧单：不排写账，作废正好去掉，不补回来。"""
    from pearnly_erp_portal.express import push

    lab = Lab()
    with mock.patch.object(push, "_eligible", lambda *a: False):
        doctype, name, moved = lab.purchase()
    assert not frappe.db.get_value(doctype, name, "ledger_state") and lab.stock()["C", "01"] == OPEN + 10
    lab.void(doctype, name)
    lab.check("没排过写账，作废", moved, 0)


@case
def 收银():
    from pearnly_erp_portal.cashier import api, sales, shifts, terminals
    from pearnly_erp_portal.express import pos_day

    lab = Lab()
    terminal = frappe.db.get_value("ERP POS Terminal", {"company": lab.company}) or \
        frappe.get_doc({"doctype": "ERP POS Terminal", "terminal_name": "LAB " + lab.tag, "company": lab.company, "warehouse": lab.place["01"], "is_active": 1}).insert(ignore_permissions=True).name
    frappe.db.set_value("ERP POS Terminal", terminal, "warehouse", lab.place["01"])
    frappe.db.commit()
    assert terminals and shifts.open_shift(terminal=terminal)
    sell = lambda **more: sales.create_sale(lines=[{"product": lab.item["C"], "qty": 4, "unit": "PCS", "unit_price": 10}], payments=[{"method": "cash", "amount": 40}], terminal=terminal, **more)["name"]  # noqa: E731
    moved = {("C", "01"): -4}
    receipt = sell()
    lab.check("今天的小票", moved, 1)
    api.api_void_sale(name=receipt, reason="lab")
    lab.check("今天的小票作废", moved, 0)
    receipt = sell(sold_at=f"{lab.year - 1}-12-30 10:00:00")   # 补记的旧小票：卖在接上以前
    lab.land()
    lab.check("补记的旧小票", moved, 0)
    api.api_void_sale(name=receipt, reason="lab")
    lab.check("补记的旧小票作废", moved, 0)
    sell()
    day = pos_day.summarize(lab.company, frappe.utils.nowdate())
    frappe.db.commit()
    lab.check("日汇总排着", moved, 1)
    from pearnly_erp_portal.express import push

    for book, copies in (("B", 0), ("A", 1)):
        with mock.patch.object(push, "_prepare_body", lambda *a: ({"hold": "choice_needed:item", "book": {"key": lab.keys[book]}}, None, None)):
            assert push.send(pos_day.DOCTYPE, day)["status"] == "held"
        lab.check(f"日汇总停在 {book}", moved, copies)


@case
def 对齐时别处同时改同一件货():
    """D-275：两个连接真的抢同一件货。落库算好差以后、写之前，另一个连接卖掉 3 件并提交：不留只有流水的一半，再读一轮就对。"""
    from pearnly_erp_portal.express import masters
    from pearnly_erp_portal.inventory import stock

    lab = Lab()
    real, fired, failed = masters.adjust, [], []

    def other():
        connect()
        try:
            stock.apply_movement(product=lab.item["C"], warehouse=lab.place["01"], movement_type="sale_out", qty=3, posting_date=frappe.utils.nowdate(), ref_type="lab", reason="lab",
                                 client_uuid="lab:" + frappe.generate_hash(length=10), internal=True, allow_inactive=True, company=lab.company, system=True)
            frappe.db.commit()
        except Exception:  # noqa: BLE001 — 报给主线程
            failed.append(traceback.format_exc())
        finally:
            frappe.destroy()

    def slow(*args):
        if not fired:
            fired.append(1)
            thread = threading.Thread(target=other)
            thread.start()
            thread.join(60)
        real(*args)
    lab.ledger["C", "01"] += 20
    with mock.patch.object(masters, "adjust", slow):
        lab.land()
    assert not failed, failed
    lab.stock()   # 结存 = 流水合计
    lab.land()
    assert lab.stock()["C", "01"] == OPEN + 20 - 3 and lab.land() == 0, lab.stock()


@case
def 两路同时准备同一张单():
    """后到的那路要看到前一路改完的样子：结存只去掉一次、不撞唯一键。"""
    from pearnly_erp_portal.express import push

    lab = Lab()
    doctype, name, moved = lab.purchase()
    frappe.db.commit()
    results, gate = [], threading.Barrier(2)

    def one():
        connect()
        try:
            frappe.db.get_value(doctype, name, "ledger_book")   # 等锁之前先读过：读视图是旧的
            gate.wait(30)
            results.append(push.send(doctype, name)["status"])
        except Exception:  # noqa: BLE001 — 报给主线程
            results.append(traceback.format_exc())
        finally:
            frappe.destroy()
    with mock.patch.object(push, "_prepare_body", lambda *a: ({"hold": "choice_needed:item", "book": {"key": lab.keys["B"]}}, None, None)):
        threads = [threading.Thread(target=one) for _ in range(2)]
        [thread.start() for thread in threads]
        [thread.join(60) for thread in threads]
    assert results == ["held", "held"], results
    frappe.db.commit()
    lab.check("两路都准备完", moved, 0)


@case
def 旧账套留下的仓():
    """换到的那本里没有 02 仓：停用、清成 0；停在那个仓上没写的单作废，那个仓还是 0。"""
    from pearnly_erp_portal.inventory import documents

    lab = Lab()
    name = documents.create_entry(direction="in", posting_date=frappe.utils.nowdate(), warehouse=lab.place["02"], submit=True, lines=[{"product": lab.item["C"], "qty": 10, "unit": "PCS"}])["name"]
    from pearnly_erp_portal.express import push

    push._set("ERP Stock Entry", name, {"ledger_book": lab.keys["A"], "ledger_state": "held", "ledger_reason": "choice_needed:item"})
    frappe.db.commit()
    data = lab.data()
    data["warehouses"], data["stock"] = data["warehouses"][:1], [row for row in data["stock"] if row["loccod"] == "01"]
    lab.land("B", data)
    held = lambda: float(frappe.db.get_value("ERP Stock Balance", {"product": lab.item["C"], "warehouse": lab.place["02"]}, "qty_on_hand") or 0)  # noqa: E731
    assert not frappe.db.get_value("ERP Warehouse", lab.place["02"], "is_active") and held() == 0, (held(), frappe.db.get_value("ERP Warehouse", lab.place["02"], ["is_active", "express_book"]))
    lab.void("ERP Stock Entry", name)
    assert held() == 0 and lab.land("B", data) == 0, held()


@case
def 第一次落库就没套用库存():
    """接上以前的入库单还挂在结存里，第一次落库没套用库存；这时作废它，冲销正好去掉。"""
    from pearnly_erp_portal.express import push

    lab = Lab()
    for name in frappe.get_all("DefaultValue", filters={"defkey": ["like", f"erp_%:{lab.company}"]}, pluck="name"):
        frappe.db.delete("DefaultValue", {"name": name})
    frappe.db.commit()   # 不留着锁：别的用例在并行
    frappe.db.set_value("ERP Company", lab.company, {"express_synced_at": None, "express_linked_at": None})
    with mock.patch.object(push, "_eligible", lambda *a: False):
        doctype, name, moved = lab.entry("in")
    lab.land(stale=True)
    assert lab.stock()["C", "01"] == OPEN + 10, lab.stock()
    lab.void(doctype, name)
    assert lab.stock()["C", "01"] == OPEN, lab.stock()
    lab.check("作废后", moved, 0)


@case
def 对不上的编码很多():
    """几千个对不上的编码、里面有像标签的字：整份记下、读回一样；两家公司同时对齐不互相锁死。"""
    from pearnly_erp_portal.express import own_book

    labs, results, gate = [Lab(), Lab()], [], threading.Barrier(2)
    many = {lab.company: sorted(f"A<b>{n:06d}</b>รหัส" for n in range(5000 + index)) for index, lab in enumerate(labs)}

    def one(company):
        connect()
        try:
            for turn in range(6):
                gate.wait(30)
                own_book.note(company, own_book.OwnBook("K", True, "2026-01-01", ["OLD"]), frappe.utils.now_datetime(), many[company] if turn % 2 else ())
                frappe.db.commit()
            found = own_book.noted(company)
            results.append((found["skipped"] == many[company], found["gone"]))
        except Exception:  # noqa: BLE001 — 报给主线程
            results.append(traceback.format_exc())
            gate.abort()
        finally:
            frappe.destroy()
    threads = [threading.Thread(target=one, args=(lab.company,)) for lab in labs]
    [thread.start() for thread in threads]
    [thread.join(90) for thread in threads]
    assert results == [(True, ["OLD"])] * 2, results


@case
def 同一家两路同时落库():
    """自动的与人点的同时落库，而且是第一次：记下的那一份不坏、结存对。"""
    from pearnly_erp_portal.express import masters, own_book

    lab = Lab()
    frappe.db.delete("DefaultValue", {"name": frappe.get_all("DefaultValue", filters=own_book._row(lab.company), pluck="name")[0]})
    frappe.db.commit()
    lab.ledger["C", "01"] += 7
    data, results, gate = lab.data(), [], threading.Barrier(2)

    def one():
        connect()
        try:
            gate.wait(30)
            masters.apply(lab.company, f"LAB {lab.tag} A", data, book_key=lab.keys["A"])
            results.append("ok")
        except Exception:  # noqa: BLE001 — 报给主线程
            results.append(traceback.format_exc())
        finally:
            frappe.destroy()
    threads = [threading.Thread(target=one) for _ in range(2)]
    [thread.start() for thread in threads]
    [thread.join(90) for thread in threads]
    frappe.db.commit()
    assert results == ["ok", "ok"], results
    assert own_book.noted(lab.company).get("book") == lab.keys["A"] and len(own_book._rows(lab.company)) == 1, own_book._rows(lab.company)
    lab.land()
    assert lab.stock()["C", "01"] == OPEN + 7 and lab.land() == 0, lab.stock()


@case
def 账套换了电脑():
    """今年这本换了电脑、键变了：停在旧键上没写的单（对话里定的、排着写账件的也一样）还算在结存里，再写一次记成新键也不变，作废当场就对。"""
    from pearnly_core.cc_desktop import documents
    from pearnly_erp_portal.express import push

    lab = Lab()
    doctype, name, moved = lab.purchase()
    push._set(doctype, name, {"ledger_state": "held", "ledger_reason": "choice_needed:item", "ledger_book": lab.keys["A"]})
    frappe.db.commit()
    lab.check("还是旧编号", moved, 1)
    old, new = lab.keys["A"], lab.keys["A"][::-1]
    frappe.db.set_value(documents.BOOK, {"book_key": old}, "book_key", new)
    from pearnly_erp_portal.express import choices

    choices.remember(lab.company, choices.ACCOUNT_SET, f"year:{lab.year}-01-01", new, "A")
    frappe.db.commit()
    lab.keys["A"] = new
    lab.land()
    lab.check("换了键", moved, 1)
    with mock.patch.object(push, "_prepare_body", lambda *a: ({"failed": "choice_needed:item", "book": {"key": new}}, None, None)):
        assert push.send(doctype, name)["status"] == "failed"
    assert frappe.db.get_value(doctype, name, "ledger_book") == new
    lab.check("换了键，再写一次", moved, 1)
    lab.void(doctype, name)
    lab.check("换了键，作废", moved, 0)


def main():
    if os.environ.get("PEARNLY_REGRESSION_LAB") != "1":
        raise SystemExit("Requires the task-owned regression laboratory")
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="")
    only, failures = parser.parse_args().only, 0
    connect()
    frappe.enqueue = lambda *a, **k: None   # 提交后的后台任务不跑
    for function in CASES:
        if only and only not in function.__name__:
            continue
        try:
            function()
            print("PASS", function.__name__, flush=True)
        except Exception:  # noqa: BLE001 — 每条各报各的
            failures += 1
            frappe.db.rollback()
            print("FAIL", function.__name__, traceback.format_exc()[-1800:], flush=True)
        for name in MADE:
            frappe.db.set_value("ERP MRERP Connection", name, "enabled", 0)
        MADE.clear()
        frappe.db.commit()
    print("FAILURES", failures)
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
