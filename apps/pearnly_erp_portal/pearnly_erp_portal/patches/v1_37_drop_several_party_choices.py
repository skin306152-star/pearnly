"""同税号几个对方档（12-14 用户：「新的一定要压住旧的，或者旧的规则直接删掉」）：存量站点上线这一刻，按每家公司各份账套已读到的
主档，删掉这些对方记过的长期对方档记忆（`express.choices.forget_several`，经 ``frappe.delete_doc`` 留「已删除文档」记录）。只管一张票
的答案（``|doc:``）与单档税号的不动。ERP 没有公司规则。幂等：删过的再跑一遍没有可删的；之后靠主档读回、写账准备时同样删。"""
import frappe

from pearnly_erp_portal.express import choices, facts, target

COMPANY = "ERP Company"
PAGE = 200


def execute():
    if not frappe.db.table_exists(choices.CHOICE) or not frappe.db.table_exists(COMPANY):
        return
    names, start = [], 0
    while True:  # 先收齐公司名再删：边删边翻页会因有的公司删空而跳页
        page = frappe.get_all(choices.CHOICE, filters={"kind": "party"}, fields=["company"], distinct=True,
                              order_by="company asc", limit_start=start, limit_page_length=PAGE)
        names += [row.company for row in page if row.company]
        if len(page) < PAGE:
            break
        start += PAGE
    for name in names:
        company = frappe.db.get_value(COMPANY, name, ["name", "tax_id", "branch"], as_dict=True)
        if not company:
            continue
        for book in target.books_of(company):
            data = facts.load(book["key"])
            if data is not None:
                choices.forget_several(company.name, facts.reported(data))
