"""Persist authenticated Express reports and lease local directory refresh work.

The machine ingress owns current credential validation and the transaction. This
module has no HTTP, authentication, commit or external IO. Directory observations
never attest the separate preparation facts needed to push an ERP document.

Several computers report into one connection (ADR-021, plan 2.3):

- a report never writes the connection's configuration (``config_json``) nor bumps
  its revision: what a computer selected and its six account mappings belong to that
  computer (Companion stores them on the computer record);
- a full account-set list goes through the identity rules (`pool.apply_report`) and
  replaces only this computer's reach; the published endpoint directory is the union
  of every computer's reach (`pool.catalog`). An empty list clears only this computer;
- masters read for an account set go into that account set's Account Facts, whichever
  computer read them. The connection's report keeps only the update-blocked note: no
  reporter binding and no versions any more (preparation evidence v2 binds no key; versions
  live on each computer), so two computers reporting in turn never rewrite the connection row.
"""
from dataclasses import replace
from datetime import datetime, timezone

import frappe
from frappe import _
from pearnly_core.ledger_sync import emptied_masters
from pearnly_cowork.connections import desktop_update
from pearnly_cowork.targets.projection import normalize_projection
from . import access, account_masters, model, pool, refresh, snapshots, state
from .reports import stored_options

# 心跳带来的每次都变、又没有读的人：不写进任何地方（报到时间记在密钥行，`companion.credentials.record_seen`）。
VOLATILE_KEYS = frozenset(('agent_last_seen_at', 'account_sets_seen_at', 'accounts_seen_at',
                           'catalog_seen_at', 'stock_acc_groups_seen_at'))
# 连接的上报记录里还留的：被拦的自动更新。版本属于各台电脑（电脑行），载荷版本在领取时按领取的电脑判（ADR-021 第 3 批）。
REPORT_KEYS = frozenset((desktop_update.KEY,))


def _slim(report):
    """上报记录只留被拦的更新；上报绑定、版本、账套名单、主档、旧的按账套缓存都不再放在连接这一行（ADR-021）。"""
    for key in [key for key in report if key not in REPORT_KEYS]:
        report.pop(key, None)
    return report


EMPTY_CHART = 'ERR_CHART_EMPTY'


def _empty_chart(values) -> bool:
    """这次报来的主档里科目表是空的（带了这一键、却一条都没有）。"""
    return isinstance(values.get('reported_accounts'), list) and not values['reported_accounts']


# 有 → 空时要判是没读出来还是真清空的几项（12-20；判据在共用层 `emptied_masters`）。科目表另有空科目表那道（:data:`EMPTY_CHART`）
HELD_KEYS = ('reported_customers', 'reported_suppliers', 'reported_products', 'reported_departments',
             'reported_warehouses', 'reported_units', 'reported_stock_acc_groups', 'reported_payment_types', 'reported_receipt_types')
# 这三张从 CC 桌面版 1.12.49 起读不到就报读失败、不交这一份（`companion.catalog_probe.MasterReadFailed`），所以它报的空就是真空，照落；
# 更早的版本被独占、读到一半出错、文件不在都给 []，空多久都不作数。部门、仓库、单位、存货科目组各版本都可能读坏了给 []，按连续读空的时间认
FAILURE_REPORTED = ('reported_customers', 'reported_suppliers', 'reported_products')
FAILURE_REPORTED_MIN_VERSION = '1.12.49'
# 账套资料附注里记「第一次读到空的时刻」的键（:func:`pool.set_fact_notes`）
EMPTY_NOTE = 'empty_since:'
# 物料表这次为空时同一次读出的记账指纹也沿用上次：1.12.27 读不了物料表时库存品数报 0，会被当成「这份账套没有库存品」
FINGERPRINT = 'catalog_fingerprint'


def _masters(plan):
    return {key: value for key, value in plan.patch.items() if key in pool.FACT_KEYS and key not in VOLATILE_KEYS}


def _emptied(doc, account, values, member, now):
    """这次带来的空表里不落、沿用上次的几个键（排好），与账套资料上该改的附注（第一次读到空的时刻，清掉的给空串）。"""
    found = {key: values[key] for key in HELD_KEYS if key in values}
    if not found:
        return [], {}   # 只带科目表的心跳（每拍）：不多读一次账套资料
    notes = pool.fact_notes(doc.name, account)
    since = {key: notes[EMPTY_NOTE + key] for key in found if notes.get(EMPTY_NOTE + key)}
    empty = any(isinstance(rows, list) and not rows for rows in found.values())
    before = (pool.facts(doc.name, account) or {}) if empty else {}
    reports = refresh.version_tuple(member.version) >= refresh.version_tuple(FAILURE_REPORTED_MIN_VERSION)
    held, marks = emptied_masters.review(found, before, since, now,
                                         **{'trusted' if reports else 'doubtful': FAILURE_REPORTED})
    return held, {EMPTY_NOTE + key: marks.get(key, '') for key in {*since, *marks} if marks.get(key, '') != since.get(key, '')}


