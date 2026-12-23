"""JS / TS / JSX / Vue 源码切段（闸门脚本共用，不依赖 Node）：哪一段是注释、字符串、模板、正则、标签里的文字，剩下的才是代码。

12-24：吞错闸门自己写的扫描不认正则，`/['"]/` 里的单个引号被当成字符串开头，那个文件后半段整段不查。要「只看代码」的检查用
:func:`mask`，不再各写一份。切不明白（引号、模板、注释到文件尾都没收住）抛 :class:`Unreadable`，调用方据此失败，不许悄悄跳过。
准不准由 `tests/test_js_source.py` 守：各种写法一例一例核；装了 typescript 时另拿全仓前端文件与它的语法树逐个对。
"""
from __future__ import annotations

import re

COMMENT, STRING, TEMPLATE, REGEX, TEXT = "comment", "string", "template", "regex", "text"
# 这些词后面的 `/` 是正则开头（别的词后面是除号）
BEFORE_REGEX = {"return", "typeof", "case", "in", "of", "else", "do", "void", "delete", "throw", "new", "instanceof", "yield", "await", "default"}
HEADS = {"if", "while", "for", "with"}  # `if (…) /re/.test(x)`：这种括号后面是正则
WORD = re.compile(r"[A-Za-z_$][\w$]*")
NUMBER = re.compile(r"\.?\d[\w.]*")
TAG = re.compile(r"</?[A-Za-z][\w.:-]*|<>|</>")
SCRIPT = re.compile(r"<script\b[^>]*>", re.I)


class Unreadable(ValueError):
    """这份源码切不明白：带行号说清卡在哪。"""


def _fail(text, at, what):
    raise Unreadable(f"第 {text.count(chr(10), 0, at) + 1} 行的{what}到文件尾都没收住")


