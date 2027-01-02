"""小助手的文件夹录入机器接口（配对码身份，四个精确 POST 方法，登记在 `companion.http_auth.FOLDER_METHODS`）。

本模块只放这四个机器方法（机器鉴权按路径前缀认请求，网页用的接口在 `api.py`）。每个请求只做一件小事：
鉴权后先提交、放掉鉴权时锁住的连接行（不与同一台小助手的心跳 / 领任务 / 回执争锁），重活（核对原件、建原件、
受理识别、推送）全部交给后台的 `pump`，以规则负责人的身份做。业务上的「不行」一律回 200 + ``{ok: false, code}``，
只有身份 / 总闸问题才是 401 / 403，小助手据此区分「连接坏了」和「这份文件不收」。
"""
import base64
import hashlib
import time
from contextlib import contextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import get_datetime, get_system_timezone, now_datetime

from pearnly_cowork.access import scope
from pearnly_cowork.companion import http_auth
from pearnly_core.cc_desktop import release
from pearnly_cowork.connections import access as connection_access
from pearnly_cowork.connections import desktop_update
from pearnly_cowork.folder_intake import (agent, company_folders, contracts, inbox, live, notify, readers, settings,
                                          workbook)
from pearnly_cowork.folder_intake.access import FILE, RULE, RUN, read, write

CONNECTION = "Cowork ERP Connection"
# 文件夹录入协议版本：小助手据此判断服务端认不认这些接口（旧服务端回 401，小助手照旧空转）。
PROTOCOL = 1


def _epoch(value):
    if not value:
        return None
    return get_datetime(value).replace(tzinfo=ZoneInfo(get_system_timezone())).timestamp()


def _naive(epoch):
    """epoch 秒 → 库里存的站点时区裸时间（`_epoch` 的反向）。"""
    return datetime.fromtimestamp(epoch, ZoneInfo(get_system_timezone())).replace(tzinfo=None)


def _released(operation):
    """取本次机器请求的身份与报文，随即提交：放掉鉴权阶段锁住的连接行。"""
    context, body = http_auth.current_request(operation)
    frappe.local.cowork_private_response = True
    frappe.db.commit()
    return context, body


def _fail(code):
    http_auth.clear_private_messages()
    return {"ok": False, "code": code}


@contextmanager
def _as(user):
    """以规则负责人的身份做一件事，做完还原成配对签发人（机器请求的会话已与浏览器脱钩，见 `http_auth`）。
    语言也换成负责人的网页语言：结果表格与文件名按这个人的语言出（用户 2026-10-08）。"""
    from frappe.translate import get_user_lang

    previous, previous_lang = frappe.session.user, getattr(frappe.local, "lang", None)
    frappe.set_user(user)
    frappe.local.lang = get_user_lang(user)
    # Frappe 16 后台任务第一次翻译时会按排队用户重设语言（`execution.work.job_language`）：标成已定，不被冲掉。
    job = getattr(frappe.local, "job", None)
    if job is not None:
        job.lang_resolved = True
    try:
        yield
    finally:
        frappe.set_user(previous)
        frappe.local.lang = previous_lang


def _rule(name, context, device):
    if not isinstance(name, str) or not name or len(name) > 140 or not frappe.db.exists(RULE, name):
        raise contracts.ContractError("cowork.folder.rule_missing")
    rule = read(RULE, name)
    # 认的是「读文件夹的小助手」（`reader`）：MR.ERP 任务可以由同一工作空间里任一台小助手读（2026-10-09）；多台电脑
    # （ADR-021 第 4 批）还要是这台电脑（`reader_device`），同一个池里别的电脑不收这条任务的文件。
    if readers.of(rule) != (device, context.connection):
        raise contracts.ContractError("cowork.folder.rule_missing")
    return rule


def _mine(entry, context, device):
    """这份文件由这台电脑这个成员读：部署前登记、还没记电脑的（空）按连接认（方案 4.1 第 6 条，在途的照常走完）。"""
    return entry.connection == context.connection and (entry.reader_device or "") in ("", device)


def extensions(rule):
    """这条任务收哪些文件（推往 Express 的销售任务另收 POS 导出），同步下发给小助手、登记时按它核。"""
    return contracts.extensions_for(rule.direction, frappe.db.get_value(CONNECTION, rule.connection, "adapter"))


def owner_ready(rule):
    """负责人此刻仍能用这条连接录入（与网页同一判据）；不行就不建原件、不扣费、不推送。"""
    try:
        if not scope.allowed("intake", rule.rule_owner):
            return False
        connection_access.require_connection(frappe.get_doc(CONNECTION, rule.connection), actor=rule.rule_owner)
        return True
    except (frappe.PermissionError, frappe.DoesNotExistError, frappe.ValidationError):
        return False


