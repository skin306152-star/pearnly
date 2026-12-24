"""实验栈里替执行电脑给 Cowork 推送记录领单、回执（产品自己的 `push.native.service`）：流程用例的脚本在站点里导入它，不各写一份。

只在造数据的那个进程里打开推送开关，站点配置不动。用法（`Lab.python` 的脚本里）::

    import sys; sys.path.insert(0, "/workspace/scripts/regression")
    import cowork_receipt
    claim = cowork_receipt.lease(job)
    cowork_receipt.written(job, claim, "RR0000001")
"""
import json
from datetime import datetime, timedelta, timezone

import frappe


def body(handle, docnum) -> dict:
    """CC 桌面版写成后交回来的回执（两个产品的正式回执入口同一种写法）。"""
    return {"log_id": handle, "result": "success", "express_docnum": docnum, "error": None, "agent_id": "c", "meta": {}}


def _scope(job, owner):
    from pearnly_cowork.push.native import service as native
    from pearnly_cowork.push.native.contracts import ReservationContext

    frappe.conf.pearnly_cowork_erp_push_enabled = True
    row = frappe.get_doc("Cowork Push Record", job)
    frappe.set_user(row.actor)
    context = ReservationContext(row.actor, row.workspace, row.client or "", row.history, int(row.history_version), row.connection,
                                 row.account_key, branch=row.branch, binding_generation=int(row.binding_generation),
                                 connection_revision=int(row.connection_revision))
    return native, {"context": context, "adapter": native.trusted_adapter_context(row.connection, owner, int(row.binding_generation))}


def lease(job, owner="synthetic-writer", hours_ago=0) -> dict:
    """电脑领走这一件；``hours_ago``：几小时前领的（之后可以当作过期）。回 ``{fence, attempt_token}``。"""
    native, scope = _scope(job, owner)
    claim = native.lease(job, now=datetime.now(timezone.utc) - timedelta(hours=hours_ago), **scope)
    if not claim.get("leased"):
        raise RuntimeError("not leased: " + json.dumps(claim, default=str)[:300])
    frappe.db.commit()
    return {"fence": claim["fence"], "attempt_token": claim["attempt_token"]}


def lost(job, owner="synthetic-writer") -> None:
    """领走后过了租约没回报：转结果不明，锁留着。"""
    native, scope = _scope(job, owner)
    native.recover_expired(job, now=datetime.now(timezone.utc), **scope)
    frappe.db.commit()


def written(job, claim, docnum, owner="synthetic-writer") -> dict:
    """这一次领单写成了，回单号（租约过期后迟到的也走这里）。回记录此刻的 ``{state, docnum}``。"""
    native, scope = _scope(job, owner)
    native.ack(job, fence=claim["fence"], attempt_token=claim["attempt_token"], success=True, express_docnum=docnum, **scope)
    frappe.db.commit()
    state, number = frappe.db.get_value("Cowork Push Record", job, ["status", "external_docnum"])
    return {"state": state, "docnum": number}


def stopped(job, claim, reason, owner="synthetic-writer", meta=None) -> None:
    """这一次领单停在要人处理（原因照 CC 桌面版回执的写法 ``[OPERATOR_<原因>] 说明``）；``meta``：回执带的明细，照产品收下、净化、存库。"""
    native, scope = _scope(job, owner)
    native.ack(job, fence=claim["fence"], attempt_token=claim["attempt_token"], success=False, outcome="needs_review", error=reason, meta=meta, **scope)
    frappe.db.commit()
