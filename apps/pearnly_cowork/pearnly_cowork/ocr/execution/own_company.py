"""识别时的「本公司」（2026-12-14）：判完整税票（`claude_kinds.with_own_buyer`，用户 12-03）与本方名称（`printed_parties.settle`）
都按这次上传所属的公司，不按站点级的工作空间。

Cowork 的典型用法是事务所一个工作空间管几家客户公司：工作空间税号是事务所的或是空的，当成本公司时 12-03 定的「采购票面出现
本公司税号就按完整税票、销售卖方即本公司」对客户公司不生效（油票这类票会被判成简易税票、丢进项税）。用户 12-03：「点采购，买方
肯定是当前账套；点销售，卖方就是当前账套」。
"""
import frappe


HOOK = "cowork_ocr_own_company"


def of(batch):
    """``(税号, 名称)``。识别批次记的推送连接 + 账套（录入工作台、LINE、CC 对话、代录、文件夹定时任务选了账套时都记）归到的
    公司主档（钩子 ``cowork_ocr_own_company`` → `companies.tasks.own_identity`，同待处理 / 月结的归属口径；ocr 域不导入
    companies），用它的税号与法定名称；主档没有税号的照样以它为准（不拿事务所的税号顶）。没选账套（「仅识别」）或账套归不到
    唯一一家公司时，兜底用工作空间的税号与名称（工作空间没起名时默认是站点名，不当公司名）。"""
    connection, account_set = batch.get("target_connection"), batch.get("target_account_set")
    if connection and account_set:
        for path in frappe.get_hooks(HOOK) or []:
            found = frappe.get_attr(path)(connection, account_set)
            if found:
                return str(found[0] or ""), str(found[1] or "")
    tax, name = frappe.db.get_value("Cowork Workspace", batch.get("workspace"), ["tax_id", "display_name"]) or ("", "")
    return str(tax or ""), "" if str(name or "").strip() == frappe.local.site else str(name or "")
