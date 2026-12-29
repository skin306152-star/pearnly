"""代录 Express 的网页接口（多产品共用）：CC 对话页（Cowork 账号、ERP 账号登录都一样）在「代录」里调这里。

- ``documents``：这家公司这个月能代录的单据（服务端分页，产品各自的来源）；
- ``precheck``：开录前逐张按产品的写账准备判一遍，要人选的项一次列出（不排写账件）；
- ``remember``：开始卡里答的题只记下、不开始写；
- ``intake`` / ``regroup``：资料区上传一张、把一张拖到别的组（产品可选声明）；``task_uploads``：任务里传过的每一份此刻识别到哪
  （``uploads``）；
- ``task_*``：实操任务的服务端记录（列表、「待处理」里需要你处理的一组、读取、新建、改名 / 置顶、删除、收尾、作答 / 单张重试、整批继续），只给本人看、改
  （``tasks``）；
- ``start``（不是页面接口，只经写入计划 `hand_in`）：建一批：权限由产品判（``products.allowed``，各用自己的角色），批次号在这里发，单据逐张交给产品按直写同一份载荷
  准备、加代录标记、交进产品自己的写账队列，派给选定的那台电脑。准备不了的（要人选、主档没有……）照产品原来的口径停在单据上，
  在回包里列出来，其余照交。这家公司录到哪种账本（执行目标，ADR-026）由 ``products.submit`` 按产品声明带进批次信息。
进度在执行的那台电脑上（CC 窗口经桥看）；每张的结论照产品原来的写账回执回到单据上。
"""
import uuid

import frappe
from frappe import _

from pearnly_core import site_time
from pearnly_core.execution.errors import Deferred
from pearnly_core.express_operator import book_change, in_turn, isolate, limits, listed, products, same_ticket, shapes, tasks, uploads
from pearnly_core.originals import local_file, upload_limits
from pearnly_core.originals.rules import UPLOAD_MAX_BYTES

PAGE_MAX = 100
BATCH_MAX = tasks.HAND_MAX  # 页面一次问 / 答几张（每张都跑一遍产品的写账准备）；开始一批不受它限（:func:`start` 分批交）


def _require(company):
    if not products.enabled() or not products.allowed(frappe.session.user, company):
        frappe.throw(_("Not Permitted"), frappe.PermissionError)


def _fresh(function, *args, **kwargs):
    """代录任务只动本库的写入口（11-28 B ②）：先结束请求开头建的读视图（到这里还没写过），再整笔重来地调 ``function``——
    `tasks._own(for_update=True)` 先锁任务行，之后的普通读读到的是别人刚提交的值；撞上死锁或保存前比对整笔回滚重来，用尽回
    「请稍后重试」。要开 / 删引擎会话的（新建、删除、任务里的对话）有外部读写，不在这里包（归 B ④）。"""
    from pearnly_core.transaction import conflicts

    frappe.db.commit()
    return conflicts.attempt(function, *args, **kwargs)


def _hand_back(task, function, /, *args, **kwargs):
    """同 :func:`_fresh`，用在会把单交给产品的入口：交的途中后台收尾先不改这个任务（`tasks.writing`，D-243）。"""
    with tasks.writing(str(task)):
        return _fresh(function, *args, **kwargs)


@frappe.whitelist(methods=["POST"])
def documents(company, period, offset=0, limit=50, task=""):
    """资料清单（服务端分页）。``task``：这次代录任务（准备中）——现查到的单记进任务的快照，第一页另补快照里已不在清单里的单
    （``gone``：按现状 ``state``，已入账的带 ``docnum``，不能拖，`listed`）：列出过的单不凭空消失（主会话 11-24）。"""
    _require(company)
    limit = max(1, min(int(limit or 50), PAGE_MAX))
    offset = max(0, int(offset or 0))
    found = products.sources(company, str(period or ""), offset, limit)
    movable = products.can_regroup()
    for row in found.get("documents") or []:
        if isinstance(row, dict):
            row["moves"] = shapes.moves(row, movable)
    if task:
        rows = [row for row in found.get("documents") or [] if isinstance(row, dict)]
        snapshot = listed.remember(str(task), company, rows)
        if not offset and snapshot:
            # 列出过、已不在待录清单里的：一律按现状给（已入账带单号 / 未完成 / 已取消 / 在队列 / 读不到），不能拖
            found["gone"] = [{**row, "moves": []}
                             for row in listed.gone(company, snapshot, [row.get("doc_id") for row in rows], period=str(period or ""))]
    return found


def _ids(doc_ids, most=BATCH_MAX) -> list:
    doc_ids = [str(d) for d in (frappe.parse_json(doc_ids) if isinstance(doc_ids, str) else doc_ids or [])]
    doc_ids = list(dict.fromkeys(d for d in doc_ids if d))
    if not doc_ids or len(doc_ids) > most:
        frappe.throw(_("Invalid request"))
    return doc_ids


def _in_task_conversation(company, task=""):
    """开始卡的判定与记答案都在这个代录任务的对话里做（`assistant.guided.within`：本对话账套、共用写账规则走引导口径）；没给任务照
    网页口径。只认本人这个任务、同一家公司。预检和记答案必须同一口径：引导口径才问的题（收入科目 A14、明细对不上 A7），按网页口径
    重判没有这一题，答案会被当成没问过（11-17 回归 erp.cc.operator.intake.sales）。"""
    from pearnly_core.assistant import guided

    session = ""
    if task:
        found_task = tasks.read(task)
        if found_task["company"] != company:
            frappe.throw(_("Invalid request"))
        session = str(found_task.get("session_id") or "")
    return guided.within(session)


