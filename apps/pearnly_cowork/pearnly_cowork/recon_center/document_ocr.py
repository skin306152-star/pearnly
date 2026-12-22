"""对账三类文档（银行账单 / 总账 / 销项税报告）要模型读时：扫描件、照片、要模型兜底的 PDF。

用户 2026-09-29（经「语料盘点与压测准备」窗口转达）：「旧项目能用，这里就要能用」—— 扫描 PDF 与手机照片原来一律读不出。

按旧线上实际在跑的路迁：2026-09-05 22:19 起旧线上把银行 / 总账 / 税报切到**企业档**（旧仓 ``docs/deployment/MIGRATION_STATUS.md``）：
Google Document AI 读字（每页约 0.05 泰铢），银行与总账先按版面坐标在本地拼行，余额链算得平就直接用、不调大模型；
算不平（以及税报，它没有本地拼行器）才逐页让 3.8 LOW 看原图 + 识别原文按冻结契约抽取。见 ``ocr.enterprise``。
用户 2026-09-29 选定「迁企业档 Document AI」。

执行：每份文件一个持久识别任务（Pearnly OCR Work，kind ``cowork.recon_document``），在识别工作进程里跑，与录入 / 销项税核查
相同的冻结配置、限流、超时让出；服务商调用记在 Work 的检查点，重跑不重复付费。原来这条模型路直接在对账后台任务里调，
服务商层要求在 Work 里（``ocr.durable_work_required``），需要模型的文件整单失败（2026-09-29 读代码发现，带文字层的收入总账 PDF 也中）。

计费：读出行的文件按页扣（与录入发票同价、同档位；旧线上对账同样按页扣），参考号固定为 Work 名，重试只补记账不重复扣；读不出不扣。
"""
import functools
import hashlib
import json
import threading
import time
from contextlib import nullcontext

import frappe
from frappe import _
from pearnly_core import billing_client, ocr
from pearnly_core.execution import pages as core_pages, pool as core_pool, reasons
from pearnly_core.execution import work as core_work
from pearnly_core.execution.errors import Deferred, QueueFull
from pearnly_core.execution import state as pearnly_state

from pearnly_cowork.files.service import inspect_content
from pearnly_cowork.recon_center import progress, waiting
from pearnly_cowork.ocr import recon_reading
from pearnly_cowork.ocr.remote import contract, forward
from pearnly_cowork.ocr.engine.errors import ContentError
from pearnly_cowork.ocr.enterprise import pipeline as enterprise
from pearnly_cowork.ocr.execution import service as intake, settings as ocr_settings, work_guard
from pearnly_cowork.ocr.execution.access import WORK
from pearnly_cowork.ocr.inputs_runtime.source import PageSource
from pearnly_cowork.ocr.providers.core import build_client

KIND = "cowork.recon_document"
RESULT = KIND + ":result"
BILLED = KIND + ":billed"
BILLING_SENT = KIND + ":billing_sent"
TERMINAL = ("succeeded", "failed", "cancelled", "uncertain")
# 让出前最多跑的时间：一次抽取最长 180 秒、等名额最多 60 秒、结果不明再重发一次，最坏 2 ×（60 + 180）= 480 秒；读字
# 3 ×（60 + 90）= 450 秒。90 + 480 = 570 仍在识别任务 600 秒的硬上限内 —— 原来 200 秒会越过上限，调用中途被杀、留下
# 「started」，续跑整份作废（2026-09-30 压测第 18 轮）。
YIELD_SECONDS = 90
WAIT_SECONDS = 25 * 60
# 到了 WAIT_SECONDS 还在读、但最近 PROGRESS_WINDOW 内还有页读完（名额挤、排着队，不是卡住）：接着等，最多
# WAIT_LIMIT（2026-09-30 压测 B02：29 页读到 23 页时 25 分钟到了，整套失败、已付的钱白付）。后台任务时限
# （jobs.TIMEOUTS）与页面等待（62 分钟）都在它之上。
PROGRESS_WINDOW = 5 * 60
PROGRESS_CHECK_SECONDS = 60
WAIT_LIMIT = 50 * 60
# 还在排队、一次调用都没做（前面排着别家的大批照片）的时间不算进上面两个时限，另算：最多排这么久
# （2026-09-30 压测 rH B08-01：2 页的 PDF 排在近 100 张照片后面，25 分钟到了还没开始读，整套失败）。
QUEUE_LIMIT = 90 * 60
IDENTITY = ("backend", "project", "location", "credentials_path")