def _guarded(operation, handler):
    context, body = _released(operation)
    try:
        result = handler(context, body)
        frappe.db.commit()
        http_auth.clear_private_messages()
        return {"ok": True, "protocol": PROTOCOL, **result}
    except contracts.ContractError as error:
        frappe.db.rollback()
        return _fail(error.code)
    except frappe.PermissionError:
        # 负责人此刻没有录入权限 / 连接使用授权：这份文件不收，配对本身照常（不回 403，免得小助手当成掉线）。
        frappe.db.rollback()
        return _fail("cowork.folder.owner_not_ready")
    except (frappe.ValidationError, frappe.DoesNotExistError) as error:
        frappe.db.rollback()
        return _fail(str(error)[:200] or "cowork.folder.invalid")


# ── 同步：上报本机情况与运行记录，取规则、立即运行请求与在途文件的状态 ──────────────────


def _in_use(connection, device):
    """还被用着的根目录（这台电脑读的任务、谁的公司文件夹都算，`company_folders.roots_in_use`）：CC 桌面版只收回
    经公司添加、连续 1 小时不在这里的根目录。查不出来就不给这个键（电脑不给就永不自动收回）。"""
    try:
        return {"roots_in_use": company_folders.roots_in_use(connection, device)}
    except Exception:
        frappe.log_error(title="Cowork folder roots in use failed", message=frappe.get_traceback()[-1500:])
        return {}


def _sync(context, body):
    device = readers.device_of(context)
    # 这条连接是哪种 ERP：MR.ERP 的小助手成员只读文件夹（小助手配对时先问一次 `probe`，见 companion/pairing.py）。
    connection = frappe.db.get_value(CONNECTION, context.connection, ["adapter", "label"], as_dict=True) or {}
    identity = {"adapter": connection.get("adapter") or "", "label": connection.get("label") or ""}
    if body.get("probe") is True:
        # 只问身份：不记本机情况、不取定时任务（配对时还没有授权文件夹，不能把已有的清掉）。
        return {"server_time": time.time(), "rules": [], "entries": {}, **identity}
    if body.get("roots_only") is True:
        # 快速同步（CC 桌面版刚为公司加了根目录，ADR-020）：只记根目录，不下发任务、不收运行记录。没带 folders 的
        # 根目录沿用上一次的下级文件夹与计数，各任务待处理数、健康照旧保留。
        agent.remember_roots(context.connection, roots=contracts.roots(body.get("roots"), keep_missing=True),
                             version=body.get("version"), device=contracts.device(body.get("device")),
                             reader_device=device)
        return {"server_time": time.time(), "max_roots": contracts.MAX_ROOTS,
                **_in_use(context.connection, device), **identity}
    roots = contracts.roots(body.get("roots"))
    pending = contracts.pending(body.get("rule_pending"))
    before = agent.read(context.connection, device).get("pending") or {}
    # update_blocked：自动更新被 Windows 拦下（同心跳，`connections.desktop_update`）；只读文件夹的 MR.ERP 成员只有这里报
    agent.remember(context.connection, roots=roots, version=body.get("version"),
                   health=contracts.health(body.get("rule_health")), device=contracts.device(body.get("device")),
                   pending=pending, update_blocked=desktop_update.parse(body.get(desktop_update.KEY)),
                   reader_device=device)
    for row in (body.get("runs") or [])[:50]:
        try:
            _record_run(context, row, device)
        except contracts.ContractError:
            # 规则已不在 / 记录不合形状：这一条不收，其余照收（不让一条坏记录堵住小助手每一次同步）。
            continue
    # 本机读的全部任务（停用的也要：之后到的完成简报照样弹）；下发只发启用的，存货进货任务排在销售前面（F7：
    # 小助手照下发顺序逐个任务跑，同一时刻到点的进货文件先登记、先识别、先推送）。只发这台电脑这个成员读的
    # （ADR-021 第 4 批）：同一个池里的别的电脑、同一台电脑上的另一个成员都不跑它。补丁时还认不出电脑的任务由这条连接上
    # 报了它那个根目录的电脑接手（`readers.adopt`）。
    readers.adopt(context.connection, device, [row["id"] for row in roots])
    found = frappe.db.sql(f"""SELECT name, direction, enabled FROM `tab{RULE}`
            WHERE IFNULL(NULLIF(reader, ''), connection) = %s AND reader_device = %s ORDER BY creation""",
                          (context.connection, device), as_dict=True)
    rules = []
    for row in contracts.purchases_first([row for row in found if row.enabled]):
        rule = read(RULE, row.name)
        rules.append({"name": rule.name, "revision": int(rule.rule_revision or 0), "title": rule.title,
                      "root_id": rule.root_id, "folder": rule.folder or "", "run_day": int(rule.run_day or 0),
                      "run_time": rule.run_time, "active_since": _epoch(rule.active_since),
                      # 1 = 新任务：到点处理文件夹里还没处理过的所有文件（不拍底）；缺这个键或 0 的照旧拍底（旧小助手不认它）
                      "existing": int(rule.include_existing or 0),
                      # 收哪些扩展名（POS 导出，2026-10-13）：旧小助手不认这个键，照旧只收 PDF / 图片
                      "extensions": list(extensions(rule)),
                      "run_request": int(rule.run_request or 0), "ready": owner_ready(rule)})
        if pending.get(rule.name) != before.get(rule.name):
            live.changed(rule.name)  # 待处理数变了：开着的定时任务页重拉
    # 在途的一次最多问 500 份：一次查齐，不逐份读（同步每分钟一次，原来 500 份要 1,800 多条查询）
    watched = contracts.watch(body.get("watch"))
    found_files = {row.name: row for row in frappe.get_all(FILE, filters={"name": ["in", watched]}, fields=workbook.STATUS_FIELDS,
                                                           limit_page_length=len(watched), ignore_permissions=True)} if watched else {}
    mine = [found_files[name] for name in dict.fromkeys(watched) if name in found_files and _mine(found_files[name], context, device)]
    entries = workbook.statuses(mine) if mine else {}
    # 根目录上限（旧版 CC 桌面版不认这两个键，照旧封顶 20）与还被用着的根目录（ADR-020）
    reply = {"server_time": time.time(), "rules": rules, "entries": entries, "max_roots": contracts.MAX_ROOTS,
             **_in_use(context.connection, device), **identity}
    # 我们最新发布的 CC 桌面版（同心跳回复的形状）：只读文件夹的 MR.ERP 成员没有心跳，也从这里拿到新版。
    latest = release.latest()
    if latest:
        reply["companion_latest"] = latest
    # 本机任务的提醒与完成简报（1.4.4 起小助手带 `notices_after` 才查，弹系统通知用）：最多 20 条、最近 12 小时。
    if "notices_after" in body:
        reply["notices"] = _notices([row.name for row in found], body.get("notices_after"))
        # 这台电脑读的全部任务名（含停用的）：小助手据此清掉很久没再出现的任务的台账（1.4.4 起，旧版不认这个键）
        reply["rule_names"] = [row.name for row in found]
    return reply


