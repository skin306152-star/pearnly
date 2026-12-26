"""LINE「选一个」的出题与打字结果（多产品共用：ERP、Cowork 上传前的公司 / 账套 / 部门 / 对方、识别后的存货 / 物料 / 仓、收款的公司 /
账套 / 菜单 / 客户，共用出题器 ``write_precheck.line_ask``；评估 ``docs/work/2026-12-18-line-pick-prompts-评估.md``）。纯函数，不碰站点与网络。

统一口径（用户 10-24 定、12-18 重申「超过 12 个才让输入匹配」）：

- 候选不超过 :data:`LIMIT` 个：第一行「选择 X」+ 全部候选（按钮；名称放不下按钮的在正文列编号全名），不出打字那句；
- 超过 :data:`LIMIT` 个：第一行「选择 X」+ 第二行「输入 <这一步真能搜的字段> 查找」，按钮只留固定快捷项；
- 打字后：找到的写「找到 N 个…」+ 前 :data:`LIMIT` 个编号；还有更多时末行请多输入几个字。

**固定按钮占不占名额**（在这里定一次，各处照它）：「取消」不占——它是第 13 个按钮；「上次使用 / 当前公司 / 推荐项 / 不记部门」这类快捷项
**占**：候选不超过 :data:`LIMIT` 时它们和候选一起算在 12 个里（Cowork 部门的「不记部门」、账套的「上次使用」、ERP 公司的「当前公司」都如此），
超过时它们就是第二行下面仅有的按钮。

句子由调用方按本轮语言给整句（ADR-009：第二行按产品术语表各自声明，四语语序不同，不在这里拼字段名）；按钮的回传数据也由调用方组，
这里只定「列不列」与正文。
"""
from __future__ import annotations

from typing import Iterable, List, Sequence

# LINE 快捷回复最多 13 个按钮，留 1 个给「取消」：一次最多列 12 个候选。三个产品的 LINE「选一个」都引用这一处，不另定。
LIMIT = 12
# 列出来的都是靠容错字找到的（`text_search.similar`）时，结果上面加的一句（四语在共用层术语表）
SIMILAR = "No exact match. Similar names:"


def listable(count: int) -> bool:
    """``count`` 个候选（含占名额的快捷项）能不能直接列成按钮；不能就请用户打字查找。"""
    return int(count) <= LIMIT


def sure(typed: str) -> bool:
    """打的字只对上一项时能不能直接选上（不列只有一项的单子，用户 12-22）。少于 4 位的纯数字不能：多半是序号打错，包含匹配会对上不相干的
    税号、电话。编号整串相同的由调用方先判。"""
    text = "".join(str(typed or "").split())
    return not (text.isdigit() and len(text) < 4)


def _join(lines: Iterable[str]) -> str:
    return "\n".join(str(line) for line in lines if line)


def numbered(labels: Sequence[str], start: int = 1) -> List[str]:
    """正文编号列表 ``["1. 名称", …]``（按钮放不下全名时，全名写在这里）。"""
    return [f"{index}. {label}" for index, label in enumerate(labels, start)]


def ask(first: str, second: str, labels: Sequence[str] = (), *, count: int | None = None, note: str = "",
        listed: bool = True, extra: Sequence[str] = ()) -> str:
    """一步「选一个」的正文。``labels``：要列的全部候选全名；``count``：候选个数（缺省 ``len(labels)``，只知道个数时给）。

    - 能列（:func:`listable`）：``note`` + ``first`` + 编号全名（``listed`` 为假时不列编号，按钮本身就是全名）；
    - 不能列：``note`` + ``first`` + ``second`` + ``extra``（例如「上次使用：…」那一行）。"""
    total = len(labels) if count is None else count
    if listable(total):
        return _join([note, first, *(numbered(labels) if listed else ())])
    return _join([note, first, second, *extra])


def results(head: str, labels: Sequence[str], more: bool, too_many: str, note: str = "") -> str:
    """打字找到的结果：``head``（「找到 N 个…」，调用方按总数写好）+ 前 :data:`LIMIT` 个编号；``more``（还有没列出的）时末行
    ``too_many``（请多输入几个字）。不悄悄截断：列不下的一定有末行那句。"""
    shown = list(labels)[:LIMIT]
    return _join([note, head, *numbered(shown), too_many if more or len(labels) > LIMIT else ""])


__all__ = ["LIMIT", "SIMILAR", "ask", "listable", "numbered", "results", "sure"]
