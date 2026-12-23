# -*- coding: utf-8 -*-
"""从一条 LINE 文字里认出客户生日 · **零 IO 纯函数**（补问生日那一步用，同 `phone_text`）。

销售怎么打都收（用户 2026-12-01 定口径）：``10/08/2536``、``10-8-2536``、``10.08.2536``、``10 ส.ค. 2536``、
``10 สิงหาคม 2536``、``10 Aug 1993``。规矩：

· 一律**日在前、月在后**（泰国习惯），不按美式月 / 日猜；
· 年份大于 2400 按佛历，否则按公历（+543）；两位数年份不收（猜不出世纪）；
· 不存在的日期（31/02）、晚于今天的日期或认不出是日期 → None，由调用方重问；
· 认出后统一成卡片现有格式 ``dd/mm/yyyy``（佛历）。
"""

from __future__ import annotations

import re
from datetime import date
from typing import Optional

from pearnly_core import site_time

_MONTHS = {}
for _number, _names in enumerate((
    ("มกราคม", "ม.ค.", "มค", "jan", "january"),
    ("กุมภาพันธ์", "ก.พ.", "กพ", "feb", "february"),
    ("มีนาคม", "มี.ค.", "มีค", "mar", "march"),
    ("เมษายน", "เม.ย.", "เมย", "apr", "april"),
    ("พฤษภาคม", "พ.ค.", "พค", "may"),
    ("มิถุนายน", "มิ.ย.", "มิย", "jun", "june"),
    ("กรกฎาคม", "ก.ค.", "กค", "jul", "july"),
    ("สิงหาคม", "ส.ค.", "สค", "aug", "august"),
    ("กันยายน", "ก.ย.", "กย", "sep", "sept", "september"),
    ("ตุลาคม", "ต.ค.", "ตค", "oct", "october"),
    ("พฤศจิกายน", "พ.ย.", "พย", "nov", "november"),
    ("ธันวาคม", "ธ.ค.", "ธค", "dec", "december"),
), 1):
    for _name in _names:
        _MONTHS[_name.replace(".", "").lower()] = _number

_NUMERIC = re.compile(r"^(\d{1,2})\s*[/\-.\s]\s*(\d{1,2})\s*[/\-.\s]\s*(\d{4})$")
_NAMED = re.compile(r"^(\d{1,2})\s*[/\-.\s]?\s*([^\d\s/\-]+?)\s*[/\-.\s]?\s*(\d{4})$")


def _month(word: str) -> Optional[int]:
    key = word.replace(".", "").replace(" ", "").lower()
    return _MONTHS.get(key)


def parse_birthday(text: str, today: Optional[date] = None) -> Optional[str]:
    value = " ".join(str(text or "").split())
    if not value:
        return None
    m = _NUMERIC.match(value)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = _NAMED.match(value)
        if not m:
            return None
        day, year = int(m.group(1)), int(m.group(3))
        month = _month(m.group(2))
        if month is None:
            return None
    if year < 1000:
        return None
    gregorian = year - 543 if year > 2400 else year
    try:
        born = date(gregorian, month, day)
    except ValueError:
        return None
    if born > (today or site_time.today()):
        return None  # 生日不会在未来（主会话 12-01）
    return f"{day:02d}/{month:02d}/{gregorian + 543}"
