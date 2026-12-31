"""共用机器通道（`pearnly_core.cc_desktop`）离线测试用的极简 Frappe 替身：内存里的四张表、唯一约束、行锁不做（单线程）。

只实现通道代码真用到的那几样：``get_all`` / ``get_doc`` / ``new_doc`` / ``db.get_value`` / ``db.set_value`` / ``db.sql``（按通道里
那几条查询的形状认）/ 保存点与回滚 / ``get_hooks`` / ``get_attr``。唯一约束照 DocType JSON 里 ``unique`` 的字段核，撞了抛
``UniqueValidationError``（写者锁 ``writing_key`` 靠它）。
"""
from copy import deepcopy
from datetime import datetime
import json
import pathlib
import re
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
DOCTYPES = (ROOT / "apps/pearnly_core/pearnly_core/pearnly_core/doctype",
            ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/pearnly_erp_portal/doctype")


class ValidationError(Exception):
    pass


class UniqueValidationError(ValidationError):
    pass


class PermissionError_(Exception):
    pass


class AuthenticationError(Exception):
    http_status_code = 401


class DuplicateEntryError(Exception):
    """同 Frappe：插入撞主键 / 唯一键。"""


class DoesNotExistError(ValidationError):
    pass


def _unique_fields(doctype):
    if doctype == "DefaultValue":   # 框架自带的表，不在本仓
        return []
    slug = doctype.lower().replace(" ", "_")
    folder = next(base / slug for base in DOCTYPES if (base / slug).is_dir())
    spec = json.loads((folder / (folder.name + ".json")).read_text(encoding="utf-8"))
    return [field["fieldname"] for field in spec["fields"] if field.get("unique")]


class DB:
    def __init__(self):
        self.tables = {}
        self.points = []
        self.clock = 0
        self.after = []  # 提交后的回调（`requests.take` 提交后删结果文件）；回滚清掉

    def table(self, doctype):
        return self.tables.setdefault(doctype, {})

    def snapshot(self):
        return deepcopy(self.tables)


STATE = types.SimpleNamespace(db=DB(), hooks={}, attrs={}, users={}, cache={}, roles={})


class Turn:
    """按公司排队交单的锁（`express_operator.in_turn`）：拿得到、放得开。"""

    def __init__(self, *_key, **_how):
        pass

    def acquire(self, blocking=True):
        return True

    def release(self):
        pass


class _Cache:
    """站点缓存（只用到的几样）：值存在 ``STATE.cache``，不算过期。"""

    lock = Turn

    def get_value(self, key):
        return STATE.cache.get(key)

    def set_value(self, key, value, expires_in_sec=None):
        STATE.cache[key] = value

    def get(self, key):
        """不经封装的 Redis 读写（取回的是字节）。"""
        found = STATE.cache.get(key)
        return str(found).encode() if found is not None else None

    def set(self, key, value, nx=False, ex=None):
        if not (nx and key in STATE.cache):
            STATE.cache[key] = value

    def delete_value(self, key):
        STATE.cache.pop(key, None)


class Doc(dict):
    def __init__(self, doctype, values=None, new=True):
        super().__init__(values or {})
        self.doctype = doctype
        self.flags = types.SimpleNamespace(cc_desktop_write=None, cc_desktop_name=None, ignore_permissions=False,
                                           ignore_version=False, notify_update=True)
        self._new = new
        self.setdefault("doctype", doctype)

    def __getattr__(self, key):
        if key.startswith("_") or key in ("doctype", "flags"):
            raise AttributeError(key)
        return self.get(key)

    def __setattr__(self, key, value):
        if key in ("doctype", "flags", "_new"):
            object.__setattr__(self, key, value)
        else:
            self[key] = value

    def set(self, key, value):
        self[key] = value

    def is_new(self):
        return self._new

    def as_dict(self):
        return dict(self)

    def _check_unique(self):
        rows = STATE.db.table(self.doctype)
        for field in _unique_fields(self.doctype):
            value = self.get(field)
            if value in (None, ""):
                continue
            if any(name != self.get("name") and row.get(field) == value for name, row in rows.items()):
                raise UniqueValidationError(field)

    def _run(self, hook):
        controller = STATE.controllers.get(self.doctype)
        if controller is not None:
            getattr(controller, hook)(self)

    def insert(self, ignore_permissions=False, set_name=None):
        self._run("autoname")
        self._run("before_insert")
        self._check_unique()
        STATE.db.clock += 1
        self["creation"] = self.get("creation") or datetime(2026, 10, 23, 0, 0, STATE.db.clock % 60,
                                                            STATE.db.clock)
        self["name"] = self.get("name") or f"{self.doctype}-{STATE.db.clock}"   # 没有命名规则的（框架自己的表）由框架发随机名
        STATE.db.table(self.doctype)[self["name"]] = dict(self)
        self._new = False
        return self

    def save(self, ignore_permissions=False, ignore_version=False):
        self._run("validate")
        self._check_unique()
        STATE.db.table(self.doctype)[self["name"]] = dict(self)
        return self


class _Controller:
    """把 `documents.ChannelDocument` 的守卫套到替身文档上（autoname 取本域交进来的名字，守卫核标记）。"""

    def __init__(self, documents):
        self.documents = documents

    def _guard(self, doc):
        if doc.flags.cc_desktop_write is not self.documents._WRITE:
            raise PermissionError_("guard")

    def autoname(self, doc):
        self._guard(doc)
        doc["name"] = doc.flags.cc_desktop_name

    def before_insert(self, doc):
        self._guard(doc)

    def validate(self, doc):
        self._guard(doc)


def _match(row, filters):
    for key, wanted in (filters or {}).items():
        value = row.get(key)
        if isinstance(wanted, (list, tuple)):
            op, operand = wanted[0], wanted[1]
            if op == "in" and value not in operand:
                return False
            if op == "not in" and value in operand:
                return False
            if op == "<=" and not (value is not None and value <= operand):
                return False
            if op == "<" and not (value is not None and value < operand):
                return False
            if op == ">" and not (value is not None and value > operand):
                return False
            if op == ">=" and not (value is not None and value >= operand):
                return False
            if op == "like" and operand.strip("%") not in str(value or ""):
                return False
            if op == "is" and operand == "set" and value in (None, ""):
                return False
            if op == "is" and operand == "not set" and value not in (None, ""):
                return False
            if op == "!=" and value == operand:
                return False
        elif value != wanted:
            return False
    return True


class _Flags(dict):
    """同 Frappe 的 ``frappe.flags``：没设过的取出来是 None，也能按属性设。"""

    def __getattr__(self, key):
        return self.get(key)

    def __setattr__(self, key, value):
        self[key] = value


class _Row(dict):
    def __getattr__(self, key):
        return self.get(key)


def get_all(doctype, filters=None, fields=None, pluck=None, limit=None, order_by=None, limit_page_length=None,
            or_filters=None, group_by=None):
    if isinstance(filters, list):  # 原生的 ``[表, 栏, 运算, 值]``：别的表 = 子表，有一行对得上就算
        children = [entry for entry in filters if entry[0] != doctype]
        filters = {key: [op, value] if op != "=" else value for table, key, op, value in filters if table == doctype}
        for table, key, op, value in children:
            parents = {row.get("parent") for row in STATE.db.table(table).values()
                       if row.get("parenttype") == doctype and _match(row, {key: value if op == "=" else [op, value]})}
            filters["name"] = ["in", parents & set(filters["name"][1]) if "name" in filters else parents]
    rows = [row for row in STATE.db.table(doctype).values() if _match(row, filters)
            and (not or_filters or any(_match(row, {key: value if op == "=" else [op, value]}) for key, op, value in or_filters))]
    rows.sort(key=lambda row: (row.get("creation") or datetime.min, row.get("name")), reverse=str(order_by or "").startswith("creation desc"))
    if group_by:   # 同 SQL GROUP BY：每个值只留第一行
        seen, kept = set(), []
        for row in rows:
            if row.get(group_by) not in seen:
                seen.add(row.get(group_by))
                kept.append(row)
        rows = kept
    count = limit or limit_page_length
    if count:
        rows = rows[:count]
    if pluck:
        return [row.get(pluck) for row in rows]
    keys = [(key.split(" as ")[0].strip(), key.split(" as ")[-1].strip()) for key in fields or ["name"]]  # 原生的「栏 as 别名」
    return [_Row({alias: row.get(key) for key, alias in keys}) for row in rows]


def get_doc(doctype, name=None, for_update=False):
    if isinstance(doctype, dict):
        return Doc(doctype["doctype"], doctype)
    row = STATE.db.table(doctype).get(name)
    if row is None:
        raise DoesNotExistError(name)
    return Doc(doctype, deepcopy(row), new=False)


def new_doc(doctype):
    return Doc(doctype)


class _AfterCommit:
    def add(self, function):
        STATE.db.after.append(function)


class _DBApi:
    after_commit = _AfterCommit()

    def sql_list(self, query, values=()):
        """手写 SQL 的一列：没有替身数据回空（按台号码那句，要的用例自己换）。"""
        return []

    def get_value(self, doctype, name, fields="name", as_dict=False, for_update=False):
        if isinstance(name, dict):
            rows = get_all(doctype, filters=name, fields=["name"])
            if not rows:
                return None
            name = rows[0]["name"]
        row = STATE.db.table(doctype).get(name) if doctype != "User" else STATE.users.get(name)
        if row is None:
            return None
        if isinstance(fields, (list, tuple)):
            values = _Row({key: row.get(key) for key in fields})
            return values if as_dict else tuple(values.values())
        return row.get(fields)

    def set_value(self, doctype, name, field, value=None, update_modified=True):
        values = field if isinstance(field, dict) else {field: value}
        if isinstance(name, dict):  # 原生：给条件就改全部对得上的行
            for row in [row for row in STATE.db.table(doctype).values() if _match(row, name)]:
                row.update(values)
            return
        STATE.db.table(doctype)[name].update(values)

    def table_exists(self, doctype):
        return True

    def exists(self, doctype, name=None):
        return name in STATE.db.table(doctype) if isinstance(name, str) else bool(STATE.db.table(doctype))

    def delete(self, doctype, filters):
        for name in [n for n, row in STATE.db.table(doctype).items() if _match(row, filters)]:
            del STATE.db.table(doctype)[name]

    def savepoint(self, point):
        STATE.db.points.append((point, STATE.db.snapshot()))

    def rollback(self, save_point=None):
        if save_point:
            for index in range(len(STATE.db.points) - 1, -1, -1):
                if STATE.db.points[index][0] == save_point:
                    STATE.db.tables = STATE.db.points[index][1]
                    del STATE.db.points[index:]
                    return
        STATE.db.after.clear()

    def commit(self):
        while STATE.db.after:
            STATE.db.after.pop(0)()

    def sql(self, query, values=(), as_dict=False):
        text = " ".join(query.split())
        values = list(values or ())
        table = re.search(r"`tab([^`]+)`", text).group(1)
        rows = list(STATE.db.table(table).values())
        rows.sort(key=lambda row: (row.get("creation") or datetime.min, row.get("name")))
        if "FOR UPDATE" in text and "WHERE name = %s" in text:
            found = [row for row in rows if row.get("name") == values[0]]
            if "status = 'requested'" in text:
                found = [row for row in found if row.get("status") == "requested"]
        elif "WHERE request_key = %s LOCK IN SHARE MODE" in text:
            found = [row for row in rows if row.get("request_key") == values[0]]
        elif "WHERE device_digest = %s" in text:
            found = [row for row in rows if row.get("device_digest") == values[0]]
        elif "lease_device = %s AND status = 'leased'" in text:
            found = [row for row in rows if row.get("lease_device") == values[0] and row.get("status") == "leased"
                     and row.get("lease_expires_at") and row["lease_expires_at"] > values[1]][:1]
        elif text.startswith("SELECT DISTINCT book_key"):
            found = [row for row in rows if row.get("status") == "leased" and row.get("book_key") in values]
            found = list({row["book_key"]: row for row in found}.values())
        elif "status = 'queued' AND book_key IN" in text:
            # 归这台写的条件（route_device / actor）由 jobs._heads 在 Python 里再核一遍，这里只按账套取
            found = [row for row in rows if row.get("status") == "queued" and row.get("book_key") in values]
            if "payload NOT LIKE %s" in text:  # 云端那台不替人做代录（12-22）：没钉的代录件不进它的排头
                found = [row for row in found if row.get("route_device") or '"entry_mode": "operator"' not in str(row.get("payload"))]
        elif "WHERE status IN ('leased', 'queued') AND ((status = 'leased'" in text:  # `jobs.sweep`
            moment, reason, stage = values
            found = [row for row in rows if (row.get("status") == "leased" and row.get("lease_expires_at") and row["lease_expires_at"] <= moment)
                     or (row.get("status") == "queued" and row.get("reason") == reason and (row.get("stage") or "") != stage)]
        elif "WHERE source_doctype = %s AND source_name = %s ORDER BY creation" in text:  # `express.written`：这张单的写账件
            found = [row for row in rows if (row.get("source_doctype"), row.get("source_name")) == tuple(values)]
        elif "WHERE source_doctype = %s AND source_name = %s AND status IN ('queued', 'manual')" in text:
            # 作废时按来源单据撤全部没写的件（`express.push._cancel_unwritten`，11-28 B ③）
            found = [row for row in rows if row.get("source_doctype") == values[0] and row.get("source_name") == values[1]
                     and row.get("status") in ("queued", "manual")]
        elif "status = 'requested' AND kind IN" in text and "AND target_device = %s" in text:
            # 定向给这台电脑的请求（取日志，NLT #9）
            kinds, device = values[:-1], values[-1]
            found = [row for row in rows if row.get("status") == "requested" and row.get("kind") in kinds
                     and row.get("target_device") == device]
        elif "status = 'requested' AND kind IN" in text:
            kinds_count = text.count("%s", text.index("kind IN"), text.index(") AND book_key"))
            kinds, keys = values[:kinds_count], values[kinds_count:]
            # 有人等着的先领（`request_contracts.LEASE_ORDER`，D-190）
            assert "ORDER BY (kind = 'account_history' OR IFNULL(actor, '') = ''), requested_at, name" in text
            found = [row for row in rows if row.get("status") == "requested" and row.get("kind") in kinds
                     and row.get("book_key") in keys]
            found.sort(key=lambda row: (row["kind"] == "account_history" or not row.get("actor"), row["requested_at"], row["name"]))
        elif text.startswith("UPDATE `tabPearnly CC Request` SET actor = %s WHERE name = %s AND status = 'requested'"):
            for row in rows:
                if row.get("name") == values[1] and row.get("status") == "requested" and not row.get("actor"):
                    row["actor"] = values[0]
            return []
        elif text.startswith("SELECT subject, value FROM `tabERP Express Choice` WHERE company = %s AND kind = %s AND value = %s"):
            # 记成某个值的选择，加锁读出（`express.choices.locked_values`）
            company, kind, value, book = values
            out = [_Row({"subject": row.get("subject"), "value": row.get("value")}) for row in rows
                   if row.get("company") == company and row.get("kind") == kind and row.get("value") == value and (row.get("book") or "") == book]
            return out if as_dict else [tuple(row.values()) for row in out]
        elif "JOIN `tabPearnly CC Job` j ON j.name = p.ledger_job" in text:
            # ERP 进项费用科目建议的历史（`express.precheck._read_history`）：这家供应商写成的采购单的写账件载荷，按科目聚合
            company, party, state, since, *skipped = values
            field = "supplier_tax_id" if "p.supplier_tax_id = %s" in text else "supplier_name"
            job_rows = STATE.db.table("Pearnly CC Job")
            counted = {}
            for doc in rows:
                job = job_rows.get(doc.get("ledger_job") or "")
                if not (doc.get("company") == company and doc.get(field) == party and doc.get("ledger_state") == state
                        and job and job.get("status") == "success" and str(job.get("written_at") or "") >= since):
                    continue
                payload = json.loads(job.get("payload") or "{}")
                code = str(payload.get("items_account") or "").strip()  # 同 SQL 的 TRIM
                if not code or str(payload.get("account_source") or "") in skipped:
                    continue
                entry = counted.setdefault(code, {"code": code, "docs": 0, "at": ""})
                entry["docs"] += 1
                entry["at"] = max(entry["at"], str(job.get("written_at")))
            out = [_Row(row) for row in sorted(counted.values(), key=lambda row: (-row["docs"], row["code"]))]
            return out if as_dict else [tuple(row.values()) for row in out]
        else:
            raise AssertionError("query not faked: " + text)
        columns = re.match(r"SELECT (?:DISTINCT )?(.+?) FROM", text).group(1).split(", ")
        out = [_Row({column: row.get(column) for column in columns}) for row in found]
        return out if as_dict else [tuple(row.values()) for row in out]


def install():
    """装好替身并回它（同一进程里只装一次；每个测试开头 :func:`reset`）。"""
    if "frappe" in sys.modules and getattr(sys.modules["frappe"], "_cc_fake", False):
        return sys.modules["frappe"]
    frappe = types.ModuleType("frappe")
    frappe._cc_fake = True
    frappe.ValidationError = ValidationError
    frappe.UniqueValidationError = UniqueValidationError
    frappe.DuplicateEntryError = DuplicateEntryError
    frappe.PermissionError = PermissionError_
    frappe.AuthenticationError = AuthenticationError
    frappe.DoesNotExistError = DoesNotExistError
    frappe.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})

    def throw(message, exc=ValidationError):
        raise exc(message)

    frappe.throw = throw
    frappe._ = lambda text, *args, **kwargs: text  # 同真的 `frappe._`（收 lang 等参数）
    frappe.get_all = get_all
    frappe.get_doc = get_doc
    frappe.new_doc = new_doc
    frappe.db = _DBApi()
    frappe.cache = _Cache()
    frappe.local = types.SimpleNamespace(site="testerp.localhost", message_log=[])
    frappe.session = types.SimpleNamespace(user="Guest")
    frappe.flags = _Flags()
    frappe.get_hooks = lambda name: deepcopy(STATE.hooks.get(name) or {})
    frappe.get_roles = lambda user=None: list(STATE.roles.get(user or frappe.session.user, ()))
    frappe.get_attr = lambda path: STATE.attrs[path]
    frappe.conf = {}  # 站点配置（替写的切换时刻 `pearnly_writer_rule_since`；每个测试开头 :func:`reset` 清空）
    frappe.utils = types.SimpleNamespace(get_system_timezone=lambda: "Asia/Bangkok",
                                         now_datetime=lambda: datetime(2026, 12, 14, 11, 12))
    frappe.generate_hash = lambda length=10: __import__("secrets").token_hex(length)[:length]
    frappe.whitelist = lambda **kw: (lambda fn: fn)
    frappe.get_site_path = lambda *parts: str(pathlib.Path(STATE.site_dir, *parts))
    frappe.logger = lambda *a, **k: types.SimpleNamespace(warning=lambda *a, **k: None)
    model = types.ModuleType("frappe.model")
    document = types.ModuleType("frappe.model.document")
    document.Document = object
    recorder = types.ModuleType("frappe.recorder")
    recorder.do_not_record = lambda fn: fn
    sys.modules.update({"frappe": frappe, "frappe.model": model, "frappe.model.document": document,
                        "frappe.recorder": recorder})
    return frappe


def reset(site_dir):
    STATE.db = DB()
    STATE.hooks, STATE.attrs, STATE.users, STATE.cache = {}, {}, {}, {}
    STATE.roles = {}  # {用户: [角色]}（取日志只给管理员，`cc_desktop.logs`）
    STATE.site_dir = str(site_dir)
    sys.modules["frappe"].conf.clear()
    from pearnly_core.cc_desktop import documents

    STATE.controllers = {doctype: _Controller(documents) for doctype in documents.DOCTYPES}
