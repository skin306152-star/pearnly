"""写成的一张在 MR.ERP 里用了哪些代码（`mrerp.push.used_codes`，12-24 D-71）。不需要 Frappe。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "pearnly_core"))

from pearnly_core.mrerp import new_units  # noqa: E402
from pearnly_core.mrerp.push import used_codes  # noqa: E402

TAX = "0105561000038"


class UsedCodes(unittest.TestCase):
    def history(self, direction="purchase", **fields):
        return {"direction": direction, "fields": {"seller_tax": TAX, "buyer_tax": TAX, "items": [{"name": "Mug"}, {"name": "Mug"}, {"name": "Cup"}, {"name": "Old"}], **fields}}

    def test_new_and_existing_items_and_the_party(self):
        auto = new_units.product_code("Mug")
        maps = {"products": [{"item_name": "Mug", "erp_code": auto}, {"item_name": "Cup", "erp_code": "C-9"}]}
        for direction in ("purchase", "sales"):
            found = used_codes.of(self.history(direction), maps)
            self.assertEqual(found["party"], TAX)
            self.assertEqual(found["items"], [{"name": "Mug", "code": auto, "created": True}, {"name": "Cup", "code": "C-9", "created": False}])

    def test_shared_records_are_not_this_documents_codes(self):
        maps = {"_mrerp_generic_product": "GEN", "products": [{"item_name": "Mug", "erp_code": "GEN"}]}
        found = used_codes.of(self.history(seller_tax="", seller_name=""), maps)
        self.assertEqual(found, {"party": "", "items": []})   # 现金供应商、通用销售商品不挂到某一件上


if __name__ == "__main__":
    unittest.main()
