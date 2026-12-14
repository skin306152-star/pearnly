"""同税号几个对方档（12-14 用户：「新的一定要压住旧的，或者旧的规则直接删掉」）：存量站点上线这一刻，按每份账套已读到的主档，
删掉这些对方的长期对方档记忆（`push.choices.forget_several`）与这家公司适用于这份账套的对方档规则（`companies.rules.forget_several`），
每删一条记一行改值记录；这些对方还没写的推送记录（冻结着旧判定定的对方，分不出是不是人选的）一律撤回，重推时按每批必选出题
（`push.native.service.withdraw_several`）。只管一张票的答案（``|doc:``）与单档税号的不动。幂等：删过 / 撤过的再跑一遍没有可动的；
之后靠主档读回、准备推送时同样删。"""
import json

import frappe

from pearnly_cowork.companies import rules
from pearnly_cowork.connections import model
from pearnly_cowork.connections.access import POOL_TYPES
from pearnly_cowork.push import choices as express_choices
from pearnly_cowork.push.native import service as native_push

ACCOUNT_SET, _REACH, FACTS = POOL_TYPES
PAGE = 200


def _directory_row(connection, account_key):
    """这份账套在池登记里的那一行（认公司与分店用，同目录行的形状 ``{source_id, attributes}``）；没有回 None。"""
    row = frappe.db.get_value(ACCOUNT_SET, {"connection": connection, "account_key": account_key}, "attributes_json")
    if row is None:
        return None
    try:
        attributes = json.loads(row) if row else {}
    except ValueError:
        attributes = {}
    return {"source_id": account_key, "attributes": attributes if isinstance(attributes, dict) else {}}


def execute():
    if not frappe.db.table_exists(FACTS):
        return
    start = 0
    while True:
        page = frappe.get_all(FACTS, fields=["connection", "account_key", "body"], order_by="name asc",
                              limit_start=start, limit_page_length=PAGE)
        for fact in page:
            body = model.parse(fact.body, {}) or {}
            if not isinstance(body, dict):
                continue
            express_choices.forget_several(fact.connection, fact.account_key, body)
            native_push.withdraw_several(fact.connection, fact.account_key, body)
            row = _directory_row(fact.connection, fact.account_key)
            company, branch = rules.account_company(fact.connection, row) if row else (None, "")
            if company:
                rules.forget_several(company, branch, body, fact.connection, fact.account_key)
        if len(page) < PAGE:
            break
        start += PAGE
