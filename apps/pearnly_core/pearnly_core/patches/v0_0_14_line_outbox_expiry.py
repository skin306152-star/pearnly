"""LINE 待取箱里没期限的旧箱子补上期限（用户 12-26：没取走留 90 天）：从各条放进那一刻算，重跑不延长。之后放进的自己带期限。"""
from pearnly_core.execution import state
from pearnly_core.line_ui import outbox


def execute():
    if state.url():  # 没配 Redis 的站点（离线检查）没有箱子
        outbox.expire_existing()
