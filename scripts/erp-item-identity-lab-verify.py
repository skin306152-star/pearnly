"""实验栈真库核对：一张票的一行写成账本里的哪一件、按什么单位、ERP 里留几条（12-30 物料身份，D-271、D-274；`express/item_codes.py`、`express/code_holders.py`）。

只在任务自己的回归实验室里跑（``PEARNLY_REGRESSION_LAB=1``），合成数据，每条用例自建新公司、两本账套。单据走真的提交与作废入口，出题、答题、
交单走真的 `express.push` / `express.api`，写账件在真的 `cc_desktop.jobs` 里，落库走真的 `masters.apply`；只有「电脑」是假的：回执由脚本照机器通道的样子交。

    docker compose -p <栈名> -f infrastructure/compose/regression-lab.yml exec -T bench \\
        bash -c "cd sites && ../env/bin/python /workspace/scripts/erp-item-identity-lab-verify.py [--only 名字里的字]"
"""
import argparse
import hashlib
import json
import os
import random
import traceback
from unittest import mock

SITE = "erp.regression.localhost"
frappe = None
PCS, DOZ, BOX = "ชิ้น", "โหล", "กล่อง"
UNITS = [{"code": "ชน", "name": PCS}, {"code": "หล", "name": DOZ}, {"code": "กล", "name": BOX}]
MAPPING = {"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00", "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00",
           "vat_input_acc": "11-06-01-00"}
CASES = []


def case(function):
    CASES.append(function)
    return function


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
    frappe.enqueue = lambda *a, **k: None   # 提交后的后台任务不跑，免得和脚本抢


def same(what, got, want):
    assert got == want, f"{what}：应为 {want}，实际 {got}"


