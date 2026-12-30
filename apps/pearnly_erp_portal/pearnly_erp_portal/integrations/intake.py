"""LINE 收单：按选好的选项识别 → 一张只有「编辑」的卡 → 网页端原生采购 / 销售页提交入账。

链条（用户 2026-09-25 定稿）：`line_flow` 问完公司、供应商/客户、已付/未付、付款方式
→ 用户发 PDF/图片 → 这里留底（私有 File）并落一条内部记录 →
交共用 OCR 队列识别 → 推一张卡，**只有「编辑」**（不过期、不回执，省官方号消息额度）→
点「编辑」在 LINE 里打开网页端**原生**的采购 / 销售新建页，识别结果与选择已填好 →
点「提交」才入账过账（与手工录入同一个入账函数，收发存按现有功能关联）→ 之后再点
「编辑」打开的是那张单的查看页，不能再改。

- 不是草稿：这条内部记录网页端列表里看不到，只能从卡片进来。
- 重复单据放行，同一个文件也放行（用户 2026-09-25）；同一张卡只入一次（`line-intake:<记录名>`）。
- 每一行对哪件物料、入不入库按行预选（`line_items`，11-06）：入库行采购入库、出库行销售出库
  （认不到物料自动新建，销售允许负库存），只记账的行不动库存。
- 要人定的题（定不了的行、仓库、写账前置判定的项）在出卡前一题一题问完，卡片最后才发（`line_questions`，用户 11-19）。
"""
import hashlib
import json

import frappe
from frappe import _
from frappe.utils import add_to_date, now, now_datetime, nowdate

from pearnly_core import line, line_binding
from pearnly_core.originals.rules import UPLOAD_MAX_BYTES

from pearnly_erp_portal.access import guard
from pearnly_erp_portal.express import walk_in
from pearnly_erp_portal.integrations import line_cards, line_flow, line_items, line_out

DOCTYPE = "ERP LINE Intake"
QUEUED, READY, FAILED, CONFIRMED = "queued", "ready", "failed", "confirmed"
CANCELLED = "cancelled"  # LINE 卡片「取消」（用户 11-19）：这一张什么都不做，记录作废、源文件删掉
# CC 引导卡点「拒绝」（12-03 主会话）：这一张这次不入账，待录 / 待处理都不再捞；源文件留着，可撤回回 ready（不重识别、不扣费）。
# 同一份文件再交（同请求键）不复用这条，同失败一样重来
REJECTED = "rejected"
OCR_KIND = "erp.line_intake"
MEDIA_TYPES = {"image": "image", "file": "pdf"}
DIRECTION_CAPABILITY = {"purchase": "purchase.write", "sales": "sales.write"}
# 同 CC 对话附件（共用层一个数）：原来 20MB，对话里收下的 20–30MB 文件交识别时被拒（11-10）；LINE 下载另有自己的上限
MAX_BYTES = UPLOAD_MAX_BYTES
# 从 LINE 取文件超过 MAX_BYTES（`_fetch` 的返回值，与取到 True / 取不到 False 分开）
TOO_LARGE = "too_large"


# ── 收件 ────────────────────────────────────────────────────────────────────


def receive_line(line_user_id, bound, choices, message, reply_token="") -> None:
    """LINE 发来的一张图片 / PDF（webhook 里刚收到的，或选完类型时会话里留着的那几张，`line_flow._next`）：按这组选择留底排队。
    webhook 是 Guest：只按核过的本地绑定账号做（不用 Administrator），做完还原，再处理下一条事件。"""
    if not guard.has(DIRECTION_CAPABILITY[choices["direction"]], user=bound):
        line_out.reply(reply_token, [{"type": "text", "text": _("This account cannot send documents")}])
        return
    media_type = message.get("type") or ""
    filename = message.get("fileName") or ""
    if not filename:
        filename = f"line-{message.get('id') or 'document'}.jpg" if media_type == "image" \
            else f"line-{message.get('id') or 'document'}.pdf"
    try:
        # 不在回调里下载（用户 09-25：发图片时回调里同步下载，LINE 先断开，访问日志 499）：
        # 这里只登记、排队，图片在识别任务里再从 LINE 取（`run` → `_fetch`）。
        previous_user = frappe.session.user
        try:
            frappe.set_user(bound)
            # 同一组选择可以连发多张：每张各排一次识别、各出一张卡；选择的 30 分钟重新计时。
            line_flow.keep(line_user_id, choices)
            receive(line_user_id=line_user_id, sent_by=bound, choices=choices,
                    media_type=media_type, content=None, filename=filename,
                    line_message_id=message.get("id") or "", reply_token=reply_token)
        finally:
            frappe.set_user(previous_user)
    except Exception:
        # 日志标题也走英文：`check-i18n` 的存量清单已经够长，新代码不再往里加中文。
        frappe.log_error(title="ERP LINE document storage failed",
                         message=frappe.get_traceback()[-1500:])
        line_out.reply(reply_token, [{"type": "text", "text": _("Could not store this document")}])


def receive(*, line_user_id, sent_by, choices, media_type, content, filename,
            line_message_id="", reply_token="") -> dict:
    """留底并排队识别。调用方已把会话用户切成绑定的这个账号。"""
    direction = choices.get("direction")
    if direction not in DIRECTION_CAPABILITY or not line_flow.ready(choices):
        frappe.throw(_("Choose a type first"))
    if sent_by != frappe.session.user or line_binding.user_of(line_user_id) != sent_by:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    guard.require(DIRECTION_CAPABILITY[direction])
    from pearnly_erp_portal.masters import company

    company.document_company(choices.get("company"), sent_by)  # still permitted?
    # `content` 为 None：webhook 不下载，识别任务里再取（见 `_fetch`）。
    file = _store(content, filename) if content is not None else None
    doc = frappe.get_doc({
        "doctype": DOCTYPE, "status": QUEUED, "direction": direction, "owner": sent_by,
        "sent_by": sent_by, "line_user_id": line_user_id,
        # 收到时这个人手机上 LINE 的语言（webhook 已按它设好）：识别在队列里跑、可能被限流后
        # 重试，重试时不能再指望缓存或临时去问 LINE（09-26 一次重试回成了泰文）。
        "language": getattr(frappe.local, "lang", None) or channel_language(),
        "media_type": MEDIA_TYPES.get(media_type, media_type or ""),
        "line_message_id": line_message_id,
        "file_hash": hashlib.sha256(content).hexdigest() if file else None,
        "source_file": file.file_url if file else None, "source_file_name": file.name if file else None,
        "received_at": now(),
        "company": choices.get("company"), "party": choices.get("party") or "",
        "is_paid": int(bool(choices.get("is_paid"))), "payment_method": choices.get("payment_method") or "",
        "item_kind": choices.get("item_kind"), "warehouse": choices.get("warehouse") or None,
    }).insert(ignore_permissions=True)
    frappe.db.commit()
    from pearnly_core.execution.errors import Deferred, QueueFull
    from pearnly_core.execution.work import submit

    from pearnly_core.line_ui import outbox, receipt as line_receipt

    # 识别常超过回复令牌的有效期：先三个点，55 秒还没好用这次的令牌回「录入中」+【查看结果】；结果到了还在等就回，兜底回过进本人的
    # 待取箱，点【查看结果】或下次有动作时回（用户 12-18：不推送）
    if not line_receipt.start(recog_key(doc.name), line_user_id, reply_token, outbox.waiting_messages(), expect=True):
        line.start_loading(line_user_id, 60)
    try:
        submit(OCR_KIND, doc.name, {"intake": doc.name, "line_user_id": line_user_id,
                                    "reply_token": reply_token, "filename": filename}, sent_by)
    except (QueueFull, Deferred):
        _drop(doc, FAILED, "queue_busy")
        line_receipt.claim(recog_key(doc.name), line_user_id)  # 当场回：不再等、不回兜底
        line_out.reply(reply_token, [{"type": "text", "text": _(
            "The recognition queue is busy. Please send the document again shortly.")}])
    return {"name": doc.name}


def _store(content, filename):
    """私有、归本人（当前会话用户）、先不挂任何单据：识别与入账都按「本人上传的未挂文件」来认它。
    所以记录上的源文件字段是 Data 不是 Attach —— Attach 会让 Frappe 保存时把这份文件
    自动挂到收单记录上，识别就会被判「不是本人未挂出的上传」而拒绝（2026-09-26 真机）。"""
    if not content:
        frappe.throw(_("This document has no content"))
    if len(content) > MAX_BYTES:
        frappe.throw(_("This document is too large"))
    # 统一原件层（ADR-024）：站点配了就交原件层存（选了 Claude → 甲骨文、谷歌租户 → 谷歌存储），本机只留登记；存放处一时
    # 连不上抛 Deferred（识别任务按队列重试，不落本机）。原件层不收的（坏图、超页数）与没配的站点照旧存本机。
    import uuid

    from pearnly_core.originals import registered

    stored = registered.put("ERO-" + (uuid.uuid4().hex + uuid.uuid4().hex)[:48], filename, content)
    if stored is not None and not isinstance(stored, dict):
        return stored
    from pearnly_core.originals import local_file

    try:
        return frappe.get_doc({"doctype": "File", "file_name": filename, "is_private": 1,
                               "content": local_file.as_bytes(content)}).insert(ignore_permissions=True)
    except Exception as exc:  # noqa: BLE001 — 只把读坏的 PDF 换成正式拒收，别的原样抛
        # 坏 PDF：Frappe 存文件时查 PDF 里有没有脚本（`frappe.utils.pdf.pdf_contains_js`），pypdf 读不了就抛 PdfStreamError 一类，
        # 原来整次交文件 500（12-03 窗口 5 拼车实测）；按读不了拒收，卡上 / LINE 说原因
        if type(exc).__module__.split(".")[0] != "pypdf":
            raise
        frappe.throw(_("This file cannot be read"))


def _sha256(content) -> str:
    """bytes 或磁盘上的一份（CC 附件、代录资料区交来的，`local_file.LocalFile`，按块算）。"""
    from pearnly_core.originals import local_file

    return local_file.digest(content)


