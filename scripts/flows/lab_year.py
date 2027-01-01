"""流程造数据用的会计期间止日：一律到今年年底。

写死年份的账套跨年后就不含今天（2027-01-01：收款流程全部停在备数据，D-298）。起日照旧留在各流程里，票据日期写的是过去某一天的仍落在期间内。
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from cc_lib import USER_TZ

YEAR_END = f"{datetime.now(ZoneInfo(USER_TZ)).year}-12-31"  # 按用户时区取今年（站点的「今天」同一个时区），不按主机时钟
