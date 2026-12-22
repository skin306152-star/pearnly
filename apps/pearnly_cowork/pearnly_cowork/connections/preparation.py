"""Server collection of native business facts and per-account-set masters (preparation evidence v2, ADR-021).

No browser/heartbeat supplied completeness flag is consumed. Empty successful
reads differ from unavailable optional evidence. The caller owns the transaction.

Evidence v2 binds no computer and no key: ``route = {connection, account_key}``. A human
confirmation (confirm / activate / still-confirmable) still compares the whole evidence,
including the Bangkok date. A computer's lease only re-checks the route and ``basis_hash``:
what the frozen payload actually uses of the server facts and the masters (the mapping rows
of its accounts, its seller's profile, the master rows it references; no bank window) —
picked by `push.express.referenced.used_facts`, handed in by the push ledger as ``used``.
"""
from copy import deepcopy
from datetime import datetime
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from pymysql.err import OperationalError, ProgrammingError

from pearnly_cowork.masters import push_inputs
from pearnly_cowork.reconciliation import bank_evidence
from pearnly_core.express_rules.push import reuse
from pearnly_core.express_rules.targets.identity import normalize_express_account_key as identity
from . import access, model, pool, state

VERSION = 2


def _read_optional(function, default, *args):
    try:
        result = function(*args)
    except (OperationalError, ProgrammingError) as error:
        # Fixed source treats an absent optional table/column as no evidence.
        # Never swallow deadlocks, lost connections or failed transactions.
        if not error.args or error.args[0] not in (1054, 1146):
            raise
        return deepcopy(default), 'unavailable'
    present = any(result.values()) if isinstance(result, dict) else bool(result)
    return result, 'present' if present else 'empty'


def reported_stock_groups(doc, account):
    """这份账套读到的存货科目组（账套资料，`pool.facts`）；没读过是 None，不当成「没有组」。与推送准备同一来源。"""
    groups = (pool.facts(doc.name, account) or {}).get('reported_stock_acc_groups')
    return deepcopy(groups) if isinstance(groups, list) else None


MASTER_LISTS = ('reported_accounts', 'reported_departments')
# 公司规则（第 2 期）存之前按这份账套的全部主档核值
ALL_MASTER_LISTS = ('reported_accounts', 'reported_departments', 'reported_products', 'reported_customers',
                    'reported_suppliers', 'reported_warehouses', 'reported_units')


def reported_masters(doc, account, keys=MASTER_LISTS):
    """这份账套读到的科目表与部门（账套资料）：文件夹自动录入的规则页选默认科目 / 部门用。

    没读过返回 ``None``，不当成「没有科目 / 部门」。只读。哪台电脑读的都一样：同一份物理账套（ADR-021）。
    ``keys`` 要哪几张（默认科目表与部门，公司规则校验要 ``ALL_MASTER_LISTS``）。"""
    found = pool.facts(doc.name, account) or {}
    # 一批单一起判定时各张共用一份（只读）；别处照旧各拿一份
    result = {key: found[key] if reuse.active() else deepcopy(found[key]) for key in keys if isinstance(found.get(key), list)}
    # 哪几张没报全跟着给（大账套，`choices.incomplete`）：拿它核值的地方据此不把「没读到」当成没有；只在有没报全的时候带
    cut = [name for name in found.get('reported_catalog_incomplete') or () if f'reported_{name}' in result]
    if cut:
        result['reported_catalog_incomplete'] = cut
    if found.get('reported_accounts_incomplete') is True and 'reported_accounts' in result:
        result['reported_accounts_incomplete'] = True
    return result or None


def _valid_masters(target, reported):
    """主档照 `model.preparation` 核一次形状与大小。"""
    try:
        return model.preparation({'complete': True, 'account_set': target.account_set, 'root_key': target.root_key,
                                  'mappings': {'accounts': [], 'clients': []}, 'supplier_profiles': {}, 'bank_index': [],
                                  'reported_config': reported})['reported_config']
    except model.ConnectionError as error:
        frappe.throw(_(error.code))