def _fetch(doc, filename):
    """识别任务里从 LINE 取这张图 / PDF，存成本人的私有文件，先提交 —— 识别若被限流推迟重跑，
    不会再下载一次。取不到（过期、网络、过大）就落为失败，告诉本人重发。"""
    from pearnly_core.execution.errors import Deferred

    try:
        # 与网页、CC 对话、CC 桌面版文件夹同一个上限（11-11；原来是下载函数默认的 20MB）
        content = line.download_message_content(doc.line_message_id or "", max_bytes=MAX_BYTES)
        file = _store(content, filename or f"line-{doc.line_message_id or 'document'}.jpg")
    except Deferred:
        frappe.db.rollback()
        raise  # 原件层一时连不上：识别任务按队列稍后再来（LINE 的内容还能再取），不算失败
    except line.MediaTooLarge:
        frappe.db.rollback()
        return TOO_LARGE
    except Exception:
        frappe.db.rollback()
        frappe.log_error(title="ERP LINE document download failed", message=frappe.get_traceback()[-1500:])
        return False
    # 先把这份 File 自己提交（④ #12）：下面「记到收单记录上」撞冲突要整笔回滚重来，File 若和它在同一笔里，回滚连 File 一起没了、
    # 存放处那份成了没人认的；重来的那次也不能再下载、再上传一次（外部动作不进会被整笔重来的事务）。
    frappe.db.commit()
    values = {"file_hash": hashlib.sha256(content).hexdigest(), "source_file": file.file_url, "source_file_name": file.name}
    from pearnly_core.transaction import conflicts

    try:
        kept = conflicts.retried(_keep_source, doc.name, values)
    except (conflicts.Exhausted, conflicts.RollbackFailed):
        # 用尽：刚上传的这份登记删掉（提交后才删盘上那份、排任务删存放处那份，`originals.registered.RegisteredFile`），
        # 按队列稍后再来（还没付费；LINE 的内容还能再取）
        _forget(file.name)
        raise Deferred("conflict") from None
    except Exception:
        # 别的错（校验失败、等锁超时 1205 等）：File 上面已单独提交，原样抛之前同样删掉这份登记，不留没人认的原件（11-28 ④ code-review）
        frappe.db.rollback()
        _forget(file.name)
        raise
    if not kept:
        _forget(file.name)  # 取件这段时间里这张已不在排队（取消 / 失败落定）：这份没人要了
        return NOT_QUEUED
    doc.update(values)
    return True


# `_fetch` 取到了，但这张已不在排队（取件期间被取消 / 落定）：run 照「不在排队」收尾
NOT_QUEUED = "not_queued"


def _keep_source(name, values):
    """把取到的原件记到收单记录上（`conflicts.retried` 包着，撞冲突整笔重来只重来这一段）：加锁读、仍在排队才写。"""
    doc = frappe.get_doc(DOCTYPE, name, for_update=True)
    if doc.status != QUEUED:
        return False
    doc.update(values)
    doc.save(ignore_permissions=True)
    frappe.db.commit()
    return True


def _forget(file_name):
    """删掉一份没记上的原件登记并提交；删不掉只记日志（不挡收尾）。"""
    try:
        if frappe.db.exists("File", file_name):
            frappe.delete_doc("File", file_name, ignore_permissions=True, force=True, delete_permanently=True)
        frappe.db.commit()
    except Exception:  # noqa: BLE001 — 收尾删不掉不改变结论；留日志查
        frappe.db.rollback()
        frappe.log_error(title="ERP LINE document cleanup failed", message=frappe.get_traceback()[-1500:])


# 同一文件拆出的另一张（:func:`_sibling`）：哪些栏随第一条、哪些每条自己的。收单记录每一栏都要归到其中一类
# （`test_cc_intake.Siblings` 按 DocType 定义核，新加栏没归类就红；11-10 拆出的记录漏了来源与对话编号，只看到第 1 张）
SIBLING_SHARED = ("direction", "direction_guessed", "sent_by", "line_user_id", "language", "media_type", "line_message_id",
                  "file_hash", "company", "party", "is_paid", "payment_method", "item_kind", "warehouse", "source",
                  "session_id", "received_at")
SIBLING_OWN = ("status", "request_key", "source_file", "source_file_name", "result", "line_choices", "decided_at", "purchase",
               "sales_document", "discard_reason", "note", "error",
               "amends")  # 修改采购单那条记录记的原单（CC 单据卡，不是识别出来的；拆出的兄弟记录不带）


def _sibling(doc, result):
    """同一文件里的另一张单（多页 / 一张图几张票）：同样的选择，自己一份源文件（内容相同；入账时
    各挂各的，不抢同一个 File），自己一张卡、自己入账。来源与对话编号随第一条（CC 对话来的拆出来仍是 CC 的，对话资料列表
    `chat_records` 只认 cc；A 线 11-10 实验栈：拆出的 23 条落成默认的 LINE、对话里只看到第 1 张）；请求键只归第一条（同一附件
    再交回原来那条，`receive_chat`）。"""
    from pearnly_core.originals import registered

    file = registered.copy(_file_name(doc))  # 原件在原件层的复制登记（同一份原件，不再存一次）
    return frappe.get_doc({"doctype": DOCTYPE, "status": READY, "owner": doc.sent_by,
                           **{key: doc.get(key) for key in SIBLING_SHARED},
                           "source_file": file.file_url, "source_file_name": file.name,
                           "result": json.dumps(result, ensure_ascii=False, default=str)}).insert(ignore_permissions=True)


def keep_web(*, direction, company, attachments, extras) -> list:
    """网页上传识别，同一批文件里第 2 张起（一页多票 / 多页几张单）各落一条待提交记录（12-03 用户批「每张都录」，同 LINE 卡片、
    CC 收单每张一条）：识别结果、每行预选同 LINE；网页按 ``<方向>/line/<记录>`` 用同一个编辑页打开、提交（:func:`open_for_edit` /
    :func:`submit`）。原件复制登记（同 :func:`_sibling`，不再存一次）：第一份当这条的源文件，其余几份记在结果的 ``web_files``，
    编辑页一并挂上。回 ``[{name, doc_no, party}]``。"""
    if not extras:
        return []
    guard.require(DIRECTION_CAPABILITY[direction])
    from pearnly_core.originals import registered

    from pearnly_erp_portal.masters import company as companies

    company = companies.document_company(company)
    bills = [row.get("file") for row in attachments or [] if isinstance(row, dict) and row.get("kind", "bill") == "bill"
             and row.get("file")]
    if not bills:
        return []
    user, out = frappe.session.user, []
    language = getattr(frappe.local, "lang", None) or channel_language()
    media_type = "pdf" if str(registered.filename(bills[0]) or "").lower().endswith(".pdf") else "image"
    # 有源文件的记录必带指纹（`ERP LINE Intake.validate`）：同 LINE / CC 收单，按第一份原件的 sha256（12-03 拼车 E7 #1：漏了它
    # 每张都建不出来、整次识别回滚）
    file_hash = registered.sha256(bills[0])
    for extra in extras:  # series-ok: 一个文件里的几张票（同 LINE / CC 拆张），张数有界（最多 128 页），建完这一批识别任务随即提交
        if direction == "purchase":
            # 分类：同网页第一张（`purchasing.recognition.recognise`），按「供应商 + 品名」记住的预填到空着的行
            from pearnly_erp_portal.purchasing import category_memory

            category_memory.fill(category_memory.matched_supplier(extra), extra.get("lines"))  # loop-query: 一个文件里几张票，同网页第一张逐张认
        copies = [registered.copy(name) for name in bills]  # loop-query: 每张票各一份复制登记（同 _sibling），张数有界
        source, rest = copies[0], copies[1:]
        result = {**extra, "web_files": [file.name for file in rest]} if rest else dict(extra)
        record = frappe.get_doc({
            "doctype": DOCTYPE, "status": READY, "direction": direction, "owner": user, "sent_by": user,
            "source": SOURCE_WEB, "language": language, "media_type": media_type,
            "source_file": source.file_url, "source_file_name": source.name, "file_hash": file_hash,
            "received_at": now(), "company": company,
            # 票面写明的照票面；没写明的先存着「已付、现金」，不算数：编辑页空着、CC 里要人定（:func:`open_for_edit`、`operator.settle_payment`）
            "party": line_flow.FROM_DOCUMENT, "is_paid": 1, "payment_method": "cash", **line_flow.printed_payment(direction, extra),
            "result": json.dumps(result, ensure_ascii=False, default=str)}).insert(ignore_permissions=True)
        line_items.prepare(record, result)  # loop-query: 每行预选并存上（同 LINE / CC 逐张），张数有界
        party = extra.get("supplier_name") if direction == "purchase" else extra.get("buyer_name")
        out.append({"name": record.name, "doc_no": extra.get("doc_no") or "", "party": party or ""})
    return out


def split_documents(direction, names) -> set:
    """这几张单里哪些是网页上传一个文件拆出来的另几张（:func:`keep_web` 建的待提交记录提交成的单）：它们与第一张挂同一份原件，
    按原件指纹查重时不算重复（12-03 拼车 E7 F4：草稿先提交，回到第一张表单提交被「单据已存在」拦下）。别的单照旧算。"""
    names = [name for name in names or () if name]
    if not names:
        return set()
    field = "purchase" if direction == "purchase" else "sales_document"
    return set(frappe.get_all(DOCTYPE, filters={"source": SOURCE_WEB, "direction": direction, field: ["in", names]},
                              pluck=field, limit_page_length=len(names)))


def _web_files(doc) -> list:
    """网页多票另建的记录：除源文件外同一批上传的其余原件（:func:`keep_web`）。"""
    names = json.loads(doc.result or "{}").get("web_files") if doc.get("source") == SOURCE_WEB else None
    return [name for name in names or [] if isinstance(name, str)]


def _file_name(doc):
    """这张单自己那份 File。按记录编号取，不按地址找：同一张照片再发一次时，Frappe 会让新旧
    两份 File 共用同一个文件地址，按地址找可能拿到另一张单的那份。"""
    return doc.get("source_file_name") or ""


def recognized(doc) -> bool:
    """这张是从图 / PDF 识别来的（不是手工新建的）。看指纹不看原图：没提交的原图满 180 天会删（`integrations.retention`），
    识别标记、票面合计照样要核。"""
    return bool(_file_name(doc) or doc.get("file_hash"))


def touch(name, idle_days=0) -> None:
    """本人动了这张还没提交的（打开编辑、点卡、又交来同一份）：原图的 180 天从此刻重新算。``idle_days``：这么多天内动过的不再记
    （CC 复核卡按 ``modified`` 认版本，同一轮里反复交来不能让卡变旧）。调用方提交。"""
    now_at = now_datetime()
    frappe.db.sql(f"""UPDATE `tab{DOCTYPE}` SET modified = %s WHERE name = %s AND sent_by = %s AND status = %s
        AND modified <= %s""", (now_at, name, frappe.session.user, READY, add_to_date(now_at, days=-idle_days)))


def _drop(doc, status, reason=""):
    """识别没成：状态落定，源文件删掉（不留件）。"""
    name = _file_name(doc)
    if name and not frappe.db.get_value("File", name, "attached_to_name"):
        frappe.delete_doc("File", name, ignore_permissions=True, force=True, delete_permanently=True)
    frappe.db.set_value(DOCTYPE, doc.name, {"status": status, "decided_at": now(),
                                            "error": reason[:500] or None})
    frappe.db.commit()


# ── 识别（共用 OCR 队列里跑）──────────────────────────────────────────────────


def _recogniser(direction):
    if direction == "purchase":
        from pearnly_erp_portal.purchasing import recognition
    else:
        from pearnly_erp_portal.sales import recognition
    return recognition