@frappe.whitelist(methods=["POST"])
def precheck(company, doc_ids, task="", stopped=""):
    """开录前预检（主会话 10-27）：产品按自己的写账准备逐张判，要人选的项连同可选值一次列出；不排写账件。
    写进哪份账套（Code 版 CC B4）：产品在判得出的单上带 ``target``（与交单同一条准备算出的），这里合成 ``targets``（几份账套、
    各几张）；只有一份时 ``target`` 就是它，没有或不止一份时为 None。
    ``task``（开始卡带上）：在这个代录任务的对话里预检——产品按本对话账套准备（同对话里的工具），本对话账套已定就不再出「账套」
    那一题（测试机1 11-13：原来按单据日期判，还问账套、选项露内部编号）。只认本人这个任务、同一家公司。
    ``stopped``（写入中停下的补问卡带上）：这张卡的代录任务，留下空单头的多一题【作废】（``left_empty``）；旧页面不带，照旧。交回答案时
    在这个任务的对话里记、再交（`tasks._resubmit`），出题也在里面：停下后换过账套的，题与答案都按此刻那一本（D-201）。"""
    _require(company)
    book = tasks._ledger_id(str(task or stopped)) if task or stopped else ""  # 先取：判的途中换了，答的时候认得出
    if stopped and not task:
        asked = book_change.ask(tasks._own(stopped), _ids(doc_ids, SOURCES_MAX))
        if asked:
            return {"documents": asked, "targets": [], "target": None, "book": book}  # 换过账套：先定写进哪本，别的题按定下的那本再出
    again = again_of(task or stopped)
    mates = tasks._mates(tasks._own(stopped), again).get("mates") if stopped and not task else None  # 与交单同一份：前面那张不被人同意另写的那张标成已入账，缺的项照出
    with _in_task_conversation(company, task or stopped):
        ids = _ids(doc_ids, SOURCES_MAX)
        found = products.precheck(company, ids[:BATCH_MAX], again, mates)
        for at in range(BATCH_MAX, len(ids), BATCH_MAX):  # 同一问停下的可能不止一批：按批判、合在一起回
            more = products.precheck(company, ids[at:at + BATCH_MAX], again, mates)  # loop-query: 一次最多 BATCH_MAX 张
            found = {**found, "documents": [*(found.get("documents") or []), *(more.get("documents") or [])]}
        if stopped and not task:  # 在任务的对话里核：查的是要写进的那一本
            found = {**found, "documents": same_ticket.ask(company, tasks._own(stopped), found.get("documents") or [], mates)}
    documents = []
    chosen, listed = _chosen(task), found.get("documents") or []
    twice = same_ticket.repeats(company, ids, again, [d for d in chosen if chosen[d] == "skip"], task, out=same_ticket.settled(listed),
                                first=lambda: _own(task)) if task else {}
    listed = [_said(doc) for doc in same_ticket.marked(listed, twice)]
    if stopped and not task:
        from pearnly_core.express_operator import left_empty

        listed = left_empty.ask(company, listed, stopped, tasks.voids_of(stopped))
    for doc in listed:
        target = shapes.target_view(doc.get("target")) if isinstance(doc, dict) else None
        documents.append({**doc, "target": target} if isinstance(doc, dict) and "target" in doc else doc)
    targets = shapes.precheck_targets(documents)
    return {**found, "documents": documents, "targets": targets, "target": targets[0] if len(targets) == 1 else None,
            **({"book": book} if task or stopped else {})}


def _chosen(task) -> dict:
    return (tasks.entered_choices(task) if task else None) or {}


def again_of(task) -> list:
    """这个代录任务里，已写进账本（或另一张还没写完）、人在开始前卡上答了「再写一次」的单。"""
    return [doc_id for doc_id, value in _chosen(task).items() if value == "again"]


def _own(task):
    """这段代录自己的单（写入计划没点名时只写它们）；没有回空。"""
    from pearnly_core.assistant import write_plan

    return write_plan._own_documents(task)[0] if task else set()


def _said(doc):
    """另一张还没写完的，页面那一行照原因说，不写「已入账」。"""
    from pearnly_core.assistant.guide import reasons

    if isinstance(doc, dict) and doc.get("state") == "written" and doc.get("reason") and not doc.get("message"):
        return {**doc, "message": reasons.text(doc["reason"])}
    return doc


@frappe.whitelist()
def entered_questions(task):
    """开始前卡（待录清单）的「已入账」题：同对话里交票那一道（`guide_start.listed_entered`，用户 12-23 两个入口一致）。只读。
    按整份清单问，不看页面加载了几页。任务不在准备中回空。"""
    from pearnly_core.express_operator import guide_start

    doc = tasks._own(task)
    _require(doc.company)
    book = tasks._ledger_id(doc.name)  # 先取：出题途中换了，答的时候认得出（同 :func:`precheck`）
    with _in_task_conversation(doc.company, doc.name):  # 同预检、写入计划：查的是要写进的那一本（D-201）
        return {"questions": guide_start.listed_entered(doc) if doc.status == "preparing" else [], "book": book}


