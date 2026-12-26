"""打几个词怎么算搜到（纯逻辑，不依赖框架；用户 12-22「都按建议」，主会话定口径）：ERP、Cowork 全部搜索框同一条规则。

- 打的每个词都要有，词按字面量比（``%`` ``_`` 不当通配符），不分大小写；
- 先按先后找：几个词按打的顺序都出现在同一栏里；找不到再不论先后：每个词出现在任一栏就算（「水泥 50」「50 水泥」、
  「编码 + 名称」跨两栏打都找得到）。两种都有时，顺序对的排在前面；
- 已取回的小表用 :func:`pick`；在库里查的单据列表要保留人选的排序，先只按先后查，一条都没有才放宽（ERP `search_rules.searched`）。

哪些字段各产品自己声明（ADR-009），这里只管比法。DMS 有自己的规则，不用这里。
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Callable, Iterable, List

ORDERED, LOOSE, MISS = 0, 1, 2

# 称谓 / 法人前缀（Express PRENAM 常见值，长的在前）。档名是「前缀 + 空格 + 核心名」，人常连着打（「ร้านลีฟ」）：
# 打的字以前缀开头就在前缀后断开，连着打、隔空格打、只打核心名都找得到。
PREFIXES = ("ห้างหุ้นส่วนจำกัด", "ห้างหุ้นส่วนสามัญ", "ห้างหุ้นส่วน", "บริษัทจำกัด", "บริษัท", "หจก.", "หจก", "หสน.", "บจก.", "บจก",
            "บมจ.", "บจ.", "ร้าน", "นางสาว", "นาย", "นาง", "คุณ")


_SARA_AM = re.compile("\u0e4d([\u0e48-\u0e4b]?)\u0e32")  # NFKC 把 ำ 拆成 ํ + า；人也会把声调打在中间


def spelled(text) -> str:
    """「是不是同一个名字」用的写法：全半角、大小写、空白（含不换行空格）归一，看不见的字符（零宽空格、读码器的 GS 分隔符）去掉——库里
    「等于」也不看它们；泰文声调、标点都照原样留着。"""
    seen = "".join(char for char in str(text or "") if char in "\t\n\r\v\f" or unicodedata.category(char) not in ("Cc", "Cf"))
    return " ".join(_SARA_AM.sub("\\1\u0e33", unicodedata.normalize("NFKC", seen)).split()).casefold()


def same(first, second) -> bool:
    """两个名称 / 编码是不是同一个。库里「等于」不论泰文声调（``utf8mb4_unicode_ci``：ตราเสือ 等于 ตราเสื้อ），拿名称在库里
    取到的行，自动用上之前都要再过这一道（`desk.equal_rows`；12-26 D-118）。"""
    return spelled(first) == spelled(second)


def words(text) -> list:
    found = str(text or "").split()
    if found:
        head = next((p for p in PREFIXES if found[0].startswith(p) and len(found[0]) > len(p)), "")
        if head:
            found[:1] = [head, found[0][len(head):]]
    return found


def literal(word) -> str:
    """``like`` 里原样当字面量的词：``\\``、``%``、``_`` 转义（打的「P_01」「50%」不当通配符）。"""
    return str(word).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def pattern(text) -> str:
    """``like`` 用的串：几个词按顺序都要有（「%甲%乙%」）；不分大小写由库的排序规则负责。"""
    return "%" + "%".join(literal(word) for word in words(text)) + "%"


def word_patterns(text) -> list:
    """逐词的 ``like`` 串（不论先后那一步用）；不到两个词没有这一步，回空表。"""
    found = words(text)
    return [f"%{literal(word)}%" for word in found] if len(found) > 1 else []


def text_matches(value, found) -> bool:
    """一个值里按顺序都有这几个词（与 ``like`` :func:`pattern` 同一口径）。"""
    hay, at = str(value or "").casefold(), 0
    for word in found:
        at = hay.find(word.casefold(), at)
        if at < 0:
            return False
        at += len(word)
    return True


def rank(values: Iterable[Any], found: List[str], *, also: Callable[[str], bool] | None = None) -> int:
    """一行里可搜的几个值 → :data:`ORDERED` / :data:`LOOSE` / :data:`MISS`。``also``：某个词在这几个值之外另有认法
    （电话去掉横线再比这类），只管不论先后那一步。"""
    values = [str(value or "").casefold() for value in values]
    if any(text_matches(value, found) for value in values):
        return ORDERED
    loose = all(any(word.casefold() in value for value in values) or bool(also and also(word)) for word in found)
    return LOOSE if loose else MISS


def pick(rows, text, values: Callable[[Any], Iterable[Any]]) -> list:
    """已取回的小表 → 搜到的行：顺序对的在前，其余在后，各自保持原来的次序；没打字原样回。``values(row)`` 给可搜的几个值。"""
    found = words(text)
    rows = list(rows)
    if not found:
        return rows
    ranked = [(rank(values(row), found), row) for row in rows]
    return [row for level in (ORDERED, LOOSE) for at, row in ranked if at == level]


def matches(values, text) -> bool:
    """这几个值合起来搜不搜得到打的字（没打字恒搜得到）。"""
    found = words(text)
    return not found or rank(values, found) != MISS