class Lab:
    """一家公司、两本今年的账套：A 是现用的，B 是另一本。``books``：{本: [(编码, 名称, 单位码)]}。"""

    def __init__(self, a=(), b=()):
        from pearnly_core.cc_desktop import documents
        from pearnly_erp_portal.express import choices
        from pearnly_erp_portal.masters import company as companies
        from pearnly_erp_portal.purchasing import suppliers

        self.tag, self.tax, self.sup_tax = frappe.generate_hash(length=6), tax(), tax()
        self.year = int(frappe.utils.nowdate()[:4])
        self.keys = {one: hashlib.sha1((self.tag + one).encode()).hexdigest() for one in "AB"}
        self.rows = {"A": [self.row(*r) for r in a], "B": [self.row(*r) for r in b]}
        self.stock = {}   # {(本, 编码): 账本里的结存}
        device = documents.new(documents.DEVICE, "PCD-" + self.tag, {"device_label": "LAB " + self.tag, "token_digest": "lab-" + self.tag, "companion_version": "1.12.80"})
        for one in "AB":
            documents.new(documents.BOOK, frappe.generate_hash(length=20), {
                "device": device.name, "book_key": self.keys[one], "label": f"LAB {self.tag} {one}", "company": "LAB " + self.tag, "tax_id": self.tax, "branch": "00000",
                "path": f"C:/LAB/{self.tag}{one}", "root": "C:/LAB", "period_start": f"{self.year}-01-01", "period_end": f"{self.year}-12-31",
                "next_end": f"{self.year + 1}-12-31", "writable": 1})
        self.company = frappe.get_doc({"doctype": "ERP Company", "company_name": "LAB " + self.tag, "tax_id": self.tax, "branch": "00000", "is_active": 1,
                                       "express_enabled": 1, "mrerp_enabled": 0}).insert(ignore_permissions=True).name
        setattr(frappe.local, companies._ACTING, (frappe.session.user, self.company))   # 只在这个进程里当前公司是它
        self.use("A")
        for one in "BA":
            self.read(one)
        self.land("A")
        self.place = frappe.db.get_value("ERP Warehouse", {"company": self.company, "express_code": "01"}, "name")
        self.supplier = suppliers.create_supplier(supplier_name="LAB SUP " + self.tag, tax_id=self.sup_tax)["name"]
        for key in self.keys.values():
            choices.remember(self.company, "payment", f"purchase|{self.sup_tax}", "credit", "LAB", book=key)
        frappe.db.commit()

    def row(self, code, name, unit="ชน", **more):
        return {"code": code, "name": f"{name} {self.tag}", "kind": "stock", "unit": unit, "sale_unit": unit, "sale_factor": "1", "purchase_unit": unit,
                "purchase_factor": "1", "prices": ["10"], "barcode": "", **more}

    def use(self, one):
        from pearnly_erp_portal.express import choices

        choices.remember(self.company, choices.ACCOUNT_SET, f"year:{self.year}-01-01", self.keys[one], one)
        frappe.db.commit()

    def data(self, one):
        accounts = [{"code": code, "name": code, "type": code[0]} for code in ("11-01-01-00", "11-02-01-00", "11-04-01-00", "52-08-00-00", *MAPPING.values())]
        return {"version": 2, "customers": [], "departments": [], "units": list(UNITS), "warehouses": [{"code": "01", "name": "W1 " + self.tag}], "settings": {"mainloc": "01"},
                "suppliers": [{"code": "S001", "name": "LAB SUP " + self.tag, "tax_id": self.sup_tax, "branch": "00000"}], "products": [dict(r) for r in self.rows[one]],
                "stock": [{"code": code, "loccod": "01", "qty": str(qty)} for (book, code), qty in self.stock.items() if book == one], "mark": "m",
                "facts": {"accounts": accounts, "mapping": MAPPING, "catalog": {"isacc_candidates": [{"code": "ST01", "desc": "Stock", "inv_acc": "11-04-01-00", "fit": True, "used_by": 1}],
                                                                              "fingerprint": {"stock_master_count": 1}}}}

    def read(self, one):
        from pearnly_erp_portal.express import facts

        facts.save(self.keys[one], self.data(one))

    def land(self, one):
        """电脑读回这一本并落库（同步）。"""
        from pearnly_erp_portal.express import masters

        self.read(one)
        masters.apply(self.company, f"LAB {self.tag} {one}", self.data(one), ledger="express", book_key=self.keys[one])
        frappe.db.commit()

    # ── 物料与单据 ──
    def item(self, name, unit=PCS):
        from pearnly_erp_portal.products import service

        made = service.create_product(product_name=f"{name} {self.tag}", unit=unit, unit_price=10, default_cost=10)["name"]
        frappe.db.commit()
        return made

    def by_code(self, code):
        return frappe.db.get_value("ERP Product", {"express_company": self.company, "express_code": code, "is_active": 1}, "name")

    def line(self, product, qty, unit, text):
        return {"product": product, "item_type": "goods", "description": f"{text} {self.tag}", "qty": qty, "unit": unit, "unit_price": 50, "vat_rate": 7, "vat_applicable": 1, "warehouse": self.place}

    def purchase(self, *lines):
        from pearnly_erp_portal.purchasing import entry

        name = entry.post({"company": self.company, "supplier": self.supplier, "doc_date": frappe.utils.nowdate(), "currency": "THB", "fx_rate": 1, "has_vat": 1,
                           "price_mode": "exclusive", "doc_kind": "purchase_invoice", "update_stock": 1, "doc_no": "T" + frappe.generate_hash(length=8), "warehouse": self.place,
                           "lines": [self.line(*one) for one in lines]}, request_id=frappe.generate_hash(length=20))["name"]
        frappe.db.commit()
        return name

    # ── 写账 ──
    def send(self, name):
        """交单：回 ``(载荷明细 | None, 停下要问的)``。"""
        from pearnly_core.cc_desktop import jobs
        from pearnly_erp_portal.express import push

        row = frappe.db.get_value(push.PURCHASE, name, ["ledger_job", "ledger_state"], as_dict=True)
        if not row.ledger_job:
            push.send(push.PURCHASE, name)
            frappe.db.commit()
        self.job = frappe.db.get_value(push.PURCHASE, name, "ledger_job")
        if self.job:
            return json.loads(frappe.db.get_value(jobs.JOB, self.job, "payload"))["items"], []
        return None, self.needed(name)

    def needed(self, name):
        from pearnly_erp_portal.express import api, push

        found = api._view(push.PURCHASE, api._document(push.PURCHASE, name))
        self.why = [frappe.db.get_value(push.PURCHASE, name, "ledger_state"), frappe.db.get_value(push.PURCHASE, name, "ledger_reason")]
        return found.get("needed") or []

    def answer(self, name, *values):
        from pearnly_erp_portal.express import api, push

        asked = self.needed(name)
        same("题数", len(asked), len(values))
        api.answer(push.PURCHASE, name, json.dumps([{"kind": q["kind"], "subject": q["subject"], "value": v} for q, v in zip(asked, values)]))
        frappe.db.commit()

    def wrote(self, one, codes, created=()):
        """电脑写成回执：``codes``：各行写成的编码（品名照载荷，同 `companion/dbf_detail.line_mode`）；``created``：这一次新建的主档行。"""
        from pearnly_core.cc_desktop import jobs

        names = [item["name"] for item in json.loads(frappe.db.get_value(jobs.JOB, self.job, "payload"))["items"]]
        same("回执行数", len(names), len(codes))
        rows = [{**r, "stock_group": "ST01"} for r in created]
        meta = {"line_codes": [{"seq": at, "name": name, "code": code} for at, (name, code) in enumerate(zip(names, codes), 1)], **({"new_masters": {"products": rows}} if rows else {})}
        frappe.db.set_value(jobs.JOB, self.job, {"status": "success", "docnum": "N" + frappe.generate_hash(length=5), "reason": "", "meta_json": json.dumps(meta)}, update_modified=False)
        jobs.products.job_changed(jobs.find_by_name(self.job))
        frappe.db.commit()
        self.rows[one] += [dict(r) for r in created]

    def booked(self, one, code, qty):
        self.stock[one, code] = self.stock.get((one, code), 0) + qty

    def void(self, name):
        from pearnly_erp_portal.express import written
        from pearnly_erp_portal.purchasing import entry

        with mock.patch.object(written, "require", lambda *a, **k: None):   # 人已确认账本里也作废了
            entry.cancel(name)
        frappe.db.commit()

    # ── 核 ──
    def products(self, code=None):
        """这家公司（与还没归公司的）本次用例的物料：``[(名称, 编码, 在用)]``。"""
        found = frappe.get_all("ERP Product", filters={"product_name": ["like", f"%{self.tag}"]}, fields=["name", "product_name", "express_code", "is_active"], order_by="creation, name",
                               limit_page_length=0)
        return [row for row in found if code is None or row.express_code == code]

    def on_hand(self, product):
        shown = sum(float(row.qty_on_hand) for row in frappe.get_all("ERP Stock Balance", filters={"product": product}, fields=["qty_on_hand"]))
        moved = float(frappe.db.sql("SELECT COALESCE(SUM(qty_base), 0) FROM `tabERP Stock Movement` WHERE product=%s", product)[0][0])
        same("结存 = 流水合计", shown, moved)
        return shown

    def lines(self, name):
        return [row.product for row in frappe.get_all("Purchase Line", filters={"parent": name}, fields=["product"], order_by="idx")]

    def one_left(self, code, name, qty):
        """这个编码只剩一条在用的，单上那行指着它，结存 = ``qty``；再同步一次不多一条、不多一笔。"""
        for again in (False, True):
            if again:
                self.land("A")
            held = self.products(code)
            live = [row for row in held if row.is_active]
            same(f"挂 {code} 的在用档（再同步 {again}）", len(live), 1)
            assert live[0].name in self.lines(name), (self.lines(name), live)
            same(f"{code} 结存（再同步 {again}）", self.on_hand(live[0].name), float(qty))
        return live[0].name