# 识别结果的检查点（执行器 `execution.work.checkpoint`，按行存、自己提交）：记结果用尽、进程中途没了，重跑从这里取回，不再付费识别。
# 状态用产品自己的「terminal」（同 Cowork `cowork.terminal:`）：不是一次付费调用，不算进调用计数（`done_calls` 只数 done）。
RESULT_CHECKPOINT = "erp.line_intake.result"
RESULT_STATE = "terminal"


def _recognised(doc):
    """LINE 这张的识别结果（扣费参考号固定 `erp.line_intake:<名>`），经 :func:`_checkpointed`。"""
    return _checkpointed(lambda: _recogniser(doc.direction).recognise(
        [{"file": _file_name(doc), "kind": "bill"}], billing_reference="erp.line_intake:" + doc.name,
        company=doc.company, prefill=False))


def _checkpointed(read):
    """本次任务已有结果检查点就取回；没有才调 ``read()`` 付费识别，成功先写检查点（自己提交）。LINE 与 CC 对话收单共用。"""
    from pearnly_core.execution import work

    saved = work.checkpoint(RESULT_CHECKPOINT)
    if saved and saved.get("state") == RESULT_STATE and isinstance(saved.get("body"), dict):
        return dict(saved["body"])
    result = read()
    work.checkpoint(RESULT_CHECKPOINT, RESULT_STATE, json.loads(json.dumps(result, ensure_ascii=False, default=str)))
    return result


def _keep_result(name, result, extras, line_user_id=None):
    """记结果（`conflicts.retried` 包着，撞冲突整笔重来只重来这一段，不再调识别）：加锁读这张，仍在排队才写成待提交、拆出同一文件里
    的其余几张、每行预选，然后提交。已不在排队回 ``None``（不改回）。CC 对话收单（:func:`run_chat`）同用，没有 LINE 用户。"""
    doc = frappe.get_doc(DOCTYPE, name, for_update=True)
    if doc.status != QUEUED:
        return None
    doc.result = json.dumps(result, ensure_ascii=False, default=str)
    doc.status = READY
    doc.save(ignore_permissions=True)
    cards = [(doc, result)] + [(_sibling(doc, extra), extra) for extra in extras]
    for card, data in cards:
        walk_in.settle_intake(card, data)  # loop-query: 一个文件里几张票，只有上传前点了现金客户的才查
        # 每一行预选（按收单前选的对方，`line_items.prepare`）；定不了的在出卡前问
        line_items.prepare(card, data, line_user_id)
    frappe.db.commit()
    return cards


def recog_key(intake) -> str:
    """这张收单从收到到出卡的等结果键（`line_ui.receipt`）。"""
    return f"erp:recog:{intake}" if intake else ""


def run(intake, line_user_id, reply_token="", filename=""):
    """登记在 `pearnly_ocr_handlers` 的识别入口。换绑 / 停用时不识别、不扣费。

    外部动作（LINE 取件、原件上传、付费识别、发 LINE）都不进会被整笔重来的事务（④ #12）：取件后先把 File 提交，记到记录上那段
    （`_keep_source`）撞冲突只重来那一段；识别结果先写进执行器检查点（自己提交），再进「记结果」（`_keep_result`，加锁读、仍在排队
    才写，撞冲突只重来这一段、不再调识别）；用尽按队列稍后再来，重跑从检查点取回结果、不再付费。发 LINE 在记结果提交之后。"""
    # 加锁读（④ #12）：关快照隔离后普通读可能停在更早的读视图，取消 / 落定了还当成在排队
    doc = frappe.get_doc(DOCTYPE, intake, for_update=True)
    if doc.status != QUEUED:
        frappe.db.commit()
        return {"cancelled": "not_queued"}
    if line_binding.user_of(line_user_id) != doc.sent_by or doc.line_user_id != line_user_id:
        _drop(doc, FAILED, "binding_changed")
        return {"cancelled": "binding_changed"}
    frappe.db.commit()  # 放掉行锁：下面去 LINE 取件、交识别，不攥着这一行
    previous, previous_lang = frappe.session.user, getattr(frappe.local, "lang", None)
    frappe.set_user(doc.sent_by)
    # 卡片与 webhook 回复同一口径：用这个人手机上 LINE 的语言（用户 2026-09-26），
    # 不随这个账号在网页端的界面语言走 —— 否则同一段对话里前面泰文、卡片突然变中文。
    frappe.local.lang = doc.get("language") or line.user_language(line_user_id, default=channel_language())
    try:
        fetched = _file_name(doc) or _fetch(doc, filename)
        if fetched == NOT_QUEUED:
            return {"cancelled": "not_queued"}
        if not fetched or fetched == TOO_LARGE:
            from pearnly_core.originals import upload_limits

            code = "too_large" if fetched == TOO_LARGE else "download_failed"
            text = upload_limits.too_large() if fetched == TOO_LARGE else _("Could not store this document")
            _drop(doc, FAILED, code)
            line_out.deliver(recog_key(intake), line_user_id, [{"type": "text", "text": text}], reply_token)
            return {"failed": code, "notified": True}
        try:
            result = _recognised(doc)
        except frappe.ValidationError as exc:
            from pearnly_erp_portal.recognition import billing, policy

            _drop(doc, FAILED, str(exc))
            # 余额不足、不能按本单录入（不是单据 / 贷项通知单）要原话告诉本人；其余识别失败统一请他重发。
            text = str(exc) if isinstance(exc, (billing.InsufficientBalance, policy.UnsupportedDocument)) else _(
                "Could not read this document. Please send it again.")
            line_out.deliver(recog_key(intake), line_user_id, [{"type": "text", "text": text}], reply_token)
            return {"failed": "recognition_failed", "notified": True}
        extras = result.pop("additional", None) or []
        from pearnly_core.execution.errors import Deferred
        from pearnly_core.transaction import conflicts

        try:
            walk_in.claim_ahead(doc, [result, *extras])
            cards = conflicts.retried(_keep_result, doc.name, result, extras, line_user_id)
        except (conflicts.Exhausted, conflicts.RollbackFailed):
            # 用尽：结果在检查点里，按队列稍后再来，重跑直接取回记上（不再识别、不再扣费）
            raise Deferred("conflict") from None
        if cards is None:
            return {"cancelled": "not_queued"}  # 识别期间这张已不在排队（取消 / 落定）：不改回、不出卡
        from pearnly_erp_portal.integrations import line_questions

        try:
            # 用户 11-19「所有问题问完 … 一气呵成」：每张要人定的题（物料、仓库、写账前置判定）问完才出卡，逐张；
            # 正在问别的就排在后面（回「排队中」，不出卡）
            messages = line_questions.begin(line_user_id, [card.name for card, _data in cards])
        except Exception:
            frappe.db.rollback()
            frappe.clear_messages()
            frappe.log_error(title="ERP LINE item question failed", message=frappe.get_traceback()[-1500:])
            messages = None  # 提问出错不挡卡片：照出卡（卡片「保存」按判定兜底）
        if messages is None:
            # 会话已过期（或已换成收款）：问不了，照旧直接出卡
            messages = [message for card, data in cards for message in line_questions.cards_of(card, data)]
        # 还在等就用那次的令牌回，兜底回过进待取箱（12-18 不推送）；一次回复放不下的已翻页（`line_ui.more`）
        line_out.deliver(recog_key(intake), line_user_id, messages, reply_token)
        return {}
    finally:
        frappe.set_user(previous)
        frappe.local.lang = previous_lang


def channel_language():
    return frappe.db.get_single_value("System Settings", "language") or "th"


def ocr_failed(arguments, code):
    """队列本身失败（排队超时、结果不确定）：告诉本人，记录落定。"""
    doc = frappe.db.get_value(DOCTYPE, arguments.get("intake"), ["name", "status", "source_file_name", "language"],
                              as_dict=True)
    if not doc or doc.status != QUEUED:
        return
    _drop(doc, FAILED, code)
    _tell_failed(doc, arguments.get("line_user_id"), code)


def _tell_failed(doc, line_user_id, code):
    """识别没成，按本人的语言回一句（还在等就用那次的令牌，否则进待取箱）。"""
    frappe.local.lang = doc.language or line.user_language(line_user_id, default=channel_language())
    from pearnly_core.execution import reasons

    text = (_("The recognition result needs checking. Please do not resend this document yet.")
            if code == "provider_outcome_unknown" else reasons.known(code) if code == reasons.UNAVAILABLE
            else _("Could not read this document. Please send it again."))
    line_out.deliver(recog_key(doc.name), line_user_id, [{"type": "text", "text": text}])


# ── 预览卡 → 入账 ────────────────────────────────────────────────────────────


def _fallback_name(direction):
    """「一般供应商 / 散客」落进单据和主档的名字用官方号语言（站点系统语言），不随打开网页的
    那个人的界面语言变 —— 否则同一个兜底供应商会按不同语言各建一个（09-26 实测记成了中文「散客」）。"""
    return _(line_flow.FALLBACK_LABELS[direction], lang=channel_language())


DEPARTMENT = "erp_department"   # 识别结果里记着的「部门」（CC 复核卡上选的；档名，空串 = 不记）；没有这一键 = 没人动过


def department_of(doc, result):
    """这张票提交时单头会记的部门（档名或 None）：卡上选过的照选的；没动过的按提交同一个取法（「修改」照原单，其余取建议值，
    `masters.document_department.settle`）。CC 复核卡、LINE 确认卡显示它。"""
    from pearnly_erp_portal.masters import document_department

    if DEPARTMENT in result:
        return result[DEPARTMENT] or None
    if doc.get("amends"):
        return frappe.db.get_value("Purchase Document", doc.amends, "department")
    # 仓同提交时单头的仓：有入库 / 出库行才有（:func:`_place`），只记账的票不按仓库绑的部门取
    chosen = line_items.choices_of(doc)
    warehouse = _place(chosen, [row for row in chosen["lines"] if row]).get("warehouse") if chosen \
        else doc.get("warehouse") if doc.get("item_kind") == "goods" else None
    return document_department.offered(doc.company, doc.direction, result.get("doc_date"), warehouse)


def buyer_tax(result) -> str:
    """销售票面读出的买方税号（13 位、过校验位，同提交时认客户的那一份），认不出回空串。"""
    from pearnly_erp_portal.sales import contracts as sales_contracts

    return sales_contracts.buyer_tax(result.get("buyer_tax_id"))


def printed_fields(result) -> dict:
    """销售识别结果 → 共用规则读的票面字段（判缺客户、收据是不是已付用；字段名同 Cowork）。"""
    return {"document_type": result.get("document_type"), "buyer_name": result.get("buyer_name"), "buyer_tax": buyer_tax(result),
            "date": result.get("doc_date"), "due_date": result.get("printed_due"),
            "payment_method": "credit" if result.get("printed_payment") == "credit" or result.get("printed_credit") else "unpaid" if result.get("printed_unpaid") else ""}


