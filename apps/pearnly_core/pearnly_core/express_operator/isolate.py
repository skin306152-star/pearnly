"""一张单的数据读坏只坏它自己（多产品共用：Cowork、ERP 的代录预检、写入计划、代录交单）。

12-04 真机：待录清单里一张旧坏单（销售单数量存成 ``abc``，E9 修复前留下的，线上也可能有）在算合计时抛
``decimal.InvalidOperation``，整批预检 / 建计划 / 开始全部失败，同批的好单也写不了。按类修：这几处逐张隔离——批量读出错时
逐张重读，读坏的那张记一条错误日志、原因 ``read_failed``（卡上照样带单号四项），其余照常。

只接数据类异常（算数、取值、类型）：权限、并发冲突、数据库错误照旧往外抛，由原来的路处理（不悄悄吞掉）。
"""
from __future__ import annotations

from typing import Callable, List, Optional, Sequence, Tuple

import frappe

READ_FAILED = "read_failed"  # 写入计划跳过原因 / 代录交单结果的原因码（guide.reason.read_failed、operator.report.reason.read_failed）
DATA_ERRORS = (ArithmeticError, ValueError, TypeError, KeyError, IndexError, AttributeError)


def _log(where: str, doc_id: str) -> None:
    frappe.log_error(title=f"{where}: {doc_id}"[:140], message=frappe.get_traceback())


def each(read: Callable[[List[str]], list], doc_ids: Sequence[str], where: str) -> Tuple[list, List[str]]:
    """``read(ids)`` 一批读（预检 / 判定）：``(读出的, 读坏的单号)``。整批出数据错误时逐张重读，读坏的只记它自己。"""
    ids = [str(doc_id) for doc_id in doc_ids]
    try:
        return list(read(ids) or []), []
    except DATA_ERRORS:
        if len(ids) == 1:
            _log(where, ids[0])
            frappe.clear_messages()
            return [], ids
    found, failed = [], []
    for doc_id in ids:
        got, bad = each(read, [doc_id], where)
        found += got
        failed += bad
    return found, failed


def one(doc_id: str, work: Callable[[], dict], where: str) -> Optional[dict]:
    """交单里的一张（``work()`` 回这一张的结果）：出数据错误时回滚这一张没提交的写、记错误日志，回 ``None``（调用方照
    ``failed(doc_id)`` 记）。同产品原来「撞上等锁只回滚这一张」一样整笔回滚：前面几张各自已提交。"""
    try:
        return work()
    except DATA_ERRORS:
        frappe.db.rollback()
        frappe.clear_messages()
        _log(where, doc_id)
        return None


def failed(doc_id: str) -> dict:
    """交单结果：这张没交（读坏），原因 ``read_failed``（共用层任务记成未完成，`tasks.attach`）。"""
    return {"doc_id": str(doc_id), "status": "failed", "reason": READ_FAILED}


__all__ = ["DATA_ERRORS", "READ_FAILED", "each", "failed", "one"]