# ── 发起与等待（在对账后台任务里）────────────────────────────────────────────


def submit(recon_job, side, file_name, filename, content, document_type, user):
    """建一个识别任务；文件不是 PDF / 图片返回 None。余额不足直接提示（不排一个注定顺延的任务）。

    这份已经交过（等识别的对账每轮从头跑、被杀续跑、预先提交过的照片）就直接用那一份：不再查余额（读完扣过费的余额
    不能拿来再判一次）、不再按当前设置重新冻结（设置变了会被当成「同一参考号换了内容」拒掉）。"""
    if document_type not in enterprise.CATEGORIES:
        return None
    reference = f"{recon_job}:{side}:{document_type}"
    existing = core_work.name_for(KIND, reference)
    if frappe.db.exists(WORK, existing):
        _progress(file_name, work=existing)
        return existing
    try:
        info = inspect_content(filename, content)
    except frappe.ValidationError:
        frappe.clear_last_message()
        frappe.throw(_("reconciliation.document_unreadable"))
    if info["kind"] not in ("pdf", "image"):
        return None
    frozen = ocr_settings.snapshot()
    arguments = {"recon_job": recon_job, "file": file_name, "filename": filename, "pages": int(info["page_count"]),
                 "sha256": info["sha256"], "document_type": document_type, "settings": frozen}
    try:
        waiting.balance(lambda: intake.balance(int(info["page_count"]), frozen["billing_tier"]), reference)
        from pearnly_cowork.recon_center import admission

        def create():
            with work_guard.work_creation():
                return core_work.submit(KIND, reference, arguments, user)
        name = admission.when_room(create, key=reference)
        _progress(file_name, work=name)
        return name
    except (Deferred, QueueFull) as error:
        # 与销项税核查读发票同一口径：余额不足、查不到余额、识别繁忙分开说。
        reason = getattr(error, "reason", "")
        frappe.throw(_("reconciliation.balance_insufficient") if reason == "insufficient_balance"
                     else _("vat_check.balance_unavailable") if reason == "lookup_error"
                     else _("reconciliation.recognition_busy"))


# 等到时限时识别已经读完（结果已存、只差扣费收尾）就再等这么久，不在这时判超时：否则识别刚扣完费、对账却判了失败，
# 客户付了钱拿不到结果（2026-09-29 压测 BAY-CA-03：对账 25 分钟判超时的同一分钟，识别读完扣了 12 页）。
FINISHING_GRACE_SECONDS = 120


def wait(name):
    """等这一份读完：成功回旧线上管线的结果形状（``pages`` + ``_needs_review``），读不出回 None。

    还没读完时不在这里守着（``waiting``）：对账后台任务这一轮先结束、交还进程，识别有结论或到了时限再接着跑；时限照旧：
    排队的时间不算（最多 ``QUEUE_LIMIT``），开始读后 ``WAIT_SECONDS``，到时已读完只差收尾再给 ``FINISHING_GRACE_SECONDS``，
    最近 ``PROGRESS_WINDOW`` 内还有页读完就一分钟一分钟地延，最多 ``WAIT_LIMIT``。"""
    def evaluate(clock, now):
        frappe.db.commit()  # 结束读快照，读到 Work 的最新状态
        row = frappe.db.get_value(WORK, name, ["status", "last_code"], as_dict=True)
        if row and row.status in TERMINAL:
            if row.last_code == reasons.UNAVAILABLE:
                frappe.throw(reasons.text(reasons.UNAVAILABLE))  # 识别服务停了（12-22）：不说成文件读不了
            return row
        if row and row.status == "deferred" and row.last_code == "insufficient_balance":
            frappe.throw(_("reconciliation.balance_insufficient"))
        calls = core_work.call_progress([name]).get(name) or {}
        entered = clock.setdefault("entered", now)
        if clock.get("started") is None:
            if calls.get("since_first") is not None:
                # 开始读了：从这一刻起算读取时限（在这之前就开始读的——预先提交的照片——从开始等它算起）
                clock["started"] = max(entered, now - calls["since_first"])
            elif row and row.status not in ("queued", "deferred"):
                clock["started"] = now
            elif now - entered > QUEUE_LIMIT:
                frappe.throw(_("reconciliation.recognition_busy"))
            else:
                raise waiting.Pending([name], due=entered + QUEUE_LIMIT, start=True)
            clock["deadline"] = clock["started"] + WAIT_SECONDS
        if now > clock["deadline"]:
            last = clock["started"] if calls.get("since_done") is None else max(clock["started"],
                                                                                  now - calls["since_done"])
            if not clock.get("extended") and core_work.saved_checkpoint(name, RESULT) is not None:
                clock["extended"] = True
                clock["deadline"] = now + FINISHING_GRACE_SECONDS
            elif now - last <= PROGRESS_WINDOW and now - clock["started"] < WAIT_LIMIT:
                clock["deadline"] = now + PROGRESS_CHECK_SECONDS  # 还在一页一页读完：再看一分钟
            else:
                frappe.throw(_("reconciliation.recognition_timeout"))
        raise waiting.Pending([name], due=clock["deadline"])

    row = waiting.settle(f"document:{name}", evaluate)
    if row.status != "succeeded":
        return None
    saved = core_work.saved_checkpoint(name, RESULT) or {}
    return (saved.get("body") or {}).get("legacy")