def customer_missing(doc, result=None) -> bool:
    """这条销售收单没读到客户、要人选（12-23，同 Cowork 一个判据 `choices.customer_missing`）：完整税票，或票面有赊账迹象的收据；
    已选了客户 / 散客的（``party``）不算。"""
    from pearnly_core.express_rules.push import choices as choice_rules

    if doc.direction != "sales" or doc.party not in ("", None, line_flow.FROM_DOCUMENT):
        return False
    result = result if result is not None else json.loads(doc.result or "{}")
    tax = buyer_tax(result)
    if tax and not str(result.get("buyer_name") or "").strip():
        # 只读到税号：ERP 或账套里认得出客户的照旧挂它；认不出的提交时没有名字可建，也要人选
        from pearnly_erp_portal.sales import entry

        return not any(entry._customer_key({"buyer_tax_id": tax, "buyer_branch_no": result.get("buyer_branch_no"),
                                            "doc_date": result.get("doc_date")}, doc.company, claim=False))
    return choice_rules.customer_missing(printed_fields(result))


def supplier_missing(doc, result=None) -> bool:
    """采购收单没有供应商：没选、票面没有名称、按税号也认不出，提交必报「供应商不能为空」（`purchasing.entry._supplier`），接哪个账本都一样。
    「修改」采购单（``amends``）沿用原单的。LINE 出卡、保存与 CC 复核卡同一个判据（D-134）。"""
    if doc.direction != "purchase" or doc.get("amends") or doc.party not in ("", None, line_flow.FROM_DOCUMENT):
        return False
    result = result if result is not None else json.loads(doc.result or "{}")
    if str(result.get("supplier_name") or "").strip():
        return False
    if not result.get("supplier_tax_id"):
        return True
    from pearnly_erp_portal.purchasing import entry

    keys = ("supplier_tax_id", "supplier_branch_type", "supplier_branch_no", "doc_date")
    return not (entry.submitted_supplier({key: result.get(key) for key in keys}, doc.company) or {}).get("supplier_name")


def lacking(doc, result=None) -> list:
    """采购收单缺了哪几项、现在一定存不了或写不进账本（D-134，同 Cowork D-122；项名用共用的 `express_rules.push.missing`）：
    供应商（:func:`supplier_missing`）；单号——接 Express 的含税采购票，写账一定停在
    单号上（`ledger.needs_number`，写账那边同一个判据）。销售不在这里：没读到客户有题可选（:func:`customer_missing`），单号提交时分配。
    「修改」采购单（``amends``）沿用原单的供应商与单号。"""
    from pearnly_core.express_rules.push import ledger, missing
    from pearnly_core.tax_documents import codes

    if doc.direction != "purchase" or doc.get("amends"):
        return []
    result = result if result is not None else json.loads(doc.result or "{}")
    found = [missing.SUPPLIER] if supplier_missing(doc, result) else []
    # 小票 / 简易税票（``slip_vat``）的票种看「抵不抵」怎么答，答完由写账判定说（:func:`stopped_reason`）
    kind = codes.TAX_INVOICE if result.get("has_vat") else codes.RECEIPT
    if not str(result.get("doc_no") or "").strip() and not result.get("slip_vat") \
            and ledger.needs_number({"document_type": kind}, "purchase"):
        from pearnly_erp_portal.express import push

        if push.linked(doc.company):
            found.append(missing.NUMBER)
    return found


def lacking_text(found) -> str:
    """「缺少供应商、单号」：同单据页、CC 复核卡那一句（`pending.known_label`）；没有缺的回空。"""
    from pearnly_core.express_rules.push import missing
    from pearnly_erp_portal.express import pending

    return pending.known_label(missing.reason(found)) if found else ""


def build_payload(doc, result=None) -> dict:
    """把「选好的主档 + 识别字段」拼成网页端入账函数要的入参（同一个形状）。部门只在卡上选过时带上，没动过的由提交时定。"""
    result = result if result is not None else json.loads(doc.result or "{}")
    payload = _build_payload(doc, result)
    if not doc.get("amends"):   # 「修改」的由 `purchasing.amendment` 记
        line_items.mark_chosen(doc, payload.get("lines"))
    return {**payload, "department": result[DEPARTMENT]} if DEPARTMENT in result else payload


def _walk_in_customer(party):
    return walk_in.cash_customer(party)  # 下面的函数里 ``walk_in`` 是局部变量


def _build_payload(doc, result) -> dict:
    if doc.get("amends"):
        # CC 里「修改」采购单（作废重开）：原单的网页表单等价载荷，只覆盖复核卡上改过的格（`purchasing.amendment`）
        from pearnly_erp_portal.purchasing import amendment

        chosen = line_items.choices_of(doc)
        if chosen:
            line_items.settle_new(doc, chosen)
        payload = amendment.payload(doc.amends, result, chosen, line_items.received(doc))
        # 加的行：票面单位同新录入的票一样照答过的换（原单带来的行不动）
        payload["lines"] = [_ticket_units([row], doc.company, payload.get("doc_date"), getattr(doc, "session_id", None) or "")[0] if row.pop(amendment.ADDED, None) else row for row in payload["lines"]]
        return {**payload, "company": doc.company}
    # 识别出口已规整成纯数字（`purchasing.recognition.tidy_numbers`、`sales.contracts.map_recognised`）；规整之前存下的记录
    # 在这里再过一次（主会话 11-19：「1,234.50」入账报值无效、「฿100」静默变 0）
    result = _tidy_numbers(doc.direction, result)
    chosen = line_items.choices_of(doc)  # 每行的选择（改版前识别的票没有：照旧按整批 `item_kind`）
    if chosen:
        line_items.settle_new(doc, chosen)
    goods = doc.item_kind == "goods"
    # CC 里手工新建的票没有文件（:func:`receive_blank`）：不带附件、不带识别标记（同网页手工录入）
    attachments = [{"file": _file_name(doc), "kind": "bill"}] if _file_name(doc) else []
    marks = _recogniser(doc.direction).marks(result) if recognized(doc) else {}
    party = doc.party if doc.party not in ("", None, line_flow.FROM_DOCUMENT, line_flow.FALLBACK) else None
    # 销售票面没有客户、又不用人选的（收据、简易税票）就是散客（12-23；原来写成「未知买方」、在 Express 新建这个客户）
    walk_in = doc.direction == "sales" and not party and not str(result.get("buyer_name") or "").strip() \
        and not buyer_tax(result)
    fallback = doc.party == line_flow.FALLBACK or walk_in and not customer_missing(doc, result)
    if doc.direction == "purchase":
        from pearnly_erp_portal.express import choices as express_choices
        from pearnly_erp_portal.purchasing import recognition

        # 小票 / 简易税票的税额抵不抵（用户 12-03，提交前问）：出卡前 / 复核前答过（按供应商记住）就按答案重算，提交的单一开始就对；
        # 还没答的带着「要问」（``slip_vat``），提交前的写账判定据此出题
        answer = (chosen or {}).get(express_choices.SLIP_CHOICE) or express_choices.slip_answer(
            doc.company, result, doc.name, str(getattr(doc, "session_id", None) or ""))
        result = recognition.with_vat_choice(result, answer)
        payload = {key: result[key] for key in recognition.HEADER_FIELDS
                   if result.get(key) not in (None, "")}
        if result.get(recognition.SLIP_VAT) and not result.get(recognition.VAT_CHOICE):
            payload[recognition.SLIP_VAT] = result[recognition.SLIP_VAT]
        if "printed_due" in result:
            payload["due_date"] = result["printed_due"]  # 票面的到期日 / 账期，复核卡改过的以改后的为准（清空了就没有）
        if payload.get("due_date"):
            # 修正前识别的卡片，到期日可能还是票面原样（「19/05/69」），网页日期框会报格式错误。
            from pearnly_erp_portal.recognition import dates

            payload["due_date"] = dates.due(payload["due_date"], payload.get("doc_date"))
        if not payload.get("due_date"):
            payload.pop("due_date", None)
        elif result.get("printed_due"):
            # 票面有的到期日：赊账写账按它（`purchasing.amendment.due_of`）。抄到了但判为不合理的（`tax_documents.payment_terms.due`：
            # 早于单据日期、远过一年）没有 printed_due，只显示、不算票面给的
            payload["due_given"] = 1
        if chosen:
            lines = _chosen_lines(result, chosen, line_items.received(doc))
            stock = _place(chosen, lines)
        else:
            lines = []
            for row in result.get("lines") or []:
                # 改版前识别的票：识别补的「不可抵扣的增值税」行永远是服务，不按 LINE 里选的「库存商品」入库。
                moved = goods and not row.get(recognition.NON_CLAIMABLE_VAT)
                row = {**row, "item_type": "goods" if moved else "service"}
                if moved and doc.warehouse:
                    row["warehouse"] = doc.warehouse
                lines.append(row)
            stock = {"update_stock": int(goods), "auto_create_product": int(goods)}
        lines = _ticket_units(lines, doc.company, payload.get("doc_date"), getattr(doc, "session_id", None) or "")
        payload.update(company=doc.company, lines=lines, is_paid=doc.is_paid,
                       payment_method=doc.payment_method or "cash", source="line", attachments=attachments, **stock,
                       **marks)  # 票面合计与识别标记（写账前核对，`express.contracts.printed_hold`）
        if party:
            payload["supplier"] = party
        elif fallback:
            # 一般供应商：票面上的供应商信息不用，统一记到同名的那一个（第一次按名字新建，之后复用）。
            for key in ("supplier_tax_id", "supplier_branch_type", "supplier_branch_no",
                        "supplier_branch_name", "supplier_address"):
                payload.pop(key, None)
            payload["supplier_name"] = _fallback_name("purchase")
        return payload
    payload = {key: result.get(key) for key in ("doc_kind", "doc_date", "buyer_name", "party_type",
                                                  "address", "has_vat", "vat_rate", "price_includes_vat",
                                                  "header_discount")}
    from pearnly_erp_portal.recognition import dates

    payload["due_date"] = dates.due(result.get("printed_due"), result.get("doc_date"))  # 票面的到期日 / 账期（复核卡可改；不是日期就不带）
    payload = {key: value for key, value in payload.items() if value not in (None, "")}
    lines = []
    for row in result.get("lines") or []:
        # 百分比折扣（discount_pct）一起带上（主会话 11-19：识别出的百分比折扣拼单据时被丢掉）
        row = {key: row.get(key) for key in ("product", "description", "qty", "unit", "unit_price",
                                             "discount", "discount_pct") if row.get(key) not in (None, "")}
        if not chosen:
            # 改版前识别的票：整批「库存商品」才出库（以前名字刚好对上已有物料的行也照样出库，现在按行）
            row["item_type"] = "goods" if goods else "service"
            if goods and doc.warehouse:
                row["warehouse"] = doc.warehouse
        lines.append(row)
    if chosen:
        lines = _chosen_lines({"lines": lines}, chosen, line_items.received(doc))
    lines = _ticket_units(lines, doc.company, payload.get("doc_date"), getattr(doc, "session_id", None) or "")
    payload.update(company=doc.company, lines=lines, is_paid=doc.is_paid,
                   payment_method=doc.payment_method or None, source="line", attachments=attachments,
                   **(_place(chosen, lines) if chosen else {}), **marks)
    if not doc.is_paid:
        payload["paid_amount"] = 0
    elif payload.get("doc_date"):
        # 定·09-25：已付的付款日期取单据日期（网页端表单默认是今天，这里预先填好）。
        payload["payment_date"] = payload["doc_date"]
    cash = _walk_in_customer(party) if party else None
    if party:
        payload["customer"] = party
        if cash:
            # 选的是现金客户：同点「散客」，不用票面买方信息（代码审查 12-28：原来把票面那家公司的名称、地址写到现金客户的单上）
            payload.pop("address", None)
            payload.update(buyer_name=cash["customer_name"], party_type=cash["party_type"])
    elif fallback:
        # 散客：不建客户档案，不用票面买方信息。
        payload.pop("address", None)
        payload.update(buyer_name=_fallback_name("sales"), party_type="anonymous")
        assumed = getattr(doc, "assumed_customer", None)
        if assumed:  # CC 卡上点了现金客户、还没交：判定按交了以后会认领的那个客户档算（只在内存里的副本上有，`express.walk_in.assumed`）
            payload.update(buyer_name=assumed["customer_name"], party_type=assumed.get("party_type") or "person", assumed_customer=dict(assumed))
    else:
        # 没读到客户、还没选的：客户名空着，提交被「请填写客户」拦下（先在题里选，或在编辑页填）
        # 票面读出的买方税号 / 分店：按它预选客户（同网页识别 `sales.recognition._customer`），提交时再按它认或记进新客户
        from pearnly_erp_portal.sales import contracts as sales_contracts
        from pearnly_erp_portal.sales import recognition as sales_recognition

        tax = sales_contracts.buyer_tax(result.get("buyer_tax_id"))
        if tax:
            payload.update(buyer_tax_id=tax, buyer_branch_no=result.get("buyer_branch_no") or "")
            customer = sales_recognition._customer(result, doc.company)
            if customer:
                payload.update(customer=customer, party_matched=1)  # 自动挂的，不当成人选的（`express.push.MATCHED`）
    return payload


