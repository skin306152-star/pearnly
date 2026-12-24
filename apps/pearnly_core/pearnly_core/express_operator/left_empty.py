"""代录中途断了、在 Express 里留下一张空单头（多产品共用，D-19）：补问卡上给【作废】，人点了，那台电脑先作废它、再接着录这一张。

- 认不认得准是空单由 CC 桌面版判（回执 ``meta.operator.partial.empty``，旧版不带）；这里只看有没有这个记号，没有就和原来一样，不出题；
- 只在写入中停下的补问卡上问（`api.precheck` 的 ``stopped`` = 这张卡的任务），出自别的任务的不问。开始前的判定、写入计划再交单都不带这一题：没答时照旧能重交；
- 点了【作废】随这一次重交带进载荷（``operator.void_empty`` = 那个单号），不记住、不影响下一次；
- 单号、批次、电脑以站点上那条回执为准：页面交来的只用来对上是不是同一张，对不上就当没答；
- 只派给留下它的那台电脑：别的电脑没有这一批的开录记录，作废不了，还会另录一张（:func:`route`）。

产品经钩子 ``left_empty`` 报：``(company, doc_ids) -> {单据: {"docnum", "computer", "batch"}}``，只报归这个人、停着等人处理的单。
"""
from pearnly_core.express_operator import contracts, products

KIND = contracts.OPERATOR_VOID
VOID, RETRY = "void", "retry"


def of_receipt(meta) -> dict:
    """一条回执的 meta → ``{"docnum", "batch"}``；没留下认得准的空单头，或 Express 还原样留着等人（``held``，先处理它）回空。"""
    from pearnly_core.express_rules.push import common

    raw = meta.get(common.OPERATOR_META) if isinstance(meta, dict) else None
    clean = common.clean_operator_meta(raw)
    partial = clean.get("partial") or {}
    if partial.get("empty") is not True or clean.get("held"):
        return {}
    batch = str(raw.get("batch") or "")
    return {"docnum": partial["docnum"], "batch": batch} if batch else {}


def ask(company, documents, task) -> list:
    """补问卡（代录任务 ``task`` 的）的预检行里加上这一题。单据本身写不了的、主档在读的不加（先处理那个原因）。"""
    from frappe import _

    wanted = [str(row.get("doc_id")) for row in documents if isinstance(row, dict) and row.get("state") in ("ready", "choose")]
    left = products.left_empty(company, wanted) if wanted else {}
    out = []
    for row in documents:
        found = left.get(str(row.get("doc_id"))) if isinstance(row, dict) and row.get("state") in ("ready", "choose") else None
        if not found or found["batch"] != str(task):
            out.append(row)
            continue
        need = {"kind": KIND, "subject": found["docnum"], "label": found["docnum"], "current": "",
                "options": [{"code": VOID, "name": _("operator.left_empty.void")}, {"code": RETRY, "name": _("operator.left_empty.retry")}]}
        out.append({**row, "state": "choose", "reason": str(row.get("reason") or "") or f"choice_needed:{KIND}",
                    "needed": [need, *(row.get("needed") or [])]})
    return out


def take(company, answers, batch_id) -> tuple:
    """交单前把这一题的答案取出来：回 ``(其余答案, {单据: {"docnum", "computer"}})``。答的单号要正是站点上记着的那张、出自这一批。"""
    rest, picked = {}, {}
    for doc_id, rows in (answers or {}).items():
        mine = [row for row in rows or () if isinstance(row, dict) and row.get("kind") == KIND]
        rest[doc_id] = [row for row in rows or () if row not in mine]
        if any(row.get("value") == VOID for row in mine):
            picked[str(doc_id)] = {str(row.get("subject") or "") for row in mine if row.get("value") == VOID}
    left = products.left_empty(company, list(picked)) if picked else {}
    void = {doc_id: {"docnum": left[doc_id]["docnum"], "computer": left[doc_id]["computer"]} for doc_id, numbers in picked.items()
            if doc_id in left and left[doc_id]["docnum"] in numbers and left[doc_id]["batch"] == str(batch_id or "")
            and left[doc_id]["computer"]}
    return rest, void


def route(batch, pinned):
    """产品钉好的电脑 → 这一张派给谁：要作废的只能是留下它的那台。钉不到它（断开了、写不了这份账套了）回 ``None``，照「没有能写的电脑」停下。"""
    void = contracts.void_of(batch)
    if not void:
        return pinned
    return pinned if pinned == void["computer"] else None


__all__ = ["KIND", "RETRY", "VOID", "ask", "of_receipt", "route", "take"]
