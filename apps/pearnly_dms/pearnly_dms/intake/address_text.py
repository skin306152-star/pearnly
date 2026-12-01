# -*- coding: utf-8 -*-
"""销售在 LINE 里打的「ต… อ… จ…」→ DMS 地址主档里的镇（含县、府）候选 · **零 IO 纯函数**（补问地址那一步用）。

规矩（与 `contracts.geo_matching` 同一套名字归一，不猜）：

· 带前缀（ต. / ตำบล / แขวง、อ. / อำเภอ / เขต、จ. / จังหวัด）的按级对；没带前缀的每一段只要对上路径里任一级即可；
· 先按名字完全一致找，一个都没有时才放宽到「同级只差一个字」（`geo_matching.near` 的口径）；
· 5 位数字当邮编，只用来在多个候选里缩小范围；
· 返回所有对得上的镇（府 → 县 → 镇 的完整路径）；放宽才对上的带 ``near=True``。名字完全一致且唯一才可直接定，
  放宽得到的哪怕只有一个也要让人点按钮确认（主会话 12-01），多个让人选、零个重问，由调用方决定。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Callable, Dict, List, Optional, Sequence

from pearnly_dms.contracts.geo_matching import _one_edit_apart, normalized

_LEVELS = (
    ("subdistrict", ("ตำบล", "แขวง", "ต.")),
    ("district", ("อำเภอ", "เขต", "อ.")),
    ("province", ("จังหวัด", "จ.")),
)
# 前缀只认在开头或空白之后（地名中间碰巧出现的同样字母不算）。
_MARKER = re.compile(r"(?<!\S)(?:" + "|".join(re.escape(p) for _, prefixes in _LEVELS for p in prefixes) + ")")
_ZIP = re.compile(r"(?<!\d)\d{5}(?!\d)")


def split_answer(text: str) -> Dict[str, object]:
    """拆成 ``{"subdistrict", "district", "province"（带前缀的）, "loose"（不带前缀的段）, "zipcode"}``。"""
    value = " ".join(unicodedata.normalize("NFKC", str(text or "")).split())
    zips = _ZIP.findall(value)
    value = _ZIP.sub(" ", value)
    out: Dict[str, object] = {"subdistrict": "", "district": "", "province": "", "loose": [],
                              "zipcode": zips[0] if len(zips) == 1 else ""}
    marks = list(_MARKER.finditer(value))
    head = value[: marks[0].start()] if marks else value
    out["loose"] = [t for t in head.split() if t]
    for index, mark in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(value)
        words = value[mark.end(): end].split()
        level = next(lv for lv, prefixes in _LEVELS if mark.group(0) in prefixes)
        if words and not out[level]:
            out[level] = words[0]
            words = words[1:]
        out["loose"].extend(words)  # 名字后面没带前缀的段（例如直接写府名）
    return out


def _same(label: str, name: str, loose: bool) -> bool:
    a, b = normalized(label), normalized(name)
    if not b:
        return False
    if a == b:
        return True
    return loose and len(b) >= 4 and _one_edit_apart(a, b)


def match_answer(text: str, provinces: Sequence, children: Callable[[str, str], Sequence]) -> List[Dict[str, str]]:
    """对得上的镇：``[{"province_id", "province_name", "district_id", "district_name", "subdistrict_id", "subdistrict_name"}]``。"""
    parts = split_answer(text)
    named = {level: str(parts[level]) for level, _ in _LEVELS if parts[level]}
    loose = [str(t) for t in parts["loose"]]  # type: ignore[union-attr]
    if not named and not loose:
        return []
    for near in (False, True):
        found = []
        for p_id, p_name in provinces:
            if named.get("province") and not _same(p_name, named["province"], near):
                continue
            for d_id, d_name in children("districts", p_id):
                if named.get("district") and not _same(d_name, named["district"], near):
                    continue
                for s_id, s_name in children("subdistricts", d_id):
                    if named.get("subdistrict") and not _same(s_name, named["subdistrict"], near):
                        continue
                    path = (p_name, d_name, s_name)
                    if not all(any(_same(label, token, near) for label in path) for token in loose):
                        continue
                    found.append({"province_id": str(p_id), "province_name": p_name, "district_id": str(d_id),
                                  "district_name": d_name, "subdistrict_id": str(s_id), "subdistrict_name": s_name,
                                  # 靠「只差一个字」放宽才对上的：调用方不得自动定，要让人点一下确认
                                  "near": near})
        if found:
            return _narrow_by_zip(found, parts["zipcode"], children)
    return []


def _narrow_by_zip(found: List[Dict[str, str]], zipcode: object, children) -> List[Dict[str, str]]:
    if not zipcode or len(found) < 2:
        return found
    kept = [f for f in found if any(str(label).strip() == zipcode for _, label in children("zipcodes", f["subdistrict_id"]))]
    return kept or found


def button_label(path: Dict[str, str], limit: int = 20) -> str:
    """快捷按钮标签（LINE 上限 20 字）：「ต.镇 อ.县」，超长截断（不只留镇名，免得两个按钮一样）。"""
    return f"ต.{path['subdistrict_name']} อ.{path['district_name']}"[:limit]


def zip_choices(rows: Sequence) -> List[Dict[str, str]]:
    return [{"id": str(value), "label": str(label)} for value, label in rows if value]


def unique_zip(rows: Sequence) -> Optional[str]:
    ids = {str(value) for value, _ in rows if value}
    return next(iter(ids)) if len(ids) == 1 else None
