"""打字找东西的唯一一套规则（纯逻辑，不依赖框架）：ERP、Cowork 全部搜索框同一份（12-22 起；12-26 改成按相关度打分，
评估 ``docs/work/2026-12-26-search-rank.md``）。DMS 有自己的规则，不用这里。

先把两边写法统一：大小写、全半角、泰文数字、拆开的 ำ、声调与 ์、标点、空白都不算差别；公司类型词（บริษัท、หจก.、Co., Ltd.…）
从名称里拿出来单独记；数字之间的 ``/ . -`` 留着（1/2 不是 12）。然后依次比，前一项分出高下就不看后一项：

1. 打的每个词都要对上，缺一个不出；
2. 错几处：5 个字起容 1 处、9 个字起容 2 处，数字与编码不容；一条零错字的都没有才看；
3. 挨得近不近：连着 > 按打的先后 > 先后不同；
4. 对在哪一栏：编码 > 名称（第一个不像编码的值）> 其余 > 税号、电话；
5. 对得多准：完全相同 > 开头 > 词的开头 > 中间；
6. 同分时公司类型一致的、声调也对得上的在前，再按原来的次序。

系统替人直接选上只认 :func:`only`：现在这套放宽之前的写法（:func:`rank`）也对得上、而且总共只有这一项。
哪些字段各产品自己声明（ADR-009），这里只管比法。大表先在库里取候选再到这里打分（ERP `masters.link_search`）。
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


# ── 按相关度打分 ──────────────────────────────────────────────────────────────

_TONES = "\u0e47\u0e48\u0e49\u0e4a\u0e4b\u0e4c\u0e4e\u200b\u200c\u200d\ufeff"  # ็ ่ ้ ๊ ๋ ์ ๎ 与零宽字符
_DIGITS = {0x0E50 + value: str(value) for value in range(10)}
_FOLD = {**dict.fromkeys(map(ord, _TONES)), **_DIGITS}
_VOWELS = frozenset(map(chr, (0x0E31, *range(0x0E34, 0x0E3B))))  # 写在上下的元音：不是标点
_AFTER = _VOWELS | set("ะาำๅ")  # 跟在字后面的元音：前面那几个字没完，不是单独的公司类型词（รานี 不是 ร้าน + ี）
_JOINT = "./-"
TEXT_MAX, WORDS_MAX = 140, 8
SHORT = 4            # 不到这么多字的词单独对上不算数，要挨着别的词或在名称里单独成词
TYPO_ONE, TYPO_TWO = 5, 9
CODE, NAME, OTHER, NUMBER = range(4)  # 对在哪类栏
PHONE = 9            # 这么长的纯数字当税号、电话
_KINDS = {"company": ("บริษัทจำกัด", "บริษัท", "บจก", "บจ", "coltd", "companylimited", "ltd", "limited", "株式会社", "有限公司", "有限会社"),
          "partner": ("ห้างหุ้นส่วนจำกัด", "ห้างหุ้นส่วนสามัญ", "ห้างหุ้นส่วน", "หจก", "หสน"), "public": ("มหาชน", "บมจ", "pcl"), "shop": ("ร้าน",),
          "": ("จำกัด", "สำนักงานใหญ่", "co")}


def _fold(text, tones=False) -> str:
    text = _SARA_AM.sub("\\1\u0e33", unicodedata.normalize("NFKC", str(text or ""))).casefold().replace("\u0e40\u0e40", "\u0e41")
    return text.translate(_DIGITS if tones else _FOLD)


def _tokens(folded, extra="") -> list:
    out, word = [], ""
    for at, char in enumerate(folded):
        if char.isalnum() or char in _VOWELS or char == "ー" or char in extra:
            word += char
        elif char in _JOINT and word[-1:].isdigit() and folded[at + 1:at + 2].isdigit():
            word += char
        elif word:
            out.append(word)
            word = ""
    return out + ([word] if word else [])


_KIND = {"".join(_tokens(_fold(word))): kind for kind, listed in _KINDS.items() for word in listed}
_KIND_HEADS = sorted((word for word, kind in _KIND.items() if kind and "\u0e00" <= word[0] <= "\u0e7f"), key=len, reverse=True)
_KIND_TAILS = tuple("".join(_tokens(_fold(word))) for word in ("จำกัด", "株式会社", "有限公司"))


def _split(folded) -> tuple:
    """``(词, 公司类型)``：类型词单独成词的、连在名称前后的都拿出来。"""
    out, kinds = [], set()
    for word in _tokens(folded):
        while word:
            head = word if word in _KIND else next(
                (item for item in _KIND_HEADS if word.startswith(item) and len(word) > len(item) + 1 and word[len(item)] not in _AFTER), "")
            if not head:
                break
            kinds.add(_KIND[head])
            word = word[len(head):]
        for tail in _KIND_TAILS:
            if word.endswith(tail) and len(word) > len(tail) + 1:
                word = word[:-len(tail)]
                kinds.add(_KIND[tail])
        if word:
            out.append(word)
    kinds.discard("")
    if "public" in kinds:
        kinds.discard("company")
    return out, kinds


def squeeze(text) -> str:
    """去掉全部空白与标点（数字之间的也去）：取候选用，只会多取、不会漏。"""
    return "".join(char for char in _fold(text) if char.isalnum() or char in _VOWELS or char == "ー")


def tolerance(word) -> int:
    """这个词容几处错字：带数字的、短的不容。"""
    return 0 if len(word) < TYPO_ONE or any(char.isdigit() for char in word) else 1 if len(word) < TYPO_TWO else 2


def cuts(word) -> list:
    """容 n 处错就切成 n + 1 片：真有这么近的，至少一片原样在里面（取候选用）。"""
    count = tolerance(word) + 1
    size = max(1, len(word) // count)
    return [word[at * size:(at + 1) * size if at < count - 1 else len(word)] for at in range(count)]


def _typos(word, key):
    """``word`` 与 ``key`` 里最像的一段差几处（多字、少字、错字各算一处）；超过容许回 None。"""
    most = tolerance(word)
    if not most or not any(piece in key for piece in cuts(word)):
        return None
    row = [0] * (len(key) + 1)
    for at, char in enumerate(word, 1):
        corner, row[0] = row[0], at
        for index, other in enumerate(key, 1):
            corner, row[index] = row[index], min(corner + (char != other), row[index] + 1, row[index - 1] + 1)
    best = min(row)
    return best if best <= most else None


class Query:
    """打的字，拆好备用。"""

    def __init__(self, text):
        self.text = " ".join(str(text or "").split())[:TEXT_MAX]
        folded = _fold(self.text)
        # 一个词 = 空白之间的一段：里面的点、横线去掉后仍要连着（「PUR-1」不拆成两个词去对）
        chunks = [_split(chunk) for chunk in folded.split()]
        self.words = ["".join(tokens) for tokens, _kinds in chunks if tokens][:WORDS_MAX]
        self.kinds = set().union(*(kinds for _tokens_, kinds in chunks)) if chunks else set()
        if "public" in self.kinds:
            self.kinds.discard("company")
        self.only_kind = not self.words and bool(self.kinds or _tokens(folded))
        if self.only_kind:
            self.words = _tokens(folded)[:WORDS_MAX]
        self.joined = "".join(self.words)
        self.code = squeeze(self.text)
        self.digits = re.sub(r"\D", "", folded) if re.fullmatch(r"[\d\s.()+\-]+", folded or " ") else ""
        self.toned = [word for word in _tokens(_fold(self.text, True), _TONES) if "".join(_tokens(_fold(word))) not in _KIND]

    def __bool__(self):
        return bool(self.words)

    @property
    def stems(self) -> list:
        """取候选用：每个词去掉数字之间的符号。"""
        return [squeeze(word) for word in self.words]

    @property
    def pieces(self) -> list:
        """一条都没有时容错取候选用：带错字也至少有一片原样在里面；没有能容错的词回空表。"""
        found = [part for word in {*self._parts(), self.joined} if tolerance(word) for part in cuts(word)]
        return sorted(set(found))

    def _parts(self) -> list:
        return [part for word in self.words for part in re.findall(r"\d[\d./\-]*|\D+", word)]


def _code_like(value) -> bool:
    return any(char.isdigit() for char in value) and not any(char.isspace() for char in value)


def _in_name(query, key, tokens, typos):
    """一个名称对上得怎样 ``(错字, 分散, 对法)``；对不上回 None。"""
    if query.joined in key:
        return 0, 0, (0 if key == query.joined else 1 if key.startswith(query.joined)
                      else 2 if any(token.startswith(query.joined) for token in tokens) else 3)
    if all(word in key for word in query.words):
        whole = [word in tokens for word in query.words]
        if not any(len(word) >= SHORT or alone for word, alone in zip(query.words, whole)):
            return None  # 全是短词、又不挨着、也没有一个单独成词：不相干（「ซี พี」对「ซีรีย์ พีเค」）
        if any(len(word) < SHORT and not alone and not any(token.startswith(word) for token in tokens)
               for word, alone in zip(query.words, whole)):
            return None
        places = [key.find(word) for word in query.words]
        return 0, 1 if places == sorted(places) else 2, 1 if key.startswith(query.words[0]) else 3
    if not typos:
        return None
    parts = query._parts()
    each = [0 if part in key else _typos(part, key) for part in parts]
    if None not in each and any(len(part) >= TYPO_ONE for part in parts):
        return sum(each), 1, 3
    whole = _typos(query.joined, key)
    return None if whole is None else (whole, 0, 3)


def score(query, values, typos=False):
    """一行的几个值（名称写在其余文字之前）对 ``query`` 打的分，越小越靠前；不该出回 None。
    ``(错字, 分散, 哪类栏, 对法, 公司类型不同, 声调不同)``。"""
    best, names, codes = None, [], []
    for value in values:
        value = str(value if value is not None else "").strip()
        if not value:
            continue
        key = squeeze(value)
        numeric = key.isdigit()
        column = NUMBER if numeric and len(key) >= PHONE else CODE if numeric or _code_like(value) else OTHER if any(
            item[0] == NAME for item in names) else NAME
        if _code_like(value) or numeric:
            codes.append(key)
        if (_code_like(value) or numeric) and query.code in key and (not numeric or query.digits):
            found = (0, 0, column, 0 if key == query.code else 1 if key.startswith(query.code) else 3, 0, 0)
            best = found if best is None or found < best else best
        if numeric:
            continue
        tokens, kinds = _split(_fold(value))
        names.append((column, value, "".join(tokens), tokens, kinds))
    if query.only_kind:
        return best or next(((0, 0, column, 3, 0, 0) for column, value, _key, _tokens_, _kinds in names
                             if all(word in squeeze(value) for word in query.stems)), None)
    for column, value, key, tokens, kinds in names:
        hit = _in_name(query, key, tokens, typos)
        if hit:
            toned = "".join(_tokens(_fold(value, True), _TONES))
            found = (hit[0], hit[1], column, hit[2], int(bool(query.kinds and not query.kinds & kinds)),
                     int(not all(word in toned for word in query.toned)))
            best = found if best is None or found < best else best
    if best is None and len(query.words) > 1:  # 几个词分在两栏（编码 + 名称、名称 + 特性）
        stems, every = query.stems, [token for _c, _v, _k, tokens, _kinds in names for token in tokens]
        solid = any(len(word) >= SHORT or word in every or stem in codes for word, stem in zip(query.words, stems))
        if solid and all(any(word in key for _c, _v, key, _t, _k in names) or any(stem in code for code in codes)
                         for word, stem in zip(query.words, stems)):
            best = (0, 2, OTHER, 3, 0, 0)
    return best


class Hit:
    """搜到的一行。``plain``：放宽之前的写法也对得上（:func:`only` 用）。"""
    __slots__ = ("row", "score", "plain")

    def __init__(self, row, score_, plain):
        self.row, self.score, self.plain = row, score_, plain


def found(rows, text, values: Callable[[Any], Iterable[Any]], *, also: Callable[[Any, str], bool] | None = None,
          typos: bool = True) -> List[Hit]:
    """已取回的行 → 搜到的，像的在前，同分照原来的次序。没打字回空表。``typos=False``：
    只要零错字的（分两步在库里取候选的用）。``also(行, 词)``：放宽之前的写法里这个词另有认法（电话去横线）。"""
    query = Query(text)
    if not query:
        return []
    listed = [(row, [str(value) for value in values(row) if value not in (None, "")]) for row in rows]
    pressed = [squeeze(" ".join(cells)) for _row, cells in listed]

    def scored(keep, typos):
        out = [(result, at) for at, key in enumerate(pressed) if keep(key)
               for result in (score(query, listed[at][1], typos),) if result is not None]
        return sorted(out)

    stems = query.stems
    ranked = scored(lambda key: all(stem in key for stem in stems) or query.code in key, False)
    if query.kinds and any(not result[4] for result, _at in ranked):
        ranked = [item for item in ranked if not item[0][4]]  # 打了公司类型、有类型一致的：另一类的是别家，不列
    if not ranked and typos and query.pieces:
        pieces = query.pieces
        ranked = scored(lambda key: any(squeeze(piece) in key for piece in pieces), True)
    plain = words(text)
    return [Hit(listed[at][0], result, rank(listed[at][1], plain, also=(lambda word, row=listed[at][0]: also(row, word)) if also else None) != MISS)
            for result, at in ranked]


def only(hits):
    """系统能替人直接选上的那一行：总共只有这一项、放宽之前的写法也对得上（容错字、去声调才对上的不算）；没有回 None。"""
    return hits[0].row if len(hits) == 1 and hits[0].plain else None


def similar(hits) -> bool:
    """列出来的都是靠容错字找到的（一条零错字的都没有）：要给人说明白是名称相近的。"""
    return bool(hits) and hits[0].score[0] > 0


def picked(rows, text, values: Callable[[Any], Iterable[Any]]) -> tuple:
    """已取回的小表 → ``(搜到的行, 是不是都靠容错字)``（:func:`found`、:func:`similar`）；没打字原样回。要写「名称相近」的地方由搜的这一步
    带出去，不拿显示的文字再猜：靠看不见的栏（分类、税号、条码）对上的会猜错（12-27 D-141）。"""
    rows = list(rows)
    if not words(text):
        return rows, False
    hits = found(rows, text, values)
    return [hit.row for hit in hits], similar(hits)


def pick(rows, text, values: Callable[[Any], Iterable[Any]]) -> list:
    """同 :func:`picked`，只要行。"""
    return picked(rows, text, values)[0]


def matches(values, text) -> bool:
    """这几个值合起来搜不搜得到打的字（没打字恒搜得到）。一行一行筛的地方用，不容错字。"""
    query = Query(text)
    return not words(text) or bool(query and score(query, [value for value in values if value not in (None, "")]) is not None)
