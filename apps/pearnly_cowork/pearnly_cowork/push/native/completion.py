"""Local ACK effects. No queue dispatch, LINE binding lookup or network IO.

Only the fenced ledger calls this on the first accepted success. Every write
shares its savepoint, so an error leaves the attempt and writer locks intact.
"""
import hashlib
import json
import frappe
from pearnly_cowork.connections import stock_effects
from pearnly_core.express_rules.push import common
from .documents import persist

NOTIFICATION = 'Cowork Push Notification'
# 按来源记「写成功通知事件」（status=held）的来源：现在一个都没有（12-18）。
# 这条记录全库没有发送方（不发 LINE、不 push），只存不读；LINE 票 12-18 起来源记成 cowork_line 后会开始攒这种没人发的记录，
# 用户 12-18 重申 LINE 不走主动推送，所以不产生。整段（这里、DocType、删除时的清理）是否删掉另列，不在这批做。
NOTIFY_SOURCES = frozenset()


def created_stock_count(branch, modes):
    """这张写成功时新建了几件库存品（进货 ``stock_item``、销售「新建并出库」``stock_sale`` 都算，12-01）：加到连接上的库存品总数，
    零库存主档的账套靠这张建了第一件后当场翻成「已有库存品」那一档，不等下一次心跳。"""
    return sum(1 for mode in (modes or []) if isinstance(mode, dict)
               and mode.get('mode') in common.STOCK_ITEM_MODES and mode.get('created')) if branch == 'legacy' else 0


def _written_new_party(row, response):
    """按「新建」写成的对方：这份账套记忆里同一对方记成「新建」的改记成回执带回的码（共用 `choices.written_new_party`，ERP 收回执同调），
    主档读回之前的下一张不再带 confirmed_new 又建一个重复档（12-04 审查）。"""
    from pearnly_core.express_rules.push import choices as choice_rules
    from pearnly_cowork.push import choices as choice_store

    code = common.written_codes(response.get('meta'))['party_code']
    payload = json.loads(row.payload_json or '{}')
    if not code or not row.account_key:
        return
    remembered = choice_store.remembered(row.connection, row.account_key).get('party') or {}
    for subject, value in choice_rules.written_new_party(remembered, payload, code):
        # 只在这一项此刻仍是「新建」时改（加锁读出再比，同时来的回执、期间有人改过都不覆盖）
        choice_store.record(row.connection, row.account_key, 'party', subject, value,  # loop-query: 同一对方记过的几条（一般一条）
                            only_if=choice_rules.NEW)


def _written_line_accounts(row):
    """写成的进项：每一条直接科目行实际记的费用科目按「对方 × 品名」记进这份账套的费用科目记忆（共用
    `choices.written_line_accounts`，ERP 收回执同调；直写、代录同一份，12-10 用户定）。"""
    from pearnly_core.express_rules.push import choices as choice_rules
    from pearnly_cowork.push import choices as choice_store

    if not row.account_key:
        return
    payload = json.loads(row.payload_json or '{}')
    label = str(((payload.get('supplier') if isinstance(payload, dict) else None) or {}).get('name') or '')
    for subject, value in choice_rules.written_line_accounts(payload):
        if len(subject) > 1000:
            continue  # 记忆表归类键上限（`record` 会拒）：不为一条记忆拖垮写成回执
        # 同值不改（`record` 自己比对）
        choice_store.record(row.connection, row.account_key, 'account', subject, value, label)  # loop-query: 一张单的几条费用行


def new_masters(row, target, rows):
    """回执里这一件新建的主档行（CC 桌面版 meta.new_masters，`service._response` 已净化，12-05）并进这份账套资料的目录：同名 / 相似
    判定不等定时读回。成败都叫：直写只在写成时报，代录开工前建的档录没录成都留在账套里。没有行什么都不做。"""
    return stock_effects.add_new_masters(row.connection, target, rows) if rows else None


def success(row, timestamp):
    response = json.loads(row.response_json)
    _written_new_party(row, response)
    _written_line_accounts(row)
    stock = stock_effects.apply(row.connection, json.loads(row.target_json),
        created_stock_count(row.branch, response.get('line_modes')))
    history = frappe.get_doc('Cowork OCR History', row.history, for_update=True)
    event = None
    if history.source in NOTIFY_SOURCES:
        event = 'CWN-' + hashlib.sha256(('success:' + row.name).encode()).hexdigest()[:48]
        # The ledger serializes the first success; a colliding existing event
        # is an invariant failure, not permission to replace its saved payload.
        payload = json.loads(row.payload_json)
        body = {'version': 1, 'source': history.source, 'channel': 'cowork',
            'actor': row.actor, 'workspace': row.workspace, 'client': row.client or '',
            'history': row.history, 'push_record': row.name, 'connection': row.connection,
            'account_set': row.account_key, 'invoice_no': row.invoice_no or '',
            'total_amount': payload.get('total_amount'), 'external_docnum': row.external_docnum,
            'succeeded_at': timestamp.isoformat()}
        doc = frappe.get_doc({'doctype': NOTIFICATION, 'record_id': event,
            'push_record': row.name, 'workspace': row.workspace, 'client': row.client,
            'history': row.history, 'actor': row.actor, 'connection': row.connection,
            'status': 'held', 'payload_json': json.dumps(body, ensure_ascii=False, sort_keys=True)})
        persist(doc)
    row.completion_json = json.dumps({'stock': stock, 'notification_event': event}, sort_keys=True)