def _notices(names, after):
    since = contracts.notices_after(after, time.time())
    try:
        items = notify.for_rules(names, since, contracts.NOTICE_LIMIT)
    except Exception:
        # 取提醒出错不拖垮文件夹同步（规则、上传都靠它）：这一轮不带，下一轮再取。
        frappe.log_error(title="Cowork folder notices failed", message=frappe.get_traceback()[-1500:])
        return []
    # 只给涉及的任务全是本机读的那几条（提醒与简报已按电脑分开写；任务之后换了电脑读，旧提醒也不跟过去）
    items = contracts.machine_notices(items, names)
    return [{key: item.get(key, "") for key in contracts.NOTICE_FIELDS} for item in items[:contracts.NOTICE_LIMIT]]


def _record_run(context, row, device):
    if not isinstance(row, dict):
        raise contracts.ContractError("cowork.folder.invalid")
    rule = _rule(row.get("rule"), context, device)
    key = hashlib.sha256(f"{rule.name}\0{contracts.run_key(row.get('run_key'))}".encode()).hexdigest()
    counts = {field: row.get(field) for field in ("found", "new_files", "skipped", "upload_failed")}
    if any(type(value) is not int or value < 0 for value in counts.values()):
        raise contracts.ContractError("cowork.folder.invalid")
    doc = read(RUN, key, for_update=True) if frappe.db.exists(RUN, key) else frappe.new_doc(RUN)
    if doc.is_new():
        trigger = row.get("trigger") if row.get("trigger") in ("schedule", "manual", "catch_up") else "schedule"
        doc.update({"input_key": key, "rule": rule.name, "connection": context.connection, "reader_device": device,
                    "trigger": trigger,
                    "started_at": now_datetime(), "run_owner": rule.rule_owner,
                    **_brief_slot(rule, trigger, row, counts["new_files"], key)})
    doc.update(counts)
    if row.get("scanned"):
        doc.scanned_at = doc.scanned_at or now_datetime()
    note = row.get("note")
    doc.note = contracts.text(note, maximum=500, optional=True) if note else doc.note
    write(doc)
    return doc.name