@frappe.whitelist(methods=["POST"])
def answer_entered(task, answers, book=None):
    """记下「已入账」那题的答案（``[{key, value}]``）。按此刻重算的题核：题变了（出题后又多一张录过的）一条不记，回 ``changed``，
    页面换新题。``book``：页面上的题是按哪本账套出的（:func:`entered_questions` 带回的）；之后换了账套的同样回 ``changed``——题的键一样，
    人看到的却是另一本里的单号（D-201 第三轮审查）。旧页面不带，照旧。回 ``{answered}`` 记下几张。"""
    from pearnly_core.assistant.guide import documents
    from pearnly_core.express_operator import guide_start

    answers = frappe.parse_json(answers) if isinstance(answers, str) else answers
    doc = tasks._own(task)
    _require(doc.company)
    if _other_book(doc.name, book):
        return {"answered": 0, "changed": True}
    with _in_task_conversation(doc.company, doc.name):
        questions = guide_start.listed_entered(doc)
    try:
        rows = guide_start.one_by_one(documents.check_answers({"questions": questions}, answers), questions)
    except documents.AnswerError as error:
        if str(error) in documents.STALE_ANSWERS:
            return {"answered": 0, "changed": True}
        frappe.throw(_("Invalid request"))
    chosen = {row["key"][len(guide_start.AGAIN_PREFIX):]: row["value"] for row in rows}
    if chosen:
        tasks.choose_entered(task, chosen)
    return {"answered": len(chosen)}


@frappe.whitelist()
def status(company, doc_ids):
    """CC 重启后恢复出来的任务：这几张单在站点上现在怎样（已入账 / 仍在队列 / 未完成 / 已取消），以站点为准收尾。只读。"""
    _require(company)
    return {"documents": products.status(company, _ids(doc_ids))}


@frappe.whitelist(methods=["POST"])
def resolve(company, doc_id, entered, docnum=""):
    """开始前确认里「结果不明」的单：人在 Express 里核对后标已入账（可填单号）或没有入账（之后可再交）。走产品复核页同一条路。"""
    _require(company)
    return products.resolve(company, str(doc_id or ""), str(entered) in ("1", "true", "True"), str(docnum or "")[:40])


UPLOAD_MAX = UPLOAD_MAX_BYTES
UPLOAD_DEFERRED = "upload.deferred"  # 暂时无法上传，请稍后重试。
GROUPS = shapes.GROUPS


@frappe.whitelist(methods=["POST"])
def intake(company, request_key, task=""):
    """资料区上传一张（multipart 的 file）：产品存成原件并交识别，归到这家公司；产品不收上传时回 unsupported。
    ``task``：在哪个实操任务里传的（Code 版 CC，B1）：先核对是本人这家公司的任务再交识别，收下后在任务上记一行，回包多带
    ``upload``（同 ``task_uploads`` 里的一项），刷新、换设备都看得到这一份。"""
    _require(company)
    if task:
        uploads.check(task, company, request_key)
    incoming = frappe.request.files.get("file") if frappe.request else None
    if not incoming:
        frappe.throw(_("Select a file to upload."))
    # 按块落到磁盘，不读成 bytes（ADR-028 第 2 步）；往下的原件层、识别都按路径 / 按块读
    content = local_file.from_upload(incoming, UPLOAD_MAX, frappe.request)
    if content is None:
        frappe.throw(upload_limits.too_large())
    try:
        result = products.intake(company, incoming.filename, content, str(request_key or ""), task=str(task or ""))
    except Deferred:
        # 原件存放处 / 识别服务一时连不上（甲骨文、Cloud Run）：回一句可重试的话，页面把文件放回输入框，不回 500
        frappe.throw(_(UPLOAD_DEFERRED))
    if task and result.get("accepted"):
        result = {**result, "upload": uploads.record(task, request_key, incoming.filename, len(content), result)}
    return result


@frappe.whitelist()
def task_uploads(name, batches=None):
    """任务里上传过的每一份与此刻的识别状态（只读，B2；形状见 ``shapes.upload_view``）。``batches``：只现读这几份（JSON 列表）。"""
    batches = frappe.parse_json(batches) if isinstance(batches, str) and batches else batches
    if batches is not None and not isinstance(batches, list):
        frappe.throw(_("Invalid request"))
    return uploads.read(name, [str(item) for item in batches] if batches else None)


@frappe.whitelist(methods=["POST"])
def regroup(company, doc_id, group):
    """资料区把一张拖到别的组。"""
    _require(company)
    if group not in GROUPS or not doc_id:
        frappe.throw(_("Invalid request"))
    return products.regroup(company, str(doc_id), str(group))


# 一家公司一个月的待录清单一次最多几张：开始前要在一次请求里逐张判（约 0.012 秒一张），再多会超时。超过照实说，不悄悄截断
SOURCES_MAX = 1000
SOURCES_TOO_MANY = "operator.sources_too_many"


def _other_book(task, book) -> bool:
    """页面上的题是按 ``book`` 那本账套出的，任务的对话此刻换了别的一本。旧页面不带 ``book``，照旧算没换。"""
    return book is not None and str(book) != tasks._ledger_id(str(task or ""))


