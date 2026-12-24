"""「本公司」是谁（2026-12-14）：识别（判完整税票、本方名称）、推送准备与派发核对、CC 对话判方向共用这一处。

按这次业务所属的公司，不按站点级的工作空间。Cowork 的典型用法是事务所一个工作空间管几家客户公司：工作空间税号是事务所的
或是空的，拿它当本公司时，12-03 定的「采购票面出现本公司税号按完整税票、销售卖方即本公司」对客户公司不生效（油票会被判成
简易税票、丢进项税）。用户 12-03：「点采购，买方肯定是当前账套；点销售，卖方就是当前账套」；主会话 12-14：选择器的公司 /
账套、已给的上下文是权威输入，能确定公司的都用公司，真的没有任何公司线索才用工作空间。

公司主档由钩子 ``cowork_own_company`` 提供（`companies.tasks.own_identity`；ocr / push / assistant 不直接导入 companies）。
"""
import frappe

HOOK = "cowork_own_company"
REPORTED_HOOK = "cowork_reported_tax"


def resolve(workspace, *, company="", connection="", account_set="") -> tuple:
    """``(税号, 名称, 公司主档编号)``。先后：给了的公司主档（选择器、CC 对话所在的公司、文件夹 / 定时任务规则记的公司）→ 连接 + 账套
    归到的唯一一家公司主档 → 工作空间（站点级兜底，主档编号为空串；工作空间没起名时默认是站点名，不当公司名）。公司主档没有税号的
    照样以它为准（不拿事务所的税号顶）。"""
    if company or (connection and account_set):
        for path in frappe.get_hooks(HOOK) or []:
            found = frappe.get_attr(path)(company=company or "", connection=connection or "", account_set=account_set or "")
            if found:
                return str(found[0] or ""), str(found[1] or ""), str(found[2] or "") if len(found) > 2 else ""
    if not workspace:
        return "", "", ""
    tax, name = frappe.db.get_value("Cowork Workspace", workspace, ["tax_id", "display_name"]) or ("", "")
    return str(tax or ""), "" if str(name or "").strip() == frappe.local.site else str(name or ""), ""


def of(workspace, *, company="", connection="", account_set="") -> tuple:
    """``(税号, 名称)``（见 :func:`resolve`）。"""
    return resolve(workspace, company=company, connection=connection, account_set=account_set)[:2]


def for_reading(workspace, *, company="", connection="", account_set="") -> tuple:
    """识别用的 ``(税号, 名称)``：同 :func:`of`，但公司档没填税号（或这份账套归不到公司档）时用账套自己上报的（``cowork_reported_tax``，
    取法与 ERP 同一份 `targets.own_tax`，12-24）。推送与派发核对不走这里：冻结的是公司档的税号，账套上报的另外一起比。"""
    from pearnly_core.express_rules.targets import own_tax

    own, name, found = resolve(workspace, company=company, connection=connection, account_set=account_set)
    reported = []
    if not (found and own.strip()) and (found or connection and account_set):
        for path in frappe.get_hooks(REPORTED_HOOK) or []:
            reported += frappe.get_attr(path)(company=found, connection=connection or "", account_set=account_set or "") or []
    taken = own_tax.for_reading(own if found else "", reported)
    if taken and not found:
        return taken, ""  # 归不到公司档、账套报了税号：工作空间的税号与名称多半是事务所的，都不用（名称会顶掉票面的买方名）
    return taken or own, name


def tax(workspace, *, company="", connection="", account_set="") -> str:
    """本公司税号（见 :func:`resolve`）。"""
    return resolve(workspace, company=company, connection=connection, account_set=account_set)[0]