def _progress(file, **values):
    """看板进度只作展示（只往前走，见 ``progress.advance``）：缓存写失败不影响识别本身。"""
    try:
        progress.advance(file, **values)
    except Exception:
        frappe.log_error(title="cowork recon progress", message=frappe.get_traceback())


def _finished(recon_job, file, filename, pages, legacy):
    """整份读完：本地拼行一次出来的（没逐页抽取）这里补上每页的「刚读出」。"""
    if legacy is None:
        _progress(file, state="failed")
        return
    _progress(file, read=int(pages), done=int(pages), state="done")
    try:
        for item in progress.legacy_summaries(legacy, filename)[-progress.LATEST:]:
            progress.latest(recon_job, item)
    except Exception:
        frappe.log_error(title="cowork recon progress", message=frappe.get_traceback())


def completed_calls(name):
    """这份识别已经做完了几次调用（读字的块、抽取的页）：检查点里记成 done 的个数。"""
    return core_work.done_calls([name])[name]


def reader(recon_job, side, file_name, user):
    """给对账读取层的模型接缝：``(document_type, content, filename) → 管线结果 / None``。

    这份文件在这个对账号下已经有识别任务（照片预先提交过，或答了预设问题后用原文件重跑）就直接等它、取它存的结果，
    不再提交：重跑的人可能不是当初上传的人，按原参数再提交会被当成「同一参考号换了内容」拒掉，也不该再过一次余额与名额。"""
    def read(document_type, content, filename):
        name = core_work.name_for(KIND, f"{recon_job}:{side}:{document_type}")
        if frappe.db.exists(WORK, name):
            _progress(file_name, work=name)
        else:
            name = submit(recon_job, side, file_name, filename, content, document_type, user)
        return wait(name) if name else None
    return read


# ── Work 里跑：逐页取字 → 读成行 → 存结果 → 扣费 ──────────────────────────────


def _rows_found(legacy):
    return any((page.get("document") or {}).get("entries") for page in (legacy or {}).get("pages") or [])


def _read_remote(content, filename, pages, frozen, document_type, recon_job, file, stored=None):
    """在 Cloud Run 上读（ADR-015）：同一份读法（ocr.recon_reading）；看板进度由事件回调，时机与本机执行相同。
    发出前、收到后各看一次对账是否已结束（云上读的过程中不能打断，读完不扣费）。原件在原件桶里（``stored`` =
    (桶, 对象名, 版本号, sha256)）只交引用，Cloud Run 按版本号读、核对 sha256。"""
    if recon_job and _recon_closed(recon_job, file):
        raise ReconClosed()
    _progress(file, state="reading")
    on_read, on_extracted, on_unread = _board(recon_job, file, filename, {"read": 0, "done": 0})
    original = (contract.original(object=stored[1], generation=stored[2], sha256=stored[3])
                if stored else None)
    legacy = forward.send_document(work_name=frappe.flags.get("pearnly_ocr_work"), filename=filename, content=content,
        original=original,
        page_count=int(pages), document_type=document_type, frozen=frozen,
        regions=frappe.conf.get("pearnly_document_ai_regions"), yield_seconds=YIELD_SECONDS, on_read=on_read,
        on_extracted=on_extracted, on_unread=on_unread)
    if recon_job and _recon_closed(recon_job, file):
        raise ReconClosed()
    return legacy


