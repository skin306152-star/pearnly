"""主档同步的批量新建（公司接入重做第 1 批，2026-11-14；评估 docs/work/2026-11-14-company-onboarding.md §1.4、§3.2）。

大账套首次落库（一万多客户）逐条 ``doc.insert`` 的时间几乎全花在 Frappe 每条的固定开销上（发号加锁、清缓存、实时推送、
每条一次往返）：实验栈 10,511 条 20.5 秒，生产约 7 分钟。这里把**新建**的行一批一批写：

- 每批先一次预留一段编号（与 Frappe 发号同一个 ``tabSeries`` 计数器、同一把行锁，预留完立刻提交放锁，网页上同时新建的
  档拿到的是这段之后的号，不会撞号）；
- 每行照 ``Document.insert`` 在写库之前的那一段原样走一遍（默认值、操作人与时间、命名、父子关系、``before_validate`` /
  ``validate`` / ``before_save``、字段长度与类型检查），所以落库的字段与逐条保存逐字段一样（`scripts/erp-masters-bulk-lab-verify.py` 核）；
- 写库用 ``frappe.db.bulk_insert``（父表、子表各一条多行 INSERT）。

``insert`` 之后被跳过的（逐项核过，均不需要）：``after_insert`` / ``on_update`` / ``on_change``（三个主档控制器与 hooks 的
doc_events 都没有）；清文档缓存（新建的档没有缓存）；列表实时刷新（同步在后台，落完公司页显示同步结果）；全局搜索（三个
DocType 没有 ``in_global_search`` 字段）；修改记录（Frappe 新建本来不写 Version）；「关注我建的文档」（后台任务的操作人是
系统）；链接校验（只有 ``express_company`` 一个链接，就是正在同步的这家公司）。

一批里撞了唯一索引（物料 ``code_key`` / ``internal_code``：同一本账套里两件编码按库的排序规则相同、内存里比不出来）：这一批
回滚到保存点、改回逐条新建（逐条的出错行只记日志，不挡整次同步，同原来）。
"""
import re

import frappe

CHUNK = 500
RESERVE_TRIES = 5
# 盘点行是 STC-ITEM-{#####}；库存流水 / 库存单 / 序列号带年份 STM-{YYYY}-{#####}（取号同一个计数器，年份按当天，同 Frappe
# `parse_naming_series` 的 YYYY），12-02 取号等锁：盘点导入、期初批量也要先预留号段
AUTONAME = re.compile(r"^format:([A-Z][A-Z-]*-)(\{YYYY\}-)?\{(#+)\}$")
SERIES_KEY = ""  # `format:XXX-{#####}` 的计数器键：Frappe `parse_naming_series` 只拿到 `#####` 一段，前缀是空串（各 DocType 共用一个计数器）


def reserve(doctype, count) -> list:
    """预留 ``count`` 个编号（同 Frappe 发号），立刻提交放开计数器的行锁。回编号列表。

    先提交再取：锁定读放在新事务的第一句，不带着之前的读视图（MariaDB 11.8 默认快照隔离，事务里先读过别的、计数器又被别的
    进程改过时，锁定读会报 1020「Record has changed since last read」；实验栈两本账套同时落库实测过）。仍撞上就重来几次。"""
    found = AUTONAME.match(frappe.get_meta(doctype).autoname or "")
    if not found:
        raise ValueError(f"{doctype}: unsupported autoname for bulk insert")
    prefix, digits = found.group(1), len(found.group(3))
    if found.group(2):
        from frappe.utils import now_datetime

        prefix += now_datetime().strftime("%Y") + "-"
    for attempt in range(RESERVE_TRIES):
        frappe.db.commit()
        try:
            start = _take(count)  # loop-query: 撞上 1020 才重来，最多 RESERVE_TRIES 次
        except frappe.QueryDeadlockError:  # conflict-ok: 取号只是 FOR UPDATE + UPDATE 计数器，没有保存前比对；内部函数，用尽原样抛给调用方
            frappe.db.rollback()
            if attempt == RESERVE_TRIES - 1:
                raise
            continue
        frappe.db.commit()
        return [prefix + ("%0" + str(digits) + "d") % (start + offset) for offset in range(1, count + 1)]


