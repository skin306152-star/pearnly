"""引导卡里的导出（多产品共用）：与网页导出同一条规则（`pearnly_core.exports`，用户 12-22「都按建议」）——行数不超过
``pearnly_export_sync_rows``（默认 1000）确定时当场出文件放进对话；超过就排同一个后台导出，卡上先「录入中」式地等（``wait``，页面过一会儿
再取，同对账引导），做好了由结果步骤放进对话，只放一次。原来一律在「确定」的网页请求里出，行数多会撞 120 秒。

产品的 ``confirm`` 在本人、本对话、本公司的范围里调 :func:`deliver`；声明的 ``result`` 点名 :func:`result`（没排后台的照
`form_result.result`），自己有结果函数的先过 :func:`settled`。
"""
from __future__ import annotations

import json
from typing import Any, Dict, Mapping, Optional

import frappe

from pearnly_core.assistant.guide import form_result, reasons
from pearnly_core.exports import service as exports

JOB = "export_job"
REFUSED = (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError)


def deliver(*, count, build, args, filename, content_type) -> Dict[str, Any]:
    """确定那一下：小的当场放进对话，大的排后台。业务拒绝（没权限、筛选不对）原样抛，由产品退回哪一步。"""
    if int(frappe.get_attr(count)(**args) or 0) > exports.sync_rows():
        return {"status": "queued", "wait": True,
                JOB: exports.enqueue(count=count, build=build, args=args, filename=filename, content_type=content_type)}
    name, content = exports.unpack(frappe.get_attr(build)(**args), filename)
    return {"status": form_result.ENTERED, "files": [_put(name, content, content_type)]}


def deliver_stepped(*, count, step, args, filename, content_type) -> Dict[str, Any]:
    """要取很多文件的（带图的）：不管几行都在后台分段做（`exports.stepped`），等法与取法同上。"""
    from pearnly_core.exports import stepped

    frappe.get_attr(count)(**args)  # 没权限、筛选不对在这里就抛
    return {"status": "queued", "wait": True,
            JOB: stepped.enqueue(count=count, step=step, args=args, filename=filename, content_type=content_type)}


def _put(name, content, content_type) -> Dict[str, str]:
    from pearnly_core.assistant import files as chat_files

    if isinstance(content, str):
        content = content.encode("utf-8")
    return {"file": chat_files.resolve(chat_files.add_to_conversation(name, content, content_type)), "name": name}


def collect(session, job) -> Dict[str, Any]:
    """后台那份此刻：还在做 ``queued`` + ``wait``；做好了放进这段对话 ``entered`` + ``files``；没做成 ``failed`` + 原因（过期没取、权限
    被收回同样）。对话引擎一时收不下文件：回滚、记日志，照旧等，下次再放。调用方锁住再调、存下结论并提交（文件已放进对话，不能重放）。"""
    before = getattr(frappe.local, "pearnly_assistant", None)
    frappe.local.pearnly_assistant = {**(before or {}), "session_id": str(session or "")}
    waiting = {"status": "queued", "wait": True}
    try:
        state = exports.status(job)
        if state["status"] in ("queued", "running"):
            return waiting
        if state["status"] == "done":
            return {"status": form_result.ENTERED, "files": [_put(*exports.read(job))]}
        return {"status": form_result.FAILED, "reason_text": state["error"]}
    except REFUSED as error:
        frappe.clear_messages()
        return {"status": form_result.FAILED, "reason_text": reasons.said(error)}
    except Exception:  # noqa: BLE001 — 一直不行到过期时写「文件已过期」
        frappe.db.rollback()
        frappe.log_error(title="Guide export could not be added to the conversation")
        frappe.db.commit()  # 取卡是 GET：日志当场落库（前面已回滚，没有别的改动）
        return waiting
    finally:
        frappe.local.pearnly_assistant = before


def settled(ctx: Mapping[str, Any], done: Mapping[str, Any]) -> Dict[str, Any]:
    """确定的回包此刻的样子：没排后台的原样；还在做的照旧等；做好了放进对话、没做成写原因，结论存回这次引导——之后再看不重放，
    后台那份 1 小时后清掉也不影响。两台设备同时来取：锁住这次引导这一行，后到的看到先到的结论。"""
    from pearnly_core.assistant.guide.run import DOCTYPE

    if not done.get(JOB):
        return dict(done)
    latest = frappe.db.get_value(DOCTYPE, ctx["run"], "result", for_update=True)
    done = json.loads(latest or "null") or dict(done)
    if not done.get(JOB):
        return done
    out = {**{key: value for key, value in done.items() if key not in (JOB, "wait", "status")}, **collect(ctx.get("session"), done[JOB])}
    if not out.get("wait"):
        frappe.db.set_value(DOCTYPE, ctx["run"], "result", json.dumps(out, ensure_ascii=False, default=str), update_modified=False)
        frappe.db.commit()  # 取卡是 GET、请求结束不提交：文件已放进对话，结论当场落库
    return out


def result(ctx: Mapping[str, Any], draft: str = "") -> Optional[Dict[str, Any]]:
    done = ctx.get("done")
    if not isinstance(done, Mapping):
        return None
    done = settled(ctx, done)
    return done if done.get("wait") else form_result.result({**ctx, "done": done}, draft)


__all__ = ["JOB", "collect", "deliver", "deliver_stepped", "result", "settled"]
