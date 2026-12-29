"""Authorized native preparation. No worker registration or external dispatch."""
from copy import deepcopy
import json
from dataclasses import asdict
from datetime import datetime, timedelta

import frappe
from frappe import _

from pearnly_core import site_time
from pearnly_cowork.access import own_company
from pearnly_cowork.access import scope
from pearnly_cowork.connections import access as connection_access
from pearnly_cowork.connections import service as connections
from pearnly_cowork.connections import preparation as preparation_sources
from pearnly_core.assistant import guided as assistant_guided
from pearnly_core.express_rules.push import effect as effect_rules
from pearnly_core.express_rules.push import face_stop as face_rules
from pearnly_core.express_rules.push import reuse, stock_acc_group
from pearnly_core.express_rules.targets import stock_groups
from pearnly_cowork.contracts import document_policy as policy_rules
from pearnly_core.express_rules.contracts import codes as code_rules
from pearnly_core.express_rules.contracts import pos as pos_contract
from pearnly_core.express_rules.contracts.history import primary_page, primary_page_fields
from pearnly_core.express_rules.contracts.push import clean_tax_id, explicit_direction, resolve_account_direction, resolve_posting_kind
from pearnly_cowork.history import document_policy, push_state, storage
from pearnly_cowork.push import choices as choice_store
from pearnly_cowork.push.application.provenance import original_history
from pearnly_cowork.push.automation import rules as automation_rules
from pearnly_cowork.push.automation import service as automation_service
from pearnly_core.write_precheck import account_suggest
from pearnly_core.express_rules.push import choices as choice_rules
from pearnly_cowork.push.express import decide as decide_rules
from pearnly_cowork.push.express import goods_posting
from pearnly_core.express_rules.push import payment as payment_rules
from pearnly_core.express_rules.push import book_questions, line_basis, new_item_negallow, pay_method, service_vat
from pearnly_cowork.push.express import pushed as pushed_rules
from pearnly_core.express_rules.push import address_cut, cost_recalc, written_check
from pearnly_core.express_rules.push import question_context
from pearnly_core.express_rules.push.common import SRC_CATEGORY, resolve_account_sourced
from pearnly_core.express_rules.push.prepare import prepare_express
from pearnly_core.express_rules.push.referenced import unread_lists
from pearnly_core.express_rules.push.preflight import ExpressContext
from pearnly_core.express_rules.push.history import flatten_history_for_mrerp
from pearnly_core.express_rules.push.common import parse_invoice_date
from pearnly_cowork.push.mrerp import runner
from pearnly_cowork.push.native import service as ledger
from pearnly_core.express_rules.receipts import derive_external_ref, express_prior_number
from pearnly_cowork.targets.choice import endpoint_with_account_choice
from pearnly_cowork.targets.contracts import TargetSelectionError
from pearnly_core.express_rules.targets import account_match
from pearnly_cowork.targets.freeze import freeze_target
from pearnly_core.express_rules.targets.identity import normalize_express_account_key, same_company_account_sets
from pearnly_cowork.targets.selection import resolve_account_choice


def _context(doc, loaded, account=""):
    return ledger.ReservationContext(actor=frappe.session.user, workspace=doc.workspace,
        client=doc.client or "", history=doc.name, history_version=int(doc.record_version),
        connection=loaded.doc.name, account_key=account,
        branch="legacy", binding_generation=0,
        connection_revision=loaded.revision)


def _view(row):
    """A preparation receipt, never credentials, transport payload or raw reply."""
    result = {key: row.get(key) for key in (
        "name", "status", "revision", "history", "connection", "history_version",
        "connection_revision", "reason", "result_unknown", "replayed", "blocked_by", "blocked_reason", "withdrawing")}
    result["checks"] = deepcopy(row.get("checks") or [])
    target = row.get('frozen_target') or {}
    evidence = target.get('preparation_evidence') or {}
    result['preparation_states'] = deepcopy(evidence.get('states') or {})
    # 这份准备能不能确认：录入人自己的电脑（定时任务：读文件夹的那台）里至少一台够得到这份账套（电脑关着也算，D4；
    # 第 51–53 条）。只对还没确认的 Express 准备查一次。旧名 `has_reported_credential` 保留同一个值（实验室脚本与旧调用方读它）。
    writer = bool(target.get('adapter') == 'express' and row.get('status') == 'prepared'
                  and int(evidence.get('version') or 1) >= 2
                  and ledger.has_writer(row.get('connection'), row.get('account_key'), actor=row.get('actor') or '',
                                        route_device=row.get('route_device') or ''))
    result['has_writer'] = result['has_reported_credential'] = writer
    result["external_reference"] = derive_external_ref(
        (row.get("frozen_target") or {}).get("adapter"), row.get("response_body"), row.get("status"))
    return result


def _document_block(doc):
    """转账凭条 / 预扣税凭证这类录不录还没选、或选了不录入 → 原因码（`contracts.document_policy`）；能推回 None。"""
    fields = primary_page_fields(json.loads(doc.pages or "[]"))
    return policy_rules.push_block(fields, document_policy.read(doc.workspace))


OPERATOR_OWNED = "push.operator_owned"
RESULT_UNKNOWN = "push.result_unknown"
OPERATOR_DONE = ("success", "cancelled")


def last_withdrawn(history) -> str:
    """这张票最近一次被人撤回的推送记录名，没有回空串（`push.native.service.last_withdrawn`）。各入口算请求号时带上：撤回后票上什么都没
    留下，不带的话又算出第一次那个号、拿回已撤的旧记录，怎么推都停下（D-177）。"""
    return ledger.last_withdrawn(history)


def operator_owned(doc) -> bool:
    """这张单交给了代录（最近一次推送的载荷带代录标记 ``entry_mode=operator``，共用层 ``express_operator``）且还没录成、
    没撤掉：归代录，直写不接。代录批次里跳过 / 撤掉（推送记录 cancelled）或录成后才回到直写。"""
    record = getattr(doc, "last_push_record", None)
    if not record:
        return False
    from pearnly_core.express_operator import contracts as operator_contracts

    row = frappe.db.get_value("Cowork Push Record", record, ["status", "payload_json"], as_dict=True)
    return bool(row) and row.status not in OPERATOR_DONE and operator_contracts.is_operator(row.payload_json)


def _touched(doc) -> bool:
    """这张票（加锁读出的现值）人改过或推过：改单次数不为 0，或票上已有推送状态 / 推送记录。同定时任务与扫描挑票的口径
    （`folder_intake.push.push_one`、`push.automation.sweep.candidates`）；推送原因不算（定时任务停下记过原因的票照常重推）。
    人在网页推送不升 ``record_version``（`push_state.mirror` 只改推送那几栏），只比版本挡不住。"""
    return bool(int(getattr(doc, "edit_count", 0) or 0) or getattr(doc, "last_push_status", None)
                or getattr(doc, "last_push_record", None))


# 同一请求号沿派生号最多往下找几跳（12-15 b）：每跳是人对同一张票同一意图又点了一次、而上一份准备没交出去就走不通（例：一直没有能写的电脑）；
# 20 次之后照旧报请求冲突，不让一次调用无界地找下去。为什么是 20：票一改、连接一变请求号就整个换了，链只在「同一张、同一版本、同一意图、
# 一直推不出去」时变长，现实里人点不到 20 次；每跳是一次主键加锁读，20 跳也只在毫秒级
REPLAY_HOPS = 20