@frappe.whitelist(methods=["POST"])
def remember(company, answers, task="", book=None):
    """开始卡里答的题只记下（``{doc_id: [{kind, subject, value, label}]}``，写账前置判定同一套记法，`write_precheck.products.remember`），
    不开始写：开始只由用户在对话里一句话下令（写入计划）。``task``：同 :func:`precheck`，在这个任务的对话里记（与出题同一口径）。``book`` 同 :func:`task_answer`：
    换了账套的一条不记，回 ``changed``。"""
    _require(company)
    if task and _other_book(task, book):
        return {"saved": 0, "changed": True}
    answers = frappe.parse_json(answers) if isinstance(answers, str) else answers
    if not isinstance(answers, dict) or not all(isinstance(rows, list) for rows in answers.values()):
        frappe.throw(_("Invalid request"))
    from pearnly_core.write_precheck import products as precheck_products

    with _in_task_conversation(company, task):
        return precheck_products.remember(company, {str(doc_id): rows for doc_id, rows in answers.items() if rows})


LEFT_OUT = "left_out"  # 写入计划跳过原因：用户在对话里说这次不录（`tasks.leave_out`）


def too_many() -> None:
    """这个月的待录单超过一次能判的张数：说清几张、怎么办（开始卡 `guide_start.start` 与写入计划同一句）。"""
    frappe.throw(_(SOURCES_TOO_MANY).format(f"{SOURCES_MAX:,}"))


def source_rows(company, period) -> list:
    """这家公司这个月此刻的全部资料行（产品 ``sources`` 分页取全、按单号去重）；超过 ``SOURCES_MAX`` 照实拒，不悄悄截断。"""
    rows, offset = [], 0
    while True:
        found = products.sources(company, str(period or ""), offset, PAGE_MAX)
        page = [row for row in found.get("documents") or [] if isinstance(row, dict) and row.get("doc_id")]
        rows += page
        following = found.get("next_offset")
        if not page or following is None or int(following) <= offset or len(rows) > SOURCES_MAX:
            break
        offset = int(following)
    if len(rows) > SOURCES_MAX:
        too_many()
    return list({str(row["doc_id"]): row for row in rows}.values())