# 单张大单先预留号段（12-02 取号等锁，主会话第二轮：不做按前缀分计数器）：一张单一个事务不拆，但开始写之前用**独立的短连接**一次取够
# 单号与每行的流水号并在那条连接上提交，本单事务就不再碰全站共用的计数器（几秒的过账期间别人建单不等）。不用 :func:`reserve`：
# 它先提交调用方的事务，单据常在调用方自己的事务里建（盘点生成调整单、CC 引导确定）。本单事务若已拿着计数器（之前在同一事务里
# 取过号），独立连接等不到它——等 :data:`ASIDE_WAIT` 秒就放弃、回 None，照旧逐条取号（只是慢，不出错）。失败只留空号。
# **边界（主会话 12-02）**：只用于内部编号（文档名 ``STE-2026-…`` / ``STM-2026-…``，留空号可接受）。对外单据号（IR / IS / TF / IA /
# 采购 / 销售…，``numbering.allocate`` 在本单事务里连续发）**不走预留、不跳号**——同类大单并发时等几秒也保持连号。
# ``tests/test_series_lock_boundaries.py`` 断言这一条。
ASIDE_WAIT = 2
RESERVABLE = ("ERP Stock Entry", "ERP Stock Movement", "ERP Serial No", "ERP Serial Movement")  # 只有这几种内部编号（文档名）可以先预留
_POOL = "pearnly_reserved_names"


def reserve_aside(doctype, count):
    """在独立短连接上预留 ``count`` 个编号并提交，不碰当前事务；等不到计数器回 None（调用方照旧逐条取号）。只认
    :data:`RESERVABLE` 的内部编号（对外单据号不预留，见上）。"""
    if doctype not in RESERVABLE:
        raise ValueError(f"{doctype}: only internal numbers are reserved aside")
    found = AUTONAME.match(frappe.get_meta(doctype).autoname or "")
    if not found or count <= 0:
        return None
    prefix, digits = found.group(1), len(found.group(3))
    if found.group(2):
        from frappe.utils import now_datetime

        prefix += now_datetime().strftime("%Y") + "-"
    database = _aside_connection()
    try:
        database.sql(f"set session innodb_lock_wait_timeout = {int(ASIDE_WAIT)}")
        row = database.sql("select `current` from `tabSeries` where `name` = %s for update", (SERIES_KEY,))
        start = int(row[0][0]) if row and row[0][0] is not None else None
        if start is None:
            return None  # 计数器还没有这一行（新站点）：照旧逐条取号建它
        database.sql("update `tabSeries` set `current` = %s where `name` = %s", (start + count, SERIES_KEY))
        database.commit()
    except Exception:  # noqa: BLE001 — 等不到 / 冲突：不预留，照旧逐条取号
        try:
            database.rollback()
        except Exception:  # noqa: BLE001
            pass
        return None
    finally:
        database.close()
    return [prefix + ("%0" + str(digits) + "d") % (start + offset) for offset in range(1, count + 1)]


def _aside_connection():
    from frappe.database import get_db

    conf = frappe.conf
    return get_db(socket=conf.db_socket, host=conf.db_host, port=conf.db_port,
                  user=conf.db_user or conf.db_name, password=conf.db_password, cur_db_name=conf.db_name)


def committed(query, values=()) -> list:
    """在独立短连接上读一列：看得到此刻别人已提交的（本次请求的读视图可能更早，`masters.new_master`）。"""
    database = _aside_connection()
    try:
        return [row[0] for row in database.sql(query, values)]
    finally:
        database.close()


def counter_aside(key, floor=0, count=1):
    """自用计数器 ``key``（``tabSeries`` 里自己一行，不是共用的 ''）在独立短连接上加一（``count``：一次领几个）并提交，回加完的值；
    领到的是最后 ``count`` 个，第一个至少是 ``floor + 1``
    （第一次用时从已有的最大号接上）。两个人同时取不会拿到同一个号，也不长时间拿锁；取了没用上只留空号。取不到回 None。"""
    database = _aside_connection()
    try:
        database.sql(f"set session innodb_lock_wait_timeout = {int(ASIDE_WAIT)}")
        for _attempt in range(RESERVE_TRIES):
            try:
                # 先加锁读；没有这一行才插（每次都 insert ignore 会先拿共享锁，两个会话互等排他锁成死锁，12-02 十线程实测）
                row = database.sql("select `current` from `tabSeries` where `name` = %s for update", (key,))
                if not row:
                    database.sql("insert ignore into `tabSeries` (`name`, `current`) values (%s, 0)", (key,))
                    row = database.sql("select `current` from `tabSeries` where `name` = %s for update", (key,))
                number = max(int(row[0][0] or 0), int(floor or 0)) + count
                database.sql("update `tabSeries` set `current` = %s where `name` = %s", (number, key))
                database.commit()
                return number
            except Exception:  # noqa: BLE001 — 撞上死锁 / 等锁超时：回滚、再来
                database.rollback()
        return None  # 取不到：调用方照旧（只是并发时可能撞号，撞了由唯一约束拦下）
    finally:
        database.close()