def prepare(history, connection, request_key, expected_history_version, expected_connection_revision,
            account_set_key=None, catalog_request_id=None, catalog_revision=None, posting_kind=None,
            *, confirm_duplicate=False, fixed=None, route_device="", automation=None, operator=None,
            unattended=False):
    """``operator``：代录 Express 的批次信息（``{"id", "index", "total", "start_at"}``，共用层 ``express_operator``）：载荷加代录
    标记（载荷 16），交给那台电脑的 CC 桌面版在 Express 界面里录，不直写。
    ``route_device``：定时任务读文件夹的那台电脑，冻结在 Express 推送记录上、只有它写（ADR-021 第 51 条；云端 Express 的账不冻结，
    由云端那台写）；网页、手机、LINE、CC 发起的不给，由录入人自己的电脑写。

    ``automation``（数字会计员第 3 期第 5 条）：无人值守的自动推（定时任务、网页上传 / LINE 的扫描）给 ``{class, tier,
    trigger, reasons}``，冻结进目标并加领单重核用的指纹（`push.automation.service.current_hash`）；人发起的不给。人推一张有
    提议的票时，推出去的与提议比的结果冻结成 ``proposal``（第 7 条证据）。

    ``unattended``：无人值守的推送（文件夹定时任务 `folder_intake.push.push_one`、自动推送扫描 `push.automation.sweep`）给 True。
    它们判「没人改过、没推过」用的是锁之前的普通读，判完到这里之间人可能刚在网页推了这张：锁住票之后按现值再核一次
    （`_touched`），人改过、推过就回 ``{"status": "human"}``，不建推送记录（11-28 ④ A2 #1 / #3）。人发起的不给，不受影响。"""
    scope.require("intake")
    doc = storage.read(history)
    loaded = connections.read_for_push(connection, doc.workspace, doc.client, lock=True)
    # Same lock order as connection refresh and ledger: connection before history.
    doc = storage.read(history, for_update=True)
    context = _context(doc, loaded)
    intent = {"history": history, "connection": connection,
        "expected_history_version": storage.revision(expected_history_version),
        "expected_connection_revision": storage.revision(expected_connection_revision),
        "account_set_key": account_set_key or None, "catalog_request_id": catalog_request_id or None,
        "catalog_revision": storage.revision(catalog_revision) if catalog_revision is not None else None,
        "posting_kind": posting_kind or None}
    if confirm_duplicate:
        # 只在点了「仍然推送」时写进意图：老的请求键回放时意图照旧对得上。
        intent["confirm_duplicate"] = True
    if posting_kind not in (None, "", "service", "stock"):
        frappe.throw(_("push.posting_kind_invalid"))
    previous = ledger.lookup_request(context, request_key)
    retired = set()
    while previous and (previous.get("frozen_target") or {}).get("request_intent") == intent \
            and ledger.retire_replayed(context, previous["name"]) is True:  # loop-query: 最多 REPLAY_HOPS（20）跳，每跳主键一行
        # 回放出来的是没交出去、已经走不通的旧准备（确认失败后留下或撤掉的，12-15 b）：换派生号当场重新准备，
        # 用户点原按钮就闭环，不重填；交出去过的照旧回放，不会写两次。这一次调用只沿派生号往下找、最后只准备一份；
        # 链有界（同一条不走第二次、最多 REPLAY_HOPS 跳），到头仍走不通就照旧报请求冲突，绝不循环
        retired.add(previous["name"])
        if len(retired) > REPLAY_HOPS:
            frappe.throw(_("push.request_conflict"))
        request_key = ledger.successor_key(request_key, previous["name"])
        previous = ledger.lookup_request(context, request_key)  # loop-query: 同上，最多 20 跳、主键一行
        if previous and previous.get("name") in retired:
            frappe.throw(_("push.request_conflict"))
    if previous:
        if (previous.get("frozen_target") or {}).get("request_intent") != intent:
            frappe.throw(_("push.request_conflict"))
        # Resolve immutable original references again: revoking the old invoice
        # must not leave an idempotency key as an access capability to its ERP ID.
        original_history(doc)
        return _view(previous)
    if unattended and _touched(doc):
        # 放在请求号回放之后：自己上一次同号的那条照旧回原记录（幂等）；放在版本比对之前：人改过的票回 human，不记成失败
        return {"status": "human", "history": doc.name, "connection": connection}
    held = ledger.unresolved(doc)
    if held:
        # 上次推送结果不明、还没核对：回那一条，不另推；换一份账套也不行（原来那本里可能已经有了，用户 12-24）。放在版本比对与各道
        # 前置检查之前：票上照旧停在「结果不明」，不被别的失败原因盖掉
        return _view(held) if held["connection"] == connection else \
            {key: held[key] for key in ("status", "history", "result_unknown", "blocked_reason")}  # 别的连接的细节不给：这里只核过这一条
    if int(doc.record_version) != intent["expected_history_version"] or loaded.revision != intent["expected_connection_revision"]:
        storage.conflict()
    adapter = loaded.endpoint.get("adapter")
    if adapter in ("express", "mrerp") and not str(account_set_key or "").strip():
        # 没带账套键的一律先拦（写账必须带明确账套，12-01）：以前 Express 落到目录证据里报「目录证据无效，请刷新后重新选择」
        # （selection_invalid，刷新也选不出来，重试不闭环），MR.ERP 落到连接默认账套 6:1。网页先「仅识别」再推的票就是这样（12-15）。
        frappe.throw(_("Choose the year and account set first."))
    if adapter not in ("express", "mrerp"):
        frappe.throw(_("push.adapter_not_connected"))
    if frappe.conf.get("pearnly_cowork_erp_push_enabled") not in (True, 1):
        return {"status": "disabled", "reason": "ERR_EXPRESS_DISABLED", "history": doc.name, "connection": connection}
    blocked = _document_block(doc)
    if blocked:  # 原因码由提交记在票上，复核页按码出文案与「录入 / 不录入」按钮
        frappe.throw(blocked)
    if not operator and operator_owned(doc):
        # 交给代录、还没录成的单：直写一律不接（主会话 10-27；待处理里回答选择只记下，由代录去录）
        frappe.throw(_(OPERATOR_OWNED))
    if adapter != "express" and pos_contract.present(primary_page(json.loads(doc.pages or "[]"))):
        # POS 日汇总票的付款方式拆分只按 Express 原生记法写（`contracts/pos.py`）：推往别的 ERP 会全额记成现金
        frappe.throw(pos_contract.EXPRESS_ONLY)
    if adapter == "mrerp":
        return _view(_prepare_mrerp(doc, loaded, request_key, intent, account_set_key,
                                    catalog_request_id, catalog_revision, operator=operator,
                                    route_device=route_device))
    try:
        target = freeze_target(loaded.endpoint, access=loaded.access, evidence=loaded.evidence,
            account_set_key=account_set_key, request_id=catalog_request_id, revision=catalog_revision)
        choice = resolve_account_choice(loaded.endpoint, tenant_id=loaded.access.tenant_id,
            user_id=loaded.access.user_id, account_set_key=account_set_key,
            state={"snapshot": loaded.evidence.snapshot or {}})
    except TargetSelectionError as error:
        frappe.throw(_(error.code), frappe.PermissionError if error.status_code == 403 else frappe.ValidationError)
    if route_device and not operator:
        # 定时任务的票推往云端 Express 的账：读文件夹的那台够不到，不钉它（待处理里重推的也经这里，12-22）
        route_device = ledger.route_device(loaded.doc.name, target.account_set, route_device)
    selected = endpoint_with_account_choice(deepcopy(loaded.endpoint), choice)
    fixed = _fixed(doc.name, loaded.doc.name, target.account_set, fixed)
    own_tax, own_company_name = _own_tax(doc, loaded.doc.name, target.account_set, lock=True)
    history_value = storage.project(doc)
    history_value.update(id=doc.name, client_id=doc.client or None,
        tenant_id=loaded.access.tenant_id, workspace_client_id=doc.workspace)
    prior = original_history(doc)
    context = _context(doc, loaded, target.account_set)
    receipt = ledger.read_success(context=context, history=prior)
    prior_docnum = None
    if receipt:
        prior_docnum = express_prior_number(receipt.get("response_body"))
        if not prior_docnum:
            frappe.throw(_("push.prior_document_number_missing"))
    pages = history_value.get("pages") or []
    primary = primary_page(pages)
    flat = flatten_history_for_mrerp(history_value)
    invoice_date = parse_invoice_date(flat.get('invoice_date') or (flat.get('fields') or {}).get('date'))
    account_tax = _account_tax(_account_row(loaded, target))
    fields = choice_rules.ticket_fields(primary.get("fields"), doc.name, _own_tax_ids(own_tax, own_company_name, account_tax))
    seller_tax = clean_tax_id(fields.get("seller_tax") or fields.get("seller_tax_id"))
    direction = resolve_account_direction(flat, history_value, own_tax_id=own_tax, account_tax_id=account_tax)
    _mark_walk_in(fields, direction, primary)
    _require_matching_account(loaded, target, fields, invoice_date)
    if direction and not explicit_direction(flat, history_value):
        # 按税号判出的方向交给预检当明确方向（预检与这里同一套判定，账套税号也给它）
        history_value["direction"] = direction
    preparation, evidence = preparation_sources.collect(loaded, target,
        seller_tax=seller_tax if direction == 'purchase' else '',
        invoice_date=invoice_date.isoformat() if invoice_date else None)
    # Choice clears other-account caches before applying attributed observations.
    selected['config'].update(deepcopy(preparation['reported_config']))
    selected['config']['book_facts'] = _book_facts(preparation['reported_config'])
    _apply_stock_group(selected['config'], loaded.doc, target.account_set)
    today = site_time.today()
    # 商品单的入账方式这家公司选过就照选的（没声明、会交人的那类，`push.express.goods_posting`）；意图里仍是调用方给的值
    posting_kind, _posting_from, decision = _posting_decision(
        doc, loaded.doc.name, lambda: _account_row(loaded, target), posting_kind, flat, direction, selected['config'],
        today, lambda kind, **more: _decisions(loaded.doc.name, target.account_set, flat, fields, direction, kind,
                                       selected['config'], preparation, fixed, **more,
                                       siblings=lambda: _same_company(loaded, target.account_set),
                                       account_row=lambda: _account_row(loaded, target),
                                       since=getattr(doc, "creation", None), refused=_refused(doc),
                                       unattended=unattended))
    # 目录还是旧版 CC 报的、电脑已经更新了：先请它重读，读回再判（D-235）
    judged = connections.catalog_full(loaded.doc.name, target.account_set)
    if not judged:
        masters = connections.ensure_account_masters(loaded.doc.name, target.account_set)
        wait = catalog_wait(masters, decision, fields, posting_kind, asking=not unattended)
        if wait:
            if masters.get("requested"):
                frappe.db.commit()
            frappe.throw(wait["message"])
    deferred = []
    if decision["needed"]:
        masters = connections.ensure_account_masters(loaded.doc.name, target.account_set)
        # 电脑离线、对方资料没读到：对方这一项不在这里等，照旧排队，电脑上线来领时按读回的主档再判（`defer_unread`）
        deferred = defer_unread(decision["needed"], masters)
        wait = masters_wait(masters, decision["needed"])
        if wait:
            # 要选的科目没有可选值（科目表还没读到）：不留一条「待人选」却没得选的记录，说清楚、读到后再推。
            # 读的请求先提交（下面抛错会整笔回滚）；没到这一步时请求随这次准备一起提交，中途不提交、不放锁。
            if masters.get("requested"):
                frappe.db.commit()
            frappe.throw(wait["message"])
    if decision["needed"]:
        # 拿不准的项（对方档 / 存货 / 费用科目 / 付款 / 抵进项 / 部门）还没人选：不发小助手，停在这里等人选一次。
        # 费用科目带上建议（只看存着的历史，这里不请电脑读、不提交）
        _suggest(decision["needed"], loaded.doc.name, target.account_set, fields, selected['config'])
        kinds = ",".join(dict.fromkeys(item["kind"] for item in decision["needed"]))
        row = ledger.reserve(context=context, request_key=request_key, frozen_target={**asdict(target),
            "request_intent": intent, "connection_revision": loaded.revision, "original_history": prior,
            "preparation_date": site_time.today().isoformat(),
            "own_tax_id": own_tax, "own_tax_basis": OWN_TAX_BASIS, "own_company": own_company_name,
            "preparation_evidence": evidence,
            **ledger.writer_scope(loaded.doc.name, target.account_set)},
            frozen_payload={"adapter": "express", "choice_needed": decision["needed"]},
            disposition="manual", reason=f"choice_needed:{kinds}", checks=[], route_device=route_device)
        return _view(row)
    selected['config']['choices'] = decision["applied"]
    prepared = prepare_express(selected, history_value, posting_kind=posting_kind,
        context=ExpressContext(enabled=True, today=today, own_tax_id=own_tax, account_tax_id=account_tax,
            tenant_id=loaded.access.tenant_id, mappings=preparation["mappings"],
            supplier_profile=preparation["supplier_profiles"].get(seller_tax),
            bank_index=preparation["bank_index"], prior_docnum=prior_docnum))
    payload = prepared.payload or {}
    disposition, reason = prepared.disposition, prepared.reason or ""
    if disposition == "ready":
        # 账套已有库存品、这张要新建库存品又没选过组：写账规则不定组、电脑照抄挂得最多的那组，那组不合格写账时才停（11-19 真机）。
        # 判据在共用层（ERP 同用）：证明不了众数组合格的，合格 1 个就带上、几个停下选一次、一个都没有停下
        group = stock_acc_group.new_item_group(payload, selected['config'])
        if group.acccod:
            payload = {**payload, "stock_acccod": group.acccod}
        elif group.fail_reason:
            disposition, reason = "manual", group.fail_reason
    if confirm_duplicate and payload:
        # 小助手的查重闸认这个键：Express 已有同号不同内容 / 上一版还在时，会计确认过就照写（`duplicate_gate`）。
        payload["duplicate_confirmed"] = True
    # 电脑来领时只核这一份（证据 v2，D5）：服务端事实 + 这份载荷实际用到的主档行，不比日期、电脑、版本
    # 准备时还没读到的主档表（新账套从没读过、电脑离线排队，或旧版不报的表，12-15 a）：这几类不进指纹，电脑上线读回后领单不再判
    # 「目标已变」，改由领单把关逐类核本单用到的码（`native.service.masters_gate`）
    masters_unread = unread_lists(preparation.get("reported_config") or {})
    evidence = {**evidence, "basis_hash": ledger.basis_hash(preparation, payload, masters_unread=masters_unread)}
    frozen = asdict(target)
    frozen.update(request_intent=intent, connection_revision=loaded.revision,
        original_history=prior, preparation_date=today.isoformat(), own_tax_id=own_tax, own_tax_basis=OWN_TAX_BASIS,
        own_company=own_company_name, preparation_evidence=evidence, **ledger.writer_scope(loaded.doc.name, target.account_set))
    if decision.get("decided_by"):
        # 每一类按什么定的（账套记忆 / 公司规则 / Express 历史 / 任务默认），经 F19 的 written 交给 CC 说清楚
        frozen["decided_by"] = dict(decision["decided_by"])
    if decision.get("company_rules"):
        # 用上的是哪几条公司规则（编号、对象、值、范围）：CC 照这里说是哪一条，规则之后删了改了也说得对
        frozen["company_rules"] = [dict(item) for item in decision["company_rules"]]
    # 推后核对拿票面的对方税号、所选档（没选就是票面）的分店比实际挂到的对方档（数字会计员第 3 期第 6 条，`ack` 里比）
    frozen["party_face"] = written_check.face(direction, fields, payload)
    if masters_unread:
        frozen[ledger.MASTERS_UNREAD] = masters_unread
    if judged or unattended:
        # 单位题按带全的目录判过了；没人在场的本来就照写不停（用户 12-23）。没有这一项的，更新过的电脑来领时再核一次（`masters_gate`，D-235）
        frozen[ledger.CATALOG_JUDGED] = True
    if deferred:
        # 对方资料没读到时排的队（12-15 主会话定 A）：电脑来领时先核这几个对方（`native.service.masters_gate`）
        frozen[PARTY_UNREAD] = deferred
    if automation:
        subjects = automation_rules.subjects(direction, fields, pos=isinstance(payload.get("pos"), dict))
        account_row = _account_row(loaded, target)
        # 账套记忆定、判成 A 的科目 / 现 / 赊（R1，10-18）：领单时再看一次同账套有没有人刚把同一个记忆值改掉
        overrule = automation.get("overrule") or None
        frozen["automation"] = automation_rules.frozen(
            automation.get("class"), automation.get("tier"), automation.get("trigger"), automation.get("reasons") or (),
            automation_service.current_hash(doc.record_version, loaded.doc.name, target.account_set,
                                            account_row, subjects, overrule), subjects, overrule)
        # 写入核不上时按这一行认公司、立刻降到 L0（回执里不再读连接目录）
        frozen["automation"]["account_row"] = account_row
    else:
        outcome = _proposal_outcome(doc, loaded.doc.name, target.account_set, fields, direction, payload,
                                    lambda: _account_row(loaded, target))
        if outcome:
            frozen["proposal"] = outcome
    if operator and disposition == "ready":
        # 旧版电脑的代录只认单位框带出来的单位：排队前换好，换不尽的停下（同 ERP `express.push.operator_units`）；没报物料单位的判不了，照旧
        from pearnly_core.express_rules.push import desktop_units

        from pearnly_cowork.connections import pool

        peer = pool.presence(loaded.doc.name).get(route_device) or {}
        payload, unfit = desktop_units.for_operator(payload, selected['config'].get('book_facts'), peer.get('payload_version'))
        if unfit:
            disposition, reason = "manual", unfit
    if operator and disposition == "ready":
        from pearnly_core.express_operator import contracts as operator_contracts

        # 定制菜单的子菜单多个候选（评估 2026-11-05 修法 D）：这家这本账套这种单记住的菜单文字，与按票面付款文字认的现金 / 转账
        payload = operator_contracts.for_operator(
            payload, operator, form_choice=choice_store.operator_form(loaded.doc.name, target.account_set,
                                                                      payload.get("doctype")),
            pay_route=operator_pay_route(fields),
            # 中途配方外的业务选择框这份账套答过的（CC 桌面版 1.12.23 照点，旧版忽略）
            dialog_answers_by_digest=choice_store.operator_dialogs(loaded.doc.name, target.account_set))
    row = ledger.reserve(context=context, request_key=request_key, frozen_target=frozen,
        frozen_payload=payload,
        disposition="prepared" if disposition == "ready" else "manual",
        reason=reason, checks=prepared.preflight.checks_json(), route_device=route_device)
    return _view(row)


def operator_pay_route(fields) -> str:
    """代录载荷 ``operator.pay_route``：票面付款文字（识别出的付款方式；印了收现金 / 找零的算现金）按共用规则认现金 / 转账，
    定不下来回空（`pearnly_core.express_operator.menu_choice.pay_route`）。``posting_payment_manual`` 是现购 / 赊购，不是付款途径，不看。"""
    from decimal import Decimal, InvalidOperation

    from pearnly_core.express_operator.menu_choice import pay_route

    def positive(value) -> bool:
        try:
            return Decimal(str(value or "0").replace(",", "").strip() or "0") > 0
        except InvalidOperation:
            return False

    fields = fields or {}
    texts = [fields.get("payment_method")]
    if positive(fields.get("cash_amount")) or positive(fields.get("change_amount")):
        texts.append("cash")
    return pay_route(*texts)


def _proposal_outcome(doc, connection, account_set, fields, direction, payload, account_row=None):
    """人推一张有提议（``auto_proposal``）的票：推出去的与提议比（`push.automation.rules.compare`，带上不同的项提议的值与推出去的
    值，统计复核行为用）；没有提议回 None。人在复核时改的账套记忆值另经 `push.choices.record` 记改值（R1）。"""
    raw = getattr(doc, "auto_proposal", None)
    try:
        proposed = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    if not isinstance(proposed, dict):
        return None
    if callable(account_row):
        account_row = account_row()  # 有提议才取目录这一行
    chosen = automation_service.chosen_kinds(connection, account_set, fields, direction, payload, proposed.get("at"),
                                             account_row)
    return automation_rules.compare(proposed, payload, chosen=chosen, edited=int(getattr(doc, "edit_count", 0) or 0) > 0)


def _goods_posting(doc, connection, account_row, posting_kind, flat, direction, config, today, vat_choice=None):
    """这次用的入账类型与来源（`push.express.goods_posting.resolve`）：本票 / 本批声明的照用；永续 / 混合库存账套里没声明的
    商品单，这家公司（按推往账套的目录行认，同 `companies.identity`）选过「走库存 / 记费用」就用选的；都没有回 (None, "")。
    ``account_row`` 可以是取那一行的函数：只有这张单会因没声明交人时才取目录行、读这个工作空间记的选择。``vat_choice``：
    这家选过的小票 / 简易税票抵不抵进项（映射器按它定车道，`field_rules.lane_verdict`）。CC 对话里（引导模式）账套还没报记账画像、
    带明细的进项（`goods_posting.unreported`，判定卡也问这一题）同样读这家选的（11-30：答了不认，再判仍是预选、写不了）。"""
    fields, declared = flat.get("fields") or {}, resolve_posting_kind(posting_kind, flat)
    guided = assistant_guided.active()
    chosen = None
    if not declared and (goods_posting.blocked(fields, direction=direction, config=config, posting_kind=None,
                                               today=today, vat_choice=vat_choice)
                         or guided and goods_posting.unreported(fields, direction=direction, config=config,
                                                                posting_kind=None)):
        company = goods_posting.company_key(connection, account_row() if callable(account_row) else account_row)
        chosen = policy_rules.goods_posting(document_policy.read(doc.workspace), company) if company else None
    return goods_posting.resolve(fields, direction=direction, config=config, posting_kind=declared, chosen=chosen,
                                 today=today, vat_choice=vat_choice, guided=guided)


def _posting_decision(doc, connection, account_row, posting_kind, flat, direction, config, today, decide):
    """入账类型与这张票的选择一起定 → ``(posting_kind, posting_from, decision)``。先按声明 / 公司选过的定入账类型、再判选择
    （``decide(入账类型)`` = `_decisions`）；选择里有这家记过的小票 / 简易税票抵不抵进项（``applied["vat"]``）时，映射器按它定
    车道，入账类型按同一个值再定一次，变了就按新的重判（审查处理 10-16：选了抵进项的小票在永续账套里同样会交人，原先公司的
    入账方式不套用，复核页点了按钮也推不动）。重判时记付款方式那一笔同值不重写（`push.choices.record`）。"""
    kind, source = _goods_posting(doc, connection, account_row, posting_kind, flat, direction, config, today)
    decision = decide(kind, undeclared_lines=_per_line(kind, flat, direction, config, today))
    vat = (decision.get("applied") or {}).get("vat")
    if vat and source != goods_posting.DECLARED:
        again = _goods_posting(doc, connection, account_row, posting_kind, flat, direction, config, today,
                               vat_choice=vat)
        if again != (kind, source):
            kind, source = again
            decision = decide(kind, undeclared_lines=_per_line(kind, flat, direction, config, today, vat))
    return kind, source, decision


def _per_line(kind, flat, direction, config, today, vat_choice=None) -> bool:
    """没声明入账类型、这家公司也没选过、推往这份账套会交人（永续 / 混合库存账套的商品单）：按行问「存货对照」（存货 / 新建存货 /
    记费用，11-06 按行选），不再整张问「走库存 / 记费用」。周期制账套、声明过的、公司选过的照旧。"""
    return not kind and goods_posting.blocked((flat.get("fields") or {}), direction=direction, config=config,
                                              posting_kind=None, today=today, vat_choice=vat_choice)


def _posting_history(connection, account_set, fields, direction, posting_from):
    """按公司选入账方式的进项商品单：这家供应商在这份账套里 Express 历史定下的入账方式（``stock`` / ``service``，
    `readback.history_rules.posting_settled`，用户 10-17）；不是按公司选的、销项、没有 v3 历史或没定下回空串。

    经钩子 ``cowork_push_account_history`` 只读存着的那份（不请电脑、不写库，同 `_settled_account`）；只给自动推前的判档用
    （`push.application.assess`），值仍取公司选的。"""
    if posting_from != goods_posting.COMPANY_CHOICE or direction != "purchase":
        return ""
    seller = {"tax": fields.get("seller_tax") or fields.get("seller_tax_id") or "", "name": fields.get("seller_name") or ""}
    for path in frappe.get_hooks("cowork_push_account_history") or []:
        found = (frappe.get_attr(path)(connection, account_set, seller, False) or {}).get("posting")
        if isinstance(found, dict) and found.get("kind") in policy_rules.GOODS_POSTING_VALUES:
            return found["kind"]
    return ""