def _tidy_numbers(direction, result):
    """一份识别结果的数字规整成纯数字（共用 `amounts.tidy`，与识别出口同一份字段）：金额读不懂原样留着让入账报错，
    税率读不懂去掉按默认算。"""
    if not isinstance(result, dict):
        return result
    if direction == "purchase":
        from pearnly_erp_portal.purchasing import recognition

        return recognition.tidy_numbers(result)
    from pearnly_core.tax_documents import amounts

    out = amounts.tidy(result, ("header_discount",), ("vat_rate",))
    if isinstance(out.get("lines"), list):
        out["lines"] = [amounts.tidy(row, ("qty", "unit_price", "discount"), ("discount_pct",)) if isinstance(row, dict) else row
                        for row in out["lines"]]
    return out


def _chosen_lines(result, chosen, since=""):
    """识别的行 + 这张票上每行的选择（`line_items`）：入库与否、物料、新建。``since``：这张票收进来的时刻，随「新建」交下去（`selection.made_since`）。"""
    lines = []
    for index, row in enumerate(result.get("lines") or []):
        choice = chosen["lines"][index] if index < len(chosen["lines"]) else None
        row = dict(row)
        if choice:
            row["item_type"] = choice.get("item_type") or "goods"
            if choice.get("product") and not row.get("product"):
                row["product"] = choice["product"]
            if choice.get("new") and not row.get("product"):
                row["new_item"] = since or 1
            if "namesake" in choice and not choice.get("decided"):
                row[line_items.line_memory.PICK] = 1   # 「编辑」打开的网页：物料栏空着、必须选（D-271）
        lines.append(row)
    return lines


def _ticket_units(lines, company=None, day=None, session_id=""):
    """收单交单（LINE 保存、CC 引导直写、代录、开始前卡片）与 LINE「编辑」打开网页的预填共用（都经 :func:`build_payload`）：行上有物料、单位是
    票面读来的（人没在单位框里选过），单位不在这件物料的单位表里 → 照人答过的（`products.ticket_units.settle`）；还没答过的照票面留着，
    由收单自己出题（`express.operator.intake_items`），没答就交单时 ERP 按「单位未定义」拒。不替人换成物料的单位（12-14 问题 D 曾这样换，
    数量照原样：12-23 D-39 实测 2 打写成 2 个）。"""
    docs = {}
    out = []
    for row in lines or []:
        product = row.get("product") if isinstance(row, dict) else None
        if product and str(row.get("unit") or "").strip():
            from pearnly_erp_portal.products import ticket_units  # 只在有物料行时取（没有物料的单不碰物料层）

            if product not in docs:
                docs[product] = frappe.get_doc("ERP Product", product) \
                    if frappe.db.exists("ERP Product", product) else None  # loop-query: 一张票里的几件物料，各取一次
            if docs[product] is not None:
                row = {**row, "unit": ticket_units.settle(company, docs[product], row["unit"], day, session_id)[0], ticket_units.READ: 1}  # loop-query: 单位对不上的几行才查答案
        out.append(row)
    return out


def _place(chosen, lines):
    """LINE 问的那一个仓（一张票问一次，各行同仓；要逐行不同仓在编辑页改）：有入库行才给，作各行的默认仓。"""
    if chosen.get("warehouse") and any(row.get("item_type") == "goods" for row in lines):
        return {"warehouse": chosen["warehouse"]}
    return {}


def totals(doc, result=None) -> dict:
    """卡上显示的金额用网页端同一套算法，算不出来（字段缺）就不显示金额。"""
    try:
        payload = build_payload(doc, result)
        if doc.direction == "purchase":
            from pearnly_erp_portal.purchasing import entry
        else:
            from pearnly_erp_portal.sales import entry
        return entry.preview(payload)
    except Exception:
        frappe.clear_messages()
        return {}


# ── 网页端：从卡片打开 → 提交 ────────────────────────────────────────────────


def _owned(name, *, lock=False):
    """只有发这张单据的本人能打开 / 提交（服务端判，不靠页面）。``lock``：先加锁、再做任何普通读（11-28 B ②）——关快照隔离后
    先普通读（exists）再锁，后面的 get_doc 读到的是旧副本，状态判断会按旧的走。"""
    if lock:
        # 加锁读整份：调用方（CC 对话、LINE 回调）的读视图可能早于别人刚提交的那次，加锁读不走读视图，状态是最新的
        if not name or not frappe.db.get_value(DOCTYPE, name, "name", for_update=True):
            frappe.throw(_("This document is no longer available"), frappe.DoesNotExistError)
        doc = frappe.get_doc(DOCTYPE, name, for_update=True)
    else:
        if not name or not frappe.db.exists(DOCTYPE, name):
            frappe.throw(_("This document is no longer available"), frappe.DoesNotExistError)
        doc = frappe.get_doc(DOCTYPE, name)
    if doc.sent_by != frappe.session.user:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    guard.require(DIRECTION_CAPABILITY[doc.direction])
    return doc


def open_for_edit(name) -> dict:
    """卡片「编辑」打开的数据：已入账就给单号（页面转去查看页），否则给预填好的表单数据。"""
    touch(name)
    doc = _owned(name)
    recorded = doc.purchase if doc.direction == "purchase" else doc.sales_document
    from pearnly_erp_portal.masters import company

    if doc.status == CONFIRMED and recorded:
        return {"direction": doc.direction, "recorded": recorded, "company": doc.company,
                "company_facts": company.current_facts(doc.company),
                "company_name": frappe.db.get_value("ERP Company", doc.company, "company_name") or doc.company}
    if doc.status != READY:
        frappe.throw(_("This document is no longer available"), frappe.DoesNotExistError)

    # 这张单在 LINE 里选的是哪家公司，页面就按哪家打开（仓库、商品选择都跟这家走）：只在这一页（页面级当前公司
    # `company.page_company`），不改本人网页的当前公司（线上 6，11-15：原来写用户默认值，点完「编辑」网页别处也换了公司）。
    if doc.company not in company.allowed_companies():
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    from pearnly_erp_portal.recognition import background

    value = line_items.choices_of(doc)
    if value and line_items.reopen(doc, value):
        doc.line_choices = json.dumps(value, ensure_ascii=False)   # 只给这一页：物料栏空着、必须选（D-271）
    # 网页编辑页：读不懂的数空着、原生必填拦着，不显示成 0（主会话 11-19；`recognition.background.web_numbers`）
    form = background.web_numbers(doc.direction, build_payload(doc))
    if form.get("slip_vat"):  # 「抵不抵」还没答的：编辑页打开就弹那道题（同网页识别后，12-23）
        from pearnly_erp_portal.express import choices as express_choices
        from pearnly_erp_portal.purchasing import recognition

        face = _tidy_numbers(doc.direction, json.loads(doc.result or "{}"))
        form["slip_vat"] = recognition.web_question(face, express_choices.slip_suggestion(doc.company, face)).get("slip_vat")
    if doc.get("source") in (SOURCE_WEB, SOURCE_CC) and not doc.get("amends") and not (json.loads(doc.line_choices or "null") or {}).get("payment_decided"):
        # 付款还没人定过的（网页一个文件拆出来的另几张、CC 里没答完的）：有依据的带出，没有的空着、选了才能提交（用户 12-23）。LINE 上传前已选
        from pearnly_erp_portal.recognition import payment

        form.update(payment.web_fields(doc.company, doc.direction, json.loads(doc.result or "{}")))
    file = frappe.db.get_value("File", _file_name(doc), ["name", "file_name", "file_url"], as_dict=True)
    from pearnly_core.originals import registered

    if file and registered.NAME.fullmatch(file.file_name or ""):
        file.file_name = registered.filename(file.name)  # 原件在原件层：给页面原文件名
    for row in form.get("lines") or []:
        if row.get("new_item"):
            row["new_item"] = 1  # 页面上是勾选格，存不了时刻；提交时由 :func:`submit` 按这张收单补回
    form["attachments"] = [{"file": file.name, "file_name": file.file_name, "file_url": file.file_url,
                            "kind": "bill", "intake": True}] if file else []
    for name in _web_files(doc):  # 网页多票另建的：同一批上传的其余原件一并挂上（:func:`keep_web`）
        other = frappe.db.get_value("File", name, ["name", "file_name", "file_url"], as_dict=True)
        if other:
            if registered.NAME.fullmatch(other.file_name or ""):
                other.file_name = registered.filename(other.name)
            form["attachments"].append({"file": other.name, "file_name": other.file_name, "file_url": other.file_url,
                                        "kind": "bill", "intake": True})
    from pearnly_erp_portal.masters.selection import several_by_tax

    party, tax = (("supplier", form.get("supplier_tax_id")) if doc.direction == "purchase"
                  else ("customer", form.get("buyer_tax_id")))
    several = not form.get(party) and several_by_tax(party, tax, company=doc.company)
    if several:
        from pearnly_erp_portal.express import push as express_push

        answered = express_push.answered_party(doc)  # LINE / CC 里已经选过是哪个档：照填，不让人再选一遍（12-22）
        if answered:
            form[party], several = answered, False
    if doc.direction == "purchase" and form.get("supplier"):
        form["supplier_name"] = frappe.db.get_value("ERP Supplier", form["supplier"], "supplier_name")
    if doc.direction == "sales" and form.get("customer"):
        form["buyer_name"] = frappe.db.get_value("ERP Customer", form["customer"], "customer_name")
    # 同税号几个对方档、还没选：页面客户 / 供应商栏留空、必填并聚焦（同网页识别，`masters.selection.require_pick`，12-14）
    form["party_several"] = several
    form.pop("company", None)
    form.pop("ocr_review", None)  # 识别标记提交时由服务端按这张卡补上（:func:`submit`）
    if not doc.get("amends"):  # 识别拿不准的格（`recognition.checks.unsure_fields`）：编辑页框出来，一改就去掉
        from pearnly_erp_portal.recognition import checks

        unsure = checks.unsure_fields(doc.direction, json.loads(doc.result or "{}"))
        if unsure:
            form["unsure_fields"] = unsure
    # 识别检查没过的原因不给页面（用户 2026-10-02：录入侧不出识别后的错误提示，只靠识别质量）。
    return {"direction": doc.direction, "intake": doc.name, "doc": form, "company": doc.company,
            "company_facts": company.current_facts(doc.company),
            "company_name": frappe.db.get_value("ERP Company", doc.company, "company_name") or doc.company}