def _board(recon_job, file, filename, counted):
    """Cloud Run 读的过程中的事件 → 看板进度（读完几页 / 一页抽完的「刚读出」/ 一页读不出），与本机执行同一时机。
    按行等回复时随事件调用；任务派发时由进度回调调用（``remote_progress``），``counted`` 是这次派发累计到的数。"""
    def on_read(pages_read):
        counted["read"] = counted.get("read", 0) + pages_read
        _progress(file, read=counted["read"], state="reading")

    def on_extracted(page, text):
        counted["done"] = counted.get("done", 0) + 1
        _progress(file, done=counted["done"])
        try:
            document = json.loads(text or "{}")
        except (TypeError, ValueError):
            document = None
        progress.latest(recon_job, progress.page_summary(document, filename, page, amounts=False))

    return on_read, on_extracted, lambda page: progress.unread(file, page)


def remote_progress(arguments, events, state, user=None):
    """任务派发（``ocr.remote.callback``）送来的进度事件：与按行等回复时同样更新看板（hooks ``cowork_remote_progress``）。
    ``state`` 由回调按派发号保存，累计读完的页数 / 抽完的页数接着上一批往下数。"""
    on_read, on_extracted, on_unread = _board(arguments.get("recon_job"), arguments.get("file"),
                                              arguments.get("filename") or "", state)
    for event in events:
        kind = event.get("event")
        if kind == "read":
            on_read(int(event.get("pages") or 1))
        elif kind == "extracted" and not event.get("reread"):
            on_extracted(int(event.get("page") or 0), event.get("text") or "")
        elif kind == "unread":
            on_unread(int(event.get("page") or 0))


# 读法在 reading（纯，Cloud Run 上用同一份）；保留原名给本域与测试。
read_file = recon_reading.read_document
_mime = recon_reading.image_mime


class ReconClosed(Exception):
    """对账已经结束（失败或完成），这份识别结果不会再被用到。"""


def _recon_closed(recon_job, file=None):
    """对账已结束：状态缓存写着失败 / 完成，或者它存的源文件已经删了（对账结束时一定删；部署、清缓存会清掉状态缓存，
    只看缓存会把已结束的对账当成还在等），或者对账后台任务本身已经没了（部署 / 重启时被杀、判为弃置：源文件还在、
    状态缓存也被清了，识别却还在一页页付费读，没人用；2026-09-30 测试机重载打断压测 rI）。"""
    job = pearnly_state.store().get_value(f"cowork:recon-job:{recon_job}") or {}
    if job.get("state") in ("failed", "done") or bool(file and not frappe.db.exists("File", file)):
        return True
    from pearnly_cowork.recon_center import jobs

    try:
        # 被杀的对账先续跑（续上了这份识别照读，结果留给续跑的那个对账）；续不了才算结束。几份识别同时发现时只有一份
        # 抢到续跑的锁，其余的再看一眼后台任务：已被别人续上（又在排队 / 在跑）就照读，不能当成结束把自己取消了。
        return (jobs._job_ended(recon_job) and jobs.resume_if_abandoned(recon_job) != jobs.RESUMED
                and jobs._job_ended(recon_job))
    except Exception:
        return False  # 队列一时查不到：不下结论，照常读


def reading_slot():
    """本机读：开了多线程时每个进程同时最多 ``local_slots()`` 份（渲染与整理吃内存，见 ``pearnly_core.execution.pool.local_slot``）。
    交给 Cloud Run 的不占这个名额（ADR-015，与录入发票同一口径）：原来对账文档与销项税核查的发票连发往 Cloud Run 的也占着它，
    生产 4 个识别进程 × 每个 1 个名额 = 全平台同时只能有 4 份对账文件在云上读，三租户压测时对账识别卡在每分钟约 10 份，
    Cloud Run 空着 160 个并发（2026-10-01）。"""
    from pearnly_core.claude_ocr import client as claude_ocr

    return nullcontext() if forward.settings() and not claude_ocr.uses_claude() else core_pool.local_slot()