NEW = "__new__"


@case
def 新物料连单位一起建():
    lab = Lab()
    made = lab.item("ถังใหม่", "แพ็คพิเศษ")
    name = lab.purchase((made, 3, "แพ็คพิเศษ", "ถังใหม่"))
    items, asked = lab.send(name)
    if items is None:
        same("只问新建还是已有", [q["kind"] for q in asked], ["item"])
        lab.answer(name, NEW)
        items, asked = lab.send(name)
    assert items, (asked, lab.why)
    same("载荷", [(i.get("unit"), i.get("unit_new"), float(i["qty"])) for i in items], [("แพ็คพิเศษ", True, 3.0)])
    row = lab.row("PN1", "ถังใหม่", "แพ")
    UNITS.append({"code": "แพ", "name": "แพ็คพิเศษ"})
    try:
        lab.wrote("A", ["PN1"], [row])
        lab.booked("A", "PN1", 3)
        lab.land("A")
        same("就是单上那件", lab.one_left("PN1", name, 3), made)
        same("单位", frappe.db.get_value("ERP Product", made, "base_unit"), "แพ็คพิเศษ")
        # 下一张同一件不再问
        again, asked = lab.send(lab.purchase((made, 1, "แพ็คพิเศษ", "ถังใหม่")))
        same("下一张直接写", [(i.get("code"), bool(i.get("unit_new"))) for i in again or []], [("PN1", False)])
    finally:
        UNITS.pop()