def submit(name, payload, pick_party=False) -> dict:
    """页面点「提交」：用页面上的内容入账（公司与源文件以这张卡为准），不回 LINE 回执。卡片「保存」也走这里（不传 ``pick_party``）。
    ``pick_party``：网页编辑页提交，同税号几个对方档时客户 / 供应商栏必须选一个（`masters.selection.require_pick`）。"""
    doc = _owned(name, lock=True)
    recorded = doc.purchase if doc.direction == "purchase" else doc.sales_document
    if doc.status == CONFIRMED and recorded:
        return {"name": recorded, "duplicate": True}
    if doc.status != READY:
        frappe.throw(_("This document is no longer available"), frappe.DoesNotExistError)
    payload = dict(payload or {})
    payload["company"] = doc.company
    if any(isinstance(row, dict) and row.get("new_item") for row in payload.get("lines") or []):
        # 「新建」带上这张票收进来的时刻（`selection.made_since`）：从编辑页回来的只剩一个勾
        since = line_items.received(doc)
        from pearnly_erp_portal.masters.selection import made_since, same_new_item

        made = made_since(doc.company, since) if since else []
        lines = []
        for row in payload["lines"]:
            if isinstance(row, dict) and row.get("new_item"):
                row = {**row, "new_item": since or 1}
                found = same_new_item(made, row.get("description"), row.get("barcode"), row.get("unit"))
                if found and not row.get("product"):
                    row.pop("new_item")
                    row = _ticket_units([{**row, "product": found}], doc.company, payload.get("doc_date"), getattr(doc, "session_id", None) or "")[0]  # loop-query: 一张票里答了新建、又被别的票刚建出的那几行；答过的单位照套
            lines.append(row)
        payload["lines"] = lines
    line_items.mark_chosen(doc, payload.get("lines"))
    # 网页多票另建的照网页上传识别记「识别」（同网页新建，`contracts.SOURCE_OCR`）；LINE / CC 来的照旧记 line
    payload["source"] = "ocr" if doc.get("source") == SOURCE_WEB else "line"
    # 识别标记按这张卡的识别结果补上（页面不带）；票面合计用页面上的（人可以改）
    payload["ocr_review"] = _recogniser(doc.direction).marks(json.loads(doc.result or "{}"))["ocr_review"]
    source = _file_name(doc)  # 空：放了 180 天没提交，原图已清（`integrations.retention`），照识别结果提交、不带原图
    others = [row for row in payload.get("attachments") or [] if row.get("file") != source]
    payload["attachments"] = [{"file": source, "kind": "bill"}, *others] if source else others

    def finish(created):
        link = "purchase" if doc.direction == "purchase" else "sales_document"
        frappe.db.set_value(DOCTYPE, doc.name, {link: created["name"], "status": CONFIRMED,
                                                "decided_at": now()})
        if not pick_party:  # 网页编辑页提交：以人在栏里选的为准（`push.remember_picked_party`），不带 LINE 上先前答的
            _carry_party(doc, created["name"])
        _carry_costs(doc, created["name"])

    if doc.direction == "purchase":
        from pearnly_erp_portal.purchasing import entry
    else:
        from pearnly_erp_portal.sales import entry
    return entry.post(payload, request_id="line-intake:" + doc.name, finalize=finish, allow_duplicate=True,
                      pick_party=pick_party)


def _carry_party(doc, created) -> None:
    """答过的「选哪个对方档」转记到单据自己的键上（提交前按收单记，`operator.intake_payload`）。"""
    from pearnly_erp_portal.express import push as express_push

    express_push.carry_party_answer(doc.name, EXPRESS_DOCTYPES[doc.direction], created)


def _carry_costs(doc, created) -> None:
    """CC 开始前答过的出库成本转记到单据自己的键上（只有销售有）。"""
    if doc.direction == "sales":
        from pearnly_erp_portal.express import push as express_push

        express_push.carry_cost_answers(doc.name, EXPRESS_DOCTYPES[doc.direction], created)


EXPRESS_DOCTYPES = {"purchase": "Purchase Document", "sales": "ERP Sales Document"}


def save_card(name) -> dict:
    """LINE 卡片「保存」（用户 11-18）：不进编辑页，按卡片上的选择与识别字段（``build_payload``，同 CC 收单）走编辑页同一个
    提交（:func:`submit`，请求号同一个：编辑页提交过的再点只回原单）。提交前先按 LINE 里出题的同一份写账前置判定核一遍
    （:func:`unanswered`，11-19）：还有没答的题（旧卡、LINE 里问不了的题）不提交；再同编辑页一样按写账规则判一遍
    （``express.api.preflight``，只对接着 Express 的公司）。有要人定的项就不提交，回 ``{"needed": [...]}``：出卡前那份题里没答的带
    ``open``，卡片一侧在 LINE 里接着问、问完再保存（D-115）；Express 提交前才判出的由卡片一侧给「编辑」。其余缺项照提交时原样报错。"""
    doc = _owned(name)
    recorded = doc.purchase if doc.direction == "purchase" else doc.sales_document
    if doc.status == CONFIRMED and recorded:
        return {"name": recorded, "duplicate": True}
    if doc.status == CANCELLED:
        return {"cancelled": True}  # 点过「取消」：保存什么都不做
    if doc.status != READY:
        frappe.throw(_("This document is no longer available"), frappe.DoesNotExistError)
    lack = lacking_text(lacking(doc))
    if lack:
        frappe.throw(lack)  # 缺供应商、单号的（旧卡）：不入账，说缺什么 + 「编辑」（D-134）
    found = judged(doc)
    needed = unanswered(doc, found)
    if needed:
        return {"needed": needed, "open": True}  # 出卡前问的那份题里还有没答的：卡片一侧在 LINE 里接着问（D-115）
    stop = stopped_reason(doc, found)
    if stop:
        frappe.throw(stop)  # 账套里没有合格的存货科目组：不入账，回原因 + 「编辑」（旧卡）
    payload = build_payload(doc)
    from pearnly_erp_portal.express import api as express_api, push as express_push

    if express_push.linked(doc.company):
        # 与出卡前问的同一个入参（:func:`operator.intake_payload`）：答案才认得出是这张的（12-22 真机：销售答过客户，保存又让人选）
        from pearnly_erp_portal.express import operator

        needed = express_api.preflight(EXPRESS_DOCTYPES[doc.direction], operator.intake_payload(doc)).get("needed") or []
        if needed:
            return {"needed": needed}
    payload.pop("ocr_review", None)  # 由 :func:`submit` 按这张卡补上
    return submit(name, payload)


def judged(doc) -> dict:
    """这张此刻的写账前置判定（同 LINE 出卡前问的那一份，`line_questions`：``I:<记录>``，共用层合成的卡片）。"""
    from pearnly_core.write_precheck import api as precheck_api
    from pearnly_erp_portal.express import precheck

    return precheck_api.card(doc.company, [f"{precheck.INTAKE_PREFIX}:{doc.name}"])


def unanswered(doc, found=None) -> list:
    """这张此刻写账前置判定里还没定的项 → ``[{kind, label}]``。推荐值没点过的同样算没定（同 CC 引导卡：卡上没点过的预选不生效）；
    条件不成立的不算。"""
    from pearnly_core.write_precheck import contracts as card, guide

    items = card.items_of(found if found is not None else judged(doc))
    by_key = {item["key"]: item for item in items}
    return [{"kind": item["kind"], "label": item.get("label") or ""} for item in items
            if guide.tier_of(item) != guide.DECIDED and card.applies(item, by_key, [])]


# 判定判出写不进 Express、又没有可选的（只能会计在 Express 里改）：出卡前说一句事实、卡上不放「保存」（11-19）。
# 原因 → 现有原因词条：账套里没有合格的存货科目组（同 CC 桌面版写账停下时的那句）
STOP_TEXTS = {"stock_acc_group_missing": "express.error.STOCK_ACC_GROUP_UNFIT"}  # = stock_acc_group.REASON_ACC_GROUP_MISSING


def stopped_reason(doc, found=None) -> str:
    """这张写不进 Express、人在 LINE / 网页里也选不了的那句原因（:data:`STOP_TEXTS`，或票上缺了哪几项）；没有回空（照常可保存）。"""
    from pearnly_core.express_rules.push import missing

    found = found if found is not None else judged(doc)
    for row in found.get("not_writable") or ():
        key = STOP_TEXTS.get(str(row.get("reason") or ""))
        if key:
            return _(key)
        if missing.items(row.get("reason")):
            return lacking_text(missing.items(row.get("reason")))
    return ""


def card_notes(doc) -> tuple:
    """出卡前卡上要用的三样（同一份判定只判一次）：``(写不进又没得选的原因, 要人处理的等待原因, 会怎么写进 Express)``；前一句有时后一句不说，
    第三样是 `express_rules.push.effect` 的结果，判定没出写账件的是 ``None``。"""
    lack = lacking_text(lacking(doc))
    if lack:
        return lack, "", None
    found = judged(doc)
    stop = stopped_reason(doc, found)
    return (stop, "" if stop else (waiting_reason(found) or writer_reason(doc)),
            next(iter((found.get("effects") or {}).values()), None))


