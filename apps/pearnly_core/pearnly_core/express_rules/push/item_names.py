"""品名归一（只用于比对、做记住的答案的键）：标点、空白不算区别，但**两个数字之间的 ``/`` ``.`` ``-`` 要留着**（12-26 D-119）。

原来一律去掉，「1/2 นิ้ว」与「12 นิ้ว」、「1.5」与「15」、「10-40」与「1040」成了同一件：账套里只有 12 寸时，票面 1/2 寸直接写到
12 寸上，记住的答案也共用一条。数字之间的逗号照旧去掉（1,000 = 1000），符号两边的空白不算（1 / 2 = 1/2）。

对方名称不走这里（`choices.norm_name`）：公司名里没有这种差别，按对方记的答案键不变。

:func:`moved` 是换键时给存量改键用的（两产品的升级补丁）：只有原名对得上旧键才按原名算新键；对不上、品名里又有两位以上连着的数字的，
看不出原来是 12 还是 1/2，回 :data:`UNSURE`，由补丁删掉重问。纯函数，不连库。
"""
from __future__ import annotations

import re
from typing import Any, Callable, Optional

_BETWEEN = re.compile(r"(?<=\d)\s*([/.\-])[\s/.\-]*(?=\d)")
_RUN = re.compile(r"\d\d")
DIRECTIONS = ("purchase", "sales")
# 归类键最后一段是品名的几类：``方向|对方|品名``（销售服务行多一段 ``@service``）；同类里另有别的写法的（整单科目、已有物料的单位）按段数、首段分开
ITEM_KINDS = ("item", "account", "unit", "negallow", "location")
UNSURE = "?"


def squeeze(text: str, noise: "re.Pattern") -> str:
    """去掉 ``noise``，两个数字之间的 ``/`` ``.`` ``-`` 留一个。"""
    return "".join(part if index % 2 else noise.sub("", part) for index, part in enumerate(_BETWEEN.split(text)))


def moved(kind: Any, subject: Any, label: Any, old: Callable, new: Callable) -> Optional[str]:
    """一条记住的答案换键后的归类键：不用动回 ``None``；定不了回 :data:`UNSURE`。``old`` / ``new``：换键前后的品名归一；``label``：
    记下时的写法——按行记的科目有时记的是对方名，所以先核它归一后正是键里的品名，才拿它算。"""
    subject, label = str(subject or ""), str(label or "").strip()
    parts = subject.split("|")
    if kind not in ITEM_KINDS or parts[0] not in DIRECTIONS or len(parts) < 3:
        return None
    for name in (label[:50], label):
        before, after = old(name), new(name)
        if after and subject.endswith("|" + after):
            return None
        if before and subject.endswith("|" + before):
            return subject[:-len(before)] + after
    item = "|".join(parts[2:])
    return UNSURE if _RUN.search(item) and not _BETWEEN.search(item) else None


__all__ = ["ITEM_KINDS", "UNSURE", "moved", "squeeze"]
