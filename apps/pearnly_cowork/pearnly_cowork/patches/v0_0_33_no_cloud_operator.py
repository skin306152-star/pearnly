"""12-22 用户定代录不含云端 Express（同 MR.ERP）：上线这一刻还排着队、没有电脑领走的云端账套代录单撤回（票回到「没推」，可以直写推送），
所在的代录任务收尾、每张单写明原因。电脑已领走的、结果不明的不动。以后重开（``contracts.OPERATOR_LEDGERS``）时不再撤。幂等。"""
from pearnly_core.express_operator import contracts, tasks
from pearnly_cowork.folder_intake import destinations
from pearnly_cowork.push.native import service as native_push


def execute():
    if contracts.operable(contracts.LEDGER_CLOUD):
        return
    places = destinations.cloud_places()
    if places:
        tasks.close_refused(native_push.withdraw_operator_target(contracts.TARGET_EXPRESS, places), contracts.OPERATOR_CLOUD)
