"""税号查询缓存里「查不到」的旧结果清掉（12-23）：旧版把税务局的出错信息、维护网页、空内容也当成「没有增值税登记」存 7 天，跟真的
查不到分不开。留着的话，上线后有人在公司页点「查询」核对是不是登记户，读到的还是旧的错结果。清掉只是下次查时重新去问；查到了的
不动，公司上已经记的状态也不动（要人核）。幂等：再跑一遍没有可删的。"""
import frappe

CACHE = "ERP Tax Lookup Cache"


def execute():
    if not frappe.db.table_exists(CACHE):
        return
    frappe.db.delete(CACHE, {"is_success": 0})
