"""用量明细满 13 个月并成按月汇总（`pearnly_core.ai_usage.retention`）在真站点上走一遍。

清理自己提交，所以只造自己的行（租户名带本次标记、日期在 2020 年），结束时删掉；不连外部。
用法（bench 容器、站点目录下）：../env/bin/python <本脚本> <站点>
"""
import sys
import uuid
from decimal import Decimal
from unittest.mock import patch

import frappe

MARK = "RT-" + uuid.uuid4().hex[:10]


def put(day, purpose="ocr", usd="0.1", user=None, model="m1", conversation="", tokens=1):
    frappe.get_doc({"doctype": "Pearnly AI Usage", "day": day, "purpose": purpose, "product": "erp", "tenant": MARK, "user": user,
                    "model": model, "usd_source": "ocr_result", "usd": usd, "conversation": conversation, "segment": conversation,
                    "input_tokens": tokens, "cache_read_tokens": 2_000_000_000 if tokens > 1 else 0,
                    "active_seconds": 1.5}).insert(ignore_permissions=True)


def details():
    return frappe.get_all("Pearnly AI Usage", filters={"tenant": MARK}, fields=["day", "purpose"], order_by="day", limit_page_length=0)


def months():
    # 美元按文本取：框架把 decimal 列读成浮点，比不出最后一位
    rows = frappe.db.sql("""select name, `month`, purpose, model, `user`, entries, cache_read_tokens, cast(usd as char) as usd
        from `tabPearnly AI Usage Month` where tenant=%s order by `month`, purpose, model, `user`""", (MARK,), as_dict=True)
    return [frappe._dict(row, usd=Decimal(row.usd)) for row in rows]


def money():
    """明细与汇总合起来的 (笔数, 美元, 缓存读)：并来并去都不许变。"""
    a = frappe.db.sql("select count(*), cast(sum(usd) as char), sum(cache_read_tokens) from `tabPearnly AI Usage` where tenant=%s", (MARK,))[0]
    b = frappe.db.sql("select sum(entries), cast(sum(usd) as char), sum(cache_read_tokens) from `tabPearnly AI Usage Month` where tenant=%s", (MARK,))[0]
    return tuple(Decimal(x or 0) + Decimal(y or 0) for x, y in zip(a, b))


def run():
    from pearnly_core.ai_usage import report, retention

    assert str(retention.cutoff("2026-12-27")) == "2025-11-01"
    assert str(retention.cutoff("2027-01-01")) == "2025-12-01"
    session = frappe.get_doc({"doctype": "Pearnly Assistant Session", "name": MARK, "session_id": MARK, "user": "Administrator",
                              "product": "erp"})
    session.db_insert()
    put("2020-01-31", usd="0.100000001")
    put("2020-01-01", usd="0.200000002", tokens=9)
    put("2020-01-15", usd="0.3", tokens=9)
    put("2020-01-15", usd="0.4", model="m2")
    put("2020-01-15", usd="0.5", user="Administrator")
    put("2020-01-10", "cc_chat", usd="1.25", conversation=MARK)          # 对话还在：先不并
    put("2020-01-10", "cc_chat", usd="2.5", conversation=MARK + "-gone")  # 对话删了：并
    put("2020-02-29", usd="0.7")
    put("2020-03-01", usd="0.9")                                          # 当作 2021-04-15 跑：这天起留着
    frappe.db.commit()
    before = money()
    with patch.object(frappe.utils, "nowdate", lambda: "2021-04-15"):
        # 删掉的行数对不上：这个月整笔回滚
        with patch.object(retention, "_oldest", lambda _before: frappe.utils.getdate("2020-01-01")):
            real = frappe.db.sql

            def skewed(query, *args, **kwargs):
                if str(query).startswith("delete d from"):
                    return real("delete from `tabPearnly AI Usage` where tenant=%s limit 1", (MARK,))
                return real(query, *args, **kwargs)

            with patch.object(frappe.db, "sql", skewed):
                try:
                    retention.prune()
                    raise AssertionError("a mismatch was not refused")
                except retention.Mismatch:
                    pass
        assert not months() and len(details()) == 9, "a refused month left something behind"
        retention.prune()
        assert [(str(r.day), r.purpose) for r in details()] == [("2020-01-10", "cc_chat"), ("2020-03-01", "ocr")]
        rows = months()
        assert [(str(r.month), r.purpose, r.model, r.user, r.entries, r.usd) for r in rows if r.model == "m1" and r.purpose == "ocr" and not r.user] == [
            ("2020-01-01", "ocr", "m1", "", 3, Decimal("0.600000003")), ("2020-02-01", "ocr", "m1", "", 1, Decimal("0.700000000"))], rows
        assert max(r.cache_read_tokens for r in rows) == 4_000_000_000, "a month of cached tokens does not fit"
        assert money() == before
        retention.prune()
        assert months() == rows and money() == before, "a second run changed something"
        frappe.db.delete("Pearnly Assistant Session", {"name": MARK})
        frappe.db.commit()
        put("2020-01-20", usd="0.000000001")
        frappe.db.commit()
        before = money()
        retention.prune()
        assert [str(r.day) for r in details()] == ["2020-03-01"] and money() == before
        merged = [r for r in months() if r.purpose == "ocr" and r.model == "m1" and not r.user and str(r.month) == "2020-01-01"]
        assert [(r.entries, r.usd) for r in merged] == [(4, Decimal("0.600000004"))], merged
        told = report.monthly(months=16, by="month,tenant")
        assert [(r["month"], r["entries"], r["usd"]) for r in told["rows"] if r["tenant"] == MARK] == [
            ("2020-01-01", 8, "5.250000"), ("2020-02-01", 1, "0.700000"), ("2020-03-01", 1, "0.900000")], told["rows"]
        assert report.summary(days=30)["detail_since"] == "2020-03-01"
    assert "pearnly_core.ai_usage.retention.prune" in frappe.get_hooks("scheduler_events")["daily"]
    print("ok")


if __name__ == "__main__":
    frappe.init(site=sys.argv[1], sites_path=".")
    frappe.connect()
    try:
        run()
    finally:
        frappe.db.rollback()
        for doctype in ("Pearnly AI Usage", "Pearnly AI Usage Month"):
            frappe.db.delete(doctype, {"tenant": MARK})
        frappe.db.delete("Pearnly Assistant Session", {"name": MARK})
        frappe.db.commit()
        frappe.destroy()
