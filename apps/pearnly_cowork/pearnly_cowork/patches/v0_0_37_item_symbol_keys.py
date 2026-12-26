"""品名里两个数字之间的 / . - 不再去掉（12-26 D-119：1/2 寸与 12 寸原来是同一个键）：账套记住的选择、公司规则、分类记忆按原名换到
新键（`desk.rekey`）。

原名对不上旧键、品名里又有两位以上连着的数字的，看不出原来是哪一个，删掉，下次重问一次。按对方记的不动；分类记忆只管推荐分类，
原名一直存着，照换，不删。改值记录（`Cowork Express Choice Change`）只有科目、付款，按值比，不看键，不动。幂等，可重跑。"""
from pearnly_core.desk import rekey
from pearnly_core.express_rules.push import item_names
from pearnly_core.express_rules.push.choices import item_norm, norm_name
from pearnly_cowork.companies import rules
from pearnly_cowork.history import categories
from pearnly_cowork.push import choices

PATCH = "pearnly_cowork.patches.v0_0_37_item_symbol_keys"


def execute():
    unsure = rekey.DROP if rekey.first_run(PATCH) else None

    def choice(row):
        to = item_names.moved(row.kind, row.subject, row.label, norm_name, item_norm)
        if to is None or to == item_names.UNSURE:
            return to and unsure
        name = choices._key(row.connection, row.account_set, row.kind, to)
        return {"name": name, "input_key": name, "subject": to}

    def rule(row):
        to = item_names.moved(row.kind, row.subject, row.subject_label, norm_name, item_norm)
        if to is None or to == item_names.UNSURE:
            return to and unsure
        name = rules.rule_key(row.company, row.kind, to, row.branch)
        return {"name": name, "input_key": name, "subject": to}

    def category(row):
        text = categories.plain(row.item_name)
        before, after = categories.NOISE.sub("", text), categories._item_key(row.item_name)
        scope = (row.workspace, row.client or "", categories._seller(row.seller_name).lower(), "item")
        if before == after or row.name != categories._key(*scope, before):
            return None
        name = categories._key(*scope, after)
        return {"name": name, "record_key": name}

    rekey.run(choices.DOCTYPE, ["connection", "account_set", "kind", "subject", "label"], choice, "chosen_at")
    rekey.run(rules.CHOICE, ["company", "kind", "subject", "subject_label", "branch"], rule, "set_at")
    rekey.run(categories.MEMORY, ["workspace", "client", "seller_name", "item_name"], category, "modified")