def _apply_stock_group(config, connection, account_set):
    """存货科目组每个账套选一次（用户 2026-09-28）：这份账套选过就用它，新建库存品都挂它；没选过照旧。选过的组已不在这份账套的合格
    名单里当没选过（`stock_groups.still_fit`，11-22），推送试算判出 ``stock_group`` 重新问。"""
    chosen = stock_groups.chosen(connection.get("stock_acc_groups"), normalize_express_account_key(account_set),
                                 config.get("reported_stock_acc_groups"))
    if chosen:
        config["stock_acccod"] = chosen


_ACCOUNT_CONFLICTS = account_match.CONFLICT_MESSAGES


def _account_row(loaded, target):
    """推往的这份账套在连接目录快照里的那一行（带 attributes：税号、会计期间）；目录里没有回 None。"""
    return _account_row_of(loaded, target.account_set)


def _account_row_of(loaded, account_set):
    """同 :func:`_account_row`，按账套键找（还没冻结推送目标时用，例如卡上判方向）。"""
    rows = (loaded.evidence.snapshot or {}).get("account_sets") or []
    if isinstance(rows, str):
        rows = json.loads(rows)
    key = normalize_express_account_key(account_set)
    return next((row for row in rows if isinstance(row, dict)
                 and normalize_express_account_key(row.get("source_id")) == key), None)


def _account_tax(account):
    attributes = (account or {}).get("attributes")
    return clean_tax_id(attributes.get("tax_id")) if isinstance(attributes, dict) else ""


def _require_matching_account(loaded, target, fields, invoice_date):
    """单据日期不在用户选的账套的会计期间里就不推（Express 自己也拒，规则见 `targets/account_match.py`）。票面本方税号、
    本方分店与账套不同、次年段而新年度账套已建都不拦（用户 2026-11-04：Express 不拦，直写与代录同步）。"""
    account = _account_row(loaded, target)
    facts = {**fields, "date": invoice_date.isoformat() if invoice_date else fields.get("date")}
    reason = account_match.conflict("express", account, fields=facts)
    if reason:
        frappe.throw(_(_ACCOUNT_CONFLICTS[reason]))


def _fixed(history, connection, account_set, fixed):
    """这张票已定的选择（`{kind: value}`，优先于账套记忆、不写进账套记忆）。

    调用方给了（文件夹后台推送，`{}` 也算给了）就照用；没给（None：网页复核页、手机、CC 重推）就按登记的提供者取
    （`cowork_push_fixed_choices`，定时任务的默认处理）。push 域不导入提供者所在的域；对方档不在此列。"""
    if fixed is not None:
        return fixed
    found = {}
    for path in frappe.get_hooks("cowork_push_fixed_choices") or []:
        found.update(frappe.get_attr(path)(history, connection, account_set) or {})
    return {kind: value for kind, value in found.items() if kind != "party"} or None


def _company_rules(connection, account_set, account_row):
    """这份账套所属公司的规则（第 2 期统一客户规则，钩子 ``cowork_push_company_choices``，`companies.rules.for_push`；
    push 域不导入 companies）：回 (``{"branch", "rules"}`` 或 None, 取到没有)。不缓存；钩子出错记日志、回 (None, False)，
    调用方这一张不用「历史已定」（免得规则没读到却按别的来源自动写）。``account_row`` 可以是取那一行的函数（有钩子才取）。"""
    for path in frappe.get_hooks("cowork_push_company_choices") or []:
        try:
            if callable(account_row):
                account_row = account_row()
            # 一批单一起判定时同一份账套的规则只取一次（只读）
            found = reuse.once(("company_rules", path, connection, account_set),
                               lambda: frappe.get_attr(path)(connection, account_set, account_row))  # noqa: B023
        except Exception:  # noqa: BLE001 — 取规则失败只让这一张多问一次，不挡推送
            frappe.log_error(title="Cowork push company choices failed", message=frappe.get_traceback()[-1500:])
            frappe.clear_messages()
            return None, False
        if found:
            return found, True
    return None, True


def _reported_tax(connection, account_set) -> str:
    """这份 Express 账套自己上报的税号（同准备时的 :func:`_account_tax`，取连接最近一次的目录）。别的 ERP 准备时不看它，读不到目录的回空串。"""
    try:
        facts = connections.account_set_facts(connection)
    except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError):
        frappe.clear_messages()
        return ""
    if facts.get("adapter") != "express":
        return ""
    key = normalize_express_account_key(account_set)
    return _account_tax(next((row for row in facts.get("account_sets") or () if normalize_express_account_key(row.get("source_id")) == key), None))


def expensed_vat_reader():
    """→ ``(票, 主页字段, 方向) → 这张票面的税额写进账本时是不是并进成本``（卡片显示要写的税额用，12-23）。答案 = 这份账套记过的 +
    这家公司的规则，同推送判定；一批单内同一份账套只取一次。推往哪还没定的回 False。"""
    kept, owns = {}, {}

    def expensed(doc, fields, direction) -> bool:
        connection, account_set = doc.get("push_connection"), doc.get("push_account_set")
        if direction != "purchase" or not connection or not account_set:
            return False
        key = (connection, account_set)
        if key not in kept:
            company, _read = _company_rules(connection, account_set, None)
            merged, _sources = decide_rules.company_choices.overlay(choice_store.remembered(connection, account_set),
                                                                    (company or {}).get("rules") or (), (company or {}).get("branch") or "")
            kept[key] = merged.get("vat") or {}
        own = (doc.get("workspace"), *key)
        if own not in owns:
            found = own_company.resolve(doc.get("workspace"), connection=connection, account_set=account_set)
            owns[own] = _own_tax_ids(found[0], found[2], _reported_tax(connection, account_set))
        return choice_rules.expensed_vat(choice_rules.ticket_fields(fields, doc.get("name"), owns[own]), kept[key])

    return expensed


def _decisions(connection, account_set, flat, fields, direction, posting_kind, config, preparation, fixed=None,
               siblings=None, account_row=None, *, since=None, undeclared_lines=False, refused="", unattended=False,
               ask_units=None):
    """这张票在这份账套里的选择（规则见 `push/express/choices.py`）：记过的套用，缺的列出来要人选。

    票上会计明确改过的付款方式按对方记下（「按对方记住会计第一次的选择」，用户 2026-09-28）。
    ``siblings``：取同一家公司其他账套的函数（`_same_company`；只有 POS 票才取），POS 收款科目按公司问一次
    （`_borrow_receipts`）。``since``：这张票传上来的时间，给费用科目分清来源（`_account_from`）。

    公司规则（第 2 期）：账套记忆之下垫一层这家公司的规则（``account_row`` 是目录里这份账套那一行，按它认公司与分店，
    `push.express.company_choices.overlay`），再往下才是 Express 历史已定；取不到规则（钩子出错）这一张不用历史已定；
    公司规则因这份账套科目表没读到先没用的那一项也不用历史已定（等电脑读到科目表再按规则定）。
    结果带 ``decided_by`` ``{kind: source}`` 与用上的公司规则 ``company_rules``（准备推送时冻结进目标，CC 据此说清按什么定的、
    按哪一条）。多仓账套定不了仓的行每个入口都按行问（自动推也停在「要人选」进待处理，不再照写主仓：用户 12-05「a吧，进待处理就好了」，
    11-08 的定法作废）；行上人选的仓按这一行记下（同付款方式，`remember_locations`）。
    ``ask_units``：已有物料的票面单位对不上时问不问（没给 = 有人在场就问）；不问的照写不停（用户 12-23），记过的都照用。"""
    category = str(flat.get("category") or (flat.get("fields") or {}).get("category") or "").strip()
    _, source = resolve_account_sourced((preparation.get("mappings") or {}).get("accounts") or [], category, None)
    company, rules_read = _company_rules(connection, account_set, account_row)
    # 判定核心是纯函数（`push.express.decide`，回放共用）；这里只取数：账套记忆、公司规则、借的收款科目、Express 历史
    decision, sources = decide_rules.decide(
        fields, direction=direction, posting_kind=resolve_posting_kind(posting_kind, flat), config=config,
        remembered=choice_store.remembered(connection, account_set), rules=(company or {}).get("rules") or (),
        branch=(company or {}).get("branch") or "", rules_read=rules_read, account_resolved=source == SRC_CATEGORY,
        fixed=fixed, receipts=_pos_receipts(flat), undeclared_lines=undeclared_lines,
        guided=assistant_guided.active(),  # CC 对话里判定与写入都按引导卡口径（引导式录入第 1 期）
        unattended=unattended,  # 无人在场（文件夹 / 定时任务）：新建物料的「允许负库存」不写，记住的 Y 也不用（12-18）
        ask_units=not unattended if ask_units is None else ask_units,
        borrow=lambda remembered, receipts: _borrow_receipts(remembered, connection, siblings, receipts, config),
        settle=lambda needed: _settled_account(needed, connection, account_set, fields, config, fixed))
    applied = decision["applied"]
    _forget_several(connection, account_set, fields, direction, config, company)
    if refused in choice_rules.PARTY_REFUSALS:
        # 上次 CC 桌面版以对方档拒写（疑似重复 / 分店认不准）：这一轮没问对方档就补出这一题，人当场选已有档或确认新建（12-05）
        question = choice_rules.refused_party_question(fields, direction, config, applied, decision["needed"])
        if question:
            decision["needed"].append(question)
    if applied.get("account"):
        applied["account_from"] = _account_from(decision, connection, account_set, fields, direction, since, sources)
    remember = applied.pop("remember_payment", None)
    if remember:
        # 票上人改的付款方式：这家还没定过才按对方记下（「记住会计第一次的选择」，用户 2026-09-28）。已记住的、公司规则定的不因单张改动
        # 而变（12-23：一张改成现金，下一张没动过的也写成现购），只另记一条改值给自动推判定看（R1）。CC「只改这一张」从不记。
        # 复核页「要选的项」、自动推判定都整笔回滚，不落
        name = fields.get("seller_name") if direction == "purchase" else fields.get("buyer_name")
        _remember_payment(connection, account_set, choice_rules.answer_subject(fields, direction), remember, name,
                          (sources.get("payment") or {}), once=bool(fields.get(PAYMENT_ONCE)))
    for subject, picked in (applied.pop("remember_locations", None) or {}).items():
        # 复核页这一行人选的仓：按这一行（同存货对照的键）记下，同一家同一样东西下回照它；整笔回滚的「只看」不落
        choice_store.record(connection, account_set, choice_rules.LOCATION, subject, picked["value"], picked["label"])
    return decision


PAYMENT_ONCE = "posting_payment_once"  # 票面字段上的记号：付款方式是 CC「只改这一张」定的，不按对方记


def _remember_payment(connection, account_set, subject, value, name, sources, *, once) -> None:
    """票上人定的付款方式要不要按对方记住（见 :func:`_decisions`）。"""
    kept = (choice_store.remembered(connection, account_set).get("payment") or {}).get(subject)
    if kept:
        choice_store.set_aside(connection, account_set, "payment", subject, value)
    elif not once and sources.get(subject) != "company_rule":
        choice_store.record(connection, account_set, "payment", subject, value, name)


def _forget_several(connection, account_set, fields, direction, config, company) -> None:
    """这张票的对方在这份账套同税号有几个档（`choices.several_party_rows`）：这份账套的旧对方档记忆与这家公司适用的旧对方档规则
    同一事务删掉（12-14 用户：新的压住旧的，旧的直接删；判定本来就不用它们）。推送准备整笔回滚的「只看」里删了也一起回滚，
    主档读回与迁移补丁另会删。push 域不导入 companies：规则经钩子删。"""
    side = "buyer" if direction == "sales" else "seller"
    if len(choice_rules.several_party_rows(config, direction, fields.get(f"{side}_tax"))) < 2:
        return
    try:
        choice_store.forget_several(connection, account_set, config)
        if company and company.get("company"):
            for path in frappe.get_hooks("cowork_push_company_rules_several") or []:
                frappe.get_attr(path)(company["company"], company.get("branch") or "", config, connection, account_set)
    except Exception:  # noqa: BLE001 — 删旧记录失败不挡这一张（判定本来就不用它们），主档读回、迁移补丁还会删
        frappe.log_error(title="Cowork several parties cleanup failed", message=frappe.get_traceback()[-1500:])
        frappe.clear_messages()


def _refused(doc) -> str:
    """这张票上次写的时候 CC 桌面版拒写的码（票上记的原因 ``[CODE] …``）；已推出去 / 在途的不算。"""
    import re

    if str(getattr(doc, "last_push_status", "") or "") in ("success", "pending"):
        return ""
    # CC 桌面版回报的原因写成 ``[CODE] 原文``（同 `export_facts.reason_code` 认的第一种写法）
    found = re.match(r"^\[([A-Za-z0-9_]+)\]", str(getattr(doc, "last_push_reason", "") or "").strip())
    return found.group(1) if found else ""


def _moment(value):
    """库里的时间（datetime 或 'YYYY-MM-DD HH:MM:SS[.ffffff]'）→ datetime，比先后用（同一站点时区，不带时区）。"""
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value))


def _account_from(decision, connection, account_set, fields, direction, since, sources=None):
    """费用科目哪来的（写进载荷 account_source，CC 推送结果照实说，验收 F19）：任务默认（task_default）、Express 历史
    很一致（express_history）、这家公司的规则（company_rule，第 2 期，``sources`` 是 `company_choices.overlay` 的来源）、
    这张票传上来以后有人选的（chosen：待处理页、复核页或对话里为它选的，按供应商记下）、之前就记过的（remembered）。"""
    applied = decision["applied"]
    if applied.get("account_from") == "task_default":
        return "task_default"
    if decision.get("history"):
        return "express_history"
    # 与 choices.resolve 记科目的键同一取法，否则按名字记下的选择 / 规则查不到
    subject = choice_rules.answer_subject(fields, "purchase")
    if ((sources or {}).get("account") or {}).get(subject) == "company_rule":
        # 规则值并进了 remembered、同键的账套记忆存规则时已删，chosen_at 查不到：先认规则，不报成 remembered
        return "company_rule"
    if since and direction == "purchase":
        chosen_at = choice_store.chosen_at(connection, account_set, "account", subject)
        if chosen_at and _moment(chosen_at) >= _moment(since):
            return "chosen"
    return "remembered"


def _settled_account(needed, connection, account_set, fields, config, fixed):
    """要人选费用科目、而这家供应商从没被人选过（也没有任务默认）时，历史很一致的科目（用户 2026-10-15：同一供应商按税号
    合并各分店，近 12 个月 ≥3 次且全记同一个科目，就直接用、不再问）；否则 None（仍作建议、问一次）。

    历史经钩子 ``cowork_push_account_history`` 只读存着的（不请电脑、不写库）；科目须还在这份账套的科目表里。"""
    # 只看进项费用科目那一题（销项收入科目那题有自己的预选，`preselect.revenue_account`；不拿卖方 = 本公司的历史去定它）
    wanted = [item for item in needed or () if item.get("kind") == "account" and item.get("subject") != choice_rules.REVENUE_SUBJECT]
    if not wanted or wanted[0].get("current") or str((fixed or {}).get("account") or "").strip():
        return None
    seller = {"tax": fields.get("seller_tax") or fields.get("seller_tax_id") or "", "name": fields.get("seller_name") or ""}
    chart = {str(row.get("code") or "").strip() for row in config.get("reported_accounts") or [] if isinstance(row, dict)}
    for path in frappe.get_hooks("cowork_push_account_history") or []:
        found = (frappe.get_attr(path)(connection, account_set, seller, False) or {}).get("settled")
        if isinstance(found, dict) and found.get("code") and (not chart or found["code"] in chart):
            return found
    return None


def _pos_receipts(flat):
    """POS 日汇总票里非现金的付款方式 ``[(归类键, 写法)]``（每一种要一个收款科目）；不是 POS 票或形状不对回空
    （形状不对由映射器拦成 `pos_facts_invalid`）。"""
    try:
        found = pos_contract.facts(primary_page(flat.get("pages") or []))
    except pos_contract.PosFactsError:
        return []
    return [(payment.subject, payment.label) for payment in found.non_cash()] if found else []


