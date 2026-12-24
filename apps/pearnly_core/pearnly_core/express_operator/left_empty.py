"""代录中途断了、在 Express 里留下一张空单头（多产品共用，D-19）：补问卡上给【作废】，人点了，那台电脑先作废它、再接着录这一张。

- 认不认得准是空单由 CC 桌面版判（回执 ``meta.operator.partial.empty``，旧版不带）；这里只看有没有这个记号，没有就和原来一样，不出题；
- 只在写入中停下的补问卡上问（`api.precheck` 的 ``stopped`` = 这张卡的任务），出自别的任务的不问。开始前的判定、写入计划再交单都不带这一题：没答时照旧能重交；
- 点了【作废】随重交带进载荷（``operator.void_empty`` = 那个单号），并记在任务的那一行上（``void_pending``）：重交会放掉停着的那件，
  回执随之找不到；这一次没到电脑上（又停在别的题、又点了停止、没有能写的电脑、那台要先更新）时，之后每次再交照样带着，
  到那台电脑的回执说清了才清（:func:`settled`）。没清之前卡上仍问这一题，改点【重试】就不再作废；
- 单号、批次、电脑以站点上那条回执为准（没有回执的看记在行上的）：页面交来的只用来对上是不是同一张，对不上就当没答；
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


def reported(meta) -> dict:
    """停下等人的那条回执对空单头怎么说：``{"docnum": 此刻留着的半截单号, "voided": [作废掉的], "empty": 那张还是认得准的空单头}``，
    前两样都没说回空。"""
    from pearnly_core.express_rules.push import common

    clean = common.clean_operator_meta(meta.get(common.OPERATOR_META) if isinstance(meta, dict) else None)
    partial, voided = clean.get("partial") or {}, clean.get("voided") or []
    docnum = str(partial.get("docnum") or "")
    return {"docnum": docnum, "voided": voided, "empty": partial.get("empty") is True} if docnum or voided else {}


def settled(pending, state, found) -> bool:
    """记在行上要作废的那张有结论了：这张单录成了；或回执说作废掉了、此刻留着的是另一张、那张已不是空单头（人改过，不能再作废）。
    回执里还是那张空单头的不算：可能是点【作废】之前的旧回执（这次没真交出去时产品报的仍是它），也可能电脑还没走到作废就停了
    （CC 桌面版原样带着上一次的半截单号）。"""
    found = found if isinstance(found, dict) else {}
    same = found.get("docnum") == pending.get("docnum") and found.get("empty")
    return state == "saved" or pending.get("docnum") in (found.get("voided") or []) or bool(found.get("docnum") and not same)


def _known(company, doc_ids, kept, batch) -> dict:
    """这几张留下的空单头：站点存着回执的以它为准，回执已随重交放掉的看记在任务行上的（``kept``）。"""
    held = {doc_id: {**row, "batch": str(batch or "")} for doc_id, row in (kept or {}).items() if doc_id in doc_ids and row.get("docnum")}
    return {**held, **(products.left_empty(company, doc_ids) if doc_ids else {})}


def ask(company, documents, task, kept=None) -> list:
    """补问卡（代录任务 ``task`` 的）的预检行里加上这一题。单据本身写不了的、主档在读的不加（先处理那个原因）。
    ``kept``：点过【作废】、还没得到回执确认的（任务行上记着的，`tasks.voids_of`）。"""
    from frappe import _

    wanted = [str(row.get("doc_id")) for row in documents if isinstance(row, dict) and row.get("state") in ("ready", "choose")]
    left = _known(company, wanted, kept, task)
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


def take(company, answers, batch_id, kept=None) -> tuple:
    """交单前把这一题的答案取出来：回 ``(其余答案, {单据: {"docnum", "computer"}})``。答的单号要正是站点上记着的那张、出自这一批。
    ``kept``：这次一起交的单里，点过【作废】还没得到确认的——没重新答这一题的照样带着，答了【重试】的不再带。"""
    rest, picked, retried = {}, {}, set()
    for doc_id, rows in (answers or {}).items():
        mine = [row for row in rows or () if isinstance(row, dict) and row.get("kind") == KIND]
        rest[doc_id] = [row for row in rows or () if row not in mine]
        if any(row.get("value") == VOID for row in mine):
            picked[str(doc_id)] = {str(row.get("subject") or "") for row in mine if row.get("value") == VOID}
        elif mine:
            retried.add(str(doc_id))
    left = _known(company, list(picked), kept, batch_id)
    void = {doc_id: {"docnum": left[doc_id]["docnum"], "computer": left[doc_id]["computer"]} for doc_id, numbers in picked.items()
            if doc_id in left and left[doc_id]["docnum"] in numbers and left[doc_id]["batch"] == str(batch_id or "")
            and left[doc_id]["computer"]}
    carried = {doc_id: dict(row) for doc_id, row in (kept or {}).items() if row.get("docnum") and doc_id not in retried}
    return rest, {**carried, **void}


def route(batch, pinned):
    """产品钉好的电脑 → 这一张派给谁：要作废的只能是留下它的那台。钉不到它（断开了、写不了这份账套了）回 ``None``，照「没有能写的电脑」停下。"""
    void = contracts.void_of(batch)
    if not void:
        return pinned
    return pinned if pinned == void["computer"] else None


__all__ = ["KIND", "RETRY", "VOID", "ask", "of_receipt", "reported", "route", "settled", "take"]