def _brief_slot(rule, trigger, row, new_files, name):
    """新运行记录（记录名 ``name``）归哪一份完成简报（`brief_group`，简报按（负责人, 分组, 电脑）合，
    `contracts.brief_groups`；口径见 `docs/work/2026-10-12-cc-closed-loop.md`）。

    定时 / 补跑：所属时刻优先用小助手报的（`runs[].slot`，1.4.4 起；离现在 40 天内才认），旧小助手不报就按任务的
    运行日与时间算不晚于现在的最近一次；分组就是这个时刻。立即运行没有所属时刻：同一负责人还没发简报、10 分钟之内
    开始的上一次立即运行在哪一批就并进哪一批（CC 一口气点几个任务仍是一份），否则自己起一批（分组 = 自己的记录名）；
    隔了几小时的立即运行各自一份，前一次卡住不拖后一次。补传（note=retry）只在真传上了新文件、且这条任务还有没发的
    非补传运行时并进那一份（同一时刻、同一分组），其余补传不出简报（免得每分钟一份）。"""
    if row.get("note") == "retry":
        if new_files > 0:
            found = frappe.db.sql(f"""SELECT name, slot_at, brief_group FROM `tab{RUN}` WHERE rule = %s
                AND brief_state = 'pending' AND IFNULL(note, '') != 'retry' ORDER BY started_at DESC LIMIT 1""",
                                  (rule.name,), as_dict=True)
            if found:
                return {"slot_at": found[0].slot_at, "brief_state": "pending",
                        "brief_group": contracts.group_of(found[0])}
        return {"slot_at": None, "brief_state": "skipped", "brief_group": ""}
    if trigger == "manual":
        found = frappe.db.sql(f"""SELECT name, slot_at, brief_group FROM `tab{RUN}` WHERE brief_state = 'pending'
            AND run_owner = %s AND `trigger` = 'manual' AND IFNULL(note, '') != 'retry' AND started_at >= %s
            ORDER BY started_at DESC LIMIT 1""", (rule.rule_owner, now_datetime() - contracts.BRIEF_BATCH), as_dict=True)
        return {"slot_at": None, "brief_state": "pending", "brief_group": contracts.group_of(found[0]) if found else name}
    now = time.time()
    slot = contracts.run_slot(row.get("slot"), now)
    if slot is None:
        slot = contracts.latest_slot(now, int(rule.run_day or 0), str(rule.run_time or "22:00"))
    slot_at = _naive(slot)
    return {"slot_at": slot_at, "brief_state": "pending", "brief_group": contracts.slot_group(slot_at)}


@frappe.whitelist(methods=["POST"])
def sync(**ignored):
    return _guarded("folder_sync", _sync)


# ── 登记一份文件：给出上传方式（签名直传原件桶，或经本接口分块） ─────────────────────────


def _begin(context, body):
    values = settings.config()
    device = readers.device_of(context)
    rule = _rule(body.get("rule"), context, device)
    if not rule.enabled:
        return {"skip": "cowork.folder.rule_disabled"}
    relpath = contracts.relpath(body.get("relpath"))
    filename = contracts.filename(body.get("filename"), extensions(rule))
    digest = contracts.sha256(body.get("sha256"))
    size = contracts.byte_size(body.get("byte_size"), 100 * 1024 * 1024)
    run = None
    if body.get("run_key"):
        run = hashlib.sha256(f"{rule.name}\0{contracts.run_key(body['run_key'])}".encode()).hexdigest()
    key = contracts.entry_key(rule.name, relpath, digest)
    if frappe.db.exists(FILE, key):
        entry = read(FILE, key, for_update=True)
        if entry.state != "registered":
            return {"entry": entry.name, "state": entry.state}
    else:
        if not owner_ready(rule):
            return {"skip": "cowork.folder.owner_not_ready"}
        entry = frappe.new_doc(FILE)
        # 文件记在读它的那台小助手名下（`reader`）：之后上传完成、取表格都由它来，按它核身份。
        entry.update({"input_key": key, "rule": rule.name, "connection": context.connection, "reader_device": device,
                      "run": run,
                      "relpath": relpath, "filename": filename, "byte_size": size, "sha256": digest,
                      "actor": rule.rule_owner, "state": "registered", "registered_at": now_datetime()})
        write(entry)
    if contracts.is_legacy_table(filename):
        # 旧版 Excel（.xls）读不了：登记成失败、写明原因，不上传（结果、简报里看得到，小助手记下不再传）
        entry.state, entry.last_code, entry.finished_at = "failed", contracts.XLS_NOT_SUPPORTED, now_datetime()
        write(entry)
        return {"entry": entry.name, "state": "failed", "code": entry.last_code}
    target = _upload_target(rule, entry)
    if target.get("direct"):
        entry.route = "direct"
        write(entry)
        if target.get("done"):
            return {"entry": entry.name, "state": "registered", "route": "direct", "uploaded": True}
        return {"entry": entry.name, "state": "registered", "route": "direct",
                "url": target["url"], "headers": target.get("headers") or {}}
    inline_max = values["inline_max_mib"] * 1024 * 1024
    if size > inline_max:
        entry.state, entry.last_code, entry.finished_at = "failed", "cowork.folder.too_large", now_datetime()
        write(entry)
        return {"entry": entry.name, "state": "failed", "code": entry.last_code}
    entry.route = "inline"
    write(entry)
    return {"entry": entry.name, "state": "registered", "route": "inline", "max_bytes": inline_max}