def _same_company(loaded, account_set):
    """这条连接里与这份账套同属一家公司（目录里公司名相同、年度不同）的其他账套键；读不出公司名回空。
    与 POS 版式按公司记同一判据（`targets.identity.account_set_company`）。"""
    rows = (loaded.evidence.snapshot or {}).get("account_sets") or []
    if isinstance(rows, str):
        rows = json.loads(rows)
    return same_company_account_sets(rows, account_set)


def _borrow_receipts(remembered, connection, siblings, receipts, config):
    """POS 收款科目按公司问一次（用户 2026-10-13）：这份账套还没记过的付款方式，同一家公司别的年度账套最近记过、
    科目又在本账套科目表里的直接带出（`choices.borrow_receipts`）；只用于这一次判断，不写进本账套记忆。"""
    wanted = [subject for subject, _label in receipts or () if subject not in (remembered.get("receipt") or {})]
    if not wanted or siblings is None or not config.get("reported_accounts"):
        return
    others = siblings()
    if not others:
        return
    borrowed = choice_store.latest(connection, others, pos_contract.RECEIPT_KIND, wanted)
    choice_rules.borrow_receipts(remembered, receipts, borrowed, config.get("reported_accounts"))


def choices_view(history, connection, account_set_key=None, posting_kind=None, *, fixed=None, hint=None, ask_units=True):
    """复核页提交前 / 退回后要人选的项与可选值（与准备同一套判定，不建推送记录）。

    要人选费用科目时那一项带 ``suggested``（最多 2 个，见 `_suggest`）；``hint`` 是会计员在对话里明说的费用类别（CC 传），
    命中的科目排第一。这本账套近 12 个月的常用科目正在由电脑读时回 ``history: "reading"``。
    多仓账套定不了仓的行都列「仓库」（按行问，每个入口都一样；用户 12-05）。
    ``ask_units=False``：没人在场（文件夹定时任务），已有物料的票面单位对不上不问、照写（用户 12-23）。"""
    scope.require("intake")
    doc = storage.read(history)
    loaded = connections.read_for_push(connection, doc.workspace, doc.client, lock=True)
    if _document_block(doc) or loaded.endpoint.get("adapter") not in ("express", "mrerp"):
        # 这类单据录不录还没定（或定了不录）：先不问对方档、科目这些，提交时停在口径那一步
        return {"needed": [], "options": {}}
    if loaded.endpoint.get("adapter") == "mrerp":
        return mrerp_choices_view(doc, loaded, account_set_key, fixed)
    found = _express_context(doc, loaded, account_set_key)
    fixed = _fixed(doc.name, loaded.doc.name, found["target"].account_set, fixed)
    return _choices(doc, loaded, found, posting_kind, fixed=fixed, hint=hint, ask_units=ask_units)[0]


def mrerp_choices_view(doc, loaded, account_set_key, fixed=None) -> dict:
    """推往 MR.ERP 的票要人选的（形状同 :func:`choices_view`）：抵不抵、没读到客户、定不出的付款（`push.mrerp.questions`，12-23），与随单
    新建的物料用哪个单位（`pearnly_core.mrerp.new_units`，用户 12-22；按已答的票面判，记费用的不问单位）。导入菜单与主档默认值按账套
    选一次，另走 `connections.service.mrerp_menu`。没带账套的不问（推送那一步会拦）；没读到过主档的不问单位。只看不写。
    另回 ``direction``（判出的进 / 销项，判不出是空串）：判不出时上面的题一道都出不来，由调用方先问方向（`precheck_source`，12-25 D-113）。"""
    key = str(account_set_key or "").strip()
    if not key:
        return {"needed": [], "options": {}}
    needed, direction = [], None
    try:
        asked = _mrerp_questions(doc, loaded, key, fixed=_fixed(doc.name, loaded.doc.name, key, fixed))
        needed, direction = asked["needed"], asked["direction"]
        target, _frozen, payload = mrerp_basis(doc, loaded, account_set_key, lock=False)
        needed = [*needed, *_mrerp_party(doc, loaded, target.account_set, payload)[1], *_mrerp_units(doc, loaded, target.account_set, payload)[1]]
    except (frappe.ValidationError, frappe.PermissionError):
        frappe.clear_messages()  # 去向本身有问题（账套目录变了、没有权限）：这里不拦，照旧由提交说明原因
    finally:
        frappe.db.rollback()
    # ``direction``：推送判出的进 / 销项（空串 = 判不出，要人先定方向，后面的题按方向才出得来；没判到这一步的不带）
    return {"needed": needed, "options": {}, "account_set": key, **({"direction": direction} if direction is not None else {})}


def _mrerp_questions(doc, loaded, account_set, *, fixed=None) -> dict:
    """推往 MR.ERP 的票要人定的与已答的（`push.mrerp.questions`）。"""
    from pearnly_cowork.push.mrerp import questions

    history_value = storage.project(doc)
    own, own_id = _own_tax(doc, loaded.doc.name, account_set)
    # 账套目录里的税号也当锚点（同推送准备 `_express_context`）：本公司没填税号、目录里这份账套的税号是票上买方时判得出，不多问方向（12-25 审查）
    account_tax = _account_tax(_account_row_of(loaded, account_set))
    fields = choice_rules.ticket_fields(primary_page(history_value.get("pages") or []).get("fields"), doc.name,
                                        _own_tax_ids(own, own_id, account_tax))
    direction = resolve_account_direction(flatten_history_for_mrerp(history_value), history_value, own_tax_id=own,
                                          account_tax_id=account_tax or None) or ""
    return {**questions.view(doc, fields, direction, loaded.doc.name, account_set, fixed=fixed, original=original_url(doc)),
            "fields": fields, "direction": direction}


def _mrerp_kind(flat, mappings):
    """这张票会走 MR.ERP 的哪一类导入（判不出方向回 None）：对方题、单位题与导入那一步同一套锚点——公司的税号，再是这份账套自己的。
    少交一个锚点，导入判得出方向的票这里会当判不出：题出不来，答案也不随导入交过去。"""
    from pearnly_core.mrerp.push import routing

    return routing.choose_doc_type(flat, flat, own_tax_id=mappings.get("_own_tax_id"), account_tax_id=mappings.get("_account_tax_id"),
                                   mappings=mappings, today=site_time.today())


def _mrerp_party(doc, loaded, account_set, payload) -> tuple:
    """→ (认对方档用的票面与答案, 要人选的)：对方在 MR.ERP 里是哪个档（D-104，`pearnly_core.mrerp.push.known_parties`，与 ERP 同一份）。Cowork 不存
    MR.ERP 的对方档：这里只按以前推送停下时存回的那几个候选先问，没存过的由导入那一步现读、定不了就停下、存回候选，回来再问。"""
    from pearnly_core.mrerp import masters as master_rules
    from pearnly_core.mrerp.push import autocreate, known_parties

    mappings, flat = payload["mappings"], payload["histories"][0]
    kind = _mrerp_kind(flat, mappings)
    if kind is None:
        return {}, []
    direction = "purchase" if kind.startswith("purchase") else "sales"
    if not autocreate.derived_party_code(flat, mappings, sales=direction == "sales"):
        return {}, []
    fields = choice_rules.ticket_fields(flat.get("fields"), doc.name)
    told = known_parties.frozen(fields, direction, choice_store.remembered(loaded.doc.name, account_set).get("party") or {})
    rows = ((connections.mrerp_observed(loaded, account_set) or {}).get(master_rules.PARTIES) or {}).get(known_parties.SIDES[direction]) or []
    if rows:  # 存回时记的是 UTC、不带时区（`connections.service.observe_mrerp_masters`），同一个钟比
        from datetime import timezone

        rows = known_parties.kept(rows, datetime.now(timezone.utc).replace(tzinfo=None))
    question = known_parties.question(told["fields"], direction, rows, told["answers"])
    return told, question_context.with_context([question], fields, direction, original_url(doc)) if question else []


def _mrerp_units(doc, loaded, account_set, payload) -> tuple:
    """→ (``{自建物料代码: 单位代码}``, 要人选的, 已有物料那道单位题答过的)。费用采购只用一件通用费用物料，不逐件定；配了通用销售商品的不新建。
    方向判不出的照旧推（要不要停由导入那一步判），只有已经停在单位上的才出题；记住的单位与换算照样带上，不让每张新票都先停一次。"""
    from pearnly_core.cc_desktop.wire import ack_rules
    from pearnly_core.mrerp import item_units, new_units
    from pearnly_core.mrerp.push.xlsx.lookups import _build_product_lookup, _resolve_product_code

    observed, mappings, flat = connections.mrerp_observed(loaded, account_set), payload["mappings"], payload["histories"][0]
    kind = _mrerp_kind(flat, mappings)
    stopped = ack_rules.error_code(getattr(doc, "last_push_reason", "")) == ack_rules.UNIT_CHOICE
    if kind == "purchase_expense" or str(mappings.get("_mrerp_generic_product") or "").strip():
        return {}, [], {}
    direction = "purchase" if kind == "purchase" else "sales"
    fields = {**choice_rules.ticket_fields(flat.get("fields"), doc.name), "items": new_units.items_of(flat)}
    remembered = choice_store.remembered(loaded.doc.name, account_set).get(choice_rules.UNIT) or {}
    units, needed = new_units.judge(fields, direction, observed=observed, mapped=mappings.get("products") or (), remembered=remembered)
    # 已有物料、票面单位在 MR.ERP 换不过去的（D-80，与 ERP 同一份）：单位是推送时读过的那几件，没读过的由导入那一步停下、记下，回来再问
    lookup = _build_product_lookup(mappings)
    rows = item_units.rows_of(fields["items"], lambda name: _resolve_product_code(name, lookup), (observed or {}).get(item_units.ITEM_UNITS))
    answers, more = item_units.judge(rows, direction, remembered)
    if kind is None and not stopped:
        return units, [], answers
    return units, question_context.with_context([*needed, *more], fields, direction, original_url(doc)), answers


def choices_picked(history, connection, account_set_key, posting_kind, picked):
    """提交弹窗里选了物料、还没点「保存」：把它当作这份账套记过的再判一次（`push.choices.assuming`，只在内存里），写账规则自己就会问出
    库存行的仓、记费用那行的科目（用户 12-22 W8，同 CC 引导卡）；选过的物料题照原样留着。只认这张票此刻在问的物料题；按暂答要等电脑读
    主档的照原判定回，存了以后照现有的说。"""
    picked = json.loads(picked) if isinstance(picked, str) else picked
    if not isinstance(picked, list) or len(picked) > 200:
        frappe.throw(_("connection.config_invalid"))
    found = choices_view(history, connection, account_set_key, posting_kind)
    asked = {item["subject"] for item in found["needed"] if item.get("kind") == "item"}
    values = {str(row["subject"]): str(row.get("value") or "").strip() for row in picked
              if isinstance(row, dict) and row.get("kind") == "item" and row.get("subject") in asked}
    values = {subject: value for subject, value in values.items() if value}
    if not values:
        return found
    with choice_store.assuming({"item": values}):
        after = choices_view(history, connection, account_set_key, posting_kind)
    if after.get("wait"):
        return found
    chosen = [item for item in found["needed"] if item.get("kind") == "item" and item["subject"] in values]
    rest = [item for item in after["needed"] if item.get("kind") != "item" or item["subject"] not in values]
    return {**after, "options": {**found["options"], **after["options"]}, "needed": [*chosen, *rest]}


def original_url(doc) -> str:
    """这张票原件第一页的地址（Cowork 自己的私有文件服务 `files.api.page`，同复核页预览）；不是实体页的票没有，回空。"""
    from urllib.parse import urlencode

    if not getattr(doc, "source_file", None) or getattr(doc, "source_reference_kind", None) != "physical_page":
        return ""
    raw = getattr(doc, "source_page_indices", None)
    try:
        found = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        found = None
    # 同 `files.access.page_indices` 的判法（推送域不依赖文件域，架构闸门）：只认从 1 起的整数页码
    pages = sorted(page for page in found if type(page) is int and page >= 1) if isinstance(found, list) else []
    if not pages:
        return ""
    return "/api/method/pearnly_cowork.files.api.page?" + urlencode({"history_name": doc.name, "physical_page": pages[0]})


def _choices(doc, loaded, found, posting_kind, *, fixed=None, hint=None, ask_units=True):
    """`choices_view` 取完数之后的那一段（写账前置判定 `assistant.precheck_source.document` 同一段）→
    (回包, 判定, (入账类型, 来源, 今天))。``fixed`` 是调用方已按 `_fixed` 取好的这张票已定的选择。"""
    target, flat, fields, direction, preparation = (found["target"], found["flat"], found["fields"],
                                                    found["direction"], found["preparation"])
    config = found["selected"]["config"]
    today = site_time.today()
    posting_kind, posting_from, decision = _posting_decision(
        doc, loaded.doc.name, lambda: _account_row(loaded, target), posting_kind, flat, direction, config,
        today,
        lambda kind, **more: _decisions(loaded.doc.name, target.account_set, flat, fields, direction, kind, config,
                                preparation, fixed, **more, siblings=lambda: _same_company(loaded, target.account_set),
                                account_row=lambda: _account_row(loaded, target), refused=_refused(doc), ask_units=ask_units))
    trial = {}
    planned = None if decision["needed"] else _planned(doc, loaded, found, posting_kind, decision, today, trial=trial)
    frappe.db.rollback()  # 只是看：记付款方式的那一笔不在这里落
    masters = account_masters(loaded.doc.name, target.account_set)
    defer_unread(decision["needed"], masters)  # 同 `prepare`：电脑离线时对方这一项不出题、不等，照常能推
    kinds = {item["kind"] for item in decision["needed"]}
    options = {}
    if "item" in kinds:
        # 存货题按每题能选的范围各给一份（`choices.item_range`，两产品同一处）；库存品那份总带着
        for wanted in {choice_rules.ITEMS_STOCK, *(choice_rules.item_range(item) for item in decision["needed"]
                                                   if item.get("kind") == "item")}:
            options[wanted] = [{"code": row["code"], "name": row.get("name") or ""}
                               for row in choice_rules.items_in(config.get("reported_products"), wanted)]
    if kinds & {"account", "receipt"}:
        options["accounts"] = [{"code": row["code"], "name": row.get("name") or ""}
                               for row in config.get("reported_accounts") or [] if isinstance(row, dict)]
    state, changed = _suggest(decision["needed"], loaded.doc.name, target.account_set, fields, config, hint=hint,
                              refresh=True)
    if changed:
        frappe.db.commit()  # 建了 / 了结了读历史的请求（网页取「要选的项」是 GET，不提交就被回滚掉）
    for item in decision["needed"]:
        # 每题的预选（共用分派，同写账前置判定卡）：复核页照它给默认值（原来只有费用科目取第一条建议，12-04 统一）
        value, source, note = decide_rules.proposal(item, fields=fields, direction=direction,
                                                    accounts=config.get("reported_accounts") or ())
        if value:
            item["preselect"] = {"value": value, "source": source, "note": note}
    # 每题说清是哪张票、哪一行、问什么、管多久、原件（提问重做 12-16，共用层一处算，各入口照摆）
    decision["needed"] = question_context.with_context(decision["needed"], fields, direction, original_url(doc))
    result = {"needed": decision["needed"], "options": options, "account_set": target.account_set,
              "masters": masters}
    party = party_field(decision)
    if party:
        result["party"] = party  # 复核表单对方那一块的「客户编号 / 供应商编号」一格（12-14）
    if state == "reading":
        result["history"] = state
    wait = catalog_wait(masters, decision, fields, posting_kind, asking=ask_units) or masters_wait(masters, decision["needed"])
    if wait:
        # 要选的科目还没有可选值（这份账套的科目表还没读到）：先等电脑读，不拿空的科目表请人选
        result["wait"] = wait
    if fixed:
        result["fixed"] = dict(fixed)  # 这张票已定的（定时任务默认处理），不再问
    if not trial.get("stock_group") and _refused(doc) == "STOCK_ACC_GROUP_UNFIT" \
            and stock_acc_group.fit_stock_acc_groups(config):
        # 记住的组也照样再问：服务端名单还当它合格、电脑却判不合格时（目录过时），不问就会照记住的再交、再被拒（代码审查 12-05）
        # 上次 CC 桌面版以存货科目组不合格拒写（服务端证明得了挂得最多的组合格、交给电脑，电脑照抄的组却不合格）：这一轮照样出存货
        # 科目组那一题，人当场选一次（12-05，同 ERP `prepare.group_needed`）
        trial["stock_group"] = stock_acc_group.REASON_ACC_GROUP_REQUIRED
    if trial.get("stock_group"):
        # 新建库存品挂哪个存货科目组还没定（`stock_acc_group.new_item_group` / 零主档那一档）：写账前置判定出题、LINE 保存兜底照它
        groups = stock_acc_group.fit_stock_acc_groups(config)
        # 推荐挂得最多的合格组：共用分派（同 ERP，来源按使用次数；平手取编码小的，都没挂过不推荐）
        recommended, source, note = decide_rules.proposal({"kind": "stock_group"}, groups=groups)
        result["stock_group"] = {"reason": trial["stock_group"], "recommended": recommended, "source": source, "note": note,
                                 "groups": [{"acccod": str(row["acccod"]).strip(), "label": stock_groups.label(row),
                                             "used_by": int(row.get("used_by") or 0)} for row in groups]}
    elif planned:
        result["planned"] = planned  # 没有要选的：推出去会怎么写（与入账后的 written 同一个函数）
        if trial.get("effect"):
            result["effect"] = trial["effect"]  # 写入前给人看的那几项（`express_rules.push.effect`，两产品同一份）
    return result, decision, (posting_kind, posting_from, today)