def waiting(company, period, again, task="", details=None, among=None) -> tuple[list, dict, list]:
    """这家公司这个月此刻该交的全部单（按产品的资料顺序）、各自的分组、去掉的单 ``[{doc_id, reason}]``：资料分页取全，去掉人移到
    「不入账」（skip）的、用户在这段代录对话里说这次不录的（``task`` 的 ``left_out``）、结果不明还没标的、同一张票已写进 Express 的
    （``again`` 里用户说了「再录一次」的照交）。不看页面加载了几页（第 4 项）。写入计划（`assistant.write_plan`）按它定代录这次写哪几张。
    开始前卡上问过「已入账」的（`tasks.entered_choices`）：答不入账的照「已入账」跳过；还没答的不写、也不当跳过，原因 ``held``（待选择）。
    同一张票有两张、或另一张还没写完的（`same_ticket`，D-209）同「已入账」一样问、一样判；``among``：这次真要写的只有这几张时，只在它们之间比。
    ``details``：给一个字典时填进每张单的单号、对方、日期、金额（`described`），写入计划给它自己判定跳过的单补全用。"""
    rows = source_rows(company, period)
    candidates = [str(row["doc_id"]) for row in rows if row.get("group") != "skip"]
    skipped = [{"doc_id": str(row["doc_id"]), "reason": "moved_to_not_entered"} for row in rows if row.get("group") == "skip"]
    if task:
        # 用户在这段代录对话里说这次不录的（`tasks.leave_out`）：照「这次不录」跳过，票本身不动（12-03 拼车 O2）
        left = set(tasks.left_out(frappe._dict(left_out=frappe.db.get_value(
            tasks.DOCTYPE, {"name": str(task), "owner": tasks._user()}, "left_out"))))
        skipped += [{"doc_id": doc_id, "reason": LEFT_OUT} for doc_id in candidates if doc_id in left]
        candidates = [doc_id for doc_id in candidates if doc_id not in left]
        # 这次代录列出过、之后被直写写进账本的：照「同一张票已写进账本」跳过，带单号（不凭空消失，主会话 11-24）
        snapshot = listed.remember(str(task), company, rows)
        for row in listed.gone(company, snapshot, [row["doc_id"] for row in rows]):
            seen = {key: row[key] for key in ("ref", "party") if row.get(key)}  # 计划卡逐张列：单号与对方（快照里记的）
            skipped.append({"doc_id": row["doc_id"], "reason": listed.ENTERED, "docnum": row["docnum"], **seen} if row["state"] == "saved"
                           else {"doc_id": row["doc_id"], "reason": listed.LEFT, "state": row["state"], **seen})
        # 记账到此为止，提交后再判（11-25 回归，main 4eb0b2499：Cowork 代录确定「未完成」）。上面这段会写：快照第一次记进某张单
        # （`listed.remember`）、读不到现状时记一条错误日志（`listed.gone`）；下面的判定是只读的，Cowork 判定开头要结束读快照
        # （`precheck_source.document` → `transaction.snapshot.require_clean`），见到没提交的写就拒（PendingWrites）。
        # 边界放在这里而不是 `remember`：三个记快照的调用方里只有这里记完在同一事务里接着判（资料清单 POST、CC 工具
        # `tools._preparing` 记完就结束，由请求 / 工具收尾提交）。调用方（写入计划 make / 交单 start）进来时没有别的半截写：
        # 交单前写入计划已提交；make 之前至多有对话账套的记存（`ledger.current`，幂等），一起落库无妨。
        frappe.db.commit()
    said = tasks.entered_choices(task) if task else None
    # 只有准备中的任务才出「已入账」题：开始以后换了账套、原来答的不算了的，照「已入账」说，不说「待选择」——没有题可答（D-201）
    choices = said if task and frappe.db.get_value(tasks.DOCTYPE, {"name": str(task), "owner": tasks._user()}, "status") == "preparing" else None
    refused = {doc_id for doc_id, value in (said or {}).items() if value == "skip" and doc_id not in again}
    judged, held = [], set()
    agreed = {*map(str, again or ()), *(doc_id for doc_id, value in (said or {}).items() if value == "again")}
    mates = same_ticket.mates(company, [*candidates, *agreed], agreed) if agreed else None  # 同交单：人同意另写的那几张不算另一张
    for start_at in range(0, len(candidates), BATCH_MAX):
        # 一张单数据读坏只跳过它自己（`isolate`，12-04 真机：一张数量是 abc 的旧单让整批预检失败），原因 read_failed
        found, broken = isolate.each(lambda ids: products.precheck(company, ids, **({"mates": mates} if mates else {})).get("documents") or [],
                                     candidates[start_at:start_at + BATCH_MAX], "operator.precheck")
        for doc_id in broken:
            held.add(doc_id)
            skipped.append({"doc_id": doc_id, "reason": isolate.READ_FAILED})
        judged += [doc for doc in found if isinstance(doc, dict)]
    twice = same_ticket.repeats(company, candidates, again, refused, task, among, {*same_ticket.settled(judged), *held}, lambda: _own(task))
    for doc in same_ticket.marked(judged, twice):
        if doc.get("state") == "blocked" and doc.get("reason") in limits.CODES:
            # 代录录不了、直写能写的（按台号码、收银日汇总）：这次不写，带着原因列进跳过，单子留在原处
            held.add(str(doc.get("doc_id")))
            skipped.append({"doc_id": str(doc.get("doc_id")), "reason": doc["reason"]})
            continue
        unknown = doc.get("state") == "blocked" and doc.get("reason") == tasks.RESULT_UNKNOWN
        written = doc.get("state") == "written" and str(doc.get("doc_id")) not in again
        if not unknown and not written and among is None and str(doc.get("doc_id")) in refused:
            # 答过「不入账」，相同的那张后来又不写了：照人说的不写；点名要写它的（``among``）照写
            held.add(str(doc.get("doc_id")))
            skipped.append({"doc_id": str(doc.get("doc_id")), "reason": LEFT_OUT})
            continue
        if unknown or written:
            held.add(str(doc.get("doc_id")))
            skipped.append({"doc_id": str(doc.get("doc_id")),
                            "reason": "last_write_result_unknown" if unknown
                            else "held" if choices is not None and str(doc.get("doc_id")) not in choices
                            else str(doc.get("reason") or "") or "already_entered",
                            # 已写进账本的是哪张：带那张的单号，结果卡、写入计划照它说（D-24）
                            **({"docnum": str(doc["docnum"])} if written and doc.get("docnum") else {})})
    doc_ids = [doc_id for doc_id in candidates if doc_id not in held]
    groups = {str(row["doc_id"]): str(row.get("group") or row.get("kind") or "") for row in rows
              if str(row["doc_id"]) in doc_ids and (row.get("group") or row.get("kind"))}
    # 每张单的单号、对方、日期、金额（待录清单这一处出）：交给调用方（写入计划按它给所有跳过的单补全，不管跳过原因，12-04 真机），
    # 这里去掉的单也照它带上
    known = described(rows)
    if details is not None:
        details.update(known)
    skipped = [{**known.get(item["doc_id"], {}), **item} for item in skipped]
    return doc_ids, groups, skipped


DESCRIBED = ("ref", "party", "date", "total")


def described(rows) -> dict:
    """待录资料行 → ``{doc_id: {ref, party, date, total}}``（有值的才带）：写入计划卡与复述逐张列跳过的单用的同一份。"""
    return {str(row["doc_id"]): {key: row[key] for key in DESCRIBED if row.get(key) not in (None, "")}
            for row in rows if row.get("doc_id")}


def start(company, doc_ids, computer="", start_at=0, answers=None, task="", groups=None, again=None, admitted=None):
    """:func:`_start`，整段钉在一本账套上（``admitted["book"]``：写入计划复述过的那本；没给取此刻的）：判定、交单途中用户在别处换了
    选择，这一次仍按开始时那本判、写进那本，剩下的再停下问（`book_change`）。撞冲突整笔重来也还是那本。"""
    from pearnly_core.assistant import ledger

    admitted = {} if admitted is None else admitted
    if task and not admitted.get("book"):
        admitted["book"] = tasks._ledger_id(task)
    with ledger.held(task, admitted.get("book")):
        return _start(company, doc_ids, computer, start_at, answers, task, groups, again, admitted)