def writer_reason(doc) -> str:
    """接 Express 的公司：这张要写进的那本账套此刻没有电脑能写（发票人一台登录过 CC 的电脑都没有 / 能写的都关着 / 都够不到这本），
    回那句原因（同排队中的单，`express.push._queued_note`）；有电脑能写、没接 Express、定不出账套回空（12-03 真机：主档早已读过、
    电脑关着时出卡前一句都不说）。"""
    from pearnly_erp_portal.express import contracts as express_contracts, pending, push

    if not push.linked(doc.company):
        return ""
    book = line_items._book(doc, json.loads(doc.result or "{}"))
    if not book or not book.get("key"):
        return ""
    code = push.idle_note(doc.sent_by or frappe.session.user, doc.company, book["key"])
    return pending.reason_label(express_contracts.QUEUED, code) if code else ""


def waiting_reason(found) -> str:
    """判定里在等要人处理的事（电脑没开、要更新 CC 桌面版、读失败、没有能写的电脑；等待事实的 ``wait`` 不是会自己好的）→ 那句原因
    （同单据页与 LINE 回执，`express.pending.reason_label`）；没有回空。在读、退货原单这类会自己好的不说（12-03 B 下半截）。"""
    from pearnly_core.write_precheck import contracts as card
    from pearnly_erp_portal.express import contracts as express_contracts
    from pearnly_erp_portal.integrations import line_cards

    for row in found.get("waiting") or ():
        if not card.waits_by_itself(row.get("wait")):
            return line_cards.waiting_why(express_contracts.HELD, row.get("reason"))
    return ""


def cancel_card(name) -> dict:
    """LINE 卡片「取消」（用户 11-19）：这一张什么都不做——不提交、不保存、不写账本；记录落为已取消、源文件删掉（`_drop`），
    编辑页与「保存」都不再认它。已入账的不动（回原单号）；重复点只回已取消。"""
    doc = _owned(name, lock=True)
    recorded = doc.purchase if doc.direction == "purchase" else doc.sales_document
    if doc.status == CONFIRMED and recorded:
        return {"name": recorded, "duplicate": True}
    if doc.status == READY:
        _drop(doc, CANCELLED)
    elif doc.status != CANCELLED:
        frappe.throw(_("This document is no longer available"), frappe.DoesNotExistError)
    return {"cancelled": True}


# ── CC 对话收单（盘点 2026-11-08 P0-2，ADR-027 段 2）────────────────────────
#
# CC 对话（直写、代录）里的附件走 LINE 收单同一条链路：留底 → 一条收单记录（来源 cc）→ 共用识别队列 → 每张票一条待提交记录
# （一个文件几张票各一条，同 LINE 卡片）→ 用户说「录入 / 入账 / 提交」才用网页同一个入账函数提交。只说「识别 / 发内容」时不提交。
# 识别、计费、按行预选物料都是 LINE 那一份；不回 LINE、不推卡片。

SOURCE_LINE, SOURCE_CC, SOURCE_WEB = "line", "cc", "web"  # web：网页上传一页多票另建的（:func:`keep_web`）
CC_OCR_KIND = "erp.cc_intake"


def receive_chat(*, company, direction, filename, content, request_key, session_id="") -> dict:
    """CC 对话里的一个附件交识别。同一个人同一个请求键（对话附件编号）回原来那条：不重复识别、不重复收费；上次失败的才重来。
    ``direction`` 空（代录放文件、用户没说采购还是销售）：先按采购读，票上卖方是本公司再按销售读（`run_chat`；主会话 11-08 定案 ②）。"""
    guessed = False
    if not direction:
        allowed = [kind for kind, capability in DIRECTION_CAPABILITY.items() if guard.has(capability)]
        if not allowed:
            frappe.throw(_("Not permitted"), frappe.PermissionError)
        direction, guessed = allowed[0], len(allowed) > 1
    if direction not in DIRECTION_CAPABILITY:
        frappe.throw(_("Choose a type first"))
    guard.require(DIRECTION_CAPABILITY[direction])
    from pearnly_erp_portal.masters import company as companies

    if not str(company or "").strip():
        # 对话来的文件必须带对话的公司：不按站点当前公司兜底（12-03 #2：无公司对话照常识别扣费，还可能收进别的公司）
        frappe.throw(_("Choose a company first"))
    company = companies.document_company(company)
    user = frappe.session.user
    key = str(request_key or "")[:140]
    found = frappe.db.get_value(DOCTYPE, {"source": SOURCE_CC, "sent_by": user, "request_key": key},
                                ["name", "status"], as_dict=True, order_by="creation desc") if key else None
    if found and found.status not in (FAILED, REJECTED):
        touch(found.name, idle_days=1)
        return {"name": found.name, "status": found.status, "reused": True}
    file = _store(content, filename)
    doc = frappe.get_doc({
        "doctype": DOCTYPE, "status": QUEUED, "direction": direction, "owner": user, "sent_by": user,
        "source": SOURCE_CC, "session_id": str(session_id or "")[:140], "request_key": key,
        "direction_guessed": int(guessed),
        "language": getattr(frappe.local, "lang", None) or channel_language(),
        "media_type": "pdf" if str(filename or "").lower().endswith(".pdf") else "image",
        "file_hash": _sha256(content), "source_file": file.file_url, "source_file_name": file.name,
        "received_at": now(), "company": company, "party": line_flow.FROM_DOCUMENT,
        # 网页采购 / 销售默认「已付、现金」（`api_purchase_defaults` / `api_sales_defaults`）；要改的在开始前卡片里改
        "is_paid": 1, "payment_method": "cash",
    }).insert(ignore_permissions=True)
    frappe.db.commit()
    from pearnly_core.execution.errors import Deferred, QueueFull
    from pearnly_core.execution.work import submit

    try:
        submit(CC_OCR_KIND, doc.name, {"intake": doc.name}, user)
    except (QueueFull, Deferred):
        _drop(doc, FAILED, "queue_busy")
        return {"name": doc.name, "status": FAILED, "reason": "queue_busy"}
    return {"name": doc.name, "status": QUEUED}


def run_chat(intake):
    """登记在 `pearnly_ocr_handlers`（``erp.cc_intake``）的识别入口：以发起人身份识别，几张票各落一条待提交记录，每行预选物料。
    识别失败（不是单据、余额不足、贷项通知单……）落定失败、原因记在记录上，对话里由 CC 照原话说。"""
    # 同 LINE（④ #12，:func:`run`）：开头加锁读判状态；识别结果先进检查点，记结果（每行预选：同 LINE，定不了的留到开始前卡片问）
    # 撞冲突只重来那一段、不再调识别；用尽按队列稍后再来，重跑从检查点取回。原件在收下时已存好（`receive_chat`），这里不取件。
    doc = frappe.get_doc(DOCTYPE, intake, for_update=True)
    frappe.db.commit()  # 放锁：下面交识别不攥着这一行
    if doc.status != QUEUED or doc.get("source") != SOURCE_CC:
        return {"cancelled": "not_queued"}
    previous, previous_lang = frappe.session.user, getattr(frappe.local, "lang", None)
    frappe.set_user(doc.sent_by)
    frappe.local.lang = doc.get("language") or previous_lang
    try:
        try:
            result = _checkpointed(lambda: _read_chat(doc))
        except frappe.ValidationError as exc:
            _drop(doc, FAILED, str(exc))
            return {"failed": "recognition_failed"}
        extras = result.pop("additional", None) or []
        from pearnly_core.execution.errors import Deferred
        from pearnly_core.transaction import conflicts

        try:
            walk_in.claim_ahead(doc, [result, *extras])
            records = conflicts.retried(_keep_result, doc.name, result, extras)
        except (conflicts.Exhausted, conflicts.RollbackFailed):
            raise Deferred("conflict") from None  # 结果在检查点里：重跑直接取回记上，不再识别、不再扣费
        if records is None:
            return {"cancelled": "not_queued"}  # 识别期间这条已不在排队：不改回
        return {"records": [record.name for record, _data in records]}
    finally:
        frappe.set_user(previous)
        frappe.local.lang = previous_lang


# 按采购读出来是本公司开出的票（`purchasing.recognition` 拒收的那句）：方向是猜的就改按销售再读一次（这一次读的费用在我们，
# 采购那遍拒收前不扣费，租户只按销售这遍收一次）
ISSUED_HERE = "This document was issued by this company, not a purchase document"


def _read_chat(doc):
    from pearnly_core.execution import reading

    files = [{"file": _file_name(doc), "kind": "bill"}]

    def progress(done, total, checking=None):
        # 读到第几页：引导卡、代录上传卡片现读（`express.operator.uploads`），并推给交的人
        reading.note(CC_OCR_KIND, doc.name, done, total, checking=checking, user=doc.sent_by)

    try:
        return _recogniser(doc.direction).recognise(files, billing_reference=CC_OCR_KIND + ":" + doc.name,
                                                    company=doc.company, prefill=False, progress=progress)
    except frappe.ValidationError as exc:
        if not (doc.get("direction_guessed") and doc.direction == "purchase" and str(exc) == _(ISSUED_HERE)
                and guard.has(DIRECTION_CAPABILITY["sales"])):
            raise
    frappe.db.rollback()
    frappe.clear_messages()
    frappe.db.set_value(DOCTYPE, doc.name, {"direction": "sales", "direction_guessed": 0})
    # 方向改定先提交（④ #12）：记结果撞冲突整笔重来时不能把它一起回滚掉（重跑从检查点取回结果、不再读这一遍）
    frappe.db.commit()
    doc.direction = "sales"
    reading.clear(CC_OCR_KIND, doc.name)  # 从头再读一遍：采购那遍的页数不算
    return _recogniser("sales").recognise(files, billing_reference=CC_OCR_KIND + ":" + doc.name, company=doc.company,
                                          prefill=False, progress=progress)


def chat_failed(arguments, code):
    """队列本身失败（排队超时、结果不确定）：记录落定失败，原因记上（对话里由 CC 说）。"""
    doc = frappe.db.get_value(DOCTYPE, arguments.get("intake"), ["name", "status", "source_file_name"], as_dict=True)
    if doc and doc.status == QUEUED:
        _drop(doc, FAILED, code)


# :func:`chat_records` 一次取回的列：状态 + 票面与合计（:func:`totals` → :func:`build_payload` 读的那几列）
CHAT_FIELDS = ["name", "status", "direction", "company", "file_hash", "received_at", "error", "result", "purchase", "sales_document",
               "is_paid", "payment_method", "warehouse", "item_kind", "party", "amends", "line_choices"]