def hold(doctype, names) -> None:
    """把预留到的编号交给本次请求，:func:`take` 逐个领用（建文档时先领，领完照旧取号）。"""
    if names:
        pool = getattr(frappe.local, _POOL, None)
        if pool is None:
            pool = {}
            setattr(frappe.local, _POOL, pool)
        pool.setdefault(doctype, []).extend(names)


def take(doctype):
    """领一个本次请求预留的编号；没有回 None。"""
    pool = getattr(frappe.local, _POOL, None) or {}
    names = pool.get(doctype)
    return names.pop(0) if names else None


def release(doctype) -> None:
    """这一单用剩的预留号不带给下一单（留成空号）。"""
    pool = getattr(frappe.local, _POOL, None)
    if pool:
        pool.pop(doctype, None)


def _take(count) -> int:
    """锁住计数器、加上 ``count``，回加之前的值（不提交）。"""
    row = frappe.db.sql("select `current` from `tabSeries` where `name` = %s for update", (SERIES_KEY,))
    if row and row[0][0] is not None:
        start = int(row[0][0])
        frappe.db.sql("update `tabSeries` set `current` = %s where `name` = %s", (start + count, SERIES_KEY))
    else:
        start = 0
        frappe.db.sql("insert into `tabSeries` (`name`, `current`) values (%s, %s)", (SERIES_KEY, count))
    return start


def prepare(doctype, values, name, express_sync=True, as_user=False):
    """一行要新建的档 → 已走完 ``insert`` 写库前那一段的 Document（不写库）。``values`` 里的 ``units`` 是物料单位子表。
    ``express_sync``：标成主档同步写的（主档同步用）；别的业务批量新建传 False。
    ``as_user``：照本人的权限（同不带 ``ignore_permissions`` 的 ``insert``）——核新建权限，没有高级别字段权限的把那几格丢回默认（如参考成本）。"""
    doc = frappe.get_doc({"doctype": doctype, **{key: value for key, value in values.items() if key != "units"}})
    for row in values.get("units") or []:
        doc.append("units", {"unit_name": row["unit_name"], "factor_to_base": float(row["factor"])})
    doc.flags.express_sync = express_sync
    doc.flags.ignore_permissions = not as_user
    doc.flags.ignore_links = True
    doc.set("__islocal", True)
    doc._action = "save"
    doc._set_defaults()
    doc.set_user_and_timestamp()
    doc.set_docstatus()
    if as_user:
        doc.check_permission("create")
    doc.run_method("before_insert")
    doc.set_new_name(set_name=name)
    doc.set_parent_in_children()
    doc.validate_higher_perm_levels()
    doc.flags.in_insert = True
    doc.run_before_save_methods()
    doc._validate()
    doc.set_docstatus()
    doc.flags.in_insert = False
    return doc


def _rows(docs):
    """按表分组的 (列, 行)：列取各行有值的字段并集（同 ``db_insert`` 的 ``get_valid_dict``），缺的填 None。"""
    tables = {}
    for doc in docs:
        for item in (doc, *doc.get_all_children()):
            tables.setdefault(item.doctype, []).append(item.get_valid_dict(convert_dates_to_str=True, ignore_virtual=True))
    out = {}
    for doctype, dicts in tables.items():
        columns = list(dict.fromkeys(column for row in dicts for column in row))
        out[doctype] = (columns, [[row.get(column) for column in columns] for row in dicts])
    return out


def write(docs) -> None:
    for doctype, (columns, rows) in _rows(docs).items():
        frappe.db.bulk_insert(doctype, columns, rows, chunk_size=CHUNK)


def insert_new(doctype, records, one) -> int:
    """批量新建 ``records``（每项是要写的字段，物料带 ``units``）。``one(values)``：逐条新建一行（撞唯一索引时的退路）。回建了几条。"""
    made = 0
    for start in range(0, len(records), CHUNK):
        chunk = records[start:start + CHUNK]
        names = reserve(doctype, len(chunk))  # loop-query: 每块 CHUNK 行预留一次编号，不是每行
        docs = [prepare(doctype, values, name) for values, name in zip(chunk, names)]
        frappe.db.savepoint("erp_masters_bulk")
        try:
            write(docs)
        except Exception as error:  # noqa: BLE001  只接住撞唯一索引，其余照旧抛给同步任务记失败
            if not (frappe.db.is_duplicate_entry(error) or frappe.db.is_unique_key_violation(error)):
                raise
            frappe.db.rollback(save_point="erp_masters_bulk")
            made += sum(one(values) for values in chunk)
        else:
            made += len(docs)
        frappe.db.commit()
    return made