LISTED_KINDS = ("item", "account", "receipt", "refund")  # 选项是这份账套整张物料表 / 科目表的题


def with_options(item, listed) -> dict:
    """一题带上自己的全部选项（网页提交弹窗，``listed`` = `choices_view` 的 ``options``）：照主档的顺序，「新建」「记费用」在末尾
    （12-16 各入口同一位置）；少的把费用科目的建议排最前，多的由弹窗先列建议（`write_precheck.choice_pages`，整张不随票变，几张票共用
    一份缓存）。对方档的题自带候选，只把「新建」归到末尾、只留一个（12-05：规则带了、页面又加，出过两个）；其余题原样回。"""
    if item.get("kind") == "party":
        # 票上没读到客户的（``missing``，12-23）没有名字可建：不给「新建」
        return {**item, "options": [*(row for row in item.get("options") or () if row.get("code") != choice_rules.NEW),
                                    *([] if item.get("missing") else [{"code": choice_rules.NEW, "name": ""}])]}
    if item.get("kind") not in LISTED_KINDS:
        return item
    from pearnly_core.write_precheck import contracts as card_rules

    goods = item["kind"] == "item"
    rows = listed.get(choice_rules.item_range(item) if goods else "accounts") or []
    if len(rows) <= card_rules.SMALL_LIST:
        first = [row["code"] for row in item.get("suggested") or () if row.get("code")]
        rows = sorted(rows, key=lambda row: first.index(row["code"]) if row["code"] in first else len(first))
    actions = [{"code": choice_rules.NEW, "name": ""}] if goods else []
    if goods and item.get("expense"):
        actions.append({"code": choice_rules.EXPENSE, "name": ""})
    return {**item, "options": [*rows, *actions]}


def _operator_target(doc, loaded, found) -> dict:
    """代录开始前说清写进哪份账套：冻结出的账套键，目录里那一行的账套名与位置，连接名（只读，不另判）。"""
    row = found.get("account_row") or {}
    attributes = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
    account_set = str(getattr(found["target"], "account_set", "") or "")
    return {"account_set": account_set, "account_set_title": str(row.get("label") or attributes.get("path") or ""),
            "account_set_path": str(attributes.get("path") or ""), "connection": doc.push_connection or "",
            "connection_title": str(getattr(loaded.doc, "label", "") or "")}


def _planned(doc, loaded, found, posting_kind, decision, today, trial=None):
    """没有要人选的项时，这张票此刻推出去会怎么写（`pushed.planned`）：与准备推送同一套试算（`prepare` 里 ``choices`` 之后那一段，
    同自动推判定 `assess._assess`），只看不记；票面本身指向的现 / 赊按付款判定不带选择再判一次。试算不成（口径没定、预检不过）
    回 None，照旧推时再说。``trial``：给了就把这次试算判出的「新建库存品的存货科目组还没定」记进 ``trial["stock_group"]``
    （停下原因码，同 `prepare`：零主档那一档或 `stock_acc_group.new_item_group`），``trial["effect"]`` 是给人看的那几项。"""
    if _document_block(doc):
        return None
    selected, fields, preparation = found["selected"], found["fields"], found["preparation"]
    selected["config"]["choices"] = decision["applied"]
    _apply_stock_group(selected["config"], loaded.doc, found["target"].account_set)
    history_value = found["history_value"]
    if found["direction"] and not explicit_direction(found["flat"], history_value):
        history_value = {**history_value, "direction": found["direction"]}  # 同 `prepare`：按税号判出的方向交给预检
    profile = preparation["supplier_profiles"].get(clean_tax_id(fields.get("seller_tax") or fields.get("seller_tax_id")))
    try:
        prepared = prepare_express(selected, history_value, posting_kind=posting_kind,
            context=ExpressContext(enabled=True, today=today, own_tax_id=found["own_tax"],
                account_tax_id=_account_tax(found["account_row"]), tenant_id=loaded.access.tenant_id,
                mappings=preparation["mappings"], supplier_profile=profile, bank_index=preparation["bank_index"]))
    except (frappe.ValidationError, ValueError, KeyError, TypeError):
        frappe.clear_messages()
        return None
    payload = prepared.payload if prepared.disposition == "ready" else None
    reason = str(getattr(prepared, "reason", "") or "")
    group = (stock_acc_group.new_item_group(payload, selected["config"]).fail_reason if payload
             else reason if reason in (stock_acc_group.REASON_ACC_GROUP_REQUIRED, stock_acc_group.REASON_ACC_GROUP_MISSING)
             else "")
    if trial is not None and group:
        trial["stock_group"] = group
    if not payload or group:
        return None
    if trial is not None:
        shown = effect_rules.effect(payload, selected["config"])
        trial["effect"] = {**shown, "printed": [str(row.get("name") or "") for row in fields.get("items") or () if isinstance(row, dict)]} if shown else None
    verdict = None
    if found["direction"] == "purchase":
        verdict = payment_rules.payment_verdict(fields, profile=profile, bank_index=preparation["bank_index"],
                                                direction="purchase",
                                                invoice_date=found["flat"].get("invoice_date") or fields.get("date"),
                                                total=found["flat"].get("total_amount") or fields.get("total_amount"))
    return pushed_rules.planned(payload, decision.get("decided_by"), decision.get("company_rules"), verdict)


def _suggest(needed, connection, account_set, fields, config, *, hint=None, refresh=False):
    """要人选费用科目的项带上 ``suggested`` ``[{code, name, source, reason}]``（`pearnly_core.write_precheck.account_suggest`：会计员说的
    类别、这家供应商近 12 个月的常用科目、名称与大类，确定性匹配）。回 (历史的状况, 要不要提交)。

    历史经钩子 ``cowork_push_account_history`` 取（`readback.history.for_push`；push 域不导入它，同 `_fixed`）：
    ``refresh`` 时缺了 / 旧了会请电脑读（建请求，调用方提交），否则只看存着的。没有提供者、取不到就只按名称与大类建议。"""
    # 只给进项费用科目：建议只出第 5 大类费用科目，销项收入科目那题不挂（12-04，原来会把费用科目建议挂到收入题上）
    wanted = [item for item in needed or () if item.get("kind") == "account" and item.get("subject") != choice_rules.REVENUE_SUBJECT]
    if not wanted:
        return None, False
    seller = {"tax": fields.get("seller_tax") or fields.get("seller_tax_id") or "", "name": fields.get("seller_name") or ""}
    state, accounts, changed = "none", [], False
    from pearnly_core.write_precheck import peek

    refresh = refresh and not peek.active()  # CC 引导卡「只看」那一次不请电脑读历史（`write_precheck.peek`）
    for path in frappe.get_hooks("cowork_push_account_history") or []:
        found = frappe.get_attr(path)(connection, account_set, seller, refresh) or {}
        changed = changed or bool(found.get("changed"))
        if found.get("state") in ("ready", "reading"):
            state, accounts = found["state"], found.get("accounts") or accounts
    for item in wanted:
        item["suggested"] = account_suggest.suggest(fields, accounts=config.get("reported_accounts") or [],
                                                    history=accounts, hint=hint)
    return state, changed


# 可选值来自这份账套科目表的选择（费用科目、POS 收款科目）：科目表没读到时这几项没法选。对方档、存货只在主档读到时才问。
CHART_KINDS = ("account", "receipt")
MASTERS_TEXT = {"reading": "cowork.masters.reading", "offline": "cowork.masters.offline",
                "update_needed": "cowork.masters.update_needed", "failed": "cowork.masters.failed",
                "unavailable": "cowork.masters.unavailable"}


# 知道是哪几台电脑时带上电脑名（用户 12-14 批准，记录 docs/work/2026-12-14-device-routing-fix.md）；原来的两个键照旧留给认不出电脑的
# 地方（它们也被当原因码存进推送记录、按词条显示，不能带占位）
MASTERS_ON = {"update_needed": "cowork.masters.update_needed_on", "failed": "cowork.masters.failed_on"}


def masters_message(masters) -> str:
    """主档状态那一句：读不到 / 要升级时有电脑名就用带电脑名的那句（几台用「、」连）。"""
    state = (masters or {}).get("state") or "reading"
    names = [str(name) for name in (masters or {}).get("computers") or () if name]
    if state in MASTERS_ON and names:
        joiner = "、" if str(getattr(frappe.local, "lang", "") or "").startswith(("zh", "ja")) else ", "
        return _(MASTERS_ON[state]).format(joiner.join(names))
    return _(MASTERS_TEXT.get(state, MASTERS_TEXT["reading"]))


def account_masters(connection, account_set):
    """这份 Express 账套的主档在不在；缺的、读过很久的请电脑读（`connections.ensure_account_masters`，同一时刻只排一个）。
    建了请求就当场提交（网页取「要选的项」是 GET，不提交就被回滚掉）。"""
    def ask():
        found = connections.ensure_account_masters(connection, account_set)
        if found.pop("requested", False):
            frappe.db.commit()
        return found

    return dict(reuse.once(("account_masters", connection, account_set), ask))  # 一批单一起判定时同一份账套只问一次


def party_field(decision) -> dict:
    """同税号几个对方档时复核表单那一格要的：候选（代码 · 名称）、这张票的答案（空 = 还没选，必填）、并题键与这张票的键；
    不是这种情形回空（12-14 每批必选，`choices.several_party_question` / ``party_review``）。"""
    asked = next((item for item in decision.get("needed") or () if item.get("kind") == "party" and item.get("record_subject")),
                 None)
    if asked:
        return {"subject": asked["subject"], "record_subject": asked["record_subject"], "value": "",
                "options": [{"code": row["code"], "name": row.get("name") or ""} for row in asked.get("options") or ()]}
    review = decision.get("party_review")
    if isinstance(review, dict) and review.get("value"):
        return {"subject": review.get("group") or "", "record_subject": review["subject"], "value": review["value"],
                "options": list(review.get("options") or ())}
    return {}


def apply_party(histories, connection, account_set_key, subject, value) -> dict:
    """复核表单选了「客户编号 / 供应商编号」：这一批里同一题（并题键 ``subject``）的每张票都记上这个答案（记在各自的键上，不进
    账套记忆、不跨批，12-14 同组一次应用）。只认这几张里真属于这一题的；值要在这份账套同税号的档里（或「新建」）。回记了几张。"""
    from pearnly_core.express_rules.push import choices as choice_rules

    scope.require("intake")
    names = json.loads(histories) if isinstance(histories, str) else histories
    if not isinstance(names, list) or not 1 <= len(names) <= 200 or not str(subject or "").strip():
        frappe.throw(_("connection.config_invalid"))
    direction = "sales" if str(subject).startswith("sales|") else "purchase"
    saved = 0
    for name in names:
        doc = storage.read(str(name))  # loop-query: 一批最多 200 张，逐张核这张属不属于这一题
        flat = choice_rules.ticket_fields(primary_page_fields(json.loads(doc.pages or "[]")), doc.name)
        if choice_rules.party_group_subject(flat, direction) != subject:
            continue
        own = choice_rules.party_document_subject(flat, direction)
        answer = [{"kind": "party", "subject": own, "value": value}]
        saved += int(save_choices(doc.name, connection, account_set_key, answer).get("saved") or 0)  # loop-query: 同上，一批最多 200 张
    return {"saved": saved}


PARTY_UNREAD = "party_unread"  # 冻结目标里：排队时对方资料还没读到的对方 ``[{direction, tax}]``
# 只有电脑离线才照旧排队（12-15 主会话：电脑关了就排队）。在读（电脑在线，几秒到几分钟读回）照旧等：网页原地等、CC 卡与 LINE 读回后
# 自己续上，几个档时当场在那一步问，不推到领单时再转人工
QUEUE_STATES = ("offline",)


def defer_unread(needed, masters) -> list:
    """对方资料从没读到（对方那一题带 ``unread``），而电脑离线（读不了）：这一题不问、不等，照旧排队
    （12-15 主会话：电脑关了就排队），电脑来领时按那时读回的主档判——一个档或没有照常写，几个档转人工要人选
    （`native.service.masters_gate`）。就地从 ``needed`` 拿掉这几题，回 ``[{direction, tax}]``；读不到 / 要更新等出不了结果的照旧等。"""
    masters = masters or {}
    state = masters.get("party_state") or masters.get("state") or "ready"
    # 没读到客户的（``missing``，12-23）一定要人选，电脑读回了也判不出是谁：不延后，照旧等客户表读到再问；散客记到哪个客户档（也带
    # ``missing``）读回了就判得出，照旧排队
    unread = [item for item in needed or () if item.get("kind") == "party" and item.get("unread")
              and (not item.get("missing") or str(item.get("subject") or "").split("|")[1:2] == [choice_rules.WALK_IN])]
    if not unread or state not in QUEUE_STATES:
        return []
    needed[:] = [item for item in needed if not any(item is row for row in unread)]
    out = []
    for item in unread:
        direction, tax = (str(item.get("subject") or "").split("|") + ["", ""])[:2]
        entry = {"direction": "sales" if direction == "sales" else "purchase", "tax": tax, **({"day": True} if item.get("day") else {})}
        if entry not in out:
            out.append(entry)
    return out


def catalog_wait(masters, decision, fields, posting_kind=None, *, asking=True):
    """按库存记、票面写了单位的票，这份账套的目录还是旧版 CC 报的而电脑已经更新了（``catalog_state``，`account_masters._catalog_state`），
    或主档从没读到过：等新版读回再判、再写，回的样子同 :func:`masters_wait`；不用等回 None（12-29 D-235）。电脑离线的不在这里等：照旧排队，
    电脑来领时再核（`native.service.masters_gate`）。别的票用不着单位，照旧。``asking`` 假（没人在场）：读不到的照写不停（用户 12-23）。"""
    masters = masters or {}
    state = masters.get("catalog_state") or (masters.get("state") if masters.get("present") is False else None)
    if state not in (("reading", "failed") if asking else ("reading",)) or not _stock_units(decision, fields, posting_kind):
        return None
    wait = {"state": state, "message": masters_message({**masters, "state": state})}
    if masters.get("error_code"):
        wait["error_code"] = masters["error_code"]
    return wait


def _stock_units(decision, fields, posting_kind) -> bool:
    """这张票有按库存记（或存货题还没答、可能按库存记）、票面写了单位的行。"""
    rows = [row for row in (fields or {}).get("items") or () if isinstance(row, dict)]
    open_item = any(item.get("kind") in ("item", choice_rules.UNIT) for item in decision.get("needed") or ())
    kinds = choice_rules.line_kinds(rows, posting_kind, (decision.get("applied") or {}).get("kinds")) if rows else ()
    return any(line_basis.unit_text(row) and (open_item or kind == "stock") for row, kind in zip(rows, kinds))