# 哪几张没报全（大账套，旧版只报前一段）：说的是名单本身，哪张沿用上次，它的标记就跟着沿用——这次空读会把它说成报全了
INCOMPLETE = 'reported_catalog_incomplete'


def _hold(values, held, before):
    """这次不落的几项去掉（物料表沿用上次时记账指纹一起沿用）；``before``：原来那份，沿用的几张按它说没报全。"""
    drop = set(held) | ({FINGERPRINT} if 'reported_products' in held else set())
    kept = {key: value for key, value in values.items() if key not in drop}
    if INCOMPLETE in kept:
        kept[INCOMPLETE] = sorted({name for name in kept[INCOMPLETE] or () if 'reported_' + name not in held}
                                  | {name for name in before.get(INCOMPLETE) or () if 'reported_' + name in held})
    return kept


# 目录快照（网页 / LINE 的下拉）里取自这几项的：这次不落时换回账套资料里沿用的那份
HELD_OPTIONS = {'reported_products': 'products', 'reported_customers': 'customers'}


# 物料行上只有新版报的单位栏（`refresh.full_catalog`）
UNIT_KEYS = ('unit', 'sale_unit', 'sale_factor', 'purchase_unit', 'purchase_factor', 'count_unit', 'count_factor')


def _catalog_notes(doc, account, values, member, asked):
    """这次带了物料目录 → ``(要落的主档, 附注)``：记下是哪一版报的（D-235）。``asked``：请它按账套读的那次。

    - 新版：有库存品却没有单位表、或请它读的这次物料没落下（读回是空的先不认）：记「没读全」，按读不到处理，过一阵再读；
    - 旧版（一新一旧两台轮流报）：盖不掉新版读到的单位，按码接着用原来的；带来了原来没有的库存品（说不出它的单位），
      或原来有的库存品没报来（旧版只报前两万条），去掉附注让新版重读。"""
    rows, full = values.get('reported_products'), refresh.full_catalog(member.version)
    if not isinstance(rows, list):   # 只带科目表的心跳（每拍）：不多读一次账套资料
        return values, {pool.CATALOG_VERSION: pool.CATALOG_PARTIAL + member.version} if full and asked else {}
    before = pool.facts(doc.name, account) or {}
    if full:
        units = values.get('reported_units') if 'reported_units' in values else before.get('reported_units')
        whole = bool(units) or not any(isinstance(row, dict) and row.get('kind') == 'stock' for row in rows)
        return values, {pool.CATALOG_VERSION: ('' if whole else pool.CATALOG_PARTIAL) + member.version}
    if not refresh.full_catalog(before.get('_catalog_version')):
        return values, {}
    known = {row.get('code'): row for row in before.get('reported_products') or [] if isinstance(row, dict)}
    kept = [{**{key: known[row['code']][key] for key in UNIT_KEYS if key in known[row['code']]}, **row}
            if isinstance(row, dict) and row.get('code') in known else row for row in rows]
    stock = {row.get('code') for row in rows if isinstance(row, dict) and row.get('kind') == 'stock'}
    changed = stock != {code for code, row in known.items() if row.get('kind') == 'stock'}
    return {**values, 'reported_products': kept}, {pool.CATALOG_VERSION: ''} if changed else {}


def _held_observation(doc, account, observation, held):
    masters = observation.get('masters')
    entities = {HELD_OPTIONS[key]: key for key in held if key in HELD_OPTIONS}
    if not entities or not isinstance(masters, dict):
        return observation
    kept = pool.facts(doc.name, account) or {}
    return {**observation, 'masters': {**masters, **{entity: stored_options(entity, kept.get(key))
                                                     for entity, key in entities.items()}}}


def _account_observation(doc, observation, account, observed_at):
    """按账套读回的主档（网页 / LINE 的下拉）发布到那份账套的规范键名下；名单换成池目录。"""
    return {**observation, 'account_set_key': account, 'observed_at': observed_at,
            'account_sets': pool.catalog(doc.name, lock=True, now=observed_at)}