@case
def 新编码被停用的旧档占着():
    lab = Lab(a=[("PN1", "ของเก่า")])
    old = lab.by_code("PN1")
    lab.rows["A"] = []   # 账本里删了，编码空出来
    lab.land("A")
    same("旧档停用", frappe.db.get_value("ERP Product", old, "is_active"), 0)
    made = lab.item("ของใหม่")
    name = lab.purchase((made, 4, PCS, "ของใหม่"))
    items, asked = lab.send(name)
    if items is None:
        lab.answer(name, *[NEW for _q in asked])
        items, asked = lab.send(name)
    assert items, (asked, lab.why)
    row = lab.row("PN1", "ของใหม่")
    lab.wrote("A", ["PN1"], [row])
    lab.booked("A", "PN1", 4)
    same("编码给新的那件", lab.one_left("PN1", name, 4), made)


@case
def 同步比回执先到():
    lab = Lab()
    made = lab.item("ของด่วน")
    name = lab.purchase((made, 5, PCS, "ของด่วน"))
    items, asked = lab.send(name)
    if items is None:
        lab.answer(name, *[NEW for _q in asked])
        items, asked = lab.send(name)
    assert items, (asked, lab.why)
    row = lab.row("PN1", "ของด่วน")
    lab.rows["A"].append(row)
    lab.booked("A", "PN1", 5)
    lab.land("A")   # 电脑写完先读回，照新编码另建了一条
    lab.rows["A"].remove(row)
    lab.wrote("A", ["PN1"], [row])
    same("留下单上那件", lab.one_left("PN1", name, 5), made)


@case
def 同名两行不同单位建一件():
    lab = Lab()
    made = lab.item("ของสองแบบ")
    from pearnly_erp_portal.products import service

    other = service.create_product(product_name=f"ของสองแบบ {lab.tag}", unit=DOZ, unit_price=10, default_cost=10)["name"]
    frappe.db.commit()
    name = lab.purchase((made, 6, PCS, "ของสองแบบ"), (other, 2, DOZ, "ของสองแบบ"))
    for _round in range(3):
        items, asked = lab.send(name)
        if items:
            break
        lab.answer(name, *["factor:12" if q["kind"] == "unit" else NEW for q in asked])
    assert items, (asked, lab.why)
    same("换成第一行的单位", sorted(float(i["qty"]) * float(i.get("factor") or 1) for i in items), [6.0, 24.0])
    row = lab.row("PN1", "ของสองแบบ")
    lab.wrote("A", ["PN1", "PN1"], [row])
    lab.booked("A", "PN1", 30)
    lab.land("A")
    lab.one_left("PN1", name, 30)


