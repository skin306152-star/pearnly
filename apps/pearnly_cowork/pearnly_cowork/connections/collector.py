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
from pearnly_cowork.connections import desktop_update
from pearnly_cowork.targets.projection import normalize_projection
from . import access, model, pool, refresh, snapshots, state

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


def _masters(plan):
    return {key: value for key, value in plan.patch.items() if key in pool.FACT_KEYS and key not in VOLATILE_KEYS}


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
    if len(encoded.encode()) > 16 * 1024 * 1024:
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
    if values and account:
        pool.put_facts(doc, account, values, device=member.device, routine=account == selected, now=now,
                       protected=protected)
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