def _without_stale_refresh(plan):
    """电脑交回的刷新回执已过期（租约到期、被顶掉……）：只丢这份回执和它读回的那份账套的目录、主档与读取失败，在线、账套名单
    与例行上报照收。以前整份心跳拒收（``connection.refresh_stale``），电脑只在上报成功后才清掉这条请求，就一直带着它每拍
    重报、永远报不进来（11-06 测试机：读账套时断网休眠，醒来心跳每 3 秒 417）；现在这一拍收下、回复里不再派它，电脑自己清掉。"""
    if (plan.completion or {}).get('scope') != 'account_set':
        return replace(plan, completion=None)  # 目录刷新：名单本来就是例行上报，照收
    refreshed = (plan.completion or {}).get('account_set')
    error = plan.projection_error if (plan.projection_error or {}).get('scope') == 'endpoint' else None
    observations = [item for item in plan.observations
                    if not item.get('account_set_key') or item.get('account_set_key') != refreshed]
    # 这一拍的主档是那份账套读回来的，不能记到所选账套名下：整拍的主档都不记，下一拍例行上报再带
    patch = {key: value for key, value in plan.patch.items() if key not in pool.FACT_KEYS}
    return replace(plan, completion=None, observations=observations, projection_error=error, refreshed_account='',
                   patch=patch)