@case
def 网页没认出答已有物料并过去():
    """随单建的本地档，写账时答成账本里已有的那件：单据改指它、流水搬过去、本地档停用；作废冲回到原来的结存。"""
    lab = Lab(a=[("PN1", "ตะไบ"), ("PN2", "เลื่อย")])
    for code, qty in (("PN1", 100), ("PN2", 50)):
        lab.booked("A", code, qty)
    lab.land("A")
    kept, made = lab.by_code("PN1"), lab.item("ตะไบตามบิล")
    name = lab.purchase((made, 7, PCS, "ตะไบตามบิล"))
    items, asked = lab.send(name)
    assert items is None, items
    same("停在物料", [q["kind"] for q in asked], ["item"])
    lab.answer(name, "PN1")
    items, asked = lab.send(name)
    same("写成已有那件", [(i.get("code"), float(i["qty"])) for i in items or []], [("PN1", 7.0)])
    lab.wrote("A", ["PN1"])
    same("本地档停用", frappe.db.get_value("ERP Product", made, "is_active"), 0)
    same("本地档结存", lab.on_hand(made), 0.0)
    lab.booked("A", "PN1", 7)
    same("并到已有那件", lab.one_left("PN1", name, 107), kept)
    lab.void(name)   # ERP 先作废：账本里还有这张，结存照账本；账本也作废、读回后冲干净（D-270 的规则，并走的单一样）
    same("ERP 先作废，当场", (lab.on_hand(kept), lab.on_hand(made)), (107.0, 0.0))
    lab.booked("A", "PN1", -7)
    lab.land("A")
    same("账本也作废、读回", (lab.on_hand(kept), lab.on_hand(made)), (100.0, 0.0))
    # 反过来：账本先作废、读回，ERP 再作废
    second = lab.item("ตะไบอีกชื่อ")
    name = lab.purchase((second, 5, PCS, "ตะไบอีกชื่อ"))
    lab.send(name)
    lab.answer(name, "PN1")
    lab.send(name)
    lab.wrote("A", ["PN1"])
    lab.booked("A", "PN1", 5)
    same("第二张并过去", lab.one_left("PN1", name, 105), kept)
    lab.booked("A", "PN1", -5)
    lab.land("A")
    lab.void(name)
    lab.land("A")
    same("账本先作废", (lab.on_hand(kept), lab.on_hand(second)), (100.0, 0.0))
    # 同一叫法下一张：不再问
    again, asked = lab.send(lab.purchase((kept, 1, PCS, "ตะไบ")))
    same("下一张", [i.get("code") for i in again or []], ["PN1"])


@case
def 单位对不上停下问换算():
    lab = Lab(a=[("PN1", "น้ำยา")])
    lab.land("A")
    kept, made = lab.by_code("PN1"), lab.item("น้ำยาตามบิล", DOZ)
    name = lab.purchase((made, 2, DOZ, "น้ำยาตามบิล"))
    items, asked = lab.send(name)
    assert items is None, items
    lab.answer(name, "PN1")
    items, asked = lab.send(name)
    assert items is None, ("照票面数写了", items)
    same("接着问单位", [q["kind"] for q in asked], ["unit"])
    lab.answer(name, "factor:12")
    items, asked = lab.send(name)
    same("按换算写", [(i.get("code"), float(i["qty"]) * float(i.get("factor") or 1)) for i in items or []], [("PN1", 24.0)])
    lab.wrote("A", ["PN1"])
    lab.booked("A", "PN1", 24)
    same("并到已有那件", lab.one_left("PN1", name, 24), kept)


@case
def 答案跟着物料走不跟品名走():
    """同一叫法、两件不同的 ERP 物料：各写各的，后一张改选不带动前一张。"""
    lab = Lab(a=[("PN1", "สินค้าเอ"), ("PN2", "สินค้าบี")])
    lab.land("A")
    first, second = lab.item("ของตามบิล"), lab.by_code("PN2")
    one = lab.purchase((first, 1, PCS, "ของตามบิล"))
    items, asked = lab.send(one)
    assert items is None, items
    lab.answer(one, "PN1")
    items, _asked = lab.send(one)
    same("第一张", [i.get("code") for i in items or []], ["PN1"])
    two = lab.purchase((second, 1, PCS, "ของตามบิล"))
    job = lab.job
    items, asked = lab.send(two)
    same("第二张照自己的物料", [i.get("code") for i in items or []], ["PN2"])
    lab.job = job
    lab.wrote("A", ["PN1"])
    same("第一张并到 PN1", lab.lines(one), [lab.by_code("PN1")])
    same("第二张没动", lab.lines(two), [second])


