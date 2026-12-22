"""一份识别此刻读到哪了（只作展示的真数，各产品共用）：读完几页、共几页；各页都读完后又在逐页重读的，重读完几页、共几页。

识别处理函数读完一段 / 一页就 :func:`note`：记在缓存里，并推给提交人（``pearnly_ocr_work``，与识别队列的结论同一个事件、同一个
``kind`` / ``reference``）；页面收到推送当场改，轮询 / 取卡时 :func:`read`。只进不退：同一份续跑（从检查点重放）、先读后页的旧回报
都不把数改小。缓存一时写不了、推送不了都不影响识别。
"""
import frappe

KEY = "pearnly:ocr-reading:"
KEEP = 6 * 3600  # 一份识别从排队到落定的最长时间（``work``：过期时限 + PAID_GRACE）之内
FIELDS = ("pages_done", "page_count", "checked", "to_check")


def _key(kind, reference):
    return f"{KEY}{kind}:{reference}"


def _clean(value):
    value = value if isinstance(value, dict) else {}
    return {field: int(value.get(field) or 0) for field in FIELDS}


def note(kind, reference, done, total=0, checking=None, user=None) -> bool:
    """``done / total``：读完几页、共几页（``total`` 不知道给 0）；``checking``：逐页重读 ``(重读完几页, 共几页)``。
    ``user``：推给谁（默认当前用户）。有新进展才记、才推，返回是否有。"""
    try:
        was = read(kind, reference)
        checked, to_check = checking or (0, 0)
        now = {"pages_done": max(was["pages_done"], int(done or 0)), "page_count": max(was["page_count"], int(total or 0)),
               "checked": max(was["checked"], int(checked or 0)), "to_check": max(was["to_check"], int(to_check or 0))}
        if now == was:
            return False
        frappe.cache.set_value(_key(kind, reference), now, expires_in_sec=KEEP)
        frappe.publish_realtime("pearnly_ocr_work", {"kind": kind, "reference": reference, "pages_done": now["pages_done"],
                                                     **({"checked": now["checked"], "to_check": now["to_check"]}
                                                        if now["to_check"] else {})},
                                user=user or frappe.session.user, after_commit=False)
        return True
    except Exception:
        return False


def read(kind, reference) -> dict:
    """``{pages_done, page_count, checked, to_check}``，没报过的是 0。"""
    try:
        return _clean(frappe.cache.get_value(_key(kind, reference)))
    except Exception:
        return _clean(None)


def clear(kind, reference) -> None:
    """同一份要从头再读一遍（ERP 收单改按销售读）：之前那遍的数不算。"""
    try:
        frappe.cache.delete_value(_key(kind, reference))
    except Exception:
        pass