def ingest(doc, plan, *, credential_id, token_generation, issuer, member, protected=None, now=None):
    """``member``：这台电脑（`member.Member`，由 Companion 读好）；``protected()``：被未了结推送记录引用的账套键
    （账套资料不淘汰它们）。"""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    if (doc.adapter != 'express' or not doc.enabled or int(doc.binding_generation or 0) != 0):
        frappe.throw(_('connection.refresh_stale'))

    def canonical(local):
        return pool.canonical(doc.name, member.device, local)

    # Validate authority before any report mutation. An obsolete or foreign
    # completion cannot publish a directory as a side effect of being rejected.
    completed, stale = refresh.current_completion(doc, plan.completion, credential_id, token_generation, now,
                                                  device=member.device, canonical=canonical)
    if stale:
        plan = _without_stale_refresh(plan)
    report = _slim(model.parse(doc.get('report_json'), {}))
    report.update({key: value for key, value in plan.patch.items() if key == desktop_update.KEY})
    encoded = model.dumps(report)
    if len(encoded.encode()) > model.FACTS_MAX_BYTES:
        frappe.throw(_('connection.snapshot_too_large'))
    # 内容没变就不写连接这一行（两台电脑轮流上报也不来回重写，第 2 批审查 9b）；`report_credential` 不再随上报改
    # （证据 v2 不绑密钥，在线看每台电脑自己的密钥，`companion.pool.state`）。`report_received_at` 是「上报内容最近一次变化」。
    if encoded != (doc.get('report_json') or ''):
        doc.report_json = encoded
        doc.report_received_at = now
        access.write(doc)
    result = {'ok': True, 'endpoint_id': doc.name, **plan.response,
              'connection': {'endpoint_id': doc.name, 'endpoint_name': doc.label or 'Express',
                             'pearnly_account': issuer}}
    if plan.offline:
        return result
    refresh.expire(doc, now, credential_id=credential_id, token_generation=token_generation, device=member.device)
    observed_at = now.replace(tzinfo=timezone.utc)
    published = {}
    changed = identified = False
    if plan.account_sets is not None:
        changed, identified = pool.apply_report(doc, member, plan.account_sets, now, protected=protected)
    else:
        pool.touch(doc.name, member.device, now)
    if pool.has_pending(doc.name, member.device):
        changed = pool.reconsider(doc, member, now, protected=protected) or changed
    if identified:
        # 一份登记刚补上文件号 / 网络路径：别的电脑等着它的待认定行这就能认上
        changed = pool.reconsider(doc, member, now, others=True, protected=protected) or changed
    if changed:
        # 名单真变了：开着的 CC 引导卡再取一次（同 ERP `express.companies.announce`），提交后才推
        from pearnly_core.assistant.guide import run as guide_run

        guide_run.ledgers_changed()
    if plan.account_sets is not None or changed:
        observation, dropped = pool.union_observation(doc.name, observed_at)
        # 并集超过上限时截掉的份数记在目录指针上（各台的名单各自不超过上限，并集可能超过：不让心跳因此失败）
        published[('endpoint', '@endpoint')] = snapshots.publish(
            doc, normalize_projection(observation), preserve_pending=True,
            note={'account_sets_dropped': dropped} if dropped else None)['revision']
    # 本机写法认不出（这台电脑状态正常的可达行里没有）是空串：不记主档、不发布、不标错，免得记到别的账套名下
    selected = canonical(plan.lease_selection) if plan.lease_selection else ''
    account = canonical(plan.refreshed_account) if plan.refreshed_account else selected
    values = _masters(plan)
    empty_chart = _empty_chart(values)
    if empty_chart:
        # Express 账套总有科目表：读回空科目表 = 这次没读出来，不记、不盖掉原来那份（12-14 erpcowork：一台电脑一次空读把好的
        # 账套资料整份盖掉，出题卡上 25 张变成「电脑读不到科目表」，另一台电脑照样写得进）；按账套读的那次照失败收尾（下面）
        values = {}
    held, notes = [], {}
    if values and account:
        # 网页「重新读取」请的那一次读回来了（`account_masters.ensure` 的 ``force``；读失败换台再读的，留给真读回的那次）
        manual = bool(plan.refreshed_account and completed is not None and completed.scope_kind == 'account_set'
                      and completed.account_set_key == account and account_masters.take_manual(doc.name, account))
        held, notes = _emptied(doc, account, values, member, now)
        if manual and held:
            # 人点了「重新读取」：读到什么落什么，账套里真把某类主档删光了也认
            notes.update({EMPTY_NOTE + key: '' for key in held})
            held = []
    if held:
        # 有 → 空、还说不准是不是真清空：这几项不落、不发布，沿用上次，其余照落
        values = _hold(values, held, pool.facts(doc.name, account) or {})
        frappe.logger('pearnly_cowork').warning('Cowork masters held: connection=%s account=%s device=%s empty=%s',
                                                doc.name, account, member.device, ','.join(held))
    if values and account:
        values, version = _catalog_notes(doc, account, values, member, bool(plan.refreshed_account and completed is not None))
        notes = {**notes, **version}
        pool.put_facts(doc, account, values, device=member.device, routine=account == selected, now=now,
                       protected=protected)
        if notes:
            pool.set_fact_notes(doc.name, account, notes)
        for path in frappe.get_hooks('cowork_account_masters_read') or []:
            # 读到的对方档里同税号几个档的：这份账套记过的旧对方档记忆删掉（12-14，`push.choices.masters_read`）；
            # 失败不挡心跳（判定本来就不用它们，准备推送、迁移补丁还会删）
            try:
                frappe.get_attr(path)(doc.name, account, values)
            except Exception:  # noqa: BLE001
                frappe.log_error(title='Cowork several parties cleanup failed', message=frappe.get_traceback()[-1500:])
                frappe.clear_messages()
        # 电脑读到了这份账套的主档：代录任务里等电脑（科目表还没读到 / 电脑不在线）的单叫醒任务再交（11-10 testcowork 代录）
        from pearnly_core.express_operator import tasks as hands_on_tasks

        hands_on_tasks.wake_waiting()
    for observation in plan.observations:
        if not observation.get('account_set_key'):
            continue  # 这台电脑自己的名单不单独发布：目录是池的并集（上面）
        key = canonical(observation['account_set_key'])
        if not key or (empty_chart and key == account):
            continue  # 空读的那份账套不发布它读回的目录（同上，不盖掉原来那份）
        if held and key == account:
            observation = _held_observation(doc, account, observation, held)
        normalized = normalize_projection(_account_observation(doc, observation, key, observed_at))
        published[('account_set', key)] = snapshots.publish(doc, normalized, preserve_pending=True)['revision']
    if plan.projection_error and plan.projection_error.get('scope') != 'endpoint':
        # 一台电脑报了空名单只清它自己的可达行，不把整个池目录标错；按账套读失败的照旧记在那份账套上
        error = plan.projection_error
        account_key = canonical(error['account_set'])
        if account_key:
            kind, key, head_key = state.scope(account_key, doc.adapter)
            heads = state.heads(doc)
            heads[head_key] = {**heads.get(head_key, {}), 'status': 'error',
                               'error_code': str(error['error_code'])[:200]}
            doc.projection_heads = model.dumps(heads)
            access.write(doc)
    if completed is not None:
        revision = published.get((completed.scope_kind, completed.scope_key))
        error = plan.completion.get('error_code')
        if not error and empty_chart and completed.scope_kind == 'account_set':
            error = EMPTY_CHART   # 主档状态照「刚读过还是没有科目表」说（`account_masters.view`），过一阵再请电脑读
        refresh.finish(doc, completed, revision=revision, error=error, now=now)
    leased = refresh.lease(doc, member, plan.lease_selection, credential_id, token_generation, now)
    if leased is not None:
        result['master_refresh'] = leased
    return result