def masters_wait(masters, needed):
    """要人选的项里有靠科目表的、而这份账套的科目表此刻不能用，或对方资料从未读回（对方档那一题带 ``unread``）：
    回 ``{"state", "message", "error_code"?}``，否则 None。"""
    masters = masters or {}
    state = masters.get("state") or "ready"
    unread = any(item.get("kind") == "party" and item.get("unread") for item in needed or [])
    if unread and masters.get("party_state"):
        # 科目表有、客户 / 供应商没读到（换所选账套后、目录读失败，`account_masters._party_state`）：按对方资料这一块说，已请电脑读
        state = masters["party_state"]
    elif unread and state == "ready":
        # 对方资料从未报上来而主档又算读好了（客户 / 供应商都读到过时不会这样）：只有太旧的 CC 桌面版才这样，请更新
        state = "update_needed"
    if state == "ready" or not (unread or any(item.get("kind") in CHART_KINDS for item in needed or [])):
        return None
    wait = {"state": state, "message": masters_message({**masters, "state": state})}
    if masters.get("error_code"):
        wait["error_code"] = masters["error_code"]
    return wait


def save_choices(history, connection, account_set_key, items):
    """记下会计在复核页选的（每项 `{kind, subject, value, label}`）；值须在这份账套的主档里（或「新建」）。账套记忆里记过的科目 /
    现 / 赊被改成别的值时 `push.choices.record` 另记一条改值（自动推判档 R1，10-18）。只记账套记忆，不改这张票自己的付款方式
    （CC 卡片为这张票答的现 / 赊走 `_document_payment`，`assistant.precheck_source`）。"""
    scope.require("intake")
    doc = storage.read(history)
    loaded = connections.read_for_push(connection, doc.workspace, doc.client, lock=True)
    items = json.loads(items) if isinstance(items, str) else items
    if not isinstance(items, list) or not 1 <= len(items) <= 200:
        frappe.throw(_("connection.config_invalid"))
    if loaded.endpoint.get("adapter") == "mrerp":
        return _save_mrerp(doc, loaded, str(account_set_key or "").strip(), items)
    target, _flat, fields, direction, _preparation, config = _express_facts(doc, loaded, account_set_key)
    # 定时任务默认处理定下的类别只管这张票：不写进账套记忆（要改就改任务），整批不记。
    covered = choice_rules.task_fixed(_fixed(doc.name, loaded.doc.name, target.account_set, None), fields, direction) or {}
    if any(isinstance(item, dict) and str(item.get("kind") or "") in covered for item in items):
        frappe.throw(_("cowork.choice.task_default"))
    allowed = {
        "party": None, "item": {r.get("code") for r in config.get("reported_products") or [] if isinstance(r, dict)},
        "account": {r.get("code") for r in config.get("reported_accounts") or [] if isinstance(r, dict)},
        "receipt": {r.get("code") for r in config.get("reported_accounts") or [] if isinstance(r, dict)},
        "department": {r.get("code") for r in config.get("reported_departments") or [] if isinstance(r, dict)},
        choice_rules.LOCATION: {r.get("code") for r in choice_rules.warehouses_in_use(config.get("reported_warehouses"))},
        "payment": set(choice_rules.PAYMENT_VALUES), "vat": set(choice_rules.VAT_VALUES),
        pay_method.KIND: pay_method.prefixes(config, direction),
        service_vat.KIND: set(service_vat.OPTIONS), "detail": set(choice_rules.DETAIL_VALUES),
        new_item_negallow.KIND: set(new_item_negallow.ANSWERS),
        choice_rules.UNIT: {r.get("code") for r in config.get("reported_units") or [] if isinstance(r, dict)}}
    # 没读到客户的销售票选「现金客户」：账套里还没有这一档时也能选（CC 桌面版认账套自己的现金客户），12-23
    parties = {choice_rules.WALK_IN_CODE} | {r.get("code") for key in ("reported_customers", "reported_suppliers")
               for r in config.get(key) or [] if isinstance(r, dict)}
    saved = 0
    for item in items:
        if not isinstance(item, dict) or item.get("kind") not in allowed:
            frappe.throw(_("connection.config_invalid"))
        kind, value = item["kind"], str(item.get("value") or "").strip()
        options = parties if kind == "party" else allowed[kind]
        if options:
            value = code_rules.choose(value, [code for code in options if code])  # 复述时空白变了的编码换回主档原样
        if kind in ("party", "item") and value == choice_rules.NEW:
            pass
        elif kind == "item" and value == choice_rules.EXPENSE:
            pass  # 这一行记费用（不建存货，11-06 按行选）
        elif kind == choice_rules.UNIT and (answer := line_basis.unit_answer(
                config.get("book_facts"), item.get("subject"), str(item.get("value") or ""))) is not None:
            # 已有物料按哪个单位记（12-23）：值是这件物料的一个单位，或「填换算」``factor:<数>``，不是整张单位表
            if not answer:
                frappe.throw(_("cowork.choice.invalid"))
            value = answer
        elif not value or (options and value not in options) or (kind in ("payment", "vat", service_vat.KIND, pay_method.KIND, choice_rules.LOCATION, "detail",
                                                                                     new_item_negallow.KIND, choice_rules.UNIT)
                                                                 and value not in options):
            frappe.throw(_("cowork.choice.invalid"))
        subject = str(item.get("subject") or "").strip() or _own_subject(kind, fields, direction)
        if not subject:
            frappe.throw(_("cowork.choice.subject_missing"))
        subject = choice_rules.current_subject(kind, subject, item.get("label"))
        saved += int(choice_store.record(loaded.doc.name, target.account_set, kind, subject, value, item.get("label")))
        if kind == "party" and direction == "sales" and choice_rules.picked_walk_in(fields, config, subject, value) \
                and not choice_store.remembered(loaded.doc.name, target.account_set).get("party", {}).get(choice_rules.walk_in_subject()):  # loop-query: 一张票只有这一题
            # 已经定过的不改：这一张另选一个只管这一张
            choice_store.record(loaded.doc.name, target.account_set, kind, choice_rules.walk_in_subject(), value, "")  # loop-query: 一张票只有这一题
    return {"saved": saved}


def _save_mrerp(doc, loaded, account_set, items) -> dict:
    """推往 MR.ERP 的票的作答（:func:`mrerp_choices_view` 的两类题）：新物料的单位按读回的单位表核，其余（抵不抵、客户、付款）按这张票
    问的那几题核；有一项不对整批拒。"""
    if not account_set:
        frappe.throw(_("connection.config_invalid"))
    units = [item for item in items if isinstance(item, dict) and item.get("kind") == choice_rules.UNIT]
    others = [item for item in items if not any(item is unit for unit in units)]
    saved, others = _save_mrerp_party(doc, loaded, account_set, others)
    if others:
        from pearnly_cowork.push.mrerp import questions

        found = _mrerp_questions(doc, loaded, account_set)
        saved += questions.save(doc, found["fields"], found["direction"], loaded.doc.name, account_set, others)
    if units:
        saved += _save_mrerp_units(doc, loaded, account_set, units)["saved"]
    return {"saved": saved}


def _save_mrerp_party(doc, loaded, account_set_key, items) -> tuple:
    """「对方在 MR.ERP 里是哪个档」这一题（:func:`_mrerp_party`）的作答 → (记了几项, 其余的项)。同税号几个档只记在这张票自己的键上。"""
    if not any(isinstance(item, dict) and item.get("kind") == "party" for item in items):
        return 0, items
    target, _frozen, payload = mrerp_basis(doc, loaded, account_set_key)
    asked = {subject: question for question in _mrerp_party(doc, loaded, target.account_set, payload)[1]
             for subject in (question["subject"], question.get("record_subject")) if subject}
    saved, rest = 0, []
    for item in items:
        question = asked.get(str(item.get("subject") or "")) if isinstance(item, dict) and item.get("kind") == "party" else None
        if question is None:
            rest.append(item)
            continue
        options = {option["code"]: option.get("name") or "" for option in question["options"]}
        value = code_rules.choose(str(item.get("value") or "").strip(), list(options))
        if value not in options:
            frappe.throw(_("cowork.choice.invalid"))
        label = options[value] or question["label"]
        saved += int(choice_store.record(loaded.doc.name, target.account_set, "party", question.get("record_subject") or question["subject"], value, label))  # loop-query: 一张票一个对方
    return saved, rest


def _save_mrerp_units(doc, loaded, account_set_key, items) -> dict:
    """推往 MR.ERP 的票只有物料的单位这一类（:func:`mrerp_choices_view`）：答的须是这道题能答的（`item_units.accepted`），按账套记住。"""
    from pearnly_core.mrerp import item_units

    target, _frozen, payload = mrerp_basis(doc, loaded, account_set_key)
    asked = {item["subject"]: item for item in _mrerp_units(doc, loaded, target.account_set, payload)[1]}
    remembered = choice_store.remembered(loaded.doc.name, target.account_set).get(choice_rules.UNIT) or {}
    table = (connections.mrerp_observed(loaded, target.account_set) or {}).get("unit") or []
    checked = []
    for item in items:
        if not isinstance(item, dict) or item.get("kind") != choice_rules.UNIT:
            frappe.throw(_("connection.config_invalid"))
        subject = str(item.get("subject") or "").strip()
        if not subject:
            frappe.throw(_("cowork.choice.subject_missing"))
        question = asked.get(subject)
        if question is None and str(remembered.get(subject) or "") == str(item.get("value") or "").strip():
            continue  # 这一题此刻不再问、记着的就是这个值（同一批前一张票刚答过）
        value = code_rules.choose(str(item.get("value") or "").strip(), [option["code"] for option in (question or {"options": table})["options"]])
        # 不再问、答的是别的单位（改以前选过的）：须是单位表里的，同以前
        told = item_units.accepted(question or {"options": table}, value)
        if told is None:
            frappe.throw(_("cowork.choice.invalid"))
        # 显示的字：已有物料那道题写答案（「1 กล่อง = 12 ชิ้น」），新物料照旧是品名
        checked.append((subject, told[0], told[1] if (question or {}).get("existing") else item.get("label")))
    saved = 0
    for subject, value, label in checked:
        saved += int(choice_store.record(loaded.doc.name, target.account_set, choice_rules.UNIT, subject, value, label))  # loop-query: 一次最多 200 项，逐项加锁记，同 save_choices
    return {"saved": saved}


# 归类键由这张单唯一确定的类（按对方记，`supplier_subject`；没读到对方、定不了抵不抵的只管这一张）：调用方没带归类键时按这张单补上，同复核页「要选的项」记的键
OWN_SUBJECT_KINDS = ("payment", "vat")


def _own_subject(kind, fields, direction) -> str:
    """没带归类键的现 / 赊、抵不抵：按这张单的对方算（同票上人改的付款方式按对方记下的取法）；补不了回空。"""
    if kind not in OWN_SUBJECT_KINDS or direction not in ("purchase", "sales"):
        return ""
    if kind == "vat" and direction == "purchase" and choice_rules.claim_undecided(fields):
        return choice_rules.party_document_subject(fields, direction)  # 只管这一张（同 `choices.resolve` 出题的键），不记成这家的
    subject = choice_rules.answer_subject(fields, direction)
    return "" if direction == "sales" and subject == choice_rules.supplier_subject(direction, "", "") else subject  # 散客不记


def _document_payment(doc, fields, direction, items):
    """CC 卡片为这张票答的现 / 赊（`assistant.precheck_source._set_document_payment`）：items 里为这张票的对方（归类键同
    `choices.resolve`）选的现 / 赊写成这张票的付款方式（`posting_payment_manual`，同复核页改付款方式，付款判定的第一级），回写下的值；
    已推出去的、方向没定的、没选这家现 / 赊的、已是这个值的不动，回 None；同时标上只管这一张（:data:`PAYMENT_ONCE`）。账套记忆按供应商只有一个值：2026-10-20 教程录制，同一家
    供应商的两张票一张现金、一张赊账，后记的盖掉先记的，两张都按同一个值写进 Express，所以按票写在票上。"""
    if direction not in ("purchase", "sales") or doc.last_push_status in ("pending", "success"):
        return None
    subject = choice_rules.answer_subject(fields, direction)
    values = [str(item.get("value") or "").strip() for item in items
              if item.get("kind") == "payment" and str(item.get("subject") or "") == subject]
    if not values or values[-1] not in choice_rules.PAYMENT_VALUES:
        return None
    value = values[-1]
    pages = json.loads(doc.pages or "[]")
    page = primary_page(pages)
    index = next((i for i, item in enumerate(pages) if item is page), None)
    if index is None or str((page.get("fields") or {}).get("posting_payment_manual") or "") == value:
        return value if index is not None else None
    pages[index] = {**page, "fields": {**(page.get("fields") or {}), "posting_payment_manual": value, PAYMENT_ONCE: True}}
    storage.update_pages(doc.name, pages, str(doc.record_version))
    return value


def assess(history, connection, account_set_key=None, posting_kind=None, *, fixed=None, trigger, route_device="",
           today=None, task_since=None):
    """自动推前的判定（数字会计员第 3 期，`push.application.assess.run`）：只看不记，回类别、档位与这次怎么办。调用方先提交。"""
    from pearnly_cowork.push.application import assess as assessing

    return assessing.run(history, connection, account_set_key, posting_kind, fixed=fixed, trigger=trigger,
                         route_device=route_device, today=today, task_since=task_since)


def face_stop(doc, adapter="") -> str:
    """这张票的票面推之前一定停在哪（`express_rules.push.face_stop`，与推送准备、MR.ERP 分流同一判据）→ 原因码；不停、没有去向回空。
    LINE 出卡前、写账前置判定用；只读。``adapter`` 不给就按票上的去向连接取。"""
    adapter = adapter or (connections.adapter_of(doc.push_connection) if doc.push_connection else "")
    if not adapter or getattr(doc, "last_push_status", None) in ("pending", "success"):
        return ""
    history_value = storage.project(doc)
    history_value.update(id=doc.name, client_id=doc.client or None, workspace_client_id=doc.workspace)
    return face_rules.of(adapter, flatten_history_for_mrerp(history_value),
                         today=site_time.today()) or ""


def _book_facts(reported):
    """这份账套的物料单位（`book_questions.facts_of_catalog`）：判票面单位、标记带换算的行用；旧版桌面版没报物料单位回 None。一批单一起
    判定时整份目录只整理一次。"""
    products = reported.get("reported_products")
    if not isinstance(products, list):
        return None
    return reuse.derived(products, "book_facts", lambda: book_questions.facts_of_catalog(reported))


def _express_facts(doc, loaded, account_set_key):
    """与准备同一套取数：冻结目标、推送准备主档、方向、主页面字段。"""
    found = _express_context(doc, loaded, account_set_key)
    return (found["target"], found["flat"], found["fields"], found["direction"], found["preparation"],
            found["selected"]["config"])


def _express_context(doc, loaded, account_set_key):
    """`_express_facts` 的全部取数（自动推送的判定 `push.application.assess` 还要整个选定的端点、票的投影、本方税号与
    目录这一行）：``{target, flat, fields, direction, preparation, selected, history_value, own_tax, account_row,
    invoice_date}``。"""
    try:
        target = freeze_target(loaded.endpoint, access=loaded.access, evidence=loaded.evidence,
                               account_set_key=account_set_key, request_id=None, revision=None)
        choice = resolve_account_choice(loaded.endpoint, tenant_id=loaded.access.tenant_id,
            user_id=loaded.access.user_id, account_set_key=account_set_key,
            state={"snapshot": loaded.evidence.snapshot or {}})
    except TargetSelectionError as error:
        frappe.throw(_(error.code), frappe.PermissionError if error.status_code == 403 else frappe.ValidationError)
    selected = endpoint_with_account_choice(deepcopy(loaded.endpoint), choice)
    own_tax, own_id = _own_tax(doc, loaded.doc.name, target.account_set)
    history_value = storage.project(doc, warn=not reuse.active())  # 一批单一起判定用不到疑似重复提醒，不逐张查
    history_value.update(id=doc.name, client_id=doc.client or None,
        tenant_id=loaded.access.tenant_id, workspace_client_id=doc.workspace)
    pages = history_value.get("pages") or []
    primary = primary_page(pages)
    flat = flatten_history_for_mrerp(history_value)
    invoice_date = parse_invoice_date(flat.get('invoice_date') or (flat.get('fields') or {}).get('date'))
    account_row = _account_row(loaded, target)
    fields = choice_rules.ticket_fields(primary.get("fields"), doc.name, _own_tax_ids(own_tax, own_id, _account_tax(account_row)))
    direction = resolve_account_direction(flat, history_value, own_tax_id=own_tax,
                                          account_tax_id=_account_tax(account_row))
    _mark_walk_in(fields, direction, primary)
    seller_tax = clean_tax_id(fields.get("seller_tax") or fields.get("seller_tax_id"))
    preparation, _evidence = preparation_sources.collect(loaded, target,
        seller_tax=seller_tax if direction == 'purchase' else '',
        invoice_date=invoice_date.isoformat() if invoice_date else None)
    reported = preparation['reported_config']
    selected['config'].update(reported if reuse.active() else deepcopy(reported))  # 一批单一起判定时共用一份、只读
    selected['config']['book_facts'] = _book_facts(reported)
    return {"target": target, "flat": flat, "fields": fields, "direction": direction, "preparation": preparation,
            "selected": selected, "history_value": history_value, "own_tax": own_tax, "account_row": account_row,
            "invoice_date": invoice_date}


