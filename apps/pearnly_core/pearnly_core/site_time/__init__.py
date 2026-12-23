"""业务上的「今天 / 现在」只从这里取：按站点时区（System Settings → Time Zone），不看容器时钟。

容器时钟是 UTC：曼谷 00:00–07:00 之间 ``date.today()`` 还是昨天，12-24 查出 MR.ERP 结存报表截止日、DMS 排行期间与交车日期都会取错。
直接取容器时钟由 `scripts/check-container-clock.py` 拦住。库里按 UTC 存的时刻、耗时计算不归这里管。

没有站点的地方（Cloud Run 识别镜像不装 Frappe、离线测试）按开户默认时区（同开户时设的 ``TENANT_DEFAULT_TIMEZONE``，用例核两处一致）。
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

DEFAULT_TIMEZONE = "Asia/Bangkok"


def _utc_now() -> datetime:
    """此刻（带时区）。测试在这里排死时刻。"""
    return datetime.now(timezone.utc)


def zone() -> ZoneInfo:
    """站点设的时区；没设时按默认的（Frappe 自己没设时按 Asia/Kolkata，比曼谷晚 1.5 小时）。"""
    try:
        import frappe

        name = frappe.get_system_settings("time_zone")
    except (ImportError, AttributeError, RuntimeError):  # 没有 Frappe，或没有站点上下文
        name = None
    return ZoneInfo(name if isinstance(name, str) and name else DEFAULT_TIMEZONE)


def now() -> datetime:
    """站点时区的此刻，不带时区（同 ``frappe.utils.now_datetime``）。"""
    return _utc_now().astimezone(zone()).replace(tzinfo=None)


def today() -> date:
    return now().date()


def at(epoch: float) -> datetime:
    """时间戳 → 站点时区的时刻，不带时区（库里 Datetime 栏的写法）。"""
    return datetime.fromtimestamp(float(epoch), timezone.utc).astimezone(zone()).replace(tzinfo=None)
