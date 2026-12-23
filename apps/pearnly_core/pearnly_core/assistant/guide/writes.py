"""引导点「确定」时写业务数据的那一次调用（多产品共用，12-24）：撞上数据库冲突整笔重来，同网页接口的 ``conflicts.attempt``。

原来 CC 的引导直接调产品的里层函数，绕过了网页接口上的重来：别人刚好改了同一条记录，卡上露出框架的英文原文、退回那一步重填。

只包「重来不会多做一份」的调用：里面只在最后提交一次，或再调一次认得出已经办过的。一段里要写几条、各自提交的（几个附件），逐条包；
逐行提交又认不出重复的（物料导入）不包。
"""
from pearnly_core.transaction import conflicts


def write(function, *args, **kwargs):
    """调 ``function``；撞冲突、等锁超时整笔重来，用尽抛现成的「请稍后重试」（:func:`busy` 认得）。"""
    return conflicts.attempt(function, *args, busy=True, **kwargs)


def busy(error) -> None:
    """接产品业务拒绝的地方先过这里：是重来用尽 / 等锁超时就原样往外抛——不是哪一步填错了，引擎留在确定那一步、答案不清，用原按钮再交
    （`run._busy_back`）。别的错不动，照旧退回对应那一步。"""
    if conflicts.is_busy(error):
        raise error


__all__ = ["busy", "write"]
