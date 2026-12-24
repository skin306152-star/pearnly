"""「结果不明」（电脑领走后没了回执，写没写进账套不知道）的单此刻怎么办：两个产品、各入口同一份判据（用户 12-24）。纯函数，不连库。

先让原来那台电脑自己去核（它本机记着写没写过），核不了才问人「没有入账 / 已入账」。别的电脑不代核、不代写（谁的活谁的电脑做）。

- :data:`CHECKING`：已经交回去、那台电脑能领：会自己核，用户看到「录入中」；
- :data:`RECHECK`：那台能核，要人点一下【重试】（人点过停止的）；
- :data:`ASK`：核不了——那台关着、移除了、够不到这份账套，或已经丢了 ``MAX_ATTEMPTS`` 次：问人。
"""
from .ack_rules import MAX_ATTEMPTS

CHECKING, RECHECK, ASK = "checking", "recheck", "ask"
# 代录任务的单据行按出口记两个原因码（`express_operator.tasks.UNKNOWN_REASONS`，页面据此给【重试】还是出题）：前一个 = `cc_desktop.jobs.LOST`
RECHECK_REASON, ASK_REASON = "cc_desktop.result_unknown", "push.result_unknown"


def outlet(*, able, lost, stopped=False, returned=False) -> str:
    """``able``：原来那台此刻在线、能写这份账套；``lost``：丢了几次；``stopped``：人点过停止 / 不要了（不自动再核）；
    ``returned``：已经交回去等它领（不再看丢了几次：重新交回时次数从头计）。"""
    if not able:
        return ASK
    if returned:
        return CHECKING
    if stopped:
        return RECHECK
    return ASK if int(lost or 0) >= MAX_ATTEMPTS else RECHECK


__all__ = ["ASK", "ASK_REASON", "CHECKING", "RECHECK", "RECHECK_REASON", "outlet"]
