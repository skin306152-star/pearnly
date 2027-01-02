"""一批新建物料（01-02「性能与量大」第 2 类）：物料导入、盘点表里系统没有的物料共用。

逐件建（`service.create_product`、盘点的 `create_product_here`）每件要把全站的系统编码取一遍、另开连接领一个号、每个码查七张
索引两三遍，越往后越慢。这里一段一段来：码一次查齐、系统编码一次领一段、行成批写（`express.bulk`）。

**规矩不另写一份**：只有「肯定没事」的行走成批——名称在、各种码都没人占、这一段里也不重、没有要挂的图。凡是拿不准的（码被占着或
只差声调大小写、字段不合格、撞了唯一索引）都交回调用方原来那条逐件的路，由它给出原来的结果和原来那句话。所以成批只会快，不会
换一种判法；落库的字段与逐件建的逐字段一样。
"""
import unicodedata

import frappe
from redis.exceptions import LockError

from pearnly_core.desk import scan_codes
from pearnly_erp_portal.express import bulk
from pearnly_erp_portal.products import codes, contracts, service

CHUNK = 200
LOCK_SECONDS = 60
# 会拿来认商品的码：写进物料的这几格都要没人占
CODE_FIELDS = ("code", "internal_code", "barcode", "qr_payload")


def fold(value) -> str:
    """宁可多认成一样：去声调、不分大小写全半角与空格。库里的「等于」（``utf8mb4_unicode_ci``）只会比这个分得更细；认成一样的走逐件。"""
    text = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(one for one in text if not unicodedata.category(one).startswith(("M", "Z", "C"))).casefold()


def held(values, owner=None) -> set:
    """这些码里已经有物料（或在用的台）占着的，按 :func:`fold` 给。范围同 `codes.holders`：停用的也算；``owner`` 空 = 全租户。"""
    values = list(dict.fromkeys(str(value).strip() for value in values if str(value or "").strip()))
    if not values:
        return set()
    scope, params = codes._scope(owner)
    wanted, found = tuple(values), []
    for field in codes.FIELDS:
        found += frappe.db.sql(f"select p.`{field}` from `tab{codes.PRODUCT}` p where p.`{field}` in %s{scope}", [wanted, *params])  # loop-query: 五种码各查一次
    found += frappe.db.sql(f"""select u.barcode from `tab{codes.UNIT}` u join `tab{codes.PRODUCT}` p on p.name = u.parent
        and u.parenttype = %s where u.barcode in %s{scope}""", [codes.PRODUCT, wanted, *params])
    in_company = " and s.company = %s" if owner else ""
    for field in codes.SERIAL_FIELDS:
        query = f"select s.`{field}` from `tab{codes.SERIAL}` s where s.`{field}` in %s and ifnull(s.serial_key, '') != ''{in_company}"
        found += frappe.db.sql(query, [wanted, *([owner] if owner else [])])  # loop-query: 两种号各查一次
    return {fold(row[0]) for row in found}


def _system_codes(number) -> list:
    """领 ``number`` 个系统编码（同 `service._allocate_code` 的计数器与下限），已被占着的不用；不够的由调用方逐件领。"""
    last = bulk.counter_aside(service.CODE_COUNTER, floor=service.highest_code(), count=number)
    if last is None:
        return []
    made = [contracts.code_of(one) for one in range(last - number + 1, last + 1)]
    taken = held(made)
    return [code for code in made if fold(code) not in taken]


def create(records, *, owner=None, as_user=False) -> dict:
    """成批新建，回 ``{第几条: 物料行}``；没在里面的是这里没建的，调用方照原来逐件建。

    ``records``：``[{字段: 值} 或 None]``，已是要落库的字段（同逐件建交给 ``frappe.get_doc`` 的那份），``code`` 空着就领一个；
    ``None`` 是调用方已经知道要逐件、又没有码的（有码的照样传，再由调用方不用结果：同一段里它的码别人不能抢先）。**会提交**（领编号要先提交，写完也当场提交），调用方手里的锁要自己重新拿。
    ``as_user``：照本人的权限写（物料导入）；盘点里就地建的权限由盘点那边判过，不带。"""
    plain, seen = {}, set()
    for index, record in enumerate(records):
        given = [str(record[field]) for field in CODE_FIELDS if record.get(field)] if record else []
        forms = {fold(code) for code in given}
        alone = "" not in forms and not forms & seen   # 前面的行（不管走哪条路）已经用了这个码：逐件建，由它报和哪件撞
        seen |= forms
        if record and alone and str(record.get("product_name") or "").strip() and not str(record.get("image_url") or "").startswith("/") \
                and not any(scan_codes.web_address(code) for code in given):
            plain[index] = (record, forms)
    if not plain:
        return {}
    lock = frappe.cache.lock(f"{frappe.local.site}:pearnly_products:batch", timeout=LOCK_SECONDS, blocking_timeout=LOCK_SECONDS)
    if not lock.acquire():
        return {}  # 等不到：照旧逐件
    try:
        frappe.db.commit()  # 别人刚写完的要看得到：查重从锁里的新事务开始
        return _write(plain, seen, owner, as_user)
    finally:
        try:
            lock.release()
        except LockError:  # 做得太久、锁已自己到期
            pass


def _write(plain, seen, owner, as_user) -> dict:
    """查码、领号、写库、提交：一次只有一份导入在做（条码没有唯一索引，同一张表传了两遍、两个后台同步走时会各建一件）。"""
    taken = held([record[field] for record, _forms in plain.values() for field in CODE_FIELDS if record.get(field)], owner)
    if taken - seen:
        return {}  # 库里认成一样、这里没认出来是哪一行：说不清就整段逐件
    plain = {index: record for index, (record, forms) in plain.items() if not forms & taken}
    blank = [index for index, record in plain.items() if not record.get("code")]
    numbers = [code for code in _system_codes(len(blank)) if fold(code) not in seen] if blank else []
    given = dict(zip(blank, numbers))
    ready = [(index, {**record, "code": record.get("code") or given[index]}) for index, record in plain.items()
             if record.get("code") or index in given]
    if not ready:
        return {}
    docs = {}
    for (index, values), name in zip(ready, bulk.reserve(codes.PRODUCT, len(ready))):
        try:
            docs[index] = bulk.prepare(codes.PRODUCT, values, name, express_sync=False, as_user=as_user)
        except Exception:  # noqa: BLE001 - 不合格的行交回逐件那条路，由它说原来那句话
            frappe.clear_messages()
    if not docs:
        return {}
    frappe.db.savepoint("erp_products_batch")
    try:
        bulk.write(list(docs.values()))
    except Exception as error:  # noqa: BLE001 - 只接住撞唯一索引（别人刚建了同码的）：整段退回逐件；其余照旧抛
        if not (frappe.db.is_duplicate_entry(error) or frappe.db.is_unique_key_violation(error)):
            raise
        frappe.db.rollback(save_point="erp_products_batch")
        return {}
    frappe.db.commit()
    return docs