def _start(company, doc_ids, computer, start_at, answers, task, groups, again, admitted):
    """建一批（不是页面接口：用户 11-10 定代录由用户在对话里一句话下令开始，页面不能直接开始；代录任务只经写入计划
    `hand_in`，测试锁住不是 whitelist）。``answers``：预检里人定的（``{doc_id: [{kind, subject, value, label}]}``），产品先记下再交代录。
    ``task``：服务端的任务号（``tasks``，批次号就用它，CC 本机进度按它对上），交单结论写进任务、状态转等电脑空闲；``groups``：各张的
    资料分组（汇报用）。``again``：用户说了「再录一次」的单（同一张票已写进 Express 的默认跳过，用户 11-09 定；产品交单时按
    ``batch["again"]`` 放行，别的照样跳过）。有 ``task`` 时交哪些单由服务端按完整待录清单定，只交 ``doc_ids`` 里也有的。
    ``admitted``：:func:`hand_in` 撞冲突整笔重来时跨次留着的字典——产品交单逐张自己提交，重来时那几张已在写账队列、不在待录清单里了，
    认上一次放行的，不当成「不在任务里」。"""
    if task:
        admitted.setdefault("book", tasks._ledger_id(str(task)))  # 答案与「再写一次」是对哪一本答的：最先取，撞冲突重来也沿用
    _require(company)
    doc_ids = _ids(doc_ids, SOURCES_MAX)
    answers = frappe.parse_json(answers) if isinstance(answers, str) else (answers or {})
    groups = frappe.parse_json(groups) if isinstance(groups, str) else (groups or {})
    again = frappe.parse_json(again) if isinstance(again, str) and again else (again or [])
    if not isinstance(answers, dict) or not isinstance(groups, dict) or not isinstance(again, list):
        frappe.throw(_("Invalid request"))
    left: list = []   # 有任务时要交而没交的 ``[{doc_id, reason}]``
    if task:
        # 「还在准备中」、月份、失效都用加锁读判（11-28 B ②）：写入计划在 CC 的事务里调这里，读视图早已建立，普通读是旧状态；
        # 加锁读整份（连单据行）拿别人刚提交的状态并锁住任务行，两路同时交单只有一路交得出去
        locked = frappe.get_doc(tasks.DOCTYPE, tasks._own_name(task, for_update=True), for_update=True)
        found = {**tasks.view(locked), "expired": tasks.expired(locked)}
        if locked.company != company:
            frappe.throw(_("Invalid request"))
        if found.get("expired"):
            frappe.throw(_(tasks.EXPIRED))  # 已失效的任务不交单（B04）：写入计划的「写入」照这句告诉用户另开一个
        if locked.status != "preparing":
            # 交过一次的任务（11-30 云端真机：第一次有一张没录成，补答后再点「写入」一律「请求无效」、写账件建不出来）：
            # 按单分流——没录成的在任务里带着答案重交（同任务内作答 / 重试），在排 / 在录 / 已入账 / 结果不明 / 不在任务里的跳过并给原因
            # 不在任务里、此刻仍在待录清单里的（开始前说过不录、后来同意现在录的，12-03）：作为新行交进同一任务
            if tasks.stopped_since(locked, admitted.setdefault("passed", {"at": admitted["since"], "sent": set(), "idle": set()} if admitted.get("since") else {})):  # 交到一半用户点了停止：不再交
                results, skipped = tasks.told(tasks._closed(locked), doc_ids)
                return {"batch": locked.name, "results": results, "skipped": skipped, **({} if results else {"status": NOTHING_HANDED_IN})}
            known = {row.doc_id for row in locked.get("documents") or []}
            before = admitted.get("queued")
            if before is None:
                admitted["queued"] = [row.doc_id for row in locked.get("documents") or [] if row.state in tasks.OPEN_STATES]
            outside = [doc_id for doc_id in doc_ids if doc_id not in known]
            fresh, fresh_groups = [], {}
            if outside:
                # 只认此刻仍在这家这个月的待录清单里（资料行，不判写账前置）：能不能写、这次不录、列出后被写掉的，写入计划已按
                # 任务判过。不走 waiting：它要记快照并提交（会放掉上面锁住的任务行），还会预检整份待录清单——清单里别的单读坏了
                # 会让这一张也开始不了（12-04 真机：另一张数量是 abc 的销售单，补录的那张「工具执行失败」）
                rows = {str(row["doc_id"]): row for row in source_rows(company, found["period"]) if row.get("group") != "skip"}
                passed = admitted.setdefault("groups", {})
                passed.update({doc_id: str(rows[doc_id].get("group") or rows[doc_id].get("kind") or "")
                               for doc_id in outside if doc_id in rows})
                fresh = [doc_id for doc_id in outside if doc_id in passed]
                fresh_groups = {doc_id: passed[doc_id] for doc_id in fresh if passed[doc_id]}
            results, skipped = tasks.rehand(locked, doc_ids, answers, again, fresh=fresh, groups=fresh_groups, book=admitted["book"], passed=admitted["passed"])
            if before is not None:
                # 重来的这一遍：第一遍已排进队列的，任务里可能已被后台收尾改成排队，被当成「早就在排」跳过——是这一次交的，算已交
                mine = [item for item in skipped if item["reason"] == tasks.ALREADY_QUEUED and item["doc_id"] not in before]
                results = [*results, *({"doc_id": item["doc_id"], "status": "queued"} for item in mine)]
                skipped = [item for item in skipped if item not in mine]
            return {"batch": locked.name, "results": results, "skipped": skipped,
                    **({} if results else {"status": NOTHING_HANDED_IN})}
        admitted.setdefault("since", tasks.now_datetime())  # 之后点的停止都是对这一次的（`tasks.attach`）
        # 交哪些单由服务端按这家公司这个月的完整待录清单定（第 4 项，主会话 11-10：页面只交已加载的那几页，第 51 张起漏掉）；
        # 写入计划给的单是这份清单里用户同意写的那几张（`hand_in`），清单外的不交
        wanted = list(dict.fromkeys(doc_ids))
        if "first" not in admitted:
            admitted["first"] = waiting(company, found["period"], [str(doc_id) for doc_id in again], task=task, among=set(wanted))
        doc_ids, server_groups, listed = admitted["first"]
        doc_ids = [doc_id for doc_id in doc_ids if doc_id in set(wanted)]
        admitted.setdefault("groups", {}).update({doc_id: server_groups.get(doc_id) or "" for doc_id in doc_ids})
        # 要交而没交的按清单给的原因（结果不明 / 已入账）说，其余是「不在待录清单里」；交了几张时也带上（12-14 拼车补验 P4：
        # 原来只有一张都没交时才回，结果卡上这几张只写「已跳过」）
        said = {str(item.get("doc_id")): item for item in listed}
        left = [{"doc_id": doc_id, "reason": str(said.get(doc_id, {}).get("reason") or "") or NOT_WAITING,
                 **({"docnum": said[doc_id]["docnum"]} if said.get(doc_id, {}).get("docnum") else {})}
                for doc_id in wanted if doc_id not in doc_ids]
        if not doc_ids:
            # 一张都不在待录清单里：不建空批次
            return {"batch": str(task), "results": [], "status": NOTHING_HANDED_IN, "skipped": left}
        groups = {**server_groups, **{key: value for key, value in groups.items() if key in server_groups}}
    mates = same_ticket.mates(company, doc_ids, again) if task else {}
    batch = {"id": str(task) if task else uuid.uuid4().hex[:12], "total": len(doc_ids), "start_at": float(start_at or 0),
             "again": [str(doc_id) for doc_id in again if str(doc_id) in doc_ids],
             # 任务号：产品按任务会话的本对话账套写（A 线 11-12）
             "task": str(task or ""), **({"book": admitted["book"]} if task else {}), **({"mates": mates} if mates else {})}
    now, later = tasks.first_batch(doc_ids) if task else (doc_ids, [])
    if later:
        # 一次请求里只交前一批，其余记成排队、由后台接着交（`tasks.HANDING_IN`）
        tasks.hold(str(task), later, answers, batch["again"], admitted["book"])
    resumed = bool(admitted.get("submitting"))
    admitted["submitting"] = True
    results = admitted.get("results")
    if results is None and task:
        frappe.db.commit()  # 上面逐张预检建了读快照：结束它，才读得到这几秒里点的停止
    if results is None and task and tasks.stopped_after(task, admitted["since"]):
        # 还没交、或上一遍交到一半撞冲突时已经点了停止：不再交；上一遍交上的由 `tasks.attach` 一起撤
        results = admitted["results"] = [{"doc_id": doc_id, "status": "queued"} for doc_id in now]
    if results is None:
        if task:
            in_turn.watch(task, admitted["since"])
        results = products.submit(company, now, batch, str(computer or ""), answers)
        if resumed:
            # 上一次交到一半撞上冲突：已有一件的就是那一次交进去的，照「已交」记，不记成没录成
            results = [{**item, "status": "queued"} if item.get("status") in tasks.ALREADY else item for item in results]
        frappe.db.commit()  # 交单到此落定：下面记任务撞冲突重来时只重记任务，不再交一次
        admitted["results"] = results
    missed = [str(item.get("doc_id")) for item in results if item.get("status") == tasks.HANDING_IN]  # 同一家公司别处正在交，没轮到（`in_turn`）
    if missed:
        tasks.hold(str(task), missed, answers, batch["again"], admitted["book"])
    # 产品入队时钉的那台（:func:`products.submit` 的回执带 ``computer``）：记在任务上，之后重交、作答仍交回它（12-22）
    computer = tasks.computer_of(results) or str(computer or "")
    results = [*results, *({"doc_id": doc_id, "status": tasks.HANDING_IN, "reason": ""} for doc_id in later)]
    if task:
        stuck = [str(item.get("doc_id")) for item in results if item.get("status") == tasks.WAITING_FOR_CC]
        if set(stuck) & set(batch["again"]):
            tasks.hold(str(task), stuck, None, batch["again"], admitted["book"])
        seen = tasks.attach(task, results, groups, computer, site_time.at(start_at) if float(start_at or 0) else None,
                            again=batch["again"], ledger=str(admitted.get("book") or ""), since=admitted["since"])
        if tasks.stopped_after(task, admitted["since"]):  # 交的途中点了停止：逐张照任务里此刻的样子说，不说已交
            results, rest = tasks.told(seen, doc_ids)
            left += rest
            if not results:
                return {"batch": batch["id"], "results": [], "status": NOTHING_HANDED_IN, "skipped": left}
        elif later or missed:
            tasks.hand_on(str(task), len(later) + len(missed))
    return {"batch": batch["id"], "results": results, **({"skipped": left} if left else {})}


