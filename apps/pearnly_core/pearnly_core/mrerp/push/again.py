"""一次导入没写进去之后怎么办：自动再试、等账号、还是交给人（两产品、四个执行器同一条规则，12-26；用户「系统先自己重试，用户用原按钮再交，
不重填」）。纯规则，只用标准库；哪个错误算哪一种由 `push.failure` 判，放在结论的 ``again``。

- **导入请求发出过的一律不在这里**：结论是结果不明（``unknown``），不带 ``again``，照原来的规则由人核对。只有确定还没发出的失败才有；
- :data:`RETRY`：连不上（超时、断线、域名解析不了、对方 5xx）→ 照 Express 普通失败计次再试（写账回执规则
  `cc_desktop.wire.ack_rules`，共 3 次），隔 :data:`DELAYS`；
- :data:`WAIT`：同一个 MR.ERP 账号的锁等不到（别的导入 / 主档读取正用着）→ 照 Express 等账套，照旧排队、不计次数；
- 其余（登录失败、上传被拒、账号在别处登录、要人选的……）不带 ``again``：再试结论一样，交给人。

产品拿 :func:`stage` 去问 ``ack_rules.acknowledgement`` 转成什么状态，拿 :func:`due` 判到没到再试的时候。
"""
from __future__ import annotations

from datetime import timedelta

from pearnly_core.express_rules.push import common

RETRY, WAIT = "retry", "wait"
DELAYS = (60, 300)  # 第 1 次失败后隔 1 分钟，第 2 次失败后隔 5 分钟


def stage(outcome) -> str:
    """没写进去的结论 → 写账回执的阶段：普通失败（计次再试）/ 等账套（不计次）/ 要人处理。"""
    kind = outcome.get("again") if outcome.get("status") == "failed" else None
    return {RETRY: common.STAGE_FAILED, WAIT: common.STAGE_WAITING_LOCK}.get(kind, common.STAGE_NEEDS_REVIEW)


def delay(attempt) -> int:
    """``attempt``：下一次是第几次（2、3……；第 1 次不用等）→ 离上一次至少隔几秒。"""
    attempt = int(attempt or 0)
    return 0 if attempt < 2 else DELAYS[min(attempt - 2, len(DELAYS) - 1)]


def due(attempt, last, now) -> bool:
    """到没到再试的时候；不知道上一次是什么时候的算到了。"""
    return last is None or now - last >= timedelta(seconds=delay(attempt))


__all__ = ["DELAYS", "RETRY", "WAIT", "delay", "due", "stage"]
