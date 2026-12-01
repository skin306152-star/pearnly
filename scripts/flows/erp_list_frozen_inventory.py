"""流程用例：ERP 库存列表（12-01 用户截图那一页）冻结列横滑后盖满整行、不漏后面列的泰文（共用模块 `desk_list_frozen.py`）。

准备三件物料入库（同一个随机标记，页面搜它只看这三行）：短名 + 20 位内部编码（别的列折两行、名称一行）、长泰文名（名称折几行、
别的列一行）、短名无编码（全一行）。名称都带泰文上下标。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import desk_list_frozen as base  # noqa: E402
from erp_lib import company as dataset_company  # noqa: E402

TITLE = "ERP 库存：" + base.TITLE


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:5]
    # 内部编码用最宽的字母 W 凑满 20 位：任何字体下都放不下文本列的上限宽（约 7.5 个字），一定折两行（GitHub 机器的字体比本机窄，12-01）
    rows = [("น้ำแข็ง " + tag, ("RC" + tag.upper() + "W" * 20)[:20]),
            ("นมพาสเจอร์ไรส์รสจืด ตราหมีพูห์ ขวดใหญ่ " + tag, None),
            ("ไข่ไก่ " + tag, None)]
    made = lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import documents
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service as products
company = {dataset_company(manifest)!r}
for user in ("stock@erp.regression", "admin@erp.regression"):
    frappe.set_user(user)
    companies.set_active_company(company)
house = frappe.get_all("ERP Warehouse", filters={{"company": company, "is_active": 1}}, pluck="name", order_by="creation asc", limit_page_length=1)[0]
made = []
for name, code in {rows!r}:
    product = products.create_product(product_name=name, internal_code=code, unit="กิโลกรัม", unit_price=100, default_cost=10)["name"]
    frappe.db.commit()
    documents.create_entry(direction="in", posting_date=frappe.utils.nowdate(), warehouse=house, submit=True,
                           lines=[{{"product": product, "qty": 3, "unit": "กิโลกรัม", "unit_cost": 10}}])
    frappe.db.commit()
    made.append(product)
print(json.dumps({{"products": made}}))
""")
    search = ("const field=n=>frappe.container.page&&frappe.container.page.page&&frappe.container.page.page.fields_dict[n];"
              "for(let k=0;k<80&&!field('search');k++) await pause(250);"
              f"await field('search').set_value({json.dumps(tag)}); await pause(800); await idle();"
              "for(let k=0;k<80&&rows().length!==3;k++) await pause(250);")
    # 一样高的行看字体（GitHub 机器与本机折行不同，12-01 GitHub 上缺这一种）：只要求两种高矮不一的行
    return {"route": "pearnly-inventory", "tag": tag, "before": search, "no_even": True, **made}


steps, judge, verify, cleanup = base.steps, base.judge, base.verify, base.cleanup