def chat_records(names) -> list:
    """本人在对话里交的收单记录此刻怎样（同一文件拆出的几张一起列）：状态、识别出的单头与合计（网页同一套算法）、提交后的单据。
    别人的、不是对话来的不列。交来几条就看几条（12-22；原来截到 50 条，代录待录清单与「已识别未提交」跟着只有 50 张）。"""
    from pearnly_core.execution import reasons

    user = frappe.session.user
    wanted = list(dict.fromkeys(str(name) for name in names or () if name))
    if not wanted:
        return []
    mine = {"sent_by": user, "source": SOURCE_CC}
    found = {row.name: row for row in frappe.get_all(DOCTYPE, filters={"name": ["in", wanted], **mine},  # bounded: 点名的几条
                                                     fields=CHAT_FIELDS, limit_page_length=0)}
    rows = [found[name] for name in wanted if name in found]
    # 同一文件拆出的兄弟记录：指纹相同、且收单时刻相同（:data:`SIBLING_SHARED` 随第一条）。只按指纹找会把这个人以前交过的同一份
    # 文件（另一次上传，早已提交）也当成这次的票列进来（12-14 拼车补验 P3：同图再传，结果卡多一行旧票「待选择 · 已跳过」）
    keys = {(row.file_hash, row.received_at) for row in rows if row.file_hash}
    if keys:
        same = frappe.get_all(DOCTYPE, filters={"file_hash": ["in", sorted({key[0] for key in keys})], **mine,  # bounded: 同几份文件拆出的
                                                "name": ["not in", wanted]},
                              fields=["name", "file_hash", "received_at"], limit_page_length=0)
        siblings = [row.name for row in same if (row.file_hash, row.received_at) in keys]
        if siblings:
            rows += frappe.get_all(DOCTYPE, filters={"name": ["in", siblings], **mine}, fields=CHAT_FIELDS,  # bounded: 点名的几条
                                   order_by="creation desc", limit_page_length=0)
    out = []
    for doc in rows:
        result = json.loads(doc.result or "{}")
        item = {"record": doc.name, "status": doc.status, "direction": doc.direction, "company": doc.company,
                "file_hash": doc.file_hash or ""}
        if doc.status == FAILED:
            item["reason"] = reasons.text(doc.error)  # 记着的可能是识别队列的码（程序出错、排队超时）：不给人看码
        if doc.status in (READY, CONFIRMED):
            party = result.get("supplier_name") if doc.direction == "purchase" else result.get("buyer_name")
            item.update(doc_no=result.get("doc_no"), doc_date=result.get("doc_date"), party=party,
                        party_tax_id=result.get("supplier_tax_id") if doc.direction == "purchase" else result.get("buyer_tax_id"),
                        lines=[{key: row.get(key) for key in ("description", "qty", "unit", "unit_price", "amount")
                                if row.get(key) not in (None, "")} for row in result.get("lines") or []],
                        totals={key: value for key, value in totals(doc, result).items()
                                if key in ("subtotal", "vat_amount", "grand_total", "net_payable")},
                        is_paid=bool(doc.is_paid), payment_method=doc.payment_method)
        if doc.status == CONFIRMED:
            item["document"] = doc.purchase if doc.direction == "purchase" else doc.sales_document
        out.append(item)
    return out


def submit_chat(name) -> dict:
    """用户说「录入 / 入账 / 提交」：按记录上的选择与识别字段拼网页同一个入参（`build_payload`），走网页同一个入账函数提交
    （库存、付款照手工录入；接了 Express 的公司提交后照规则排写账）。请求号按记录固定（同 LINE），同一张只入一次。"""
    doc = _owned(name, lock=True)
    if doc.get("source") != SOURCE_CC:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    recorded = doc.purchase if doc.direction == "purchase" else doc.sales_document
    if doc.status == CONFIRMED and recorded:
        return {"name": recorded, "duplicate": True}
    if doc.status != READY:
        frappe.throw(_("This document is no longer available"), frappe.DoesNotExistError)
    if doc.get("amends"):
        from pearnly_erp_portal.express import guide_pending

        # 修改采购单：提交这一刻按 CC 作废同一判据再核原单（这期间写进了账本 / 被领走在写 / 不再是已提交的不改）
        if not guide_pending.amendable(doc.amends):
            frappe.throw(_("This document is no longer available"))
    payload = build_payload(doc)
    if not doc.get("amends"):
        payload["source"] = SOURCE_CC   # 修改照网页：来源沿用原单

    def finish(created):
        link = "purchase" if doc.direction == "purchase" else "sales_document"
        frappe.db.set_value(DOCTYPE, doc.name, {link: created["name"], "status": CONFIRMED, "decided_at": now()})
        _carry_party(doc, created["name"])
        _carry_costs(doc, created["name"])

    if doc.direction == "purchase":
        from pearnly_erp_portal.purchasing import entry
    else:
        from pearnly_erp_portal.sales import entry
    if doc.get("amends"):
        from pearnly_erp_portal.purchasing.api import _fresh

        # 修改采购单：网页「修改」同一个入口写法（`api_post_purchase`：拿到 post 锁后提交、结束读视图，作废原单时按最新的付款冲回；
        # 撞冲突整笔重来，11-28 B ②）。这一提交会放掉上面加的记录锁：同一条记录再交一次由固定请求号认成同一张（post 加锁查重）
        return _fresh(entry.post, payload, request_id="cc-intake:" + doc.name, amended_from=doc.amends, finalize=finish,
                      allow_duplicate=True, fresh=True)
    return entry.post(payload, request_id="cc-intake:" + doc.name, finalize=finish, allow_duplicate=True)


# ── CC 里手工新建、修改（单据卡，评估 2026-11-30-cc-erp-parity-docs P3）────────────────────────────
#
# 不经识别：建一条没有文件的待提交记录（来源 cc），交采购 / 销售引导先在复核卡上填票面（`assistant.guide.documents` 的 ``at=fill``），
# 再出判定卡（每行物料、付款、仓库，同识别票），确定 = 上面同一个 :func:`submit_chat`。


def _blank_record(company, direction, session_id, result, **values):
    guard.require(DIRECTION_CAPABILITY[direction])
    user = frappe.session.user
    return frappe.get_doc({
        "doctype": DOCTYPE, "status": READY, "direction": direction, "owner": user, "sent_by": user, "source": SOURCE_CC,
        "session_id": str(session_id or "")[:140], "request_key": "cc-blank:" + frappe.generate_hash(length=20),
        "language": getattr(frappe.local, "lang", None) or channel_language(), "received_at": now(), "company": company,
        "party": line_flow.FROM_DOCUMENT, "result": json.dumps(result, ensure_ascii=False, default=str), **values,
    }).insert(ignore_permissions=True)


SALES_DEFAULT_VAT_RATE = 7  # 同 `sales.api.api_sales_defaults` 的 default_vat_rate（网页新建销售表单的默认税率）


def receive_blank(*, company, direction, session_id="") -> dict:
    """手工新建：一张空白票（单据日期今天、销售单号先显示将分配的号，同网页新建表单），每行选择从空开始（复核卡加行时对齐，
    `line_items.relined`）。付款同网页新建默认「已付、现金」，判定卡上再定。"""
    if direction not in DIRECTION_CAPABILITY:
        frappe.throw(_("Choose a type first"))
    from pearnly_erp_portal.masters import company as companies

    company = companies.document_company(company)
    result = {"doc_no": "", "doc_date": nowdate(), "lines": []}
    if direction == "sales":
        from pearnly_erp_portal.numbering import service as numbering

        # 销售单号提交时才分配（`build_payload` 不带票面单号）：复核卡上显示将分配的那个号（同网页新建表单），不占号
        result["doc_no"] = numbering.preview("sales", on=result["doc_date"])
        # 税同网页新建销售表单的默认（`sales-form.js`：含增值税、税率取 `sales.api.api_sales_defaults` 的 default_vat_rate、
        # 价格不含税）；不带时销售按 0 税率算（12-04 真机：CC 新建的销售单 FLGVAT=0）。采购按采购设置的默认税率，本来就有
        result.update(has_vat=1, vat_rate=SALES_DEFAULT_VAT_RATE, price_includes_vat=0)
    doc = _blank_record(company, direction, session_id, result, is_paid=1, payment_method="cash",
                        line_choices=json.dumps({"lines": [], "warehouse": None}))
    return {"name": doc.name, "status": READY}


def receive_amend(*, name, session_id="") -> dict:
    """修改采购单：一条记着原单的待提交记录（``amends``），票面从原单来（`purchasing.amendment.face`），原单每行已定的物料 /
    只记账、付款、仓库照原单记成已定（判定卡不再问）。能不能改由调用方按 CC 作废同一判据先核（`express.guide_pending.amendable`）。"""
    from pearnly_erp_portal.purchasing import amendment

    base = amendment.form_payload(name)   # 网页单据页同一个读法与权限
    from pearnly_erp_portal.products import line_memory, rewritten

    # 原单是换上新版以前建的：挂的物料早被改写成另一件的行重新问（D-271），其余照原单
    doubt = rewritten.in_old({**base, "creation": frappe.db.get_value("Purchase Document", name, "creation")})
    lines = [{"item_type": row.get("item_type") or "goods", "product": row.get("product"), "decided": True, "new": False}
             if (str(row.get("description") or ""), row.get("product")) not in doubt else
             {"item_type": row.get("item_type") or "goods", "product": None, "decided": False, "new": False, "was": row.get("product"),
              "namesake": line_memory.namesake(row.get("description"), base.get("company"))}  # loop-query: 只有可疑的那几行
             for row in base.get("lines") or ()]
    # 仓库：单头的默认仓（原单提交时存的就是第一条入库行的仓），没有再取行上的；判定卡不再问（加的入库行也落这个仓）
    place = base.get("warehouse") or next((row.get("warehouse") for row in base.get("lines") or () if row.get("warehouse")), None)
    doc = _blank_record(base.get("company") or "", "purchase", session_id, amendment.face(base), amends=name,
                        is_paid=int(bool(base.get("is_paid"))), payment_method=base.get("payment_method") or "cash",
                        line_choices=json.dumps({"lines": lines, "warehouse": place, "payment_decided": True}))
    return {"name": doc.name, "status": READY}


# ── 清理 ────────────────────────────────────────────────────────────────────


def expire_stale():
    """每小时：卡在排队里超过 6 小时的记录落为失败并清掉源文件（卡片本身不过期）。LINE 发来的照识别失败那句请本人重发：不推送，进待取箱，
    他下次在 LINE 里有动作时回（12-22，原来不说，本人一直以为还在读）。"""
    cutoff = add_to_date(now_datetime(), hours=-6)
    for row in frappe.get_all(DOCTYPE, filters={"status": QUEUED, "received_at": ["<", cutoff]},
                              fields=["name", "source_file_name", "status", "line_user_id", "language"], limit_page_length=500):
        _drop(row, FAILED, "stale")
        if row.line_user_id:
            _tell_failed(row, row.line_user_id, "stale")