NOTHING_HANDED_IN = "nothing_handed_in"  # 这次一张都没交出去（结构化，不再是笼统的「请求无效」）：原因逐张在 skipped 里
NOT_WAITING = "not_waiting"  # 不在这家这个月的待录清单里（期间被移到不入账、已被别处写掉等）


def hand_in(company, task, doc_ids, again=None, answers=None, book=None, since=None) -> dict:
    """``since``：用户点「写入」、开始核对的时刻，之后点的停止都算（不给按进来的时刻）。
    写入计划开始（`assistant.write_plan.start`）：把用户同意写的单交给这个代录任务（同 `start` 的任务路径）。``answers``：
    计划复述过、用户同意的预选值（``{doc_id: [{kind, subject, value, label, remember}]}``，`write_plan.agreed_answers`），
    产品当作人定的记下再交；``ledger``：计划复述过的账套，照它写（D-211）（11-30：只预选、没点过的行物料 / 付款，ERP 收单记录开录时判「未定」整张不交）。
    产品交单途中会提交、放掉任务行锁，后台收尾（`tasks.settle`）恰好也在存同一条任务就撞冲突：同重试 / 继续 / 作答一样整笔重来
    （:func:`_fresh`，12-23）；已交进写账队列的不会再交出第二件（产品回 already_queued），这几张照样算已交。``book``：写入计划核过的那本账套（照它写，答案与「再写一次」也是对它答的，D-211），不给按此刻的。"""
    return _hand_back(task, start, company, list(doc_ids), task=task, again=list(again or ()), answers=dict(answers or {}), admitted={**({} if book is None else {"book": str(book)}), **({"since": since} if since else {})})