def _read_claude(content, filename, pages, frozen, document_type, recon_job=None, file=None, stored=None):
    """本租户选了 Claude 识别（ADR-022）：逐页交 Claude，不调 Document AI / Gemini、不交 Cloud Run。原件存在甲骨文
    （``stored`` = (对象名, sha256)，原件层 ADR-024）就按页号交甲骨文自己读、渲染，原件字节不经过这台；否则在本机逐页渲染。
    每页调用前同样看对账是否已结束、到时限让出；每页结果存检查点，续跑不重复付费。"""
    from pearnly_core.claude_ocr import client as claude_ocr
    from pearnly_cowork.ocr.execution import claude_documents

    started = time.monotonic()
    counted, lock = {"done": 0}, threading.Lock()
    _progress(file, state="reading")

    def read_page(kind, image, mime, number):
        frappe.db.commit()
        if recon_job and _recon_closed(recon_job, file):
            raise ReconClosed()
        if time.monotonic() - started > YIELD_SECONDS:
            raise Deferred("progress_yield", 1)
        outcome = (claude_ocr.read_original(kind, *stored, page=number) if stored
                   else claude_ocr.read(kind, [(image, mime)]))
        with lock:
            counted["done"] += 1
            done = counted["done"]
        _progress(file, read=done, done=done, state="reading")
        progress.latest(recon_job, progress.page_summary(outcome.get("read"), filename, number, amounts=False))
        return outcome

    map_pages = core_pages.mapper() if int(pages) > 1 else None
    if stored:
        return claude_documents.read_document(claude_documents.Numbered(pages), document_type, read_page,
                                              map_pages=map_pages)
    environment = frozen["environment"]
    with PageSource(content, filename, expected_page_count=int(pages), enable_text_path=False,
                    image_max_long_edge=int(environment.get("OCR_IMG_MAX_LONG_EDGE", "2400")),
                    orient=ocr.orient) as source:
        return claude_documents.read_document(source, document_type, read_page, map_pages=map_pages)


def _read(content, filename, pages, frozen, document_type, recon_job=None, file=None, stored=None):
    """``stored``：原件在原件层时的引用（``storage.stored``）——甲骨文 (对象名, sha256) 或谷歌存储 (桶, 对象名, 版本号, sha256)，
    这时 ``content`` 为 None，由存放那边自己读。"""
    from pearnly_core.claude_ocr import client as claude_ocr

    if claude_ocr.uses_claude():
        return _read_claude(content, filename, pages, frozen, document_type, recon_job, file, stored=stored)
    environment = frozen["environment"]
    if forward.settings():
        return _read_remote(content, filename, pages, frozen, document_type, recon_job, file, stored=stored)
    client = build_client(environment, core_identity={key: frozen["target"][key] for key in IDENTITY})
    started = time.monotonic()

    def guarded(callback):
        def invoke(*args, **kwargs):
            # 每次付费调用前结束读快照；超过时限就让出，重跑时已完成的调用从检查点取回。对账已经结束就不再调用
            # （2026-09-29 压测 BAY-CA-03：对账判失败后识别任务还在读、占名额）。
            frappe.db.commit()
            if recon_job and _recon_closed(recon_job, file):
                raise ReconClosed()
            if time.monotonic() - started > YIELD_SECONDS:
                raise Deferred("progress_yield", 1)
            return callback(*args, **kwargs)
        return invoke

    _progress(file, state="reading")  # 识别一开始就算读取中（状态只往前走，让出续跑时不退回排队）
    # 看板进度（``progress``）：这次运行里从 0 数起（续跑时已完成的调用从检查点取回、照样经过这里），写进去取较大的。
    counted = {"read": 0, "done": 0}

    def reading(callback):
        def invoke(*args, **kwargs):
            result = callback(*args, **kwargs)
            counted["read"] += int(kwargs.get("expected_pages") or 1)
            _progress(file, read=counted["read"], state="reading")
            return result
        return invoke

    def extracting(callback):
        def invoke(request, *args, **kwargs):
            try:
                response = callback(request, *args, **kwargs)
            except ContentError as error:
                if error.code == enterprise.UNREAD_PAGE:
                    progress.unread(file, getattr(request, "page_number", 0))
                raise
            if getattr(request, "stage", "") == enterprise.REREAD_STAGE:
                return response  # 自核没过、这页再读一次：看板不重复记页数、不再报一次「刚读出」
            counted["done"] += 1
            _progress(file, done=counted["done"])
            try:
                document = json.loads(response.text or "{}")
            except (TypeError, ValueError):
                document = None
            progress.latest(recon_job, progress.page_summary(document, filename, getattr(request, "page_number", 0),
                                                             amounts=False))
            return response
        return invoke

    is_pdf = filename.lower().endswith(".pdf")
    with PageSource(content, filename, expected_page_count=int(pages), enable_text_path=False,
                    image_max_long_edge=int(environment.get("OCR_IMG_MAX_LONG_EDGE", "2400")),
                    orient=ocr.orient) as source:
        # 结果不明（上传超时、连接中断）时重发一次：读字每页约 0.05 泰铢、抽取每页约 0.5 泰铢，只在出事时多花；
        # 不重发的话整份文件读空、整套对账失败，用户只能整份重传（2026-09-29 压测 45 个识别任务里 7 个）。
        return read_file(source, content, is_pdf, None if is_pdf else _mime(content), document_type,
            reading(guarded(functools.partial(client.document_ai_call, retry_unknown=True))),
            extracting(page_failure(guarded(functools.partial(client.model_call, retry_unknown=True)))),
            map_pages=core_pages.mapper() if int(pages) > 1 else None)


