# -*- coding: utf-8 -*-
"""OCR 单位串 → 本账套合法的 Express 单位码(ISTAB `TABTYP='20'` 单位表)。

单位码不是"单位名的前两个字"。真账套 70EXP 的 ISTAB 里 `ถัง` 的码是 `ถง`、`ชิ้น` 是 `ชน`;
截前两字得到的 `ถั`/`ชิ` 在该表 39 个合法码里根本不存在,写进 `STMAS.QUCOD` 就是一个
Express 认不出的单位(同一件商品的 `STCRD.TQUCOD` 走映射反而是对的,主档与卡片自相矛盾)。

码表随账套走(同一个 `กระป๋อง`,这套账是 `กง` 而内置映射给的是 `กป`),所以先查客户自己的
ISTAB;查不到才退回内置映射,且内置映射的结果同样要在该账套的合法码里 —— 否则宁可返空,
让调用方保留从同账套模板克隆来的单位(见 product_master 的"字段禁硬编码"原则)。
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Tuple

import dbf

from . import dbf_meta
from . import dbf_schema as S

_UNIT_TABTYP = "20"  # ISTAB 里单位码那一段


def resolve(account_dir, unit: str) -> str:
    """单位串 → 本账套的 `QUCOD`。解析不出/不合法一律返 ''(调用方保留模板值,不硬塞)。"""
    key = _norm(unit)
    if not key:
        return ""
    rows = _unit_rows(account_dir)
    if not rows:
        return ""
    for code, short, des in rows:
        if key in (_norm(code), _norm(short), _norm(des)):
            return _accept(account_dir, code)
    # 账套码表里没有这个说法 → 退回内置映射,但结果必须仍是该账套的合法码
    fallback = S.unit_to_tqucod(unit)
    if fallback and any(fallback == code for code, _s, _d in rows):
        return _accept(account_dir, fallback)
    return ""


def legal_codes(account_dir) -> List[str]:
    """本账套 ISTAB 里的全部合法单位码(诊断/测试用)。"""
    return [code for code, _s, _d in _unit_rows(account_dir)]


def _accept(account_dir, code: str) -> str:
    """码宽超过 `STMAS.QUCOD` 就返空:截短会造出另一个(可能不存在的)码,比不写更糟。"""
    width = dbf_meta.field_width(account_dir, "STMAS", "QUCOD")
    return code if len(code.encode(S.CODEPAGE, "replace")) <= width else ""


NEW = "unit_new"  # 明细行键（载荷 32）：票面单位这本账的单位表里没有,人答了新建物料——连单位一起建


def create_missing(account_dir, items, rec) -> List[str]:
    """带 :data:`NEW` 的行,票面单位在这本账的单位表里还没有的:照原生的样子追加一行(ISTAB 20 段),返回新码。记进记录器,和单据同一次写入、同一次撤回。

    原生 627 行样本:短名、全名都是单位自己,码 1–2 位,倍数栏多数是 0,其余栏空。码从单位的字母里取,和用过的(含删掉的)都不重。
    写不进这张表的(字符不在代码页里)不建,留给调用方按「定不出单位」停下。"""
    from . import master_create

    made: List[str] = []
    for item in items:
        unit = " ".join(str(item.get("unit") or "").split()) if isinstance(item, dict) and item.get(NEW) else ""
        if not unit or resolve(account_dir, unit) or not _writable(account_dir, unit):
            continue
        used = {str(code).strip().upper() for code in master_create.used_codes(Path(account_dir), "ISTAB", "TYPCOD", rec)}
        code = next((code for code in _codes(unit) if code.upper() not in used), "")
        if not code:
            continue
        rec.append("ISTAB", {"TABTYP": _UNIT_TABTYP, "TYPCOD": code, "SHORTNAM": dbf_meta.fit(unit, dbf_meta.field_width(account_dir, "ISTAB", "SHORTNAM")),
                             "TYPDES": unit}, native=False)
        made.append(code)
    return made


def verify_created(account_dir, codes) -> str:
    """APPLY 之后:本次新建的单位码在单位表里恰好一条。同一刻 Express 也建了同码的抛 ``CodeTakenMeanwhile``(整单撤回重写)。"""
    from . import master_create

    if not codes:   # 没建单位的单不为它多读一次单位表
        return ""
    held = legal_codes(account_dir)
    for code in codes:
        if held.count(code) > 1:
            raise master_create.CodeTakenMeanwhile("ISTAB", code, [])
        if code not in held:
            return f"ISTAB unit {code} readback failed"
    return ""


def created_codes(rec) -> List[str]:
    return [str(row.get("TYPCOD") or "").strip() for row in rec.pending("ISTAB") if str(row.get("TABTYP")) == _UNIT_TABTYP]


def _writable(account_dir, unit: str) -> bool:
    try:
        return len(unit.encode(S.CODEPAGE)) <= dbf_meta.field_width(account_dir, "ISTAB", "TYPDES")
    except UnicodeEncodeError:
        return False


def _codes(unit: str):
    """两位的候选码:单位里的辅音 / 拉丁字母两两相配(先用头一个字),再是头一个字配数字。"""
    letters = [ch.upper() for ch in unit if "ก" <= ch <= "ฮ" or (ch.isascii() and ch.isalpha())] or ["U"]
    for first in range(len(letters)):
        for second in range(first + 1, len(letters)):
            yield letters[first] + letters[second]
    for letter in dict.fromkeys([*letters, "U"]):
        for tail in "123456789":
            yield letter + tail


def _unit_rows(account_dir) -> List[Tuple[str, str, str]]:
    """ISTAB 单位段 → [(TYPCOD, SHORTNAM, TYPDES)],连同本单待追加的。表缺失/读不动 → 空表,调用方回落模板。"""
    from . import shared_write as W

    path = Path(account_dir) / "ISTAB.DBF"
    if not path.is_file():
        return []
    # 盘上的一次写入只解析一遍(几十行的单每行都要认单位)
    on_disk = S.reuse_file_value(path, "istab-units", lambda: _disk_rows(path))
    rec = W.current()
    if rec is None or not W._same_dir(rec.account_dir, account_dir):
        return on_disk
    return on_disk + [(str(row["TYPCOD"]), str(row["SHORTNAM"]), str(row["TYPDES"])) for row in rec.pending("ISTAB") if str(row.get("TABTYP")) == _UNIT_TABTYP]


def _disk_rows(path) -> List[Tuple[str, str, str]]:
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        out = []
        for r in S.all_rows(t):
            if dbf.is_deleted(r) or str(_gv(r, "TABTYP")) != _UNIT_TABTYP:
                continue
            code = _gv(r, "TYPCOD")
            if code:
                out.append((code, _gv(r, "SHORTNAM"), _gv(r, "TYPDES")))
        return out
    finally:
        t.close()


def _norm(text: str) -> str:
    s = (text or "").strip().lower()
    return "".join(ch for ch in s if not ch.isspace() and ch != "\xa0")


def _gv(rec, field: str, default=""):
    try:
        v = rec[field]
    except Exception:
        return default
    return v.strip() if isinstance(v, str) else v