def request_key(entry_name):
    return "folder:" + entry_name


def _upload_target(rule, entry):
    from pearnly_cowork.files import service as originals

    point = "cowork_folder_target"
    frappe.db.savepoint(point)
    with _as(entry.actor):
        try:
            return originals.begin_direct(rule.workspace, entry.filename, int(entry.byte_size),
                                          request_key(entry.name), rule.client or None)
        except frappe.ValidationError:
            # 直传条件不满足（类型 / 大小 / 原件桶未开）：改走经本接口上传，由受理时按原规则再核一遍。
            frappe.db.rollback(save_point=point)
            frappe.clear_messages()
            return {"direct": 0}


@frappe.whitelist(methods=["POST"])
def begin(**ignored):
    return _guarded("folder_begin", _begin)


# ── 上传完成：直传的只记一笔；经本接口的原件先落在站点私有目录，等受理时建原件 ────────────────


def _finish(context, body):
    name = contracts.sha256(body.get("entry"))
    if not frappe.db.exists(FILE, name):
        raise contracts.ContractError("cowork.folder.entry_missing")
    entry = read(FILE, name, for_update=True)
    if not _mine(entry, context, readers.device_of(context)):
        raise contracts.ContractError("cowork.folder.entry_missing")
    if entry.state != "registered":
        return {"entry": entry.name, "state": entry.state}
    if entry.route == "inline":
        encoded = body.get("content")
        if not isinstance(encoded, str) or len(encoded) > (settings.config()["inline_max_mib"] * 1024 * 1024 * 4) // 3 + 8:
            raise contracts.ContractError("cowork.folder.size_invalid")
        try:
            content = base64.b64decode(encoded, validate=True)
        except ValueError as error:
            raise contracts.ContractError("cowork.folder.invalid") from error
        if len(content) != int(entry.byte_size) or hashlib.sha256(content).hexdigest() != entry.sha256:
            raise contracts.ContractError("cowork.folder.content_mismatch")
        inbox.put(entry.name, content)
    elif entry.route != "direct":
        raise contracts.ContractError("cowork.folder.invalid")
    entry.state = "uploaded"
    write(entry)
    from pearnly_cowork.folder_intake import pump

    pump.kick()
    return {"entry": entry.name, "state": entry.state}


@frappe.whitelist(methods=["POST"])
def finish(**ignored):
    return _guarded("folder_finish", _finish)


# ── 结果表格：一张发票一份，与网页导出的复核表同一模板 ───────────────────────────────


def _workbook(context, body):
    name = contracts.sha256(body.get("entry"))
    if not frappe.db.exists(FILE, name):
        raise contracts.ContractError("cowork.folder.entry_missing")
    entry = read(FILE, name)
    if not _mine(entry, context, readers.device_of(context)):
        raise contracts.ContractError("cowork.folder.entry_missing")
    history = body.get("history")
    with _as(entry.actor):
        filename, content, revision = workbook.render(entry, history)
    folder = contracts.result_folder(frappe.db.get_value(RULE, entry.rule, "result_folder"))
    return {"entry": entry.name, "history": history, "filename": filename, "revision": revision,
            "result_folder": folder, "content": base64.b64encode(content).decode("ascii")}


@frappe.whitelist(methods=["POST"])
def workbook_file(**ignored):
    return _guarded("folder_workbook", _workbook)


__all__ = ["begin", "finish", "owner_ready", "request_key", "sync", "workbook_file"]
