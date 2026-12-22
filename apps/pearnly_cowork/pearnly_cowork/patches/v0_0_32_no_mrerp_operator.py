"""12-22 用户定不做 MR.ERP 代录：上线这一刻还排着队的 MR.ERP 代录单给出结论——没有电脑领走的推送记录撤回（票回到「没推」，可以直写
推送，`push.native.service.withdraw_operator_target`），所在的代录任务收尾、每张单写明原因（`express_operator.tasks.close_refused`），
不再一直「等待电脑」。幂等：处理过的再跑没有可动的。"""
from pearnly_core.express_operator import contracts, tasks
from pearnly_cowork.push.native import service as native_push


def execute():
    if contracts.MRERP_OPERATOR_ENABLED:
        return
    tasks.close_refused(native_push.withdraw_operator_target(contracts.TARGET_MRERP))
