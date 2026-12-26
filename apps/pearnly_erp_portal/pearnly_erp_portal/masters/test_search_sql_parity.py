"""库里取候选（`link_search`，SQL 里去声调与标点）与共用规则（`text_search`，Python）两边写法逐条对照：同一批档、同一批打法，
经库搜到的要和把全部档取回来搜的一样。要真 MariaDB：回归实验栈里跑（`scripts/regression/site_tests.py`），跑完回滚。
"""
import unittest

import frappe

from pearnly_core.desk import text_search
from pearnly_erp_portal.masters import link_search, search_rules

NAMES = ("บริษัท ซี.พี.ฟู้ดสโตร์ จำกัด", "บริษัท ซีพี ออลล์ จำกัด (มหาชน)", "ห้างหุ้นส่วนจำกัด ซีรีย์ พีเค การค้า", "บริษัท พีซี อินเตอร์ฟู้ด จำกัด",
         "บริษัท สมชายการค้า จำกัด", "ห้างหุ้นส่วนจำกัด สมชาย  การค้า", "ร้านข้าวสารเจ๊แดง", "ร้านขาวสะอาด", "บริษัท น้ำแข็งหลอดไทย จำกัด",
         "บริษัท โฮมโปรดักส์ เซ็นเตอร์ จำกัด (มหาชน)", "บมจ.บิ๊กซี ซูเปอร์เซ็นเตอร์", "TOYO SEIKO (THAILAND) CO., LTD.", "ＴＯＹＯＴＡ Motor",
         "株式会社トヨタ商事", "ﾀｲﾖｰ産業株式会社", "永盛（泰国）有限公司", "ร้าน 7-Eleven สาขา 1/2", "นาย เเดง ๑๒๓", "O'Neil & Sons_50%")
TYPED = ("ซีพี", "ซี พี", "ซี.พี. ฟูดส์", "ซีพีออล", "สมชายการค้า", "สมชาย การค้า", "หจก.สมชาย", "บริษัท", "ขาว", "ข้าว", "นำแข็ง", "น\u0e4d\u0e49าแข็ง",
         "โฮมโปรดัคส์", "บิกซี", "บิ๊กซี ซุปเปอร์", "toyo", "Toyo-Seiko", "ｔｏｙｏｔａ", "トヨタ", "ﾄﾖﾀ", "タイヨー", "永盛", "永盛(泰国)", "7-11", "7eleven",
         "1/2", "12", "แดง", "123", "๑๒๓", "o'neil", "50%", "_", "SSP00004", "ssp-00004", "0-1055-00000-00-7", "081 000 0005", "ไม่มีเลยจริงๆ", "zzzz")


class SqlParity(unittest.TestCase):
    def setUp(self):
        self.addCleanup(frappe.db.rollback)
        self.company = frappe.get_doc({"doctype": "ERP Company", "company_name": "Search parity", "is_active": 1}).insert(ignore_permissions=True).name
        for at, name in enumerate(NAMES):
            frappe.get_doc({"doctype": "ERP Customer", "customer_name": name, "express_code": f"SSP{at:05d}", "is_active": 1, "party_type": "company",
                            "express_company": self.company, "tax_id": f"0105500000{at:03d}", "contact_phone": f"081-000-{at:04d}"}).insert(ignore_permissions=True)

    def test_the_database_finds_what_the_shared_rule_finds(self):
        columns = [column for column in search_rules.ranked("ERP Customer")]
        every = frappe.get_all("ERP Customer", filters={"express_company": self.company}, fields=columns, limit_page_length=0)
        self.assertEqual(len(every), len(NAMES))
        for text in TYPED:
            with self.subTest(text=text):
                here = {hit.row.name for hit in text_search.found(every, text, lambda row: [row.get(column) for column in columns])}
                got, total = link_search.page("ERP Customer", self.company, text, limit=50, ledger_only=True)
                if text_search.Query(text):
                    self.assertEqual(({row.name for row in got}, total), (here, len(here)))
                    self.assertEqual({item for _field, _in, names in link_search.or_filters("ERP Customer", text) for item in names} & {row.name for row in every}, here)
                else:
                    self.assertEqual(total, len(NAMES))   # 只打了符号：同没打字


if __name__ == "__main__":
    unittest.main()
