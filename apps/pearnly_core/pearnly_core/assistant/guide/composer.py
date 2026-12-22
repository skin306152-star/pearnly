"""输入框里交来的票据进单据引导（多产品共用，11-28 testerp「点采购后用输入框 + 上传，不进识别」）。

按单据办的业务（采购、销售，声明 ``source: documents``）的识别只有一个入口：单据引导交文件那一题（`run.answer` → `files.commit(via="guide")`
→ 产品 ``intake``）。用户不点卡上的上传、直接在输入框挂文件发出，原来直写会话只记「已交出」、什么都不识别（ERP 直写的模型也没有识别工具），
停在「文件在会话里」。这里把它接住，直写与代录、ERP 与 Cowork 同一套判据：

- 选了按单据的业务（菜单上点过）：发出的这几份交进这段对话这项业务的单据引导——有开着、还在交文件那一步的同业务引导就交进它，
  没有开着的同业务引导就开一次（开新的会照旧取消别的业务那条）；同业务引导已过了交文件（在识别 / 题卡 / 复核）不动它，由模型照常处理。
  开引导在发出前（同一请求，便宜），交文件（存原件、交识别要走网络）在发出后由后台做（:func:`hand_in`，同代录 ``files.start_sent``）；
  交不成卡停在交文件那一题，用户在卡上再交。识别按对话文件编号去重（产品 ``intake`` 的请求键），模型再调识别工具也不会再扣一次。
- 没选业务、这个产品这个模式有按单据的业务（12-03 用户：直接传票也开引导卡）：先按采购开卡交识别、不定方向，识别完卡片按票面方向
  改投（`run.reroute`：全是销售改成销售卡；混批销售的排在采购卡办完后接着开）。
- 代录会话同一套（12-03 用户：引导式为主，代录交票也出引导卡）：按代录模式能开的业务判；引导交文件那一题照旧经
  ``files.commit(via="guide")`` 记进这次代录任务，识别请求键同一个文件编号，与发出时的 ``files.start_sent`` 不会重复识别、重复扣费。

识别完照引导走题卡、复核、确定，确定前不写账（11-09「识别后必须复核再录」）。
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping

import frappe

from pearnly_core.assistant.guide import declaration as d
from pearnly_core.assistant.guide import registry

HAND_JOB = "pearnly_core.assistant.guide.composer.hand_in"
FILES_MAX = 20   # 一次交几份（同产品 intake 的上限）


def documents_businesses(session_id: str, mode: str) -> List[str]:
    """这段对话此刻（本人、这个模式、这家公司的账本种类）能开的按单据办的业务（菜单同一份，`guided.offered_for`）。"""
    from pearnly_core.assistant import guided

    offered = guided.offered_for(session_id).get(mode, [])
    return [guide["id"] for guide in registry.declared()
            if guide["id"] in offered and guide.get("source") == d.DOCUMENTS
            and all(guide.get(key) for key in d.DOCUMENT_HOOKS)]


def _may(row: Mapping[str, Any], business: str) -> bool:
    """这项业务此刻还在不在本人这段对话的菜单上（不限按单据办的）。"""
    from pearnly_core.assistant import guided

    return business in guided.offered_for(row["session_id"]).get(_mode(row), [])


def _unfiled(row: Mapping[str, Any]) -> bool:
    """这段对话还没选公司（产品有公司分组时才算）。"""
    from pearnly_core.assistant import projects

    return not row.get("project") and projects.provider() is not None


def _mode(row: Mapping[str, Any]) -> str:
    return "operator" if row.get("operator_task") else "chat"


def _run_taking_files(session_id: str, business: str) -> str | None:
    """开着、同业务、还在交文件那一步的单据引导（交进它）→ 运行号；没有开着的同业务引导 → ""（要开新的）；
    同业务引导已过交文件 → None（不动它）。"""
    from pearnly_core.assistant.guide import documents, run

    for name in run._open_runs(session_id):
        doc = frappe.get_doc(run.DOCTYPE, name)  # loop-query: 一段对话同一时刻最多一条开着的引导（_open_runs 有界）
        if doc.business != business:
            continue
        state = documents.state(doc)
        return name if not state.get("preset") and not state["batches"] else None
    return ""


def _run_holding(session_id: str, file_ids: List[str]):
    """这段对话里已拿着这几份文件的单据引导（不分业务：没点业务交的票改投后业务变了；开着的、办完的都算，取消 / 失效的不算，
    新的在前）→ 那条记录；
    没有回 None。12-04 B2：卡已改投成销售，模型按采购重交同几份，原来只按同业务找、找不到就开采购卡，把那张销售卡作废了。"""
    from pearnly_core.assistant.guide import documents, run

    wanted = set(file_ids)
    if not wanted:
        return None
    for name in run._recent_runs(session_id):
        doc = frappe.get_doc(run.DOCTYPE, name)  # loop-query: 这段对话最近 20 条引导（_recent_runs 有界）
        # 取消 / 失效的不算（拒绝、换了业务、放太久）：用户这时重交是要重来
        if doc.status not in (run.CANCELLED, run.EXPIRED) and wanted <= set(documents.state(doc).get("files") or ()):
            return doc
    return None


def plan(row: Mapping[str, Any], text: str) -> Dict[str, Any]:
    """发出前（`sessions.send`）：这句带着的本人上传文件怎么接。回 ``{"business", "run", "files"}``（交进这次引导，引导已开好）/
    没选业务时同样交进开出的引导（多带 ``"guessed": True``）/ ``{"busy": 业务, "files"}``（同业务的卡还开着、已过交文件）/
    ``{"no_company": True, "files"}``（还没选公司）/ ``{}``（不接）。出错不挡发消息，只记日志。"""
    from pearnly_core.assistant import files

    ids = files.ids_in(row, text)[:FILES_MAX]
    if not ids:
        return {}
    try:
        if _unfiled(row):
            return {"no_company": True, "files": ids}   # 页面加票前先弹「选择公司」，这里是选了「最近」的：不开卡、不识别，模型先问录到哪家
        offered = documents_businesses(row.session_id, _mode(row))
        business = str(row.get("business") or "")
        if business and business not in offered and not _may(row, business):
            # 早先选下的业务本人已不能办（没有这项权限 / 权限收回）：当作没选，照没点业务的路开卡；不接的话代录会话发出后
            # 会不经卡片直接交识别（12-22 菜单按权限出之后，之前选过「销售」的老对话）
            business = ""
        if business in offered:
            name = _run_taking_files(row.session_id, business)
            if name is None:
                # 同业务的卡还开着、已过交文件（上一张在识别 / 题卡 / 复核）：不另开（会把那张作废），叫模型请用户先办完或取消再交
                return {"busy": business, "files": ids}
            if not name:
                from pearnly_core.assistant.guide import run

                name = str(run.start(row.session_id, business).get("run") or "")
            return {"business": business, "run": name, "files": ids} if name else {}
        if not business and offered:
            # 没点业务（12-03 用户：直接传票也开引导卡）：先按采购开、交识别不定方向，识别完卡片按票面方向改投（`run.reroute`）；
            # 同一段对话已有开着、还在交文件的单据卡就交进它
            first = "purchase" if "purchase" in offered else offered[0]
            open_runs = {item: _run_taking_files(row.session_id, item) for item in offered}  # loop-query: 按单据的业务两三项，每项看本对话开着的引导（最多一条）
            busy = next((item for item, found in open_runs.items() if found is None), "")
            if busy:
                return {"busy": busy, "files": ids}   # 有张单据卡还在办（已过交文件）：不另开（会把它作废）
            taking = next(((item, found) for item, found in open_runs.items() if found), None)
            if taking:
                # 交进开着、还在交文件的那张（点过业务开的就按它的业务，不改投；没点业务开的照旧按票面改投）
                from pearnly_core.assistant.guide import documents, run

                guessed = bool(documents.state(frappe.get_doc(run.DOCTYPE, taking[1])).get("guessed"))
                return {"business": taking[0], "run": taking[1], "files": ids, **({"guessed": True} if guessed else {})}
            from pearnly_core.assistant.guide import run

            name = str(run.start(row.session_id, first, guessed=True).get("run") or "")
            return {"business": first, "run": name, "files": ids, "guessed": True} if name else {}
    except Exception:  # noqa: BLE001 — 接不住就照旧发消息（模型按说明处理），不让这句发不出
        frappe.db.rollback()
        frappe.log_error(title="Assistant composer files to guide failed")
    return {}


def queue(planned: Mapping[str, Any]) -> None:
    """发出后：排后台把这几份交进那次引导（提交后才排，任务里读得到引导与文件留存）。"""
    if not planned.get("run"):
        return
    frappe.enqueue(HAND_JOB, queue="default", enqueue_after_commit=True, run_name=planned["run"],
                   file_ids=list(planned["files"]), user=frappe.session.user,
                   lang=getattr(frappe.local, "lang", None) or "")


def hand_in(run_name: str, file_ids: List[str], user: str, lang: str = "") -> None:
    """后台任务：以发消息的人、按那时的界面语言，把输入框交的几份当作这次引导交文件那一题的回答（`run.answer`，唯一入口：
    登记交出、产品 ``intake`` 交识别）。引导已不在交文件（用户先在卡上交了、取消了）就不交；交不成只记日志，卡停在交文件那一题。"""
    from pearnly_core.assistant.guide import documents, run

    frappe.set_user(user)
    if lang:
        from pearnly_core.execution import language

        language.settle(lang)
    try:
        found = run.answer(run_name, {documents.FILE_KEY: list(file_ids)})
        frappe.db.commit()
        if found.get("outcome"):
            frappe.logger("pearnly.assistant").info({"event": "composer_files_not_taken", "run": run_name,
                                                     "outcome": found.get("outcome"), "refused": found.get("refused")})
    except Exception:
        frappe.db.rollback()
        frappe.log_error(title="Assistant composer files hand-in failed")


def open_with_files(session_id: str, business: str, refs) -> Dict[str, Any]:
    """打字路径（``pearnly_guide`` 带 ``business`` 与 ``files``）：在这段对话开这项业务的单据引导，并把这几份当场交进去识别。
    回给模型的结果 ``{status: opened, run, files} | {status: refused, reason}``（英文原因码，模型照实转述）。"""
    from pearnly_core.assistant import files, sessions
    from pearnly_core.assistant.guide import documents, run

    row = sessions.owned(session_id)
    if _unfiled(row):
        # 还没挂公司：先问录到哪家、挂上再开（同写入计划的 no_company，`tools.file_conversation`）；不交识别、不扣费
        return {"status": "refused", "reason": "no_company"}
    offered = documents_businesses(row.session_id, _mode(row))
    if business not in offered:
        return {"status": "refused", "reason": "business_not_offered", "offered": offered}
    given = [str(ref) for ref in refs or () if str(ref or "").strip()][:FILES_MAX]
    ids = list(dict.fromkeys(files.resolve(ref) for ref in given))  # loop-query: 模型给的文件，最多 FILES_MAX 份，逐份按本对话认编号
    if not ids:
        return {"status": "refused", "reason": "no_files"}
    held = _run_holding(row.session_id, ids)
    if held is not None:
        # 这几份已在一张卡上（输入框交的、改投过的、已办完的）：不另开、不重交、不作废它，回那张卡此刻的业务与状态，模型按卡说
        # （11-30 testerp 副本：模型又调一次带同几份；12-04 B2：卡改投成销售后模型按采购重交，原来把销售卡作废了）
        return {"status": "on_card", "run": held.name, "business": held.business, "state": held.status, "files": ids}
    name = _run_taking_files(row.session_id, business)
    if name is None:
        return {"status": "refused", "reason": "guide_busy"}   # 同业务的卡开着、拿的是别的票：叫用户先办完那张
    if not name:
        name = str(run.start(row.session_id, business).get("run") or "")
    found = run.answer(name, {documents.FILE_KEY: ids})
    if found.get("outcome"):
        code = ((found.get("refused") or {}).get(documents.FILE_KEY) or {}).get("code") \
            if isinstance((found.get("refused") or {}).get(documents.FILE_KEY), Mapping) else ""
        # 对话还没有公司：没交识别（不扣费），模型照实说、请用户先选公司
        reason = documents.COMPANY_NEEDED if code == documents.COMPANY_NEEDED else "files_not_taken"
        return {"status": "refused", "reason": reason, "run": name}
    return {"status": "opened", "run": name, "files": ids}


__all__ = ["HAND_JOB", "documents_businesses", "hand_in", "open_with_files", "plan", "queue"]
