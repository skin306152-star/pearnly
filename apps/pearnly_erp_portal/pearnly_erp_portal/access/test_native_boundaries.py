"""Writes synthetic data only in the isolated local ERP lab; never calls external identity.

Run with bench run-tests --module pearnly_erp_portal.access.test_native_boundaries.
Fixtures are retained for diagnosis; this module never deletes pre-existing business records.
"""
import json
import unittest
from uuid import uuid4

import frappe
from frappe import client

from pearnly_erp_portal.access import guard, menu
from pearnly_erp_portal.access.setup import sync_roles
from pearnly_erp_portal.cashier import sales, shifts
from pearnly_erp_portal.inventory import api, count, documents, openings, stock
from pearnly_erp_portal.masters import company, selection
from pearnly_erp_portal.products import service as products
from pearnly_erp_portal.team import service as team


class NativeBoundaries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert frappe.conf.pearnly_erp_pos_lab and frappe.conf.db_host == "db"
        assert team._local_password_allowed(), "Synthetic fixtures must not contact identity services"
        from pearnly_core.provisioning import ensure_feature_roles
        from pearnly_control.features import codes_of, roles_payload

        frappe.set_user("Administrator")
        cls.features = codes_of("erp")
        frappe.conf.pearnly_features = cls.features
        ensure_feature_roles(json.dumps(roles_payload("erp", cls.features)), admin_user="Administrator")
        sync_roles()
        cls.prefix = "boundary" + uuid4().hex[:8]
        cls.a = company.create_company(company_name=cls.prefix + " A", pos_enabled=True)
        cls.b = company.create_company(company_name=cls.prefix + " B", pos_enabled=True)
        company.set_active_company(cls.a["name"])
        cls.product = products.create_product(product_name=cls.prefix, unit="pcs",
                                              default_cost=17, unit_price=29)["name"]
        cls.users = {}
        for key in ("purchase", "inventory", "stock-card", "stock-count", "stock-in", "warehouses", "company",
                    "cashier", "pos-shifts", "team", "products"):
            name = cls.prefix + key + "@example.test"
            team.add_member(username=cls.prefix + key.replace("-", ""), email=name, password="lab-only", first_name="Lab",  # scan: fake
                            roles=[menu.role(key)], companies=[cls.a["name"]])
            cls.users[key] = name
        cls.outside = cls.prefix + "outside@example.test"
        team.add_member(username=cls.prefix + "outside", email=cls.outside, password="lab-only", first_name="Lab",  # scan: fake
                        roles=[menu.role("purchase")], companies=[cls.b["name"]])
        cls.mixed = cls.prefix + "mixed@example.test"
        team.add_member(username=cls.prefix + "mixed", email=cls.mixed, password="lab-only", first_name="Lab",  # scan: fake
                        roles=[menu.role("purchase"), menu.role("inventory"), menu.role("stock-card")],
                        companies=[cls.a["name"]])
        cls.owner = cls.prefix + "owner@example.test"
        frappe.get_doc({"doctype": "User", "email": cls.owner, "first_name": cls.prefix + "owner",
            "send_welcome_email": 0, "roles": [{"role": "Desk User"}, {"role": "ERP Admin"}]}).insert()
        cls.ledger, cls.counts, cls.receipts, cls.shift_docs, cls.entries, cls.terminals = {}, {}, {}, {}, {}, {}
        for key, target in (("a", cls.a), ("b", cls.b)):
            company.set_active_company(target["name"])
            moved = stock.apply_movement(product=cls.product, warehouse=target["warehouse"],
                movement_type="stock_in", qty=3, unit_cost=17, internal=True, client_uuid=uuid4().hex)
            cls.ledger[key] = {"movement": moved["movement"], "balance": frappe.db.get_value(
                "ERP Stock Balance", {"product": cls.product, "warehouse": target["warehouse"]}, "name")}
            cls.counts[key] = count.create_count(title=cls.prefix + key, warehouse=target["warehouse"])["name"]
            cls.entries[key] = documents.create_entry(direction="in" if key == "a" else "out",
                posting_date="2026-09-24", warehouse=target["warehouse"],
                lines=[{"product": cls.product, "qty": 1, "unit_cost": 17}], submit=True, commit=False)["name"]
            terminal = frappe.db.get_value("ERP POS Terminal", {"company": target["name"]}, "name")
            cls.terminals[key] = terminal
            shift = frappe.get_doc({"doctype": "ERP Shift", "terminal": terminal,
                "cashier": cls.users["cashier"], "status": "open", "opened_at": "2026-09-24 09:00:00"}).insert()
            cls.shift_docs[key] = shift.name
            sale = frappe.get_doc({"doctype": "ERP Sale", "cashier": cls.users["cashier"],
                "terminal": terminal, "shift": shift.name, "warehouse": target["warehouse"],
                "sale_type": "sale", "status": "completed", "sold_at": "2026-09-24 09:01:00",
                "lines": [{"product": cls.product, "description": cls.prefix, "qty": 1, "unit_price": 29,
                           "line_total": 29, "warehouse": target["warehouse"]}]}).insert()
            # 真实收银时录单人就是收银员；员工默认只看自己录的（用户 12-15，原生 If Owner）
            for doctype, name in (("ERP Shift", shift.name), ("ERP Sale", sale.name)):
                frappe.db.set_value(doctype, name, "owner", cls.users["cashier"], update_modified=False)
            cls.receipts[key] = sale.name
        frappe.db.commit()

    def setUp(self):
        frappe.set_user("Administrator")
        frappe.conf.pearnly_features = self.features
        company.set_active_company(self.a["name"])

    def tearDown(self):
        frappe.db.rollback()
        frappe.conf.pearnly_features = self.features
        frappe.set_user("Administrator")
        frappe.clear_cache()

    def as_user(self, key):
        frappe.set_user(self.users.get(key, key))
        company.set_active_company(self.a["name"])

    def denied(self, fn, *args, **kwargs):
        with self.assertRaises(frappe.PermissionError):
            fn(*args, **kwargs)

    def test_native_inventory_permission_and_cost_projection(self):
        self.as_user("purchase")
        for doctype, field in (("ERP Stock Balance", "balance"), ("ERP Stock Movement", "movement")):
            self.denied(client.get_list, doctype, fields=["*"])
            self.denied(client.get, doctype, self.ledger["a"][field])
            self.assertFalse(frappe.has_permission(doctype, "read", doc=self.ledger["b"][field]))
        native = client.get("ERP Product", self.product)
        self.assertEqual(frappe.db.get_value("ERP Product", self.product, "default_cost"), 17)
        self.assertEqual(native["default_cost"], 0.0)
        self.as_user("inventory")
        rows = client.get_list("ERP Stock Balance", fields=["name", "unit_cost", "warehouse"])
        self.assertIn(self.ledger["a"]["balance"], {row.name for row in rows})
        self.assertNotIn(self.ledger["b"]["balance"], {row.name for row in rows})
        self.denied(client.get, "ERP Stock Balance", self.ledger["b"]["balance"])
        self.assertEqual(products.get_product(self.product)["default_cost"], 17)

    def test_disabled_inventory_roles_do_not_leak_costs_through_purchase(self):
        self.as_user(self.mixed)
        frappe.conf.pearnly_features = ["purchase"]
        self.assertFalse(guard.cost_visible())
        self.assertEqual(frappe.db.get_value("ERP Product", self.product, "default_cost"), 17)
        self.assertEqual(client.get("ERP Product", self.product)["default_cost"], 0.0)
        self.assertIsNone(products.get_product(self.product)["default_cost"])
        choices = selection.api_choices("product", "purchase", self.prefix)
        self.assertTrue(choices)
        self.assertNotIn("default_cost", choices[0])
        for doctype, field in (("ERP Stock Balance", "balance"), ("ERP Stock Movement", "movement")):
            self.assertEqual(client.get_list(doctype, fields=["name", "unit_cost"]), [])
            self.denied(client.get, doctype, self.ledger["a"][field])
        frappe.conf.pearnly_features = self.features
        self.assertEqual(products.get_product(self.product)["default_cost"], 17)

    def test_count_native_services_exports_and_other_positions_are_scoped(self):
        self.as_user("stock-count")
        self.assertEqual(count.get_count(self.counts["a"])["name"], self.counts["a"])
        self.denied(count.get_count, self.counts["b"])
        self.denied(api.api_stock_count_export, name=self.counts["b"])
        self.denied(count.recount_product, count=self.counts["b"], product=self.product)
        self.denied(client.get, "ERP Stock Count", self.counts["b"])
        self.assertNotIn(self.counts["b"], {row.name for row in client.get_list("ERP Stock Count")})
        elsewhere = count.lookup_count(count=self.counts["a"], product=self.product)["elsewhere"]
        self.assertFalse(any(row["warehouse_name"] == frappe.db.get_value(
            "ERP Warehouse", self.b["warehouse"], "warehouse_name") for row in elsewhere))
        created = count.create_count(title=self.prefix + " allowed", warehouse=self.a["warehouse"])
        self.assertTrue(count.list_items(count=created["name"]))
        self.assertTrue(count.template_rows(warehouse=self.a["warehouse"]))

    def test_openings_and_native_exports_respect_company(self):
        self.as_user("stock-card")
        before = stock.current_balance(self.product, self.a["warehouse"])
        with self.assertRaises(frappe.ValidationError):
            openings.upsert_opening(product=self.product, warehouse=self.a["warehouse"],
                                    as_of_date="2026-09-24", qty=1, unit_cost=17)
        self.assertEqual(stock.current_balance(self.product, self.a["warehouse"]), before)
        frappe.set_user("Administrator")
        fresh = products.create_product(product_name=self.prefix + " opening " + uuid4().hex[:8],
                                        unit="pcs", default_cost=17, unit_price=29)["name"]
        self.as_user("stock-card")
        opening = openings.upsert_opening(product=fresh, warehouse=self.a["warehouse"],
                                          as_of_date="2026-09-24", qty=1, unit_cost=17)
        self.assertIn(opening["name"], set(frappe.get_list("ERP Stock Opening",
            filters={"product": fresh, "warehouse": self.a["warehouse"]}, pluck="name")))
        tampered = client.get("ERP Stock Opening", opening["name"])
        tampered["qty"] = 99
        self.denied(client.save, tampered)
        self.assertEqual(client.get("ERP Stock Opening", opening["name"])["qty"], 1)
        self.assertEqual(stock.current_balance(fresh, self.a["warehouse"]).qty, 1)
        self.as_user("stock-count")
        from frappe.core.doctype.data_export.exporter import DataExporter

        exporter = DataExporter("ERP Stock Count", file_type="CSV", export_without_column_meta=True,
                                filters={"name": ["in", [self.counts["a"], self.counts["b"]]]})
        exporter.build_response()
        self.assertIn(self.counts["a"], {row.name for row in exporter.data})
        self.assertNotIn(self.counts["b"], {row.name for row in exporter.data})

    def test_pos_native_parent_child_and_old_ids_recheck_company(self):
        self.as_user("cashier")
        self.assertEqual(sales.get_sale(self.receipts["a"])["name"], self.receipts["a"])
        self.denied(sales.get_sale, self.receipts["b"])
        self.denied(shifts.summary, self.shift_docs["b"])
        self.denied(client.get, "ERP Sale", self.receipts["b"])
        lines = client.get_list("ERP Sale Line", parent="ERP Sale", fields=["parent", "product"])
        self.assertTrue(any(row.parent == self.receipts["a"] for row in lines))
        self.assertFalse(any(row.parent == self.receipts["b"] for row in lines))
        self.assertEqual(shifts.current_shift()["shift"]["name"], self.shift_docs["a"])
        self.as_user("pos-shifts")
        terminal = frappe.db.get_value("ERP POS Terminal", {"company": self.b["name"]}, "name")
        with self.assertRaises((frappe.PermissionError, frappe.ValidationError)):
            shifts.list_shifts(terminal=terminal)

    def test_team_delegate_cannot_expand_or_manage_outside_scope(self):
        self.as_user("team")
        manager = self.users["team"]
        self.denied(team.set_member_companies, manager, companies=[])
        self.denied(team.set_member_companies, manager, companies=[self.b["name"]])
        self.denied(team.set_member_active, self.outside, 0)
        self.denied(team.set_member_password, "Guest", "not-used")
        self.assertNotIn(self.outside, {row["email"] for row in team.list_members()})
        # 用户 12-15 第 2 步：岗位不全在自己范围内的人也管不了（采购员的采购岗位，这个管理员自己没有）
        self.denied(team.set_member_companies, self.users["purchase"], companies=[self.a["name"]])
        self.assertNotIn(self.users["purchase"], {row["email"] for row in team.list_members()})
        frappe.set_user("Administrator")
        team.set_member_roles(manager, roles=[menu.role("team"), menu.role("purchase")], companies=[self.a["name"]])
        try:
            self.as_user("team")
            team.set_member_companies(self.users["purchase"], companies=[self.a["name"]])
            self.assertIn(self.users["purchase"], {row["email"] for row in team.list_members()})
        finally:
            frappe.set_user("Administrator")
            team.set_member_roles(manager, roles=[menu.role("team")], companies=[self.a["name"]])
        team.set_member_companies(self.outside, companies=[self.a["name"], self.b["name"]])
        self.assertEqual(set(team.member_companies(self.outside)), {self.a["name"], self.b["name"]})
        team.set_member_companies(self.outside, companies=[self.b["name"]])

    def test_disabled_members_stay_manageable_and_cannot_be_newly_granted(self):
        self.as_user("team")
        frappe.conf.pearnly_features = ["purchase"]
        employee = self.users["inventory"]
        self.assertIn(employee, {row["email"] for row in team.list_members()})
        self.assertNotIn(menu.role("inventory"), team.assignable_roles())
        team.set_member_roles(employee, roles=[], companies=[self.a["name"]])
        self.assertIn(menu.role("inventory"), frappe.get_roles(employee))
        self.denied(team.set_member_roles, self.users["purchase"], roles=[menu.role("inventory")])

    def test_tenant_owner_stays_visible_and_can_manage_all_companies(self):
        self.as_user(self.owner)
        row = next(row for row in team.list_members() if row["email"] == self.owner)
        self.assertTrue(row["is_admin"])
        self.denied(team.set_member_active, self.owner, 0)
        self.assertIn(self.outside, {row["email"] for row in team.list_members()})
        team.set_member_companies(self.outside, companies=[self.a["name"], self.b["name"]])
        self.assertEqual(set(team.member_companies(self.outside)), {self.a["name"], self.b["name"]})
        team.set_member_companies(self.outside, companies=[self.b["name"]])

    def test_role_sync_revokes_legacy_cost_grants_and_sharing_is_closed(self):
        from pearnly_core.provisioning import _grant
        from frappe.share import add

        _grant("ERP Stock Balance", menu.role("purchase"), {"read": 1})
        _grant("ERP Product", "ERP Stock", {"read": 1}, permlevel=1)
        sync_roles()
        sync_roles()
        self.assertFalse(frappe.db.exists("Custom DocPerm", {"parent": "ERP Stock Balance",
            "role": menu.role("purchase"), "permlevel": 0}))
        self.assertFalse(frappe.db.exists("Custom DocPerm", {"parent": "ERP Product",
            "role": "ERP Stock", "permlevel": 1}))
        self.denied(add, "ERP Stock Balance", self.ledger["b"]["balance"], self.users["purchase"], read=1)

    def test_product_management_keeps_its_non_cost_operations(self):
        self.as_user("products")
        products.update_product(self.product, min_stock=4)
        self.assertEqual(products.get_product(self.product)["min_stock"], 4)
        self.assertIsNone(products.get_product(self.product)["default_cost"])

    def test_native_master_updates_check_old_company_and_keep_history_immutable(self):
        for doctype, role, names, label in (
            ("ERP Warehouse", "warehouses", {"a": self.a["warehouse"], "b": self.b["warehouse"]}, "warehouse_name"),
            ("ERP POS Terminal", "company", self.terminals, "terminal_name"),
        ):
            self.as_user(role)
            stolen = frappe.get_doc(doctype, names["b"]).as_dict()
            stolen["company"] = self.a["name"]
            if doctype == "ERP POS Terminal":
                stolen["warehouse"] = self.a["warehouse"]
            self.assertFalse(frappe.has_permission(doctype, "write", doc=frappe.get_doc(stolen)))
            self.denied(client.save, stolen)
            self.assertEqual(frappe.db.get_value(doctype, names["b"], "company"), self.b["name"])

            allowed = frappe.get_doc(doctype, names["a"]).as_dict()
            allowed[label] = self.prefix + " renamed"
            client.save(allowed)
            self.assertEqual(frappe.db.get_value(doctype, names["a"], label), allowed[label])

            # Even a trusted ignore_permissions save must not reinterpret historical links.
            frappe.set_user("Administrator")
            moved = frappe.get_doc(stolen)
            moved.flags.ignore_validate = True
            self.denied(moved.save, ignore_permissions=True)
            self.assertEqual(frappe.db.get_value(doctype, names["b"], "company"), self.b["name"])

    def test_native_stock_entry_updates_cannot_take_ownership_or_bypass_posting(self):
        self.as_user("stock-in")
        stolen = frappe.get_doc("ERP Stock Entry", self.entries["b"]).as_dict()
        stolen.update(direction="in", warehouse=self.a["warehouse"], status="draft")
        for row in stolen["lines"]:
            row.update(warehouse=self.a["warehouse"], qty=99)
        self.denied(client.save, stolen)
        self.assertEqual(frappe.db.get_value("ERP Stock Entry", self.entries["b"], "warehouse"), self.b["warehouse"])

        tampered = frappe.get_doc("ERP Stock Entry", self.entries["a"]).as_dict()
        tampered["status"] = "draft"
        tampered["lines"][0]["qty"] = 99
        tampered["flags"] = {"ignore_permissions": True, "ignore_validate": True, "stock_entry_service_write": True}
        self.denied(client.save, tampered)
        self.denied(client.set_value, "ERP Stock Entry Line", tampered["lines"][0]["name"], "qty", 99)
        self.denied(client.delete, "ERP Stock Entry", self.entries["a"])
        frappe.set_user("Administrator")
        bypass = frappe.get_doc(tampered)
        bypass.flags.ignore_validate = True
        bypass.flags.stock_entry_service_write = True
        self.denied(bypass.save, ignore_permissions=True)
        self.assertEqual(frappe.db.get_value("ERP Stock Entry", self.entries["a"], "status"), "submitted")
        self.assertEqual(frappe.db.get_value("ERP Stock Entry Line", tampered["lines"][0]["name"], "qty"), 1)

        new_entry = frappe.get_doc({"doctype": "ERP Stock Entry", "direction": "in",
            "warehouse": self.a["warehouse"], "posting_date": "2026-09-24", "status": "submitted",
            "lines": [{"product": self.product, "qty": 99, "warehouse": self.a["warehouse"]}]})
        self.denied(new_entry.insert, ignore_permissions=True)

    def test_native_stock_entry_rename_cannot_skip_service_boundary(self):
        from frappe.handler import run_doc_method
        from werkzeug.wrappers import Request

        self.as_user("stock-in")
        renamed = self.prefix + "-native-rename"
        savepoint = "entry_rename_" + uuid4().hex
        frappe.db.savepoint(savepoint)
        missing = object()
        previous_request = getattr(frappe.local, "request", missing)
        try:
            frappe.local.request = Request.from_values(method="POST")
            self.denied(run_doc_method, "rename", dt="ERP Stock Entry", dn=self.entries["a"],
                        args={"name": renamed, "validate_rename": False})
        finally:
            if previous_request is missing:
                del frappe.local.request
            else:
                frappe.local.request = previous_request
            # after_rename runs after SQL; the HTTP request rolls back on the denial.
            frappe.db.rollback(save_point=savepoint)
        self.assertTrue(frappe.db.exists("ERP Stock Entry", self.entries["a"]))
        self.assertFalse(frappe.db.exists("ERP Stock Entry", renamed))

    def test_stock_entry_services_still_update_post_and_void(self):
        self.as_user("stock-in")
        before = stock.current_balance(self.product, self.a["warehouse"]).qty
        created = documents.create_entry(direction="in", posting_date="2026-09-24",
            warehouse=self.a["warehouse"], lines=[{"product": self.product, "qty": 1, "unit_cost": 17}])
        self.assertEqual(created["status"], "draft")
        documents.update_entry(created["name"], lines=[{"product": self.product, "qty": 2, "unit_cost": 17}])
        self.assertEqual(documents.get_entry(created["name"])["lines"][0]["qty"], 2)
        self.assertEqual(documents.submit_entry(created["name"])["status"], "submitted")
        self.assertEqual(stock.current_balance(self.product, self.a["warehouse"]).qty, before + 2)
        self.assertEqual(documents.void_entry(created["name"])["status"], "void")
        self.assertEqual(stock.current_balance(self.product, self.a["warehouse"]).qty, before)