@case
def 写进另一本停下问那本里的():
    """现用 A 换到 B：物料在 A 有编码，在 B 没有同名的 → 问那本里是哪一件；答了写那本的编码，A 的编码留着，换回来照旧。"""
    lab = Lab(a=[("PN1", "ของร้านเอ")], b=[("QB1", "ของร้านบี"), ("QB2", "อื่นอื่น")])
    kept = lab.by_code("PN1")
    lab.use("B")
    name = lab.purchase((kept, 2, PCS, "ของร้านเอ"))
    items, asked = lab.send(name)
    assert items is None, ("没问就写了", items)
    same("问物料", [q["kind"] for q in asked], ["item"])
    same("选项是那本的", {row["code"] for row in asked[0]["options"]} & {"PN1", "QB1", "QB2"}, {"QB1", "QB2"})
    lab.answer(name, "QB1")
    items, asked = lab.send(name)
    same("写那本的编码", [i.get("code") for i in items or []], ["QB1"])
    lab.wrote("B", ["QB1"])
    lab.booked("B", "QB1", 2)
    lab.use("A")
    lab.land("A")
    row = frappe.db.get_value("ERP Product", kept, ["express_code", "is_active"], as_dict=True)
    same("换回来编码照旧", (row.express_code, row.is_active), ("PN1", 1))
    items, asked = lab.send(lab.purchase((kept, 1, PCS, "ของร้านเอ")))
    same("换回来照写", [i.get("code") for i in items or []], ["PN1"])


@case
def 收单同名两行只问一次换算():
    """收进来的一张票：两行同名、单位不同、都答新建。出卡前只问一次第二行的换算；答完再判不再问，交出去的数量与提交后写进账本的一样。"""
    import base64

    from pearnly_erp_portal.express import operator, push
    from pearnly_erp_portal.integrations import intake

    lab = Lab()
    pixel = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    file = frappe.get_doc({"doctype": "File", "file_name": f"{lab.tag}.png", "is_private": 1, "content": base64.b64decode(pixel)}).insert(ignore_permissions=True)
    title = f"ของสองหน่วย {lab.tag}"
    lines = [{"item_type": "goods", "description": title, "qty": qty, "unit": unit, "unit_price": price, "vat_rate": 7} for qty, unit, price in ((2, BOX, 300), (3, PCS, 30))]
    result = {"doc_date": frappe.utils.nowdate(), "has_vat": 1, "vat_rate": 7, "price_mode": "exclusive", "lines": lines, "doc_kind": "purchase_invoice", "doc_no": "T" + lab.tag, "printed": {"subtotal": 690.0, "vat": 48.3, "total": 738.3},
              "supplier_name": "LAB SUP " + lab.tag, "supplier_tax_id": lab.sup_tax}
    chosen = {"warehouse": lab.place, "payment_decided": True, "lines": [{"item_type": "goods", "product": None, "new": True, "decided": True, "negallow": "N"} for _line in lines]}
    ticket = frappe.get_doc({"doctype": intake.DOCTYPE, "status": intake.READY, "direction": "purchase", "sent_by": frappe.session.user, "line_user_id": "U-" + lab.tag, "language": "zh",
                             "media_type": "image", "company": lab.company, "party": "@doc", "source": "line", "is_paid": 0, "payment_method": "", "source_file": file.file_url,
                             "source_file_name": file.name, "file_hash": hashlib.sha256(lab.tag.encode()).hexdigest(), "received_at": frappe.utils.now(),
                             "line_choices": json.dumps(chosen), "result": json.dumps(result, ensure_ascii=False)}).insert(ignore_permissions=True).name
    frappe.db.commit()

    def asked(answers=()):
        from pearnly_erp_portal.express import precheck

        with mock.patch.object(precheck, "assumed", lambda doc_id: list(answers)):
            view = operator._intake_precheck(lab.company, "I:" + ticket, judged=True)["precheck"]
        frappe.db.rollback()
        return [q for q in view.get("items") or [] if q["kind"] in ("item", "unit")]

    question, = asked()
    same("问的是第二行", (question["kind"], question["context"]["line"]["row"]), ("unit", 2))
    told = {"kind": "unit", "subject": question["subject"], "value": "per:12"}
    same("卡上刚答、还没交：不再问第二道", [q["subject"] for q in asked([told])], [question["subject"]])
    operator.apply_intake_answers(lab.company, ticket, [told])
    frappe.db.commit()
    same("答完再判：不问", asked(), [])
    doc = frappe.get_doc(intake.DOCTYPE, ticket)
    face = push.form_document(push.PURCHASE, operator.intake_payload(doc), lab.company)
    same("出卡前判定用的数量", [(float(item["qty"]), item["unit"]) for item in face["items"]], [(2.0, BOX), (0.25, BOX)])
    name = intake.submit(ticket, intake.build_payload(doc))["name"]
    frappe.db.commit()
    items, more = lab.send(name)
    if items is None:
        same(f"写账只问新建 {lab.why}", [q["kind"] for q in more], ["item"])
        lab.answer(name, NEW)
        items, more = lab.send(name)
    assert items, (more, lab.why)
    same("写进账本的数量", [float(item["qty"]) * float(item.get("factor") or 1) for item in items], [2.0, 0.25])
    same("只建一件", len(set(lab.lines(name))), 1)


