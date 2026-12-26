"""CC 操作记录随对话删（用户 12-26）在真站点上走一遍。清理自己提交，所以只造自己的行，结束时按编号删掉；引擎是替身，不连外部。

用法（bench 容器、站点目录下）：../env/bin/python <本脚本> <站点>
"""
import sys
import uuid
from datetime import timedelta
from unittest.mock import Mock, patch

import frappe
from frappe.utils import now_datetime

MADE = []


def put(doctype, days, **values):
    """直接写库造一行（绕过业务校验），创建与改动时间都拨到 ``days`` 天前。"""
    doc = frappe.get_doc({"doctype": doctype, "name": values.pop("name", None) or uuid.uuid4().hex, **values})
    doc.db_insert()
    age(doctype, doc.name, days)
    MADE.append((doctype, doc.name))
    return doc.name


def age(doctype, name, days):
    when = now_datetime() - timedelta(days=days)
    frappe.db.sql(f"UPDATE `tab{doctype}` SET creation=%s, modified=%s WHERE name=%s", (when, when, name))


def operations():
    """删对话：操作记录 0 条；归档、别的对话一条不少；对话早没了的每天补收，一天内动过的先不动。"""
    from pearnly_core.assistant import engine, sessions, toolrun

    def run_of(session, days=0):
        return put(toolrun.TOOL_RUN, days, tool_use_id="t_" + uuid.uuid4().hex, session_id=session, user="Administrator",
                   tool="x", status="running", tool_input="{}", result="r")

    def conversation(archived=0):
        sid = "sesn_ret" + uuid.uuid4().hex[:20]
        put(sessions.SESSION, 0, session_id=sid, user="Administrator", product="cowork", archived=archived,
            engine_code=sessions.config.engine_code())
        return sid

    gone, other, archived = conversation(), conversation(), conversation(1)
    rows = {sid: [run_of(sid, 400) for _ in range(3)] for sid in (gone, other, archived)}
    old, fresh = run_of("sesn_missing", 2), run_of("sesn_missing", 0)
    frappe.db.commit()
    left = lambda names: frappe.db.count(toolrun.TOOL_RUN, {"name": ["in", names]})  # noqa: E731
    with patch.object(engine, "adapter", return_value=Mock()):
        sessions.delete(gone)
    frappe.db.commit()
    assert left(rows[gone]) == 0 and left(rows[other]) == left(rows[archived]) == 3
    toolrun.prune()
    assert (left([old]), left([fresh])) == (0, 1)
    assert left(rows[other]) == left(rows[archived]) == 3
    # 别人的对话删不了，记录也在
    frappe.db.set_value(sessions.SESSION, {"session_id": other}, "user", "Guest")
    frappe.db.commit()
    try:
        sessions.delete(other)
        raise AssertionError("deleted a conversation of someone else")
    except frappe.DoesNotExistError:
        frappe.clear_messages()
    frappe.db.rollback()
    assert left(rows[other]) == 3


def main(site):
    frappe.init(site=site)
    frappe.connect()
    try:
        operations()
        print("RESULT: PASS")
    finally:
        frappe.db.rollback()
        for doctype, name in MADE:
            frappe.db.delete(doctype, {"name": name})
        frappe.db.commit()
        frappe.destroy()


if __name__ == "__main__":
    main(sys.argv[1])