# 冻结的本方税号怎么来的（12-14 起 ``company``：这份账套所属公司，`access.own_company`）；派发核对按同一来源重算
# （`push.native.service`）。上线前准备、没带这一键的照旧按工作空间税号核。
OWN_TAX_BASIS = "company"


def _own_tax(doc, connection, account_set, *, lock=False) -> tuple:
    """推往这份账套时的本方 ``(税号, 公司主档编号)``：这份账套所属公司的，归不到公司用工作空间的（编号为空串）
    （`access.own_company`，12-14；事务所一个工作空间管几家客户公司，工作空间税号不是这家公司的）。冻结时两样都记，派发核对按冻结的
    公司编号直接读主档（不再读账套目录）。``lock``：照旧锁工作空间行（派发核对同一把锁）。"""
    if lock:
        frappe.db.get_value("Cowork Workspace", doc.workspace, "tax_id", for_update=True)
    found = own_company.resolve(doc.workspace, connection=connection, account_set=account_set)
    return found[0], found[2]


def _mark_walk_in(fields, direction, primary) -> None:
    """散客的销售票标上 ``walk_in``：记到这本账套自己的散客档，定不下来问一次、按账套记住，同 ERP（主会话 12-23；原来一律写「เงินสด」，
    账套里没有就由 CC 桌面版悄悄新建）。收银日汇总（POS 导入）同一套，没有散客档的照旧新建（D-54）。"""
    if direction != "sales":
        return
    if pos_contract.present(primary):
        fields["walk_in"] = choice_rules.POS_DAY
    elif choice_rules.walk_in_sale(fields):
        fields["walk_in"] = True


def _own_tax_ids(own_tax, company, account_tax="") -> tuple:
    """判票面买方是不是别家公司时拿来比的本公司税号：这份账套归到的公司的、账套自己上报的。归不到公司、只剩工作空间税号的不拿来比
    （事务所的工作空间管几家客户公司，它的税号不是这家的；比了每张票都要问，12-23）。"""
    return tuple(tax for tax in (own_tax if company else "", account_tax) if tax)


def mrerp_basis(doc, loaded, account_set_key, catalog_request_id=None, catalog_revision=None, *, lock=True):
    """MR.ERP 直写与代录同一份准备：冻结目标账套 + 整理后的票面 + 已配置映射 + 本方税号 → (目标, 冻结的目标信息, 载荷)。

    推什么由票面决定（旧 `push_mrerp_history` 同一组输入）：用户在入口选的进 / 销项与付款方式、
    复核改过的字段都已写在票面里（`direction` / `posting_payment_manual`），分流与建档在执行时按旧规则做。
    ``lock=False``：代录开录前的服务端准备（`push.mrerp.operator.stage`）只读、不加锁，紧接着要对外请求。
    """
    # 现购（进项 + 现金）11-14 起照写：导入表第 9 列放现金供应商、第 10 列真实卖家（`pearnly_core.mrerp.push.defaults.cash_supplier`）。
    try:
        target = freeze_target(loaded.endpoint, access=loaded.access, evidence=loaded.evidence,
            account_set_key=account_set_key, request_id=catalog_request_id, revision=catalog_revision)
    except TargetSelectionError as error:
        frappe.throw(_(error.code), frappe.PermissionError if error.status_code == 403 else frappe.ValidationError)
    own_tax, own_company_name = _own_tax(doc, loaded.doc.name, target.account_set, lock=lock)
    history_value = storage.project(doc)
    history_value.update(id=doc.name, client_id=doc.client or None,
        tenant_id=loaded.access.tenant_id, workspace_client_id=doc.workspace)
    prior = original_history(doc)
    mappings = deepcopy(connections.mrerp_mappings(loaded))
    if own_tax:
        mappings["_own_tax_id"] = own_tax  # 方向锚点：判进项 / 销项（`mrerp.push.routing`），不拿它挡别家的票
    account_tax = _account_tax(_account_row(loaded, target))
    if account_tax:
        # 第二个锚点先用账套目录里这份账套的税号（卡上判方向同一份，`_mrerp_questions`，12-25 审查）；执行时在 MR.ERP 会话里读到登记的
        # 税号照旧覆盖它（`transport.note_account_tax`）
        mappings["_account_tax_id"] = account_tax
    # 推往的这家公司自己的税号目录里没有（MR.ERP 选公司页不带税号）：执行时在 MR.ERP 会话里读它登记的税号，
    # 作第二个锚点判方向（`pearnly_core.mrerp.push.transport.upload_routed_batch`，同 Express 按账套税号判）。
    # 这份账套各类单据选过的 MR.ERP 菜单（选一次记住，用户 2026-09-28）；推送时按导入页核对，失效就停下。
    mappings["_mrerp_menus"] = connections.mrerp_chosen_menus(loaded, target.account_set)
    # 主档默认值（部门 / 员工 / 科目等，选一次记住，用户 2026-10-08）；推送时按这次读到的主档核对，失效就停下。
    mappings["_mrerp_defaults"] = connections.mrerp_chosen_defaults(loaded, target.account_set)
    today = site_time.today()
    frozen = asdict(target)
    frozen.update(request_intent=None, connection_revision=loaded.revision, original_history=prior,
        preparation_date=today.isoformat(), own_tax_id=own_tax, own_tax_basis=OWN_TAX_BASIS,
        own_company=own_company_name)
    # 冻结进账本须是纯 JSON：库里读出的日期 / 时间 / Decimal 转成字符串（生成器按字符串解析日期）。
    flat = _mrerp_answered(doc, loaded, target.account_set, flatten_history_for_mrerp(history_value), frozen)
    payload = json.loads(json.dumps({"histories": [flat], "mappings": mappings}, ensure_ascii=False, default=str))
    return target, frozen, payload


CHOICES_NEEDED = "choices_needed"  # 冻结的目标信息里：推 MR.ERP 还缺人定的题（只在准备时用，不进账本）


def _mrerp_answered(doc, loaded, account_set, flat, frozen) -> dict:
    """人答过的（抵不抵、客户、现 / 赊，`push.mrerp.questions`）写进要推的那份票面（票本身不改）；还缺的记在 ``frozen``，由准备停下。
    有名称没税号、又没收款的客户按名称建自己的客户档（码按名称算、同名同码），不挂到「เงินสด」名下（12-23）。"""
    from pearnly_cowork.push.mrerp import questions

    found = _mrerp_questions(doc, loaded, account_set, fixed=_fixed(doc.name, loaded.doc.name, account_set, None))
    if found["needed"]:
        frozen[CHOICES_NEEDED] = found["needed"]
    flat = {**flat, "fields": questions.apply(flat.get("fields") or {}, found["applied"], loaded.doc.name, account_set,
                                              subject_of=found["fields"])}
    if found["direction"] == "sales" and not flat.get("client_id"):
        customer = questions.named_customer(flat["fields"])
        if customer:
            flat["client_id"] = customer
    return flat


MRERP_OPERATOR_STAGE = "mrerp"  # 代录批次信息里开录前服务端准备好的 ``mrerp`` 块（`push.mrerp.operator.stage`）


def _prepare_mrerp(doc, loaded, request_key, intent, account_set_key, catalog_request_id, catalog_revision, *,
                   operator=None, route_device=""):
    """MR.ERP：冻结后交服务端执行（`push.mrerp.runner`）。

    ``operator``（ADR-026 第 2 条，MR.ERP 代录，``contracts.MRERP_OPERATOR_ENABLED`` 开着才走到）：同一份载荷加代录标记、
    ``operator.target = mrerp``（载荷 18）与开录前服务端准备好的 ``mrerp`` 块（网页表单要填的值），冻结在推送记录上、
    派给 ``route_device`` 那台电脑的 CC 桌面版在 MR.ERP 网页里录；不交服务端执行器（`runner.run` 跳过代录记录）。"""
    target, frozen, payload = mrerp_basis(doc, loaded, account_set_key, catalog_request_id, catalog_revision)
    frozen["request_intent"] = intent
    needed = frozen.pop(CHOICES_NEEDED, None)
    if needed and not operator:
        # 还有要人定的：不发，停在这里等人选（同 Express 准备）
        kinds = ",".join(dict.fromkeys(item["kind"] for item in needed))
        return ledger.reserve(context=_context(doc, loaded, target.account_set), request_key=request_key, frozen_target=frozen,
                              frozen_payload={"adapter": "mrerp", "choice_needed": needed}, disposition="manual",
                              reason=f"choice_needed:{kinds}", checks=[])
    if operator:
        from pearnly_core.express_operator import contracts as operator_contracts

        staged = operator.get(MRERP_OPERATOR_STAGE)
        if (not operator_contracts.MRERP_OPERATOR_ENABLED or not isinstance(staged, dict)
                or not route_device or staged.get("connection") != loaded.doc.name):
            frappe.throw(_("Invalid request"))
        batch = {key: value for key, value in operator.items() if key != MRERP_OPERATOR_STAGE}
        payload = operator_contracts.for_operator({**payload, "mrerp": staged}, batch,
                                                  target=operator_contracts.TARGET_MRERP)
    else:
        party, asked = _mrerp_party(doc, loaded, target.account_set, payload)
        units, needed, answers = _mrerp_units(doc, loaded, target.account_set, payload)
        needed = [*asked, *needed]
        if needed:
            # 对方是哪个档、新物料的单位还没人选：不导入，停在这里等人选一次（同 Express 的 ``choice_needed``，`prepare`）
            return ledger.reserve(context=_context(doc, loaded, target.account_set), request_key=request_key,
                frozen_target=frozen, frozen_payload={"adapter": "mrerp", "choice_needed": needed},
                disposition="manual", reason="choice_needed:" + ",".join(dict.fromkeys(item["kind"] for item in needed)), checks=[])
        if party:
            from pearnly_core.mrerp.push import known_parties

            payload["mappings"][known_parties.MAPPING] = party
        if units:
            from pearnly_core.mrerp import new_units

            payload["mappings"][new_units.MAPPING] = units
        if answers:
            from pearnly_core.mrerp import item_units

            payload["mappings"][item_units.ANSWERS] = answers
    return ledger.reserve(context=_context(doc, loaded, target.account_set), request_key=request_key,
        frozen_target=frozen, frozen_payload=payload, disposition="prepared",
        route_device=route_device if operator else "")


def detail(name):
    # Native generic access remains denied. The purpose-built log view checks
    # the current log role and connection grant even for disabled connections.
    row = frappe.db.get_value("Cowork Push Record", name,
        ["connection", "workspace", "client"], as_dict=True)
    if not row:
        frappe.throw(_("push.record_not_found"), frappe.DoesNotExistError)
    connections.read_for_log(row.connection, row.workspace, row.client)
    doc = frappe.get_doc("Cowork Push Record", name, for_update=True)
    if (doc.connection, doc.workspace, doc.client or "") != (row.connection, row.workspace, row.client or ""):
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    return _view(ledger.project(doc))


def resolve_unknown(name, entered, docnum=None):
    """复核页「已在 ERP 核对」：结果不明的推送由人判定已入账 / 未入账（规则见 `ledger.resolve_unknown`）。"""
    scope.require("intake")
    row = frappe.db.get_value("Cowork Push Record", name,
        ["connection", "workspace", "client", "history"], as_dict=True)
    if not row:
        frappe.throw(_("push.record_not_found"), frappe.DoesNotExistError)
    loaded = connections.read_to_settle(row.connection, row.workspace, row.client)
    history = storage.read(row.history, for_update=True)
    doc = frappe.get_doc("Cowork Push Record", name, for_update=True)
    context = _context(history, loaded, doc.account_key)
    done = ledger.resolve_unknown(name, context=context, entered=entered, docnum=docnum)
    runner.settled(name)
    return _view(done)


def cancel_prepared(name, expected_revision):
    scope.require("intake")
    row = frappe.db.get_value("Cowork Push Record", name,
        ["connection", "workspace", "client", "history"], as_dict=True)
    if not row:
        frappe.throw(_("push.record_not_found"), frappe.DoesNotExistError)
    loaded = connections.read_for_push(row.connection, row.workspace, row.client)
    history = storage.read(row.history, for_update=True)
    doc = frappe.get_doc("Cowork Push Record", name, for_update=True)
    context = _context(history, loaded, doc.account_key)
    return _view(ledger.cancel_prepared(name, context=context,
        expected_revision=storage.revision(expected_revision)))


def withdraw(name):
    """录入详情页「撤回」：撤回已放行、还在排队的推送（``ledger.withdraw_pending``）。网页不另确认（用户口径：误操作要能撤回）；
    按此刻的版本号撤，正在写入、已有结果的由账本拒并说明。"""
    scope.require("intake")
    row = frappe.db.get_value("Cowork Push Record", name,
        ["connection", "workspace", "client", "history"], as_dict=True)
    if not row:
        frappe.throw(_("push.record_not_found"), frappe.DoesNotExistError)
    loaded = connections.read_for_push(row.connection, row.workspace, row.client)
    history = storage.read(row.history, for_update=True)
    doc = frappe.get_doc("Cowork Push Record", name, for_update=True)
    context = _context(history, loaded, doc.account_key)
    return _view(ledger.withdraw_pending(name, context=context, expected_revision=int(doc.revision or 0)))


def confirm(name, expected_revision, request_key):
    """Called by authenticated Companion submission orchestration, never RPC. Express needs no computer's key
    (ADR-021): the ledger checks the actor's grant and that some computer reaches the account set."""
    scope.require('intake')
    row = frappe.db.get_value('Cowork Push Record', name,
        ['connection', 'workspace', 'client', 'history'], as_dict=True)
    if not row:
        frappe.throw(_('push.record_not_found'), frappe.DoesNotExistError)
    loaded = connections.read_for_push(row.connection, row.workspace, row.client)
    history = storage.read(row.history, for_update=True)
    original_history(history)
    doc = frappe.get_doc('Cowork Push Record', name, for_update=True)
    context = _context(history, loaded, doc.account_key)
    return _view(ledger.confirm(name, context=context,
        expected_revision=storage.revision(expected_revision), request_key=request_key))


def confirm_server(name, expected_revision, request_key):
    """MR.ERP：人工确认（prepared → pending）后排服务端执行任务。Express 走小助手确认入口。"""
    scope.require('intake')
    row = frappe.db.get_value('Cowork Push Record', name,
        ['connection', 'workspace', 'client', 'history', 'target_json'], as_dict=True)
    if not row:
        frappe.throw(_('push.record_not_found'), frappe.DoesNotExistError)
    if (frappe.parse_json(row.target_json or '{}') or {}).get('adapter') != 'mrerp':
        frappe.throw(_('push.native_target_changed'))
    result = confirm(name, expected_revision, request_key)
    if result.get('status') == 'pending':
        runner.dispatch(name)
    return result


