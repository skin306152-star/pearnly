"""关卡：companion 源码里不许直接逐行迭代打开的 dbf 表（``for r in t`` / ``… for r in table if …``）。

dbf 库每读一条记录都 seek + read 一次，账套在网络盘上就是一次网络往返：大账套几十万行，客户机隔网要几分钟（12-06 主档逐行扫、
12-10 退货播种与核单逐行读 ARTRN）。逐行扫要走 ``dbf_schema`` 的 ``live_rows`` / ``all_rows``（大表先一次读进内存、并按「表@模块」
计数，回归与极端测试判得出来）或 ``field_rows``（按栏 4 MB 一块快读）。直接迭代会绕过计数，回归测不出慢。

白名单只放：``dbf_schema`` 自身（上面三个函数的实现）、补齐查漏 ``express_repair``（只在有嫌疑且索引用不了时确认）、
``express_locate``（SCCOMP 公司登记表，几行）。要加白名单先写清为什么这张表一定小或这条路一定少走。"""
from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "companion"
ALLOWED = {"dbf_schema.py", "express_repair.py", "express_locate.py"}
# 变量名像表、其实不是 dbf 表的行（文件, 行里的片段）：代录批处理里按表分组的普通列表、Express 窗口列表
NOT_TABLES = {("express_operator/batch.py", "for table in rows.values() for r in table)"),
              ("express_operator/batch.py", "for w in opened]")}
# 「in 表变量」后面跟冒号 / 右括号 / 右方括号 / for / if：for 循环与推导式里直接迭代表对象；条件表达式的一支是表变量
# （``for r in (按索引 if x else t):``，12-11 small 回归 TEST70 漏过的形状）
PATTERN = re.compile(r"\bfor\s+\w+\s+in\s+(t|table|tab|tbl|opened|head|src_table)\s*(:|\)|\]|\bfor\b|\bif\b)"
                     r"|\biter\((t|table|tab|tbl|opened|head|src_table)\)"
                     r"|\bfor\s+\w+\s+in\s*\(.*\belse\s+(t|table|tab|tbl|opened|head|src_table)\s*\)")


def test_no_module_iterates_an_opened_table_directly():
    hits = []
    for path in sorted(SRC.rglob("*.py")):
        if path.name in ALLOWED:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if PATTERN.search(code) and not any(path.relative_to(SRC).as_posix() == name and part in line for name, part in NOT_TABLES):
                hits.append(f"{path.relative_to(SRC)}:{number}: {line.strip()}")
    assert not hits, "直接逐行迭代打开的表（改用 S.live_rows / S.all_rows / S.field_rows）：\n" + "\n".join(hits)


def test_the_pattern_catches_the_shapes_it_is_meant_to():
    for code in ("for r in t:", "items = {v for r in t for v in pick(r)}", "found = [x(r) for r in t if x(r)]",
                 "return sum(1 for r in table if ok(r))", "for row in opened:", "rows = iter(table)",
                 "for r in (_by_code(d, t, w) if by_code else t):"):
        assert PATTERN.search(code), code
    for code in ("for r in S.live_rows(t):", "for r in S.all_rows(table):", "for name in table.field_names:", "if x not in t:"):
        assert not PATTERN.search(code), code