# ── 实操任务（服务端记录，``tasks``）：只给本人看、改 ─────────────────────────────────────────────
@frappe.whitelist()
def task_list(start=0, limit=50):
    return tasks.listing(int(start or 0), int(limit or 50))


@frappe.whitelist()
def task_attention():
    """CC「待处理」里的代录一组与它的数（``tasks.attention``：按单据去重）。"""
    return tasks.attention()


@frappe.whitelist()
def task_get(name):
    return tasks.read(name)


@frappe.whitelist(methods=["POST"])
def task_create(company, period, company_title=""):
    _require(company)
    return tasks.create(company, period, company_title)


@frappe.whitelist(methods=["POST"])
def task_update(name, title=None, starred=None, company=None, company_title=None, period=None):
    if company is not None:
        _require(company)
    return _fresh(tasks.update, name, title=title, starred=starred, company=company, company_title=company_title, period=period)


@frappe.whitelist(methods=["POST"])
def task_delete(name):
    return tasks.delete(name)


@frappe.whitelist(methods=["POST"])
def task_running(name):
    return _fresh(tasks.mark_running, name)


@frappe.whitelist(methods=["POST"])
def task_settle(name):
    return _fresh(tasks.settle, name)


# ── 任务里的对话与选项（对话框甲）────────────────────────────────────────────────────────────────
@frappe.whitelist(methods=["POST"])
def task_thread(name):
    """这个任务的对话（第一次打字发问时建）；回会话编号，页面照对话页那一套收发。"""
    return tasks.thread(name)


@frappe.whitelist(methods=["POST"])
def task_answer(name, doc_id, answers, book=None):
    """录到中途停下等人选的那一张：点了选项（``[{kind, subject, value, label}]``），产品记下后交回这个任务接着录。不调模型。
    单张「重试」走同一条路，``answers`` 为空列表。``book``：题是按哪本账套出的（:func:`precheck` 带回的），之后换了的不收、回 ``changed``，
    页面按此刻那一本重新出题（D-201）；旧页面不带，照旧。"""
    answers = frappe.parse_json(answers) if isinstance(answers, str) else answers
    if not isinstance(answers, list):
        frappe.throw(_("Invalid request"))
    if answers and _other_book(name, book):
        return {"changed": True}
    return _hand_back(name, tasks.answer, name, str(doc_id or ""), answers, book, passed={})


@frappe.whitelist(methods=["POST"])
def task_answer_many(name, answers, book=None):
    """同一题合成一张卡后的一次作答：``{单据: [{kind, subject, value, label}]}``，几张一起交回这个任务。不调模型。``book`` 同 :func:`task_answer`。"""
    answers = frappe.parse_json(answers) if isinstance(answers, str) else answers
    if not isinstance(answers, dict) or len(answers) > SOURCES_MAX or any(not isinstance(v, list) for v in answers.values()):
        frappe.throw(_("Invalid request"))
    if any(answers.values()) and _other_book(name, book):
        return {"changed": True}
    return _hand_back(name, tasks.answer_many, name, {str(k): v for k, v in answers.items()}, book, passed={})


@frappe.whitelist(methods=["POST"])
def task_resume(name):
    """整批停下以后的「继续」：因整批停而没录成的单按原批次号交回原来那台电脑。"""
    return _hand_back(name, tasks.resume, name, passed={})


@frappe.whitelist(methods=["POST"])
def task_controls(name):
    """执行的那台电脑的 CC 页面取走对话里交代的跳过 / 重做（取走即清空）。"""
    return {"controls": _fresh(tasks.take_controls, name)}
