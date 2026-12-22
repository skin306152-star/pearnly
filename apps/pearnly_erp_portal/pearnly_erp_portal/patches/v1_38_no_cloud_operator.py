"""12-22 用户定代录不含云端 Express：上线这一刻还排着队、没有电脑领走的云端账套代录单撤回，单据停在「已停止」等人处理（每分钟那一轮
不会把它改成直写交出去），所在的代录任务收尾、每张单写明原因。电脑已领走的、结果不明的不动。以后重开
（``contracts.OPERATOR_LEDGERS``）时不再撤。幂等。"""
from pearnly_core.express_operator import contracts, tasks
from pearnly_erp_portal.express import operator


def execute():
    if contracts.operable(contracts.LEDGER_CLOUD):
        return
    withdrawn = operator.withdraw_cloud()
    if withdrawn:
        tasks.close_refused(withdrawn, contracts.OPERATOR_CLOUD)