def submit(history, connection, request_key, expected_history_version, expected_connection_revision,
           account_set_key=None, catalog_request_id=None, catalog_revision=None, posting_kind=None,
           *, confirm_duplicate=False, fixed=None, route_device="", automation=None, operator=None, manual=False,
           unattended=False):
    """复核页「提交」的一张票：准备 →（MR.ERP）确认发送并排执行任务；Express 的确认由小助手确认入口做。

    ``manual``：人在明确的推送入口点的（网页推送 / 待处理再推 `api.submit`、CC 推送工具 `assistant.tools`）：MR.ERP 直写排执行任务前
    清掉这个账号的「被踢」标记（`push.mrerp.runner.release_kick`，11-09 风险 7），这次照常登录；任务提交后才排，清在前面。
    自动推送（定时巡检、自动推档位、文件夹定时）不传，有标记时导入入口快速失败。
    ``unattended``：同 `prepare`；人改过、推过回 ``{"status": "human"}``，不记失败原因。

    失败不抛给页面（用户 2026-09-26：只在列表状态图标上看原因）：整笔回滚后把原因记到这张票上
    （`push_state.record_failure`），回 `{"status": "failed", "reason"}`。推送状态本身仍只由账本投影。

    CC 引导卡上「拒绝」过的票（``guide_rejected``，这次不入账）一律不推，回 ``{"status": "rejected"}``、不记成失败：网页整批提交、
    CC 对话与引导卡、文件夹任务都经这里，同一处拦（12-14：网页整批提交只跳过推成 / 在推的，拒绝过的照样推出去）。要录先在
    单据页「撤回」拒绝再提交。
    """
    if frappe.db.get_value(storage.DOCTYPE, history, push_state.REJECTED_FIELD):
        return {"status": "rejected", "reason": _("Rejected")}
    try:
        result = prepare(history, connection, request_key, expected_history_version, expected_connection_revision,
            account_set_key, catalog_request_id, catalog_revision, posting_kind, confirm_duplicate=confirm_duplicate,
            fixed=fixed, route_device=route_device, automation=automation, operator=operator, unattended=unattended)
        if result.get("status") == "disabled":
            return submission_failed(history, _("push.disabled"))
        if result.get("status") == "prepared" and connections.adapter_of(connection) == "mrerp":
            if operator:
                # MR.ERP 代录：确认后排着等选定的那台电脑来领（`companion.transport`），不排服务端执行任务
                result = confirm(result["name"], result["revision"], "confirm:" + str(request_key))
            else:
                if manual:
                    doc = storage.read(history)
                    runner.release_kick(connection, doc.workspace, doc.client)
                result = confirm_server(result["name"], result["revision"], "confirm:" + str(request_key))
        return result
    except (frappe.ValidationError, frappe.PermissionError) as error:
        return submission_failed(history, str(error))


def submission_failed(history, reason):
    """提交失败：整笔回滚，只把原因记在这张票上（小助手确认入口共用）。"""
    frappe.db.rollback()
    frappe.clear_messages()  # 原因记在票上，不再弹给页面
    storage.read(history)  # 仍要有这张票的读取范围才记
    push_state.record_failure(history, reason)
    return {"status": "failed", "reason": reason, "history": history}


OUTCOMES_MAX = 20  # 同 CC 一次推送的张数上限


def outcomes(records):
    """推送的人看自己这几次推送此刻的结论（CC 推送后等写账结果，用户 2026-10-13 第 9 条）：
    ``{记录名: {"status", "reason", "docnum", "result_unknown", "written"}}``；status 是账本状态（pending / leased 还在路上，
    success 已入账，manual 要人处理）。docnum 只在入账成功时给：ERP 回报的单号（Express 由 CC 桌面版写完回读）。
    written 也只在入账成功时给：Express 载荷里现购 / 赊购、哪层定的、记的科目加上单号（`_entered`，验收 F19；同单据详情、
    推送结果，复审第 3 轮），别的为 None。

    只认本人发起（actor）的记录，别人的、不存在的不回；只读、不加锁、不改任何东西。调用方要看别的请求刚提交的结论时，
    先自己 ``frappe.db.rollback()`` 换一份新快照。"""
    scope.require("intake")
    names = list(dict.fromkeys(str(name) for name in records or () if name))[:OUTCOMES_MAX]
    if not names:
        return {}
    rows = frappe.db.sql("""SELECT name, status, reason, external_docnum, result_unknown, payload_json, target_json,
        response_json, written_by_device, verify_state, verify_json FROM `tabCowork Push Record`
        WHERE actor=%s AND name IN %s""",
        (frappe.session.user, tuple(names)), as_dict=True)
    successes = [row for row in rows if row.status == "success"]
    now = _rules_now(successes)
    written = _with_writers(rows, {row.name: _entered(row, now) for row in successes})
    return {row.name: {"status": row.status, "reason": row.reason or "",
                       "docnum": (row.external_docnum or "") if row.status == "success" else "",
                       "result_unknown": bool(row.result_unknown),
                       "written": written.get(row.name) if row.status == "success" else None}
            for row in rows}


WRITTEN_MAX = 50  # 同 CC 列单据一页的上限


def _rules_now(rows):
    """这几条记录冻结的公司规则现在还在不在：``{规则编号: 现在的值}``（删了的不在里面）。经钩子
    ``cowork_push_company_choices_saved``（`companies.rules.values_now`，push 域不导入 companies）一次查完；没有提供者、
    出错回 None（``written`` 就不说还在不在）。"""
    ids = set()
    for row in rows:
        target = _loads(getattr(row, "target_json", None))
        for item in (target.get("company_rules") if isinstance(target, dict) else None) or ():
            if isinstance(item, dict) and item.get("id"):
                ids.add(str(item["id"]))
    if not ids:
        return {}
    found = None
    for path in frappe.get_hooks("cowork_push_company_choices_saved") or []:
        try:
            found = {**(found or {}), **(frappe.get_attr(path)(sorted(ids)) or {})}
        except Exception:  # noqa: BLE001 — 查不到只少说一句「还在不在」，不挡回读
            frappe.log_error(title="Cowork push company choices state failed", message=frappe.get_traceback()[-1500:])
            frappe.clear_messages()
            return None
    return found


def _entered(row, rules_now=None):
    """一条入账成功的记录给 CC 的 ``written``：Express 载荷里怎么写的（`pushed.written`，含冻结目标里的 ``decided_by``，
    第 2 期按什么定的；用上的公司规则 ``company_rules``，带 ``rules_now`` 核的「现在还在不在」），加上 ERP 回报的单号
    ``docnum``（测试窗口第 3 轮：待处理页当场选完重推、定时任务推的票，CC 后来查详情 / 推送结果时只有现赊与科目，没有单号）。
    MR.ERP 的给单号与 `_mrerp_entered`（单据类型、现 / 赊、导入菜单）；什么都没有回 None。"""
    target = _loads(getattr(row, "target_json", None))
    target = target if isinstance(target, dict) else {}
    response = _loads(getattr(row, "response_json", None))
    item = dict(pushed_rules.written(_loads(row.payload_json), target.get("decided_by"), target.get("company_rules"),
                                     rules_now, response=response) or {})
    docnum = str(getattr(row, "external_docnum", None) or "").strip()
    if docnum:
        item["docnum"] = docnum
        if target.get("adapter") != "mrerp":
            # 票面号没原样进 Express（销项超出单号宽度改用自编号、进项参考号被缩写）：两个号都给，CC 说清楚
            item.update(pushed_rules.numbers(_loads(row.payload_json), docnum))
    if target.get("adapter") == "mrerp":
        item.update(_mrerp_entered(response))
    # 新建的对方档地址没写全：没写进去的是哪一截（12-22）
    cut = address_cut.text(address_cut.of(response.get("meta") if isinstance(response, dict) else None), _)
    if cut:
        item["address_cut"] = cut
    # 跟着重算了成本的旧单、没能重算的存货（12-26）：同样随写成结果说出来
    for rule in (cost_recalc.Left, cost_recalc.Done):
        said = rule.text(rule.of(response.get("meta") if isinstance(response, dict) else None), _)
        if said:
            item[rule.META] = said
    # 数字会计员第 3 期第 13 条：自动推的单说清是哪一类、按哪一档、谁触发的；写完核对的结论（只防写入走样与挂错对方）
    automation = target.get("automation") if isinstance(target, dict) else None
    if isinstance(automation, dict):
        item["automation"] = {key: automation.get(key) for key in ("class", "tier", "trigger", "reasons")}
    state = str(getattr(row, "verify_state", None) or "")
    if state:
        checked = _loads(getattr(row, "verify_json", None))
        item["verify"] = {"state": state,
                          "fields": list(checked.get("fields") or []) if isinstance(checked, dict) else []}
    return item or None


# MR.ERP 推成的单进了哪类单据（服务端执行器记在回执 meta.doc_type，`push.mrerp.runner.execute`）→ 现 / 赊（同 Express 的
# ``payment`` 一套词）。MR.ERP 没有 Express 那些「按什么定的」与科目事实：只给这两项和导入菜单名。
MRERP_PAYMENT = {"sales_cash": "cash", "sales_credit": "credit", "purchase": "credit", "purchase_expense": "credit"}


def _mrerp_entered(response):
    """MR.ERP 推送回执 → ``{entered_as, payment, menu}`` 里有的几项；2026-10-19 前推的回执没记，回空。"""
    meta = response.get("meta") if isinstance(response, dict) else None
    meta = meta if isinstance(meta, dict) else {}
    kind = str(meta.get("doc_type") or "")
    out = {"entered_as": kind, "payment": MRERP_PAYMENT[kind]} if kind in MRERP_PAYMENT else {}
    if str(meta.get("mrerp_menu") or "").strip():
        out["menu"] = str(meta["mrerp_menu"]).strip()
    return out


def written(records):
    """推送成功的这几条记录各自怎么写进 ERP 的（`_entered`）：``{记录名: {...}}``，没成功的、什么都没有的不回。
    给 CC 列推送结果、单据详情、已入账重推用（验收 F19）：记录名取自调用方已按权限取到的单据（``last_push_record``），
    这里不再按人筛；只读。走哪条路推的（对话、待处理页当场选、定时任务）都一样，单号都从推送记录取。"""
    scope.require_read()
    names = list(dict.fromkeys(str(name) for name in records or () if name))[:WRITTEN_MAX]
    if not names:
        return {}
    rows = frappe.db.sql("""SELECT name, payload_json, target_json, response_json, external_docnum, written_by_device,
        verify_state, verify_json FROM `tabCowork Push Record` WHERE status='success' AND name IN %s""", (tuple(names),),
        as_dict=True)
    now = _rules_now(rows)
    found = _with_writers(rows, {row.name: _entered(row, now) for row in rows})
    return {name: item for name, item in found.items() if item}


def _with_writers(rows, found):
    """``written`` 再加由哪台电脑写入（Express，ADR-021 第 6 批 ``writer``：电脑名，CC 说「由 ACC-02 写入」）。电脑归
    companion，经钩子 ``cowork_device_labels`` 一次取齐；记录没记电脑（MR.ERP、部署前的）不加。"""
    devices = [name for name in dict.fromkeys(getattr(row, "written_by_device", None) for row in rows) if name]
    labels = {}
    for path in (frappe.get_hooks("cowork_device_labels") or []) if devices else []:
        labels = dict(frappe.get_attr(path)(devices) or {})
        if labels:
            break
    for row in rows:
        label = labels.get(getattr(row, "written_by_device", None) or "")
        if label and found.get(row.name):
            found[row.name] = {**found[row.name], "writer": label}
    return found


def records(connection, start=0, limit=50):
    owner = connections.read_for_log(connection)
    try:
        start, limit = max(0, int(start)), max(1, min(int(limit), 100))
    except (TypeError, ValueError):
        frappe.throw(_("push.request_invalid"))
    rows = frappe.db.sql("""SELECT name FROM `tabCowork Push Record`
        WHERE connection=%s AND workspace=%s AND COALESCE(client, '')=%s
        ORDER BY creation DESC, name DESC LIMIT %s OFFSET %s FOR UPDATE""",
        (connection, owner["workspace"], owner.get("client") or "", limit, start), as_dict=True)
    return {"records": [_view(ledger.project(frappe.get_doc("Cowork Push Record", row.name, for_update=True))) for row in rows]}


KNOWN_NUMBERS_MAX = 2000


def known_numbers(workspace, invoice_numbers, docnums):
    """收入对账问的：这个工作空间里推送成功、Express 单号在 ``docnums`` 里的记录各自的票面号 → ``[(票号, 单号)]``（钩子
    ``cowork_recon_known_numbers``，`reconciliation.income_recon_service.known_numbers`）。票号超出 Express 单号宽度时 CC 桌面版
    给销项单自编号，总账只有自编号（2026-10-20 教程录制）；配不配、怎么比号由对账自己定，这里只回推送记录里的两个号。
    调用方已核过这个工作空间的对账权限；只读、不加锁。"""
    docnums = sorted({str(item).strip() for item in docnums or () if str(item or "").strip()})[:KNOWN_NUMBERS_MAX]
    if not workspace or not docnums or not invoice_numbers:
        return []
    rows = frappe.db.sql("""SELECT invoice_no, external_docnum FROM `tabCowork Push Record`
        WHERE workspace=%s AND status='success' AND external_docnum IN %s""", (workspace, tuple(docnums)))
    return [(str(invoice or "").strip(), str(docnum or "").strip()) for invoice, docnum in rows
            if str(invoice or "").strip() and str(docnum or "").strip()]


PUSHED_MAX = 3000
PUSHED_PAGE = 500
# 按期间找推送记录时只看月初前这么多天以后建立的：单据日在这个月的单，不会早三个月就推（日期只在载荷里，库里没有可筛的列）
PUSHED_EARLIER_DAYS = 92
_PUSHED_SELECT = """SELECT name, creation, history, external_docnum, payload_json, response_json
    FROM `tabCowork Push Record` WHERE connection=%s AND account_key=%s AND status='success'
    AND COALESCE(external_docnum, '') != ''"""


def _loads(value):
    try:
        return json.loads(value) if value else {}
    except (TypeError, ValueError):
        return {}


def pushed_express(connection, account_set_key, date_from=None, date_to=None, docnums=None):
    """Express 回读比对用（2026-10 CC 闭环 L1，`readback` 域）：这条连接推进这本账套、推送成功的单据，单据日期落在
    [date_from, date_to] 的，加上 Express 单号在 ``docnums`` 里的（不论日期）。同一单号推过几次取最后一次。

    判据同推送：录入权限 + 这条连接的使用授权。只读，回 `push.express.pushed.project` 的形状，按单号排，最多
    ``PUSHED_MAX`` 张。不整表扫：按期间的只取月初前 ``PUSHED_EARLIER_DAYS`` 天以后建立的记录，按单号的直接按单号查。"""
    scope.require("intake")
    connection_access.require_connection(frappe.get_doc("Cowork ERP Connection", connection))
    key = normalize_express_account_key(account_set_key)
    wanted = sorted({str(item or "").strip().upper() for item in docnums or () if str(item or "").strip()})
    rows = {}
    if key and date_from is not None and date_to is not None:
        since = datetime(date_from.year, date_from.month, date_from.day) - timedelta(days=PUSHED_EARLIER_DAYS)
        start = 0
        while True:
            page = frappe.db.sql(_PUSHED_SELECT + " AND creation >= %s ORDER BY creation, name LIMIT %s OFFSET %s",
                                 (connection, key, since, PUSHED_PAGE, start), as_dict=True)
            rows.update((row.name, row) for row in page)
            start += len(page)
            if len(page) < PUSHED_PAGE:
                break
    for offset in range(0, len(wanted) if key else 0, PUSHED_PAGE):
        part = wanted[offset:offset + PUSHED_PAGE]
        rows.update((row.name, row) for row in frappe.db.sql(
            _PUSHED_SELECT + f" AND external_docnum IN ({', '.join(['%s'] * len(part))})",
            (connection, key, *part), as_dict=True))
    named, found = set(wanted), {}
    for row in sorted(rows.values(), key=lambda row: (row.creation or datetime.min, row.name)):
        item = pushed_rules.project(row.name, row.history, row.external_docnum, _loads(row.payload_json),
                                    _loads(row.response_json))
        if item and (item["docnum"].upper() in named or pushed_rules.in_window(item, date_from, date_to)):
            found[item["docnum"].upper()] = item
    return [found[docnum] for docnum in sorted(found)][:PUSHED_MAX]
