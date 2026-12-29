"""LINE 快捷回复 / 按钮上「点序号选」的标签（多产品共用：ERP、Cowork、DMS 的 LINE 入口都按这一条做）。纯函数，不碰站点与网络。

LINE 标签最多 20 个字。各处原来各自 ``[:20]`` 截断：同一组里名称开头相同（同一家公司的两本账套「9.บริษัท Pearnly จำกัด TEST2」
「9.บริษัท Pearnly จำกัด」、同名分店、同前缀的仓库）截完就一样，只能靠序号猜（11-13 收款真机）。这里保证序号后面那段在名称不同时彼此不同。
"""
import os
import unicodedata

QUICK_LABEL_MAX = 20
# LINE 一条文字消息最多 5000 个字（Messaging API 硬约束，按 UTF-16 单元数：一个 emoji 算两个），超过整条发不出去
MESSAGE_MAX = 5000
_BREAKS = " ·-_/\\"


def choice_labels(names, limit=QUICK_LABEL_MAX) -> list:
    """``["1. 名称", …]``，每个不超过 ``limit`` 字。先照开头截；截完相同的那几个跳过共同开头（退到词边界）、显示开始不同的那一段
    （前面加「…」）；还相同就显示结尾。名称本身相同的不强分（列表里写全名，靠序号）。"""
    names = [" ".join(str(name or "").split()) for name in names]
    prefixes = [f"{index}. " for index in range(1, len(names) + 1)]
    rooms = [max(2, limit - len(prefix)) for prefix in prefixes]
    parts = [name[:room] for name, room in zip(names, rooms)]

    def clashes():
        seen = {}
        for index, part in enumerate(parts):
            seen.setdefault(part, []).append(index)
        return [group for group in seen.values() if len(group) > 1 and len({names[i] for i in group}) > 1]

    for group in clashes():
        common = len(os.path.commonprefix([names[i] for i in group]))
        cut = max((names[group[0]].rfind(mark, 0, common + 1) for mark in _BREAKS), default=-1) + 1 if common else 0
        for i in group:
            rest = names[i][cut:].strip(" ·-_")
            parts[i] = ("…" + rest)[:rooms[i]] if cut and rest else names[i][:rooms[i]]
    for group in clashes():
        for i in group:
            parts[i] = ("…" + names[i][-(rooms[i] - 1):]) if len(names[i]) > rooms[i] else names[i]
    return [prefix + part for prefix, part in zip(prefixes, parts)]


def distinguish(names, details, keys=None) -> list:
    """同名的几条补上分得开的信息：``名称 (信息 · 信息)``；不同名的原样返回（12-10 走查 O3 / O4：同名供应商、总部与分店同名的公司
    在 LINE 列表和按钮上一模一样）。

    ``details``：每条一组候选信息，按优先顺序（例如 公司：分店号、税号；供应商 / 客户：税号、分店号、账本编码、主档编号）；
    同名那一组里，只挑**能多分开几条**的那几项，够分开就停（总部 00000 与分店 00012 只带分店号，不把相同的税号也写上）。
    ``keys``：按什么算「同名」（默认名称去多余空格、不分大小写；按钮上的短名相同也算时传短名）。纯函数。"""
    names = [str(name or "") for name in names]
    fold = [" ".join(str(key or "").split()).casefold() for key in (keys if keys is not None else names)]
    details = [tuple(str(value or "").strip() for value in row) for row in details]
    groups = {}
    for index, key in enumerate(fold):
        groups.setdefault(key, []).append(index)
    out = list(names)
    for group in groups.values():
        if len(group) < 2:
            continue
        width = max(len(details[i]) for i in group)
        cell = lambda i, j: details[i][j] if j < len(details[i]) else ""  # noqa: E731
        chosen = []
        for column in range(width):
            before = {tuple(cell(i, j) for j in chosen) for i in group}
            after = {tuple(cell(i, j) for j in chosen + [column]) for i in group}
            if len(after) > len(before):
                chosen.append(column)
            if len(after) == len(group):
                break
        for i in group:
            parts = [cell(i, j) for j in chosen if cell(i, j)]
            if parts:
                out[i] = f"{names[i]} ({' · '.join(parts)})"
    return out


def more(count) -> str:
    """列不下时的末行「另有 N 项」（本轮语言）。LINE 上消息、卡片明细、候选名单都用这一句，不另写别的说法。"""
    from frappe import _

    return _("{0} more items").format(count)


def fit_lines(head, rows, more=more, limit=MESSAGE_MAX) -> str:
    """一条消息：``head`` 几行 + ``rows`` 逐行，装得下几行列几行，装不下的不悄悄丢，末行 :func:`more`。
    全部装得下就没有末行。空行去掉。"""
    size = lambda text: len(text.encode("utf-16-le")) // 2 + 1  # noqa: E731 — 加换行
    head, rows = [str(line) for line in head if line], [str(row) for row in rows if row]
    room = limit - sum(size(line) for line in head)
    if sum(size(row) for row in rows) > room:
        room -= size(more(len(rows)))
        shown = 0
        while size(rows[shown]) <= room:
            room -= size(rows[shown])
            shown += 1
        rows = [*rows[:shown], more(len(rows) - shown)]
    return "\n".join([*head, *rows])


def zero_led(text) -> str:
    """打的是带前导 0 的一两位数字（「01」）：多半是编码，先按编码认，认不到再当序号（12-29：客户编码 01 被当成第 1 个）。不是回空串。"""
    wanted = unicodedata.normalize("NFKC", str(text or "")).strip()
    if len(wanted) != 2 or not wanted.isdecimal() or int(wanted[0]) or not int(wanted):
        return ""
    return "".join(str(int(mark)) for mark in wanted)   # 泰文数字换成阿拉伯数字再比编码


def typed_number(text, count, codes=()):
    """打的是列表里的序号（1..count；全角、泰文数字、末尾带「.」也认）→ 从 0 起的下标；不是序号回 ``None``。
    列着带序号的选项时，打数字就是选第几项、不当关键字搜（12-03 真机：ERP 选公司打「5」回了另一份「找到 9 个」）。
    只认一两位数：13 位税号、长编码照旧交给按编码 / 名称找。``codes``：列着的各项的编码，打的「01」正好是其中一个就是那一项（:func:`zero_led`）。"""
    listed = [str(code or "") for code in list(codes)[:count]]
    if zero_led(text) and listed.count(zero_led(text)) == 1:
        return listed.index(zero_led(text))
    wanted = unicodedata.normalize("NFKC", str(text or "")).strip().rstrip(".")
    if not wanted or len(wanted) > 2 or not wanted.isdecimal():
        return None
    index = int(wanted) - 1
    return index if 0 <= index < count else None


__all__ = ["MESSAGE_MAX", "QUICK_LABEL_MAX", "choice_labels", "distinguish", "fit_lines", "more", "typed_number", "zero_led"]
