#!/usr/bin/env python3
"""直写写出来的单 vs Express 自己录的同类单，逐表逐栏比（12-23，起因见 docs/work/2026-12-23-cc-native-parity-check.md）。

离线回放比的是「新写法 vs 旧写法」，比不出「一直就和原生不一样」的栏：没付清的赊账单一律记成已完成（CMPLAPP），五次有人看到、五次当成
「既有写法」放过去。这里直接拿原生当尺子：

- 基准 ``companion/express_native_baseline.json``：语料里每类单、每种状态、每张表每一栏的**形状**分布（空、0、正、负、等于单号、等于单据日……，
  只有两位以内的标记栏记原值）与张数。不含任何客户内容，所以能进公开仓库。
  **按状态分开算**：付清 / 没付清 / 部分、含税 / 免税 / 无税、按不按商品记税、付现 / 其他方式、退现金 / 抵账、分不分仓计价。混着算会把少数状态当杂音（当年 1,741 张里
  1,739 张是 Y，那 2 张不是 Y 的正是没付清的）。
- 比对：用当前源码把每类单在语料副本上各写一遍（``express_regression_types`` 的插件拼单），逐栏看形状在原生里有没有；原生会改、我们没改的
  主档栏也算不同（只看新增的行看不出来）。
- 登记表 ``companion/express_native_differences.json``：允许不同的栏逐条写明原因、会计会看到什么、证据档、谁哪天定的。
  **没登记的不同 = 不通过；登记了却不再不同 = 也不通过**（要同一提交删掉）。

**挑原生样本先把直写的单剔干净**（12-23 混进过 57 张，才得出「原生也有空的」这种假例外）：凭证建立人 CREBY 是 PEARNLY 的；以及凭证建立日
CREDAT 为空的——早期直写借用 Express 用户名、没有机器标记，只看用户名认不出来。人录的凭证一定有建立日（语料 27 万张无一例外）。以后要拿语料说
「原生怎么写」，用这里的 ``documents`` / ``is_ours``，不要另写一份只认 PEARNLY 的。

语料是客户账套副本，不在仓库里。缺语料时 ``check`` 报「没跑（缺语料）」、退出码 3，不算通过；GitHub 上由 ``corpus`` 先判，那一步显示为跳过
（灰的）并出一条警告，不显示成绿。

    python3 scripts/express-native-parity.py check                       # 真跑比对（本机全闸门）
    python3 scripts/express-native-parity.py registry                    # 只核登记表与基准本身（不要语料）
    python3 scripts/express-native-parity.py corpus                      # 有没有语料（GitHub 的步骤条件用）
    python3 scripts/express-native-parity.py baseline [--touch 单种=录前:录后 ...]   # 从语料重算基准

环境变量：``PEARNLY_EXPRESS_CORPUS`` 语料目录（缺省 ~/pearnly-devtools/1222/corpus-62，里面是 books / books_real / books62）；
``PEARNLY_COMPANION_PYTHON`` 装了桌面版依赖的 python（缺省 ~/pearnly-devtools/venv-companion/bin/python，再缺省用当前的）。只读语料，写只在临时副本里。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "companion" / "express_native_baseline.json"
DIFFERENCES = ROOT / "companion" / "express_native_differences.json"
REGRESSION = ROOT / "scripts" / "express-shared-write-regression.py"
NOT_RUN = 3

# 直写的插件 → 单种。作废的只比作废后的样子
KIND_OF = {"purchase": "RR", "purchase_new": "RR", "purchase_converted": "RR", "purchase_cash": "HP", "sales": "IV", "sales_converted": "IV", "sales_hot": "IV",
           "sales_new": "HS", "sales_pos": "HS",
           "refund": "SR", "refund_cross_year": "SR", "receipt": "RE", "receipt_offsets": "RE", "stock_issue": "OU",
           "stock_adjust": "JU", "stock_count": "TK", "stock_transfer": "RL", "stock_void": "OU", "stock_transfer_void": "RL"}
HEADS = {"ARTRN": {"1": "HS", "3": "IV", "5": "SR", "9": "RE"}, "APTRN": {"1": "HP", "3": "RR"}}
STOCK_KINDS = ("OU", "JU", "TK", "RL")
LESS = {"4", ";"}   # 调出、盘亏：同一张单里和调入、盘盈是两种行
SIDES = {"ISVAT": "DOCNUM", "GLJNL": "VOUCHER", "GLJNLIT": "VOUCHER", "STCRD": "DOCNUM", "ARRCPIT": "RCPNUM", "ARRCPCQ": "RCPNUM",
         "APRCPCQ": "RCPNUM", "BKTRN": "VOUCHER", "STTAK": "DOCNUM"}
MASTERS = ("STMAS", "STLOC", "ARMAS", "APMAS", "ISRUN")
# 两位以内、只表示状态或动作的栏记原值；其余文字只记「有值」，不把客户内容带进基准
MARKS = {"RECTYP", "FLGVAT", "CMPLAPP", "DOCSTAT", "POSOPR", "FLAG", "FREE", "RETSTK", "SRV_VATTYP", "CNTYP", "VATREC", "SELF_ADDED",
         "HAD_MODIFY", "TRNSTAT", "TRNTYP", "JNLTYP", "PVATPRORAT", "VATCOD", "BILNUM", "TAKFLG", "BKTRNTYP", "CHQSTAT", "JNLTRNTYP",
         "VATLATE", "VATTYP", "ADVNUM", "PSTKCOD"}
SAME_AS = ("DOCDAT", "DOCNUM", "YOUREF", "REFNUM")   # 与单头的哪一栏相同
STAMPS = {"CREDAT", "CHGDAT", "DUEDAT"}   # 录入、修改、到期日：只看有没有（哪天录的、账期几天是内容，不是写法）
FROM_HEAD = {"DEPCOD", "ORGNUM", "SLMCOD"}   # 税记录、明细上的这几栏应当跟单头走：记「同单头 / 不同单头」
FROM_PARTY = {"ORGNUM", "SLMCOD", "AREACOD", "PAYTRM", "TAXID", "PRENAM"}   # 单头与税记录上应当跟对方档走的：记「同主档 / 不同主档」
# 不比的栏与理由（检查结束时照印）
NOT_COMPARED = {
    "随这件存货当时的结存与成本走，值对不对由库存回放与成本重放管": {
        "STCRD": {"MREMBAL", "MREMVAL", "XUNITPR", "XTRNVAL", "LOTBAL", "LOTVAL", "LUNITPR", "PHYBAL"}},
    "库存单的单价、货值、数量同上": {"库存单 STCRD": {"UNITPR", "TRNVAL", "NETVAL", "TRNQTY", "XTRNQTY"}, "STTRN": {"TRNVAL"}},
}
MIN_DOCS = 5        # 这种状态的原生单少于这么多，退到粗一档的状态
RARE, USUAL, ALWAYS = 0.10, 0.70, 0.95
LARGE = 5000        # 一本账单头超过这么多张算大账本


# ── 读表 ────────────────────────────────────────────────────────────────────────────────────


def table_file(folder: Path, table: str):
    want = f"{table}.DBF"
    return next((p for p in Path(folder).iterdir() if p.name.upper() == want), None)


def fields(data: bytes) -> list:
    out, at, pos = [], 32, 1
    while data[at] != 0x0D:
        kind, size = chr(data[at + 11]), data[at + 16]
        if kind == "C":
            size += data[at + 17] * 256
        out.append((data[at:at + 11].split(b"\0")[0].decode("ascii", "replace").upper(), kind, pos, size))
        pos, at = pos + size, at + 32
    return out


def value(raw: bytes, kind: str):
    if kind == "C":
        return raw.decode("cp874", "replace").strip(" \0")
    if kind == "I":
        return float(struct.unpack("<i", raw)[0])
    if kind == "B":
        return struct.unpack("<d", raw)[0]
    text = raw.decode("latin1").strip(" \0")
    if kind in "NF":
        try:
            return float(text) if text else None
        except ValueError:
            return None
    return text


def read(folder: Path, table: str, *, deleted=False) -> list:
    """[(行序, {栏: 值})]；``_del`` = 打了删除标记。没有这张表回空。"""
    path = table_file(folder, table)
    if path is None:
        return []
    data = path.read_bytes()
    count, head, size = struct.unpack("<IHH", data[4:12])
    names = fields(data)
    out = []
    for i in range(count):
        row = data[head + i * size:head + (i + 1) * size]
        gone = row[:1] == b"*"
        if gone and not deleted:
            continue
        out.append((i, {**{n: value(row[p:p + s], k) for n, k, p, s in names}, "_del": gone}))
    return out


# ── 形状与状态 ──────────────────────────────────────────────────────────────────────────────


def same(a, b) -> bool:
    """空与 0 当一样（分店号、账期：有的账套空着，有的记 0）。"""
    return (a or None) == (b or None)


def shape(name: str, got, head: dict, *, beside: dict = None, party: dict = None) -> str:
    """一格的形状。只有 :data:`MARKS` 里两位以内的标记栏回原值，别的一律不带内容。``beside``：这一行跟着的单头（单头自己不给）；
    ``party``：这张单的对方档。"""
    if beside is not None and name in FROM_HEAD and name in beside:
        return "同单头" if same(got, beside[name]) else "不同单头"
    if party and name in FROM_PARTY and name in party:
        return "同主档" if same(got, party[name]) else "不同主档"
    if name in STAMPS:
        return "有值" if got else "空"
    if got is None or got == "":
        return "空"
    if isinstance(got, float):
        return "0" if abs(got) < 0.005 else ("负" if got < 0 else "正")
    if name in MARKS and len(got) <= 2:
        return f"「{got}」"
    for other in SAME_AS:
        if head.get(other) and str(head[other]).strip() == got and other != name:
            return f"={other}"
    return "有值"


def tax_state(head: dict) -> str:
    if head.get("VATAMT"):
        return "部分免税" if head.get("AMTRAT0") else "含税"
    return "整单免税" if str(head.get("FLGVAT") or "") in ("1", "2") else "无税"


def state(kind: str, head: dict, per_item: bool, per_store: bool = False) -> tuple:
    """从要紧到次要：(付清没有, 怎么付, 税, 按不按商品记税)；样本不够时只许去掉最后一档。"""
    if head.get("DOCSTAT") == "C":
        return ("作废",)
    if kind in STOCK_KINDS:
        return ("有效", "分仓计价" if per_store else "不分仓计价")
    left, paid = abs(head.get("REMAMT") or 0) >= 0.005, abs(head.get("RCVAMT") or head.get("PAYAMT") or 0) >= 0.005
    settled = "付清" if not left else ("部分" if paid else "未付")
    other = any(abs(head.get(n) or 0) >= 0.005 for n in ("CHQRCV", "CHQPAY", "CHQPAS"))
    way = "其他方式" if other else "现金"
    if kind == "RE":
        return (settled, way)
    if kind == "SR":   # 减项单：退现金的与留着抵账的不是一种写法
        return ("退现金" if head.get("CNTYP") == "3" else "抵账", settled, tax_state(head), "按商品" if per_item else "不按商品")
    return (settled, *((way,) if kind in ("HP", "HS") else ()), tax_state(head), "按商品" if per_item else "不按商品")


def is_ours(head: dict, voucher: dict) -> bool:
    """直写的单：凭证建立人是 PEARNLY；或凭证没有建立日——早期直写借用 Express 用户名、还没有机器标记，但这一栏空着，
    而语料里人录的 27 万张凭证全部有（12-23）。漏掉它们，原生样本里就混进我们自己以前的写法。"""
    if voucher and not voucher.get("CREDAT"):
        return True
    return "PEARNLY" in f"{(voucher or {}).get('CREBY') or ''}{head.get('USERID') or ''}"


def documents(folder: Path, *, only=None, ours=False):
    """这本账里的单：(单种, 状态, {表: [行]})。``only``：只要这几个单号；``ours``：连直写的也要。"""
    info = next(iter(read(folder, "ISINFO")), (0, {}))[1]
    per_item, per_store = info.get("VAT_INITEM") == "Y", info.get("LOC_COST") == "Y"
    parties = {t: {r[c]: r for _, r in read(folder, m)} for t, m, c in (("ARTRN", "ARMAS", "CUSCOD"), ("APTRN", "APMAS", "SUPCOD"))}
    vouchers = {r["VOUCHER"]: r for _, r in read(folder, "GLJNL", deleted=True) if not r["_del"] or only}
    stocked = {r["STKCOD"]: r.get("STKTYP") == "0" for _, r in read(folder, "STMAS")}
    heads, twice = {}, set()
    for table, kinds in HEADS.items():
        for _, row in read(folder, table):
            kind = kinds.get(str(row.get("RECTYP") or ""))
            if kind:
                (twice.add(row["DOCNUM"]) if row["DOCNUM"] in heads else heads.setdefault(row["DOCNUM"], (kind, table, row)))
    for _, row in read(folder, "STTRN"):
        if row["DOCNUM"][:2] in STOCK_KINDS:
            (twice.add(row["DOCNUM"]) if row["DOCNUM"] in heads else heads.setdefault(row["DOCNUM"], (row["DOCNUM"][:2], "STTRN", row)))
    keep = {n: h for n, h in heads.items() if n and n not in twice and (only is None or n in only)
            and (ours or not is_ours(h[2], vouchers.get(n)))}
    rows = {n: defaultdict(list) for n in keep}
    for table, key in SIDES.items():
        for _, row in read(folder, table, deleted=True):
            number = str(row.get(key) or "")
            if number not in keep or (row["_del"] and keep[number][2].get("DOCSTAT") != "C"):
                continue
            name = table
            if table == "STCRD":
                name = "STCRD/库存" if stocked.get(row.get("STKCOD")) else "STCRD/非库存"
                if row.get("POSOPR") in LESS or (keep[number][0] in ("JU", "TK") and (row.get("XTRNQTY") or 0) < 0):
                    name = "STCRD/减"
            rows[number][name].append(row)
    for number, (kind, table, head) in keep.items():
        party = parties.get(table, {}).get(head.get("CUSCOD") or head.get("SUPCOD"))
        yield kind, state(kind, head, per_item, per_store), {table: [head], **rows[number]}, party


# ── 基准 ────────────────────────────────────────────────────────────────────────────────────


def left_out(kind: str, table: str, name: str) -> bool:
    base = table.split("/")[0]
    return any(name in names for group in NOT_COMPARED.values() for where, names in group.items()
               if where == base or (where == f"库存单 {base}" and kind in STOCK_KINDS))


def tally(folders, **kw) -> dict:
    """{单种: {状态: {"docs": 张数, "tables": {表: 有这张表的行的张数}, "cells": {表.栏: Counter(形状)}}}}"""
    out: dict = {}
    for folder in folders:
        for kind, status, tables, party in documents(folder, **kw):
            cell = out.setdefault(kind, {}).setdefault(status, {"docs": 0, "tables": Counter(), "cells": defaultdict(Counter)})
            cell["docs"] += 1
            head = next(iter(tables.values()))[0]
            for table in {t.split("/")[0] for t, rows in tables.items() if rows}:   # 明细分成几种行写，有没有明细只看一次
                cell["tables"][table] += 1
            for table, rows in tables.items():
                for row in rows:
                    for name, got in row.items():
                        if name != "_del" and not left_out(kind, table, name):
                            source = {k: v for k, v in head.items() if not (row is head and k == name)}
                            cell["cells"][f"{table}.{name}"][
                                shape(name, got, source, beside=None if row is head else head, party=party)] += 1
    return out


def corpus_dir() -> Path:
    return Path(os.environ.get("PEARNLY_EXPRESS_CORPUS") or Path.home() / "pearnly-devtools" / "1222" / "corpus-62")


def books(*groups) -> list:
    root = corpus_dir()
    found = [p.parent for g in groups for p in sorted((root / g).rglob("*")) if p.name.upper() == "ARTRN.DBF"] if root.is_dir() else []
    return sorted(set(found))


def small_books() -> list:
    """直写要写的那几本：语料的小套（测试账套与小账本），每本都有原生单。"""
    return books("books", "books_real")


def touched(before: Path, after: Path) -> tuple:
    """录一张前后主档哪些栏变了：({表: {栏}}, 新单张数)。"""
    out, new = {}, sum(max(0, len(read(after, t, deleted=True)) - len(read(before, t, deleted=True))) for t in ("ARTRN", "APTRN", "STTRN"))
    for table in MASTERS:
        old, now = read(before, table, deleted=True), read(after, table, deleted=True)
        cols = {n for (_, a), (_, b) in zip(old, now) for n in b if n in a and a[n] != b[n] and n != "_del"}
        if cols:
            out[table] = cols
    return out, new


def money_period(column: str) -> bool:
    """按月分桶的栏（QTY12、VAL12NY）：哪一格变只看单据月份，不比。"""
    return column.rstrip("NY").rstrip("0123456789") in ("QTY", "VAL") and any(c.isdigit() for c in column)


def build_baseline(touch_args) -> dict:
    groups: dict = {"large": [], "small": []}   # 大账本（同一家公司的几份）占绝大多数，分开记，免得把测试账套的样子淹没
    for folder in books("books", "books_real", "books62"):
        groups["large" if sum(len(read(folder, t)) for t in HEADS) >= LARGE else "small"].append(folder)
    kinds: dict = {}
    for group, folders in groups.items():
        for kind, states in tally(folders).items():
            for status, cell in states.items():
                kinds.setdefault(kind, {}).setdefault("|".join(status), {})[group] = {
                    "docs": cell["docs"], "tables": dict(sorted(cell["tables"].items())),
                    "cells": {n: dict(c.most_common()) for n, c in sorted(cell["cells"].items())}}
    touches: dict = {}
    for arg in touch_args:
        kind, pair = arg.split("=", 1)
        before, after = (Path(p).expanduser() for p in pair.split(":", 1))
        cols, new = touched(before, after)
        cell = touches.setdefault(kind, {"docs": 0, "columns": Counter()})
        cell["docs"] += new
        cell["columns"].update(f"{t}.{c}" for t, names in cols.items() for c in names if not money_period(c))
    return {"about": "Express 原生单逐栏的形状与张数（scripts/express-native-parity.py baseline 生成，不手改）。只有形状，没有客户内容。",
            "made": dt.date.today().isoformat(), "kinds": kinds,
            "touches": {k: {"docs": v["docs"], "columns": dict(sorted(v["columns"].items()))} for k, v in sorted(touches.items())}}


def dump_baseline(made: dict) -> str:
    """每种单、每种状态、每组一行：重算之后看得出哪一段变了，又不至于一格一行。"""
    def line(got):
        return json.dumps(got, ensure_ascii=False, separators=(",", ":"))

    kinds = ",\n".join(f'  {line(kind)}: {{\n' + ",\n".join(
        f'   {line(status)}: {{\n' + ",\n".join(f"    {line(group)}: {line(cell)}" for group, cell in groups.items()) + "\n   }"
        for status, groups in sorted(states.items())) + "\n  }" for kind, states in sorted(made["kinds"].items()))
    return (f'{{\n "about": {line(made["about"])},\n "made": {line(made["made"])},\n "touches": {line(made["touches"])},\n'
            f' "kinds": {{\n{kinds}\n }}\n}}\n')


# ── 比对 ────────────────────────────────────────────────────────────────────────────────────


def native_cell(baseline: dict, kind: str, status: tuple):
    """这种状态的原生样本；不够 :data:`MIN_DOCS` 就去掉最后一档（按不按商品、分不分仓）再合并，不再往前去——付清没有、怎么付、
    税是哪种，写法本来就不同，拿别的状态顶上会比出假的不同、也会盖住真的。回 (用的状态, {组: 单元})；不够回 (None, {})。"""
    states = baseline["kinds"].get(kind, {})
    for size in range(len(status), max(0, len(status) - 2), -1):
        prefix = status[:size]
        merged: dict = {}
        for name, groups in states.items():
            if tuple(name.split("|"))[:size] != prefix:
                continue
            for group, cell in groups.items():
                into = merged.setdefault(group, {"docs": 0, "tables": Counter(), "cells": defaultdict(Counter)})
                into["docs"] += cell["docs"]
                into["tables"].update(cell["tables"])
                for column, shapes in cell["cells"].items():
                    into["cells"][column].update(shapes)
        docs = sum(c["docs"] for c in merged.values())
        if docs >= MIN_DOCS:
            return prefix, merged
    return None, {}


def judge(native: Counter, ours: Counter) -> bool:
    """这一栏算不算不同：我们写的形状在原生各组里都不到一成，或原生七成以上是某种形状、我们写成那样的不到三成。"""
    groups = [c for c in native if sum(c.values())]
    if not groups:
        return False
    if any(all(c[s] / sum(c.values()) < RARE for c in groups) for s in ours):
        return True
    top = [c.most_common(1)[0] for c in groups]
    total = sum(ours.values())
    return all(n / sum(c.values()) > USUAL and ours[s] / total < 0.30 for c, (s, n) in zip(groups, top))


def compare(baseline: dict, written: dict, changed: dict) -> dict:
    """{(单种, 表.栏): 说明}。``written`` = :func:`tally` 的结果（直写的单），``changed`` = {单种: {"docs", "columns": Counter}}。"""
    found: dict = {}
    for kind, states in written.items():
        for status, cell in states.items():
            used, groups = native_cell(baseline, kind, status)
            label = "|".join(status)
            if used is None:
                found.setdefault((kind, "<无原生样本>"), []).append(f"{label}：没有原生样本")
                continue
            native_docs = sum(c["docs"] for c in groups.values())
            for table in {t for c in groups.values() for t in c["tables"]} | set(cell["tables"]):
                share = max(c["tables"].get(table, 0) / c["docs"] for c in groups.values())
                least = min(c["tables"].get(table, 0) / c["docs"] for c in groups.values())
                mine = cell["tables"].get(table, 0) / cell["docs"]
                if (least >= ALWAYS and mine < 1) or (mine and share < RARE):   # 原生张张都有的，我们缺一张也算
                    found.setdefault((kind, f"{table}.<行>"), []).append(f"{label}：原生 {share:.0%} 的单有，直写 {mine:.0%}（{native_docs} 张）")
            for column, ours in cell["cells"].items():
                native = [c["cells"].get(column, Counter()) for c in groups.values()]
                if judge(native, ours):
                    merged = sum((Counter(n) for n in native), Counter())
                    found.setdefault((kind, column), []).append(
                        f"{label}{'' if used == status else '（按 ' + '|'.join(used) + ' 比）'}：原生 {text(merged)}；直写 {text(ours)}")
    for kind, cell in changed.items():
        native = baseline["touches"].get(kind)
        if native is None:
            continue
        for column in native["columns"]:
            if not cell["columns"].get(column):
                found.setdefault((kind, f"{column}<会改>"), []).append(
                    f"原生录单会改（{native['columns'][column]} 次）；直写 {cell['docs']} 张一次没改")
    return found


TRADES = ("RR", "HP", "IV", "HS", "SR")


def price_problem(row: dict, digits: int) -> str:
    """明细一行的数量 × 单价对不对得上行金额；对得上、有折扣、没有数量的回空。形状比对看不出数写错了（D-45：2 打 × 120 写成 24 个 × 120、
    行金额 240，每一栏单看都像原生）。原生没折扣的行全部相等（12-23 语料 15,109 行）；我们反推的单价除不尽，容许差在单价末位的一半以内。"""
    qty, price, amount = (abs(float(row.get(name) or 0)) for name in ("TRNQTY", "UNITPR", "TRNVAL"))
    if not qty or str(row.get("DISC") or "").strip() or abs(qty * price - amount) <= qty * 0.5 * 10 ** -digits + 0.0051:
        return ""
    return f"{qty:g} × {price:g} ≠ {amount:g}"


def price_problems(folder: Path, kind: str, number: str) -> list:
    """刚写的这张单里数量 × 单价对不上行金额的行。库存单、调拨的单价是成本，不在这里核。"""
    if kind not in TRADES:
        return []
    info = next(iter(read(folder, "ISINFO")), (0, {}))[1]
    rows = (row for _, row in read(folder, "STCRD") if row.get("DOCNUM") == number)
    return [why for why in (price_problem(row, int(info.get("DSIMLPRI") or 0)) for row in rows) if why]


def text(shapes: Counter) -> str:
    total = sum(shapes.values()) or 1
    return "、".join(f"{s} {n / total:.0%}" for s, n in Counter(shapes).most_common(3)) + f"（{total} 格）"


# ── 登记表 ──────────────────────────────────────────────────────────────────────────────────

NEEDED = ("id", "cells", "native", "direct", "reason", "consequence", "evidence", "decided")
EVIDENCE = ("实测", "推断", "没核到")
STATUS = ("有意不同", "待补", "待真机", "载荷内容", "没有后果")
EMPTY_WORDS = ("既有写法", "既有做法", "原有差别", "原有的差别", "原有问题", "一直这样", "与本次无关")


def registry_problems(registry: dict) -> list:
    out, seen = [], set()
    for entry in registry.get("differences", []):
        name = entry.get("id") or "?"
        if name in seen:
            out.append(f"{name}：编号重复")
        seen.add(name)
        out += [f"{name}：缺 {key}" for key in NEEDED if not entry.get(key)]
        if entry.get("evidence") and not str(entry["evidence"]).startswith(EVIDENCE):
            out.append(f"{name}：证据档要以「{'」「'.join(EVIDENCE)}」开头")
        if entry.get("status") not in STATUS:
            out.append(f"{name}：status 只能是 {'、'.join(STATUS)}")
        for word in EMPTY_WORDS:
            if word in f"{entry.get('reason')}{entry.get('consequence')}":
                out.append(f"{name}：「{word}」不是原因，写清为什么不同、会计会看到什么")
        if entry.get("reproduced") is False and not entry.get("why_not_reproduced"):
            out.append(f"{name}：比对里重现不出来的，要写 why_not_reproduced")
    return out


def verdict(found: dict, registry: dict) -> tuple:
    """(没登记的不同, 登记了却没再出现的)。登记逐格写「单种 表.栏」。"""
    seen = {f"{kind} {column}" for kind, column in found}
    known = {cell for entry in registry["differences"] for cell in entry["cells"]}
    missing = {key: why for key, why in found.items() if f"{key[0]} {key[1]}" not in known}
    stale = [f"{e['id']}：{cell}" for e in registry["differences"] if e.get("reproduced") is not False for cell in e["cells"] if cell not in seen]
    return missing, stale


# ── 写一遍 ──────────────────────────────────────────────────────────────────────────────────

PLAN = """import importlib.util, json, sys
from pathlib import Path
sys.path[:0] = [{src!r}, {types!r}]
spec = importlib.util.spec_from_file_location("plug", Path({types!r}) / (sys.argv[1] + ".py"))
plug = importlib.util.module_from_spec(spec); spec.loader.exec_module(plug)
print("@@" + json.dumps(plug.plan(Path(sys.argv[2])), ensure_ascii=False, default=str))"""


def python_with_dbf() -> str:
    given = os.environ.get("PEARNLY_COMPANION_PYTHON")
    usual = Path.home() / "pearnly-devtools" / "venv-companion" / "bin" / "python"
    return given or (str(usual) if usual.exists() else sys.executable)


def write_one(task) -> dict:
    book, plug, work = task
    folder = Path(tempfile.mkdtemp(prefix=f"{plug}-", dir=work))
    src, types = str(ROOT / "companion" / "src"), str(ROOT / "scripts" / "express_regression_types")
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    copy = folder / "book"
    try:
        shutil.copytree(book, copy)
        done = subprocess.run([python_with_dbf(), "-c", PLAN.format(src=src, types=types), plug, str(copy)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env, timeout=600)
        line = next((x for x in reversed(done.stdout.splitlines()) if x.startswith("@@")), None)
        if line is None:
            return {"plug": plug, "state": "error", "why": (done.stderr or done.stdout)[-400:]}
        payload, why = json.loads(line[2:])
        if payload is None:
            return {"plug": plug, "state": "skip", "why": why}
        before = folder / "before"
        shutil.copytree(copy, before)   # 插件可能先在副本里垫一张，从这里起才算
        given = folder / "payload.json"
        given.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        done = subprocess.run([python_with_dbf(), "-I", str(REGRESSION), "--one", "--type", plug, "--companion", src, "--book", str(copy),
                               "--payload", str(given)], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=600)
        got = json.loads((done.stdout.strip().splitlines() or ["{}"])[-1])
        if not got.get("ok"):
            return {"plug": plug, "state": "error", "why": f"{got.get('code')} {(done.stderr or '')[-300:]}"}
        kind = KIND_OF[plug]
        counted = {k: {s: {"docs": c["docs"], "tables": c["tables"], "cells": dict(c["cells"])} for s, c in v.items()}
                   for k, v in tally([copy], only={got["docnum"]}, ours=True).items()}
        cols, _ = touched(before, copy)
        return {"plug": plug, "state": "ok", "kind": kind, "counted": counted, "prices": price_problems(copy, kind, got["docnum"]), "void": plug.endswith("_void"),
                "touched": [f"{t}.{c}" for t, names in cols.items() for c in names]}
    except (subprocess.TimeoutExpired, ValueError, OSError) as exc:
        return {"plug": plug, "state": "error", "why": repr(exc)[:300]}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def write_all(jobs: int) -> tuple:
    tasks = []
    with tempfile.TemporaryDirectory(prefix="express-parity-") as work:
        tasks = [(b, p, work) for b in small_books() for p in KIND_OF]
        with ThreadPoolExecutor(jobs) as pool:
            results = list(pool.map(write_one, tasks))
    written: dict = {}
    changed: dict = {}
    for got in results:
        if got["state"] != "ok":
            continue
        for kind, states in got["counted"].items():
            for status, cell in states.items():
                into = written.setdefault(kind, {}).setdefault(status, {"docs": 0, "tables": Counter(), "cells": defaultdict(Counter)})
                into["docs"] += cell["docs"]
                into["tables"].update(cell["tables"])
                for column, shapes in cell["cells"].items():
                    into["cells"][column].update(shapes)
        if not got["void"]:
            cell = changed.setdefault(got["kind"], {"docs": 0, "columns": Counter()})
            cell["docs"] += 1
            cell["columns"].update(got["touched"])
    return written, changed, results


# ── 命令 ────────────────────────────────────────────────────────────────────────────────────


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def check(jobs: int) -> int:
    problems = registry_problems(load(DIFFERENCES))
    if problems:
        print("登记表不合格：\n  " + "\n  ".join(problems))
        return 1
    if not small_books():
        print(f"没跑（缺语料）：{corpus_dir()} 里没有账套。这不是通过；要在有语料的机器上跑一遍。")
        return NOT_RUN
    written, changed, results = write_all(jobs)
    tried = Counter(r["state"] for r in results)
    failed = [r for r in results if r["state"] == "error"]
    for got in failed:
        print(f"没写成：{got['plug']} {got['why']}")
    never = sorted(set(KIND_OF) - {r["plug"] for r in results if r["state"] == "ok"})
    if never:
        print(f"一张都没写成的类型（没比到，不算通过）：{'、'.join(never)}")
    found = compare(load(BASELINE), written, changed)
    for got in results:
        for why in got.get("prices") or ():
            found.setdefault((got["kind"], "STCRD.<数量×单价>"), []).append(f"{got['plug']}：{why}")
    missing, stale = verdict(found, load(DIFFERENCES))
    for (kind, column), why in sorted(missing.items()):
        print(f"没登记的不同：{kind} {column}\n    " + "\n    ".join(why[:3]))
    for line in stale:
        print(f"登记了、但已经没有不同（同一提交里删掉这条，或写明重现不出来的原因）：{line}")
    states = sorted(f"{k} {'|'.join(s)}" for k, v in written.items() for s in v)
    for why, where in NOT_COMPARED.items():
        print(f"不比：{'；'.join(f'{t} {chr(47).join(sorted(c))}' for t, c in where.items())}——{why}")
    print(f"直写 {tried['ok']} 张（跳过 {tried['skip']}）；比到的状态：{'；'.join(states)}")
    print(f"不同的栏 {len(found)}，没登记 {len(missing)}，登记过期 {len(stale)}")
    return 1 if missing or stale or failed or never else 0


def corpus() -> int:
    """GitHub 的步骤条件：输出 present=true / false；没有语料时出一条警告，比对那一步显示为跳过。"""
    present = bool(small_books())
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"present={'true' if present else 'false'}\n")
    if not present:
        print("::warning title=Express native parity NOT RUN::no corpus on this machine, run the local gate" if out else "没跑（缺语料）")
    else:
        print("有语料")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=("check", "registry", "corpus", "baseline"))
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--touch", action="append", default=[], help="单种=录前目录:录后目录（Express 界面录一张前后的快照）")
    args = parser.parse_args(argv)
    if args.command == "corpus":
        return corpus()
    if args.command == "registry":
        problems = registry_problems(load(DIFFERENCES))
        print("\n".join(problems) or f"登记表合格：{len(load(DIFFERENCES)['differences'])} 条")
        return 1 if problems else 0
    if args.command == "baseline":
        if not small_books():
            print("没跑（缺语料）")
            return NOT_RUN
        BASELINE.write_text(dump_baseline(build_baseline(args.touch)), encoding="utf-8")
        print(f"写好 {BASELINE.relative_to(ROOT)}")
        return 0
    return check(args.jobs)


if __name__ == "__main__":
    sys.exit(main())
