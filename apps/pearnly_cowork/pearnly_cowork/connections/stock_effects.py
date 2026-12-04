"""Apply a verified legacy ACK delta to its account set's Account Facts.

Two deltas: how many stock masters the write created (``apply``), and the
master rows it created (``add_new_masters``, CC Desktop ``meta.new_masters``,
12-05) so the name / similar-party checks see them before the next scheduled read.

Does not invent directory evidence or write ERP stock. The push ledger owns
idempotency and transaction rollback. A new machine scan remains authoritative.
Account Facts are per (connection, canonical account set key), whichever computer
read them (ADR-021); the registration's canonical root must still be the frozen one.
"""
from . import pool, state


def apply(connection, target, count):
    if not count:
        return {'count': 0, 'state': 'not_applicable'}
    doc = state.read(state.CONNECTION, connection)
    if doc.adapter != 'express' or doc.binding_generation:
        return {'count': count, 'state': 'target_changed'}
    return pool.add_stock_masters(doc.name, target.get('account_set'), count, root=target.get('root_key'))


def add_new_masters(connection, target, new):
    """回执里这一件新建的主档行并进这份账套资料的目录（`pool.add_new_masters`）；没有行、不是 Express 连接、连接已换绑都不动。"""
    if not new:
        return {'state': 'not_applicable'}
    doc = state.read(state.CONNECTION, connection)
    if doc.adapter != 'express' or doc.binding_generation:
        return {'state': 'target_changed'}
    return pool.add_new_masters(doc.name, target.get('account_set'), new, root=target.get('root_key'))