page_failure = recon_reading.document_page_failure


def _source(file):
    """``(引用, 字节)``：原件在原件层、这条识别路线能按引用读（选了 Claude 的读甲骨文上的、交 Cloud Run 的读谷歌存储里的）
    就只给引用（字节为 None，不经过这台）；否则取回字节。"""
    from pearnly_core.claude_ocr import client as claude_ocr
    from pearnly_cowork.recon_center import storage

    stored, claude = storage.stored(file), claude_ocr.uses_claude()
    if stored and (len(stored) == 2 if claude else len(stored) == 4 and forward.settings()):
        return stored, None
    return None, storage.read(file)[1]


def _charge(work_name, pages, frozen):
    try:
        result = billing_client.charge("cowork", "pdf", int(pages), tier=frozen["billing_tier"],
            reference=KIND + ":" + work_name, description="Cowork reconciliation document recognition")
    except Exception:
        result = {"ok": False}  # 结果不明也按“待记账”：参考号固定，重试安全
    if not (isinstance(result, dict) and result.get("ok") is True):
        raise Deferred("billing_pending", 60)


def run(recon_job, file, filename, pages, sha256, document_type, settings):
    name = frappe.flags.get("pearnly_ocr_work")
    current = frappe.db.get_value(WORK, name, ["kind", "user", "status"], as_dict=True) if name else None
    if not current or current.kind != KIND or current.status != "running":
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    frozen = settings
    previous = frappe.session.user
    frappe.set_user(current.user)
    try:
        saved = core_work.checkpoint(RESULT)
        if not saved:
            if _recon_closed(recon_job, file):
                return {"cancelled": "recon_job_closed"}
            stored, content = _source(file)
            if (stored[-1] if stored else hashlib.sha256(content).hexdigest()) != sha256:
                return {"failed": "source_changed"}
            ocr_settings.revalidate(frozen)
            intake.balance(int(pages), frozen["billing_tier"])
            try:
                with nullcontext() if stored else reading_slot():  # 按引用读的不在这台渲染，不占本机名额
                    legacy = _read(content, filename, pages, frozen, document_type, recon_job, file, stored=stored)
            except ReconClosed:
                return {"cancelled": "recon_job_closed"}
            except ContentError as error:
                # 读不出（模型回的不是这类文档、整份没有字）：记成读不出，不扣费、不重跑付费调用。
                frappe.log_error(title="cowork recon document", message=f"{filename}: {error}")
                legacy = None
            saved = core_work.checkpoint(RESULT, "done", {"legacy": legacy})
            _finished(recon_job, file, filename, pages, legacy)
        if _rows_found(saved["body"]["legacy"]) and not core_work.checkpoint(BILLED):
            # 扣费前再看一次对账：已经失败（等满 25 分钟判失败）或已经结束，这份结果不会再被用到 —— 不扣客户的钱，
            # 任务记成取消（2026-09-29 压测：BAY 12 页读了 46 分钟，对账早已判失败，识别读完照样扣费）。用到结果的
            # 识别一定在对账结束前扣费（对账等它成功才往下走）。已发出的供应商调用费由平台承担。
            # 已经发过一次扣费（结果可能不明：产品端等计费超时、计费那边其实扣了）就照同一参考号把它记完，不再因对账已结束而
            # 取消——否则会「扣了钱、对账却失败、这份结果也不记账」（独立复查 2026-10-01）。同一参考号重复扣计费会认出来、不多扣。
            if not core_work.checkpoint(BILLING_SENT) and _recon_closed(recon_job, file):
                return {"cancelled": "recon_job_closed"}
            core_work.checkpoint(BILLING_SENT, "done", {})
            _charge(name, pages, frozen)
            core_work.checkpoint(BILLED, "done", {"units": int(pages)})
        return {}
    finally:
        frappe.set_user(previous)