@case
def MRERP的本地档被作废单用过也并过去():
    """MR.ERP 公司：本地档先被一张作废单引用过；之后同名的两张都答成已有那件，结存只在已有那件上，本地档停用、归零。"""
    from pearnly_core.mrerp import catalog as core_catalog
    from pearnly_erp_portal.express import push
    from pearnly_erp_portal.mrerp import catalog

    lab = Lab()
    key = f"{lab.tag}:db{lab.tag}"
    conn = frappe.get_doc({"doctype": "ERP MRERP Connection", "system_url": f"https://lab-{lab.tag}.mrerp.test", "enabled": 1, "catalog_json": frappe.as_json(core_catalog.account_sets([
        {"comidyear": lab.tag, "seldb": "db" + lab.tag, "name": lab.tag, "company": lab.tag, "company_name": "LAB " + lab.tag, "tax_id": lab.tax,
         "period_start": f"{lab.year}-01-01", "period_end": f"{lab.year}-12-31"}]))}).insert(ignore_permissions=True)
    frappe.db.set_value("ERP Company", lab.company, {"express_enabled": 0, "mrerp_enabled": 1, "mrerp_connection": conn.name, "mrerp_account_set": key,
                                                     "mrerp_linked_at": frappe.utils.now_datetime(), "mrerp_company": catalog.identity(conn.name, {"tax_id": lab.tax})})
    kept, made = lab.item("ตะไบ"), lab.item("ตะไบตามบิล")
    frappe.db.set_value("ERP Product", kept, {"express_company": lab.company, "express_code": "MR1", "express_stock": 1, "ledger": "mrerp"})
    try:
        voided = lab.purchase((made, 9, PCS, "ตะไบตามบิล"))
        lab.void(voided)
        same("作废单", lab.on_hand(made), 0.0)
        names = [lab.purchase((made, qty, PCS, "ตะไบตามบิล")) for qty in (6, 4)]
        for name, left, here, active in zip(names, (4.0, 0.0), (6.0, 10.0), (1, 0)):
            push.link_products(push.PURCHASE, name, lab.company, [{"name": f"ตะไบตามบิล {lab.tag}", "code": "MR1"}], (), "mrerp", "")
            frappe.db.commit()
            same("单据改指已有那件", lab.lines(name), [kept])
            same("本地档、已有那件", (lab.on_hand(made), lab.on_hand(kept), frappe.db.get_value("ERP Product", made, "is_active")), (left, here, active))
    finally:
        frappe.db.set_value("ERP MRERP Connection", conn.name, "enabled", 0)   # 一个站点只看最早的 20 条连接，不留着占位
        frappe.db.commit()


def main():
    if os.environ.get("PEARNLY_REGRESSION_LAB") != "1":
        raise SystemExit("Requires the task-owned regression laboratory")
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="")
    only, failures = parser.parse_args().only, 0
    connect()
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
        frappe.db.commit()
    print("FAILURES", failures)
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
