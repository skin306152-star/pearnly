"""品名里两个数字之间的 / . - 不再去掉（12-26 D-119：1/2 寸与 12 寸原来是同一个键），记住的答案按原名换到新键（`desk.rekey`）。

原名对不上旧键、品名里又有两位以上连着的数字的，看不出原来是哪一个，删掉，下次重问一次。按对方记的、库存单按物料记的不动。
分类记忆只管推荐分类，原名一直存着，照换，不删。幂等，可重跑。"""
from pearnly_core.desk import rekey
from pearnly_core.express_rules.push import item_names
from pearnly_core.express_rules.push.choices import item_norm, norm_name
from pearnly_erp_portal.express import choices
from pearnly_erp_portal.products import line_memory
from pearnly_erp_portal.purchasing import category_memory

PATCH = "pearnly_erp_portal.patches.v1_40_item_symbol_keys"


def execute():
    unsure = rekey.DROP if rekey.first_run(PATCH) else None

    def choice(row):
        to = item_names.moved(row.kind, row.subject, row.label, norm_name, item_norm)
        return unsure if to == item_names.UNSURE else to and {
            "name": choices._name(row.company or "", row.kind, to), "subject": to}

    def line(row):
        to = item_names.moved("item", row.subject, row.item_name, norm_name, item_norm)
        return unsure if to == item_names.UNSURE else to and {
            "name": line_memory.memory_name(row.company, to[:280]), "subject": to[:280], "item_key": item_norm(row.item_name)[:140]}

    def category(row):
        before = category_memory.NOISE.sub("", category_memory.plain(row.item_name))[:140]
        after = category_memory.item_key(row.item_name)
        return {"name": category_memory.memory_name(row.supplier, after), "item_key": after} \
            if row.item_key == before != after else None

    rekey.run(choices.CHOICE, ["company", "kind", "subject", "label"], choice, "modified")
    rekey.run(line_memory.MEMORY, ["company", "subject", "item_name"], line, "modified")
    rekey.run(category_memory.MEMORY, ["supplier", "item_key", "item_name"], category, "modified")