class _Lexer:
    def __init__(self, text, jsx):
        self.text, self.jsx, self.out = text, jsx, []

    def comment(self, i):
        """i 处是注释就记下并返回结束位置，不是回 None。"""
        text = self.text
        if text.startswith("//", i):
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                _fail(text, i, "注释")
            end += 2
        else:
            return None
        self.out.append((COMMENT, i, end))
        return end

    def string(self, i, multiline=False):
        text, quote, j = self.text, self.text[i], i + 1
        while j < len(text) and text[j] != quote:
            if text[j] == "\n" and not multiline:
                raise Unreadable(f"第 {text.count(chr(10), 0, i) + 1} 行的引号到行尾没收住")
            j += 2 if text[j] == "\\" and not multiline else 1  # 标签属性里的反斜杠不转义
        if j >= len(text):
            _fail(text, i, "引号")
        self.out.append((STRING, i + 1, j))
        return j + 1

    def template(self, i):
        """模板串：文字部分记成 TEMPLATE，``${…}`` 里面照代码继续切。"""
        text, j, start = self.text, i + 1, i + 1
        while j < len(text):
            if text[j] == "\\":
                j += 2
            elif text[j] == "`":
                self.out.append((TEMPLATE, start, j))
                return j + 1
            elif text.startswith("${", j):
                self.out.append((TEMPLATE, start, j))
                j = start = self.code(j + 2, "}")
            else:
                j += 1
        _fail(text, i, "模板串")

    def regex(self, i):
        """i 处当正则读得通就记下并返回结束位置；到行尾没收住就不是正则。"""
        text, j, klass = self.text, i + 1, False
        while j < len(text) and text[j] != "\n":
            if text[j] == "\\":
                j += 1
            elif text[j] == "[":
                klass = True
            elif text[j] == "]":
                klass = False
            elif text[j] == "/" and not klass:
                self.out.append((REGEX, i + 1, j))
                return WORD.match(text, j + 1).end() if WORD.match(text, j + 1) else j + 1
            j += 1
        return None

    def code(self, i, until=""):
        """从 i 起按代码切，到配对的 ``until``（``}``）之后，或文件尾。"""
        text, n, stack, begun = self.text, len(self.text), [], i
        value, word, after_head = False, "", False  # value：前一个记号是一个值，后面的 / 是除号、< 是小于号
        while i < n:
            c = text[i]
            if c.isspace():
                i += 1
                continue
            if c == "/" and (end := self.comment(i)) is not None:
                i = end
                continue
            if c in "'\"":
                i, value, word = self.string(i), True, ""
                continue
            if c == "`":
                i, value, word = self.template(i), True, ""
                continue
            if c == "/" and not value and (end := self.regex(i)) is not None:
                i, value, word = end, True, ""
                continue
            if c == "<" and self.jsx and not value and TAG.match(text, i) and not self.generic(i):
                i, value, word = self.element(i), True, ""
                continue
            found = WORD.match(text, i)
            if found:
                member = word == "."  # `x.in`、`x.catch`：是属性名，不是关键字
                word, i = found.group(), found.end()
                value = member or word not in BEFORE_REGEX
                after_head = not member and word in HEADS
                continue
            found = NUMBER.match(text, i)
            if found:
                i, value, word = found.end(), True, ""
                continue
            if c in "([{":
                stack.append((c, after_head))
                value, word, after_head = False, "", False
            elif c in ")]}":
                if c == "}" and until and not stack:
                    return i + 1
                opened, head = stack.pop() if stack else ("", False)
                # `)` 后面是除号，除非它收的是 if / while / for 的条件；`}` 后面多是新语句（对象后面直接除的写法没有人写）
                value, word = c == "]" or (c == ")" and not head), ""
            elif text.startswith(("++", "--"), i):
                i += 2  # `i++ / 2`、`++i`：前面是值，后面还是值
                word = ""
                continue
            else:
                value, word = c == "!" and value and text[i + 1:i + 2] != "=", c  # `x! / 2`：TS 的非空断言
            i += 1
        if until:
            _fail(text, begun, "花括号")
        return n

    def generic(self, i):
        """`.tsx` 里箭头函数的类型参数 `<T,>(…)`、`<T extends X>(…)`，不是标签。"""
        return re.match(r"<\s*(const\s+)?[A-Za-z_]\w*\s*(,|extends\b)", self.text[i:i + 80]) is not None

    def element(self, i):
        """一个 JSX 元素（或片段），到它的收尾标签之后；标签之间的文字记成 TEXT。"""
        text, start = self.text, i
        i, closed = self.tag(i)
        if closed:
            return i
        while i < len(text):
            at = i
            while i < len(text) and text[i] not in "<{":
                i += 1
            self.out.append((TEXT, at, i))
            if i >= len(text):
                break
            if text[i] == "{":
                i = self.code(i + 1, "}")
            elif text.startswith("</", i):
                return self.tag(i)[0]
            else:
                i = self.element(i)
        _fail(text, start, "标签")

    def tag(self, i):
        """一个标签：``(结束位置, 是不是自己收尾)``。属性里的 ``{…}`` 照代码切。"""
        text, start = self.text, i
        i = TAG.match(text, i).end() if TAG.match(text, i) else i + 1
        if text[i - 1] == ">":
            return i, False
        while i < len(text):
            c = text[i]
            if c == "/" and (end := self.comment(i)) is not None:
                i = end
            elif c in "'\"":
                i = self.string(i, multiline=True)
            elif c == "{":
                i = self.code(i + 1, "}")
            elif c == "<":  # `<Table<Row> …>`：类型参数
                depth, i = 1, i + 1
                while i < len(text) and depth:
                    depth += {"<": 1, ">": -1}.get(text[i], 0)
                    i += 1
            elif text.startswith("/>", i):
                return i + 2, True
            elif c == ">":
                return i + 1, False
            else:
                i += 1
        _fail(text, start, "标签")


def spans(text: str, name: str = "") -> list:
    """不是代码的各段 ``[(种类, 起, 止)]``，按位置排好。``name``：文件名，按后缀认 JSX 与 Vue（Vue 只看 ``<script>``，其余整段算文字）。"""
    if name.endswith(".vue"):
        out, at = [], 0
        for found in SCRIPT.finditer(text):
            if found.start() < at:
                continue
            end = text.find("</script", found.end())
            if end < 0:
                _fail(text, found.start(), " <script> ")
            out.append((TEXT, at, found.end()))
            lexer = _Lexer(text[:end], False)
            lexer.code(found.end())
            out += lexer.out
            at = end
        return sorted([*out, (TEXT, at, len(text))], key=lambda span: span[1:])
    lexer = _Lexer(text, name.endswith((".tsx", ".jsx")))
    lexer.code(0)
    return sorted(lexer.out, key=lambda span: span[1:])


def mask(text: str, name: str = "", keep=()) -> str:
    """不是代码的部分换成空格（长度与换行不变，引号与正则两头的斜杠留着）。``keep``：这几种原样留下。"""
    out = []
    at = 0
    for kind, start, end in spans(text, name):
        if kind in keep:
            continue
        out += [text[at:start], re.sub(r"[^\n]", " ", text[start:end])]
        at = end
    return "".join([*out, text[at:]])
