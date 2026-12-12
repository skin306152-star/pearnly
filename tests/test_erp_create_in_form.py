"""单据表单里就地新建主档按所在功能放行（12-10 线上走查 O2，主会话 12-12 审定）。

起因：testerp 员工 walk1210p 只勾了「采购」，采购单供应商下拉里没有「新建供应商」（管理员有）——员工的菜单岗位对供应商表只有读，
建供应商要「供应商」菜单的 suppliers.write。用户口径「勾了功能就能用」：录采购的能在采购单里建供应商，录销售的能建客户，
录采购 / 销售的能建物料（同保存单据时的「采购 / 销售自动建」）；**只建**——改名、停用仍归主档那一页的岗位；仓库不放开（归「仓库」功能）。

纯逻辑（能力表、菜单表）+ 源码静态核对（服务端新建函数认 *.create、原生 DocPerm 只给建不给写、弹窗新建看「建」权限），不需要 Frappe。
"""
import importlib.util
from pathlib import Path
import sys
from types import ModuleType
import unittest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


package = ModuleType("pearnly_erp_portal")
package.__path__ = []
access = ModuleType("pearnly_erp_portal.access")
access.__path__ = []
sys.modules.setdefault("pearnly_erp_portal", package)
sys.modules.setdefault("pearnly_erp_portal.access", access)
menu = load("pearnly_erp_portal.access.menu", APP / "access/menu.py")
access.menu = menu
rules = load("pearnly_erp_portal.access.rules", APP / "access/rules.py")


def can(keys, capability):
    return rules.can({menu.role(key) for key in keys}, capability)


class CreateInForm(unittest.TestCase):
    def test_each_entry_menu_creates_only_its_own_masters(self):
        self.assertTrue(can(["purchase"], "suppliers.create"))
        self.assertTrue(can(["purchase"], "products.create"))
        self.assertTrue(can(["purchase"], "tax.lookup"))  # 新建弹窗里按税号查抬头
        self.assertTrue(can(["sales"], "customers.create"))
        self.assertTrue(can(["sales"], "products.create"))
        self.assertFalse(can(["purchase"], "customers.create"))
        self.assertFalse(can(["sales"], "suppliers.create"))
        for key in ("home", "tasks", "stock-in", "inventory", "cashier", "warehouses"):
            for capability in ("suppliers.create", "customers.create"):
                self.assertFalse(can([key], capability), (key, capability))
        self.assertFalse(can(["home"], "products.create"))

    def test_create_does_not_open_edit_or_deactivate(self):
        for key, capability in (("purchase", "suppliers.write"), ("sales", "customers.manage"),
                                ("purchase", "products.manage"), ("sales", "products.manage"),
                                ("purchase", "warehouses.manage"), ("sales", "warehouses.manage")):
            self.assertFalse(can([key], capability), (key, capability))

    def test_master_pages_and_legacy_roles_keep_creating(self):
        self.assertTrue(can(["suppliers"], "suppliers.create") and can(["suppliers"], "suppliers.write"))
        self.assertTrue(can(["clients"], "customers.create") and can(["clients"], "customers.manage"))
        self.assertTrue(can(["products"], "products.create") and can(["products"], "products.manage"))
        self.assertTrue(rules.can({"ERP Purchase"}, "suppliers.create"))
        self.assertTrue(rules.can({"ERP Sales"}, "customers.create"))
        self.assertTrue(rules.can({"ERP Products"}, "products.create"))
        self.assertFalse(rules.can({"ERP Stock"}, "suppliers.create"))

    def test_native_permission_is_create_without_write(self):
        self.assertEqual(menu.CREATE_ONLY, {"purchase": ("ERP Supplier", "ERP Product"),
                                            "sales": ("ERP Customer", "ERP Product")})
        for key, doctypes in menu.CREATE_ONLY.items():
            writable = menu.CATALOG[key][3]
            self.assertFalse(set(doctypes) & set(writable), key)
        self.assertNotIn("ERP Warehouse", {d for doctypes in menu.CREATE_ONLY.values() for d in doctypes})
        setup = (APP / "access/setup.py").read_text(encoding="utf-8")
        self.assertIn('{**read, "create": 1} if doctype in create_only', setup)

    def test_services_check_create_and_keep_write_for_changes(self):
        suppliers = (APP / "purchasing/suppliers.py").read_text(encoding="utf-8")
        create, update = suppliers.split("def create_supplier", 1)[1].split("def update_supplier", 1)
        self.assertIn('guard.require("suppliers.create")', create)
        self.assertIn('guard.require("suppliers.write")', update)
        customers = (APP / "masters/customers.py").read_text(encoding="utf-8")
        self.assertIn('guard.require("customers.create")', customers.split("def create_customer", 1)[1][:300])
        self.assertEqual(customers.count('guard.require("customers.manage")'), 1, "update keeps customers.manage")
        products = (APP / "products/service.py").read_text(encoding="utf-8")
        body = products.split("def create_product(", 1)[1].split("\ndef ", 1)[0]
        self.assertIn('guard.require("products.create")', body)
        self.assertIn("if opening:", body)  # 只建的人不放期初
        self.assertIn("guard.cost_visible()", body)  # 看不到成本的不收参考成本

    def test_dialogs_open_editable_for_create_and_read_only_for_change(self):
        for page, doctype in (("suppliers.js", "ERP Supplier"), ("clients.js", "ERP Customer")):
            source = (APP / "public/desk" / page).read_text(encoding="utf-8")
            self.assertIn(f'row.name ? can_write : frappe.model.can_create("{doctype}")', source, page)
        # 原生 can_write 把能建也算成能写（frappe.utils.user：can_write += can_create）：改不改认服务端启动数据 pearnly_edit
        for page in ("suppliers.js", "clients.js", "products.js"):
            source = (APP / "public/desk" / page).read_text(encoding="utf-8")
            self.assertNotIn('frappe.model.can_write("ERP', source, page)
        boot = (APP / "masters/boot.py").read_text(encoding="utf-8")
        for needle in ('"ERP Supplier": guard.has("suppliers.write")', '"ERP Customer": guard.has("customers.manage")',
                       '"ERP Product": guard.has("products.manage")'):
            self.assertIn(needle, boot)
        products = (APP / "public/desk/products.js").read_text(encoding="utf-8")
        self.assertIn("frappe.boot.pearnly_cost", products)
        self.assertIn("manage && can_open()", products)
        self.assertIn('["track_serial", "serial_kind"]', products)  # 开按台要物料修改权（code-review：建完再开会被拒）


if __name__ == "__main__":
    unittest.main(verbosity=2)