def collect(loaded, target, *, seller_tax='', invoice_date=None):
    if reuse.active():
        doc = loaded.doc  # 这一批单刚按版本核过、锁着（`service.read_for_push`）
    else:
        doc = state.read(state.CONNECTION, loaded.doc.name)
        access.require_connection(doc, actor=loaded.access.user_id)
    if int(doc.record_revision) != loaded.revision:
        frappe.throw(_('connection.revision_conflict'))
    account = identity(target.account_set)
    if (target.endpoint_id != doc.name or target.user_id != loaded.access.user_id
            or target.tenant_id != frappe.local.site or target.binding_generation != doc.binding_generation):
        frappe.throw(_('connection.preparation_invalid'))
    # 目录刷新进行中 / 失败不拦推送（用户 2026-09-27 选 A）：检查用得上的资料就用，没有就留给电脑写入时核。
    # 主档取这份账套自己的账套资料（哪台电脑读的都一样，同一份物理账套）；不含版本号：载荷版本在领取时按领取的电脑判。
    shared = reuse.active()  # 一批单一起判定（只看不写）：主档各张共用一份，只核一次、不逐张复制
    reported = {}
    if doc.adapter == 'express':
        reported = pool.masters(pool.facts(doc.name, account))
        reported = (reuse.once(('reported', doc.name, account), lambda: _valid_masters(target, reported)) if shared
                    else deepcopy(reported))
    maps, map_state = _read_optional(push_inputs.mappings, {'accounts': [], 'clients': []}, doc.client)
    profiles, profile_state = (_read_optional(push_inputs.profiles, {}, doc.workspace, seller_tax)
        if seller_tax else ({}, 'not_applicable'))
    # 银行流水窗口按录入人取（以前按电脑的签发人）；今天表里没有数据，不作为决策
    actor = loaded.access.user_id
    bank, bank_state = _read_optional(bank_evidence.window, [], actor, invoice_date)
    if not invoice_date:
        bank_state = 'not_applicable'
    facts = {'complete': True, 'account_set': target.account_set, 'root_key': target.root_key,
        'mappings': maps, 'supplier_profiles': profiles, 'bank_index': bank, 'reported_config': {} if shared else reported}
    try:
        facts = model.preparation(facts)
    except model.ConnectionError as error:
        frappe.throw(_(error.code))
    if shared:
        return {**facts, 'reported_config': reported}, None  # 证据只有准备 / 确认 / 领取用，那几处不在这个范围里
    evidence = {'version': VERSION, 'query': {'seller_tax': seller_tax, 'invoice_date': invoice_date},
        'route': {'connection': doc.name, 'account_key': account},
        'states': {'mappings': map_state, 'supplier_profiles': profile_state,
            'bank_index': bank_state, 'reported_config': 'present' if reported else 'empty'},
        'facts_hash': model.fingerprint(facts),
        'date': datetime.now(ZoneInfo('Asia/Bangkok')).date().isoformat()}
    return facts, evidence


def basis(used):
    """领取时要核的那一份的指纹：``used`` 是本单载荷实际用到的那部分事实（`push.express.referenced.used_facts`）。"""
    return model.fingerprint(used)


def revalidate(loaded, target, evidence, *, mode='confirm', used=None):
    """``confirm``：整份相等（除领取用的 ``basis_hash``），含日期——人确认的就是当天这份；给了 ``used`` 时，整份不等但同一天、
    同一账套与查询、本单用到的那份没变也算（准备与确认之间资料换了一版，12-14）。
    ``lease``：这份账套的登记还在、``route`` 没变、``basis_hash`` 与按现在的事实重算的相同（``used(事实)`` 挑本单用到的部分）。"""
    facts, current = collect(loaded, target, **evidence['query'])
    if mode == 'lease':
        route = current['route']
        if (evidence.get('route') != route or not pool.registration(route['connection'], route['account_key'])
                or used is None or basis(used(facts)) != evidence.get('basis_hash')):
            frappe.throw(_('connection.preparation_incomplete'))
        return
    if current == {key: value for key, value in evidence.items() if key != 'basis_hash'}:
        return
    # 准备到确认之间账套资料换了一版（电脑重新上报、回执补进新建主档，12-14 IV69/00827 整批提交中间 20:06:23 重报）：
    # 本单实际用到的那份（``basis_hash``，同领取）没变、同一天、同一账套与查询 → 照领取的判据确认，冻结的载荷照旧，不换值；
    # 用到的变了（对方 / 物料 / 科目行、映射、画像）照旧拒，交人重新准备（准备时有要选的项照常出题）
    if (used is not None and evidence.get('basis_hash')
            and all(current.get(key) == evidence.get(key) for key in ('version', 'route', 'query', 'date'))
            and pool.registration(current['route']['connection'], current['route']['account_key'])
            and basis(used(facts)) == evidence['basis_hash']):
        return
    frappe.throw(_('connection.preparation_incomplete'))
