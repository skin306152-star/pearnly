"""账本明细留 13 个月，更早的只留按月汇总（用户 2026-12-27 定）。每天由 `hooks.scheduler_events` 的 daily 清理列表叫一次。

汇总口径：
- 明细留最近 13 个整月加本月；只按整月并，所以任何一天的明细至少留满 13 个月。月份按明细的 ``day``（站点当地日期）归。
- 一行 = 月份 × 用途 × 产品 × 租户 × 用户 × 模型 × 美元来源；笔数、四种 token、运行秒数、美元各自相加。对话编号、会话编号、单号不留。
- 美元在库里按 decimal 相加（`usd` 列是 decimal(21,9)），不经过浮点、不四舍五入：明细并掉前后，任何分组的合计一分不差。
- CC 对话：对话还在的那几行先不并。引擎给的是整段会话的累计用量，今天那一行 = 累计 − 以前各行（`contracts.day_delta`）；以前的
  行没了，这段对话接着聊时会把老用量再记一遍。对话删掉以后，下一次就并进去。
- 同一个月可以并几次（后来才能并的那些）：汇总行名由分组算出，撞上就加上去。

一个月一笔事务：锁住要并的明细 → 加进汇总 → 删明细，删掉的行数与锁住的不同就整笔回滚。中途断了不会重复、不会少。
"""
import frappe

from pearnly_core.ai_usage import contracts

DETAIL = "Pearnly AI Usage"
MONTH = "Pearnly AI Usage Month"
SESSION = "Pearnly Assistant Session"
KEEP_MONTHS = 13
MONTHS_PER_RUN = 3  # 一趟最多并这么多个月；多出来的明天接着
KEYS = ("purpose", "product", "tenant", "user", "model", "usd_source")

# 对话还在的 CC 对话行不并（见文件头）
READY = (f"d.day between %(first)s and %(last)s and not (d.purpose = 'cc_chat' and exists "
         f"(select 1 from `tab{SESSION}` s where s.session_id = d.conversation))")


class Mismatch(RuntimeError):
    """汇总时锁住的行数与删掉的不同：这个月整笔回滚。"""


def cutoff(today):
    """这一天（某月 1 日）以前的明细可以并。"""
    return frappe.utils.add_months(frappe.utils.get_first_day(today), -KEEP_MONTHS)


def _fold(first) -> int:
    """把 ``first`` 那个月能并的明细并成汇总、删掉明细，回并了几行（调用方提交）。"""
    values = {"first": first, "last": frappe.utils.get_last_day(first), "now": frappe.utils.now(), "month": first}
    locked = len(frappe.db.sql(f"select d.name from `tab{DETAIL}` d where {READY} for update", values))
    if not locked:
        return 0
    keys = ", ".join(f"coalesce(d.`{key}`, '')" for key in KEYS)
    columns = ", ".join(f"`{key}`" for key in KEYS + ("entries",) + contracts.METRICS)
    sums = ", ".join(f"sum(coalesce(d.`{metric}`, 0))" for metric in contracts.METRICS)
    added = ", ".join(f"`{column}` = `{column}` + values(`{column}`)" for column in ("entries",) + contracts.METRICS)
    # 名字里各项前面带长度：两组不同的值拼不出同一串
    parts = ", ".join(f"char_length(coalesce(d.`{key}`, '')), ':', coalesce(d.`{key}`, '')" for key in KEYS)
    frappe.db.sql(f"""insert into `tab{MONTH}` (name, creation, modified, owner, modified_by, `month`, {columns})
        select sha1(concat(%(month)s, '|', {parts})), %(now)s, %(now)s, 'Administrator', 'Administrator', %(month)s, {keys}, count(*), {sums}
        from `tab{DETAIL}` d where {READY} group by {keys}
        on duplicate key update modified = values(modified), {added}""", values)
    frappe.db.sql(f"delete d from `tab{DETAIL}` d where {READY}", values)
    gone = frappe.db._cursor.rowcount
    if gone != locked:
        raise Mismatch(f"{first}: {locked} rows summarised, {gone} deleted")
    return locked


def _oldest(before):
    """最早一个还有能并的明细的月份（1 日）；没有回 None。"""
    day = frappe.db.sql(f"select min(d.day) from `tab{DETAIL}` d where {READY}",
                        {"first": "1900-01-01", "last": frappe.utils.add_days(before, -1)})[0][0]
    return frappe.utils.get_first_day(day) if day else None


def prune() -> None:
    """每天：满 13 个月的明细按月并掉。平常没有可并的，只查一次最早的日期。"""
    before = cutoff(frappe.utils.nowdate())
    for _round in range(MONTHS_PER_RUN):
        frappe.db.commit()  # 每个月从新的读快照开始
        month = _oldest(before)  # loop-query: 一趟最多 MONTHS_PER_RUN 个月
        if not month:
            return
        try:
            _fold(month)  # loop-query: 同上，一个月整批并
        except Exception:
            frappe.db.rollback()
            raise
        frappe.db.commit()
