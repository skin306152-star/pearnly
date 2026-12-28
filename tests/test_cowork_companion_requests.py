"""CC 桌面端按需请求（2026-10 CC 闭环）：纯规则、结果字节的分块存放、建 / 领 / 交 / 取 / 删的服务、两条机器方法的
回包，以及 CC 从已授权文件夹列文件、取文件（`folder_intake/fetch.py`）。不连库、不依赖 Frappe（最小替身）。"""
from pathlib import Path
import base64
import gzip
import hashlib
import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
APP = ROOT / "apps/pearnly_cowork/pearnly_cowork"
_spec = importlib.util.spec_from_file_location("local_file_for_requests", ROOT / "apps/pearnly_core/pearnly_core/originals/local_file.py")
local_file = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(local_file)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


contracts = _load("request_contracts_under_test", Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/cc_desktop/wire/request_contracts.py")
member = _load("member_for_requests", APP / "connections/member.py")
# 归属判据 serves 搬进共用层（ADR-025）
route = _load("route_for_requests", Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/cc_desktop/wire/route_contracts.py")
identity = _load("identity_for_requests", Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/express_rules/targets/identity.py")
NOW = datetime(2026, 10, 13, 5, 0, 0)


def _b64(data):
    return base64.b64encode(data).decode("ascii")


class ContractTests(unittest.TestCase):
    def test_the_request_table_accepts_every_kind_and_status(self):
        """表的下拉选项要含契约里的每一种：Frappe 写入时按选项校验，漏一项那种请求就建不出来（2026-10-15 生产：
        `account_history` 没进 `kind` 选项，科目历史请求全被 `_validate_selects` 拒掉，替身测试没拦住）。"""
        doctype = json.loads((APP / "pearnly_cowork/doctype/cowork_companion_request/cowork_companion_request.json")
                             .read_text(encoding="utf-8"))
        options = {field["fieldname"]: field.get("options", "").split("\n") for field in doctype["fields"]
                   if field.get("fieldtype") == "Select"}
        self.assertEqual(sorted(options["kind"]), sorted(contracts.KINDS))
        self.assertEqual(sorted(options["status"]), sorted(contracts.STATUSES))

    def test_kinds_keys_and_params(self):
        self.assertEqual(contracts.kind("folder_fetch"), "folder_fetch")
        for bad in ("folder_delete", None, ""):
            with self.assertRaises(contracts.ContractError):
                contracts.kind(bad)
        self.assertEqual(contracts.request_key("folder_fetch:abc"), "folder_fetch:abc")
        for bad in ("", "x" * 141, "a b", None, "a/b"):
            with self.assertRaises(contracts.ContractError):
                contracts.request_key(bad)
        self.assertEqual(contracts.params({"root_id": "r", "path": "ก.pdf"}), {"path": "ก.pdf", "root_id": "r"})
        for bad in ([], "x", {"x": "y" * contracts.PARAMS_MAX}, {"x": float("nan")}):
            with self.assertRaises(contracts.ContractError):
                contracts.params(bad)

    def test_what_a_computer_can_take_depends_on_its_erp(self):
        self.assertEqual(contracts.allowed_kinds("express", ["folder_list", "express_read"]),
                         ["folder_list", "express_read"])
        self.assertEqual(contracts.allowed_kinds("mrerp", ["folder_list", "express_read"]), ["folder_list"])
        self.assertEqual(contracts.allowed_kinds("other", list(contracts.KINDS)), [])
        # 新版小助手声明了这里还不认识的种类：略过那几种，不整个拒绝
        self.assertEqual(contracts.next_request({"version": "1.6.0", "kinds": ["folder_list", "future", "folder_list"],
                                                 "device": "PC-1"}),
                         {"version": "1.6.0", "kinds": ["folder_list"], "device": "PC-1"})
        for bad in ([], {"kinds": []}, {"version": "1", "kinds": "folder_list"}, {"version": "1", "kinds": [],
                                                                                    "device": "x" * 61}):
            with self.assertRaises(contracts.ContractError):
                contracts.next_request(bad)

    def test_completion_messages(self):
        base = {"request": "a" * 32, "handle": "b" * 32}
        self.assertEqual(contracts.complete_request({**base, "ok": False, "code": "root_missing"}),
                         {**base, "ok": False, "code": "root_missing"})
        chunk = contracts.complete_request({**base, "ok": True, "offset": 0, "content": _b64(b"abc"), "final": False})
        self.assertEqual((chunk["content"], chunk["final"]), (b"abc", False))
        last = contracts.complete_request({**base, "ok": True, "offset": 3, "content": _b64(b"d"), "final": True,
                                           "size": 4, "sha256": hashlib.sha256(b"abcd").hexdigest(), "meta": {"n": 1}})
        self.assertEqual((last["size"], last["meta"]), (4, {"n": 1}))
        for bad in ({**base, "ok": False, "code": "bad code"}, {**base, "request": "A" * 32, "ok": False, "code": "x"},
                    {**base, "ok": True, "offset": -1, "content": "", "final": False},
                    {**base, "ok": True, "offset": True, "content": "", "final": False},
                    {**base, "ok": True, "offset": 0, "content": "@@", "final": False},
                    {**base, "ok": True, "offset": 0, "content": "", "final": True},
                    {**base, "ok": True, "offset": 0, "content": "A" * (4 * contracts.CHUNK_BYTES // 3 + 8),
                     "final": False},
                    {**base, "ok": True, "offset": 0, "content": "", "final": True, "size": 0,
                     "sha256": hashlib.sha256(b"").hexdigest(), "meta": {"x": "y" * contracts.META_MAX}},
                    {**base, "ok": "yes"}):
            with self.assertRaises(contracts.ContractError):
                contracts.complete_request(bad)

    def test_waiting_and_leased_requests_expire_when_read(self):
        old = NOW - timedelta(seconds=contracts.CLAIM_SECONDS + 1)
        self.assertEqual(contracts.effective("requested", "", old, None, NOW), ("expired", "not_claimed"))
        self.assertEqual(contracts.effective("requested", "", NOW, None, NOW), ("requested", ""))
        self.assertEqual(contracts.effective("leased", "", old, NOW, NOW), ("expired", "lease_expired"))
        self.assertEqual(contracts.effective("leased", "", old, NOW + timedelta(seconds=1), NOW), ("leased", ""))
        self.assertEqual(contracts.effective("failed", "root_missing", old, None, NOW), ("failed", "root_missing"))
        self.assertTrue(contracts.supports("1.5.0") and contracts.supports("1.10.1"))
        self.assertFalse(contracts.supports("1.4.4") or contracts.supports("") or contracts.supports("x"))
        self.assertTrue(contracts.seen_recently(NOW - timedelta(seconds=contracts.SEEN_SECONDS), NOW))
        self.assertFalse(contracts.seen_recently(NOW - timedelta(seconds=contracts.SEEN_SECONDS + 1), NOW))
        self.assertFalse(contracts.seen_recently(None, NOW))


# ── Frappe 替身 ─────────────────────────────────────────────────────────────


class Row(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value

    def update(self, values=None, **more):
        dict.update(self, values or {}, **more)


class FakeDB:
    def __init__(self, frappe):
        self.frappe = frappe
        self.rows, self.deleted, self.after = {}, [], []
        self.expire_scans, self.locked = [], []
        self.snapshot = set()
        self.after_commit = types.SimpleNamespace(add=self.after.append)
        self.adapters = {"C1": "express", "M1": "mrerp"}

    def commit(self):
        for callback in self.after:
            callback()
        self.after.clear()

    def savepoint(self, name):
        pass

    def rollback(self, save_point=None):
        pass

    def exists(self, doctype, name):
        return name in self.rows

    def get_value(self, doctype, filters, field):
        if doctype == "Cowork ERP Connection":
            return self.adapters.get(filters)
        # 普通读看本事务快照：`snapshot` 里登记的请求号读不到（别的事务刚提交的行）
        if filters.get("request_key") in self.snapshot:
            return None
        found = [row.name for row in self.rows.values() if all(row.get(k) == v for k, v in filters.items())]
        return found[0] if found else None

    def delete(self, doctype, filters):
        self.rows.pop(filters["name"], None)
        self.deleted.append(filters["name"])

    def _ordered(self, rows):
        return sorted(rows, key=lambda row: (row.requested_at, row.name))

    def sql(self, query, values=(), as_dict=False):
        query = " ".join(query.split())
        if "request_key = %s LOCK IN SHARE MODE" in query:
            # 加锁读：看最新提交的（不受 `snapshot` 影响）
            assert as_dict
            return [row for row in self.rows.values() if row.request_key == values[0]]
        if "status = 'leased' AND lease_expires_at > %s" in query:
            # 这台电脑手上没到期的租约（按电脑，ADR-021 第 4 批）
            connection, now, device = values
            found = sorted((row for row in self.rows.values() if row.connection == connection
                            and row.status == "leased" and row.lease_expires_at and row.lease_expires_at > now
                            and (row.lease_device or "") == device),
                           key=lambda row: row.lease_expires_at, reverse=True)
            return [(found[0].kind, found[0].companion_version)] if found else []
        if "COUNT(*)" in query:
            connection, actor = values
            return [[sum(1 for row in self.rows.values() if row.connection == connection and row.actor == actor
                         and row.status in ("requested", "leased"))]]
        if "(status = 'requested' AND requested_at < %s)" in query:
            # 到期的先不加锁挑出来
            assert "FOR UPDATE" not in query
            connection, cutoff, now = values
            self.expire_scans.append(connection)
            return [(row.name,) for row in self._ordered(self.rows.values()) if row.connection == connection and (
                (row.status == "requested" and row.requested_at < cutoff)
                or (row.status == "leased" and (not row.lease_expires_at or row.lease_expires_at <= now)))]
        if "WHERE name = %s AND status" in query and "FOR UPDATE" in query:
            # 逐件加锁复核
            self.locked.append(values[0])
            row = self.rows.get(values[0])
            wanted = ("requested",) if "status = 'requested'" in query else ("requested", "leased")
            return [(values[0],)] if row and row.status in wanted else []
        if "requested_at <" in query:
            connection, cutoff = values
            return [(row.name,) for row in self.rows.values() if row.connection == connection and row.requested_at < cutoff]
        if "WHERE name = %s" in query:
            return [(values[0],)] if values[0] in self.rows else []
        if "status = 'requested' AND kind IN" in query:
            # 领取：只看定向给这台的与没定向的、读账套的只看它够得到的几份，先不加锁，最多 LEASE_SCAN 件
            assert as_dict and "FOR UPDATE" not in query
            count = query.split("kind IN (")[1].split(")")[0].count("%s")
            connection, kinds, device = values[0], values[1:1 + count], values[1 + count]
            reach = set(values[2 + count:])
            assert "IFNULL(account_key, '') = ''" in query and (not reach or "OR account_key IN" in query)
            limit = int(query.rsplit("LIMIT ", 1)[1])
            # 有人等着的先领（`request_contracts.LEASE_ORDER`，D-190）
            assert "ORDER BY (kind = 'account_history' OR IFNULL(actor, '') = ''), requested_at, name" in query
            waited = sorted(self._ordered(self.rows.values()), key=lambda row: row.kind == "account_history" or not row.actor)
            return [row for row in waited if row.connection == connection
                    and row.status == "requested" and row.kind in kinds and (row.target_device or "") in (device, "")
                    and (not row.account_key or row.account_key in reach)][:limit]
        raise AssertionError(query)


class FakeState:
    def __init__(self):
        self.values = {}

    def get_value(self, key, use_local_cache=True):
        return self.values.get(key)

    def set_value(self, key, value, expires_in_sec=None):
        self.values[key] = value


def _frappe():
    frappe = types.ModuleType("frappe")
    frappe.conf = {}  # 没配替写的切换时刻（新开户站点）：替读对全部请求生效

    class ValidationError(Exception):
        pass

    class PermissionError(Exception):
        pass

    class DoesNotExistError(Exception):
        pass

    frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError = (
        ValidationError, PermissionError, DoesNotExistError)
    frappe.UniqueValidationError = type("UniqueValidationError", (ValidationError,), {})
    frappe.DuplicateEntryError = type("DuplicateEntryError", (Exception,), {})
    frappe.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})
    frappe.session = types.SimpleNamespace(user="acc@x.com")
    frappe._ = lambda text: text

    def throw(message, exc=None):
        raise (exc or ValidationError)(message)

    frappe.throw = throw
    frappe.clear_messages = lambda: None
    frappe.log_error = lambda **kw: None
    frappe.get_traceback = lambda: ""
    frappe.db = FakeDB(frappe)
    frappe.connections = {"C1": Row(name="C1", adapter="express"), "M1": Row(name="M1", adapter="mrerp")}
    frappe.get_doc = lambda doctype, name: frappe.connections[name]

    def new_doc(doctype):
        return Row(doctype=doctype)

    frappe.new_doc = new_doc
    root = tempfile.mkdtemp()
    frappe.get_site_path = lambda *parts: os.path.join(root, *parts)
    frappe.root = root
    utils = types.ModuleType("frappe.utils")
    utils.get_datetime = lambda value: value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    frappe.utils = utils
    return frappe, utils


class Pool:
    """池的替身（ADR-021 第 4 批）：密钥 → 电脑、各条连接上的电脑（`credentials.pool_peers`）、谁够得到哪份账套
    （`connections.pool`）。默认每条连接上一台电脑 PC1（密钥 CRED-1；CRED-2 是另一台 PC2）。"""

    def __init__(self):
        self.devices = {"CRED-1": "PC1", "CRED-2": "PC2", "CRED-3": "PC3"}
        self.peers = {"C1": {"PC1": {"users": set(), "version": ""}},
                      "M1": {"PC1": {"users": set(), "version": ""}}}
        # {(连接, 电脑, 规范键): 可达行（本机写法）}
        self.reach = {}

    def readable_keys(self, connection, device):
        return {key for (conn, name, key) in self.reach if (conn, name) == (connection, device)}

    def readable_reach(self, connection, device, keys):
        return {key: row for (conn, name, key), row in self.reach.items()
                if (conn, name) == (connection, device) and key in set(keys)}

    def reachers(self, connection, key, writable=False):
        return sorted(name for (conn, name, found) in self.reach if (conn, found) == (connection, key))

    def reachers_of(self, connection, keys, writable=False):
        return {key: self.reachers(connection, key) for key in keys}

    @staticmethod
    def usable(doc, user):
        return True

    def stand_in_user(self, doc, users, actor):
        return route.pick_user(users, lambda user: user != actor and self.usable(doc, user))

    def stand_ins(self, doc, account_key, actor, *, peers=None, readable=False):
        """同 `connections.pool.stand_ins`（真函数在 `test_cowork_express_account_sets` 里守着）。"""
        peers = self.peers.get(doc.name, {}) if peers is None else peers
        mine = self.owned(peers, actor)
        found = {}
        for device in (self.reachers(doc.name, account_key) if account_key else sorted(peers)):
            if device in peers and device not in mine:
                user = self.stand_in_user(doc, (peers[device] or {}).get("users"), actor)
                if user:
                    found[device] = user
        return found

    @staticmethod
    def owned(peers, actor, *, device=""):
        """同 `connections.pool.owned`（纯函数那一段，按真的 `route_contracts.serves`）。"""
        if device:
            return {device: peers[device]} if device in peers else {}
        return {name: peer for name, peer in peers.items() if route.serves((peer or {}).get("users"), actor)}


def _service(clock):
    """request_service 连同替身：允许谁用哪条连接在 `allowed` 里改。"""
    frappe, utils = _frappe()
    state = FakeState()
    rings = []
    allowed = {("acc@x.com", "C1"), ("acc@x.com", "M1"), ("other@x.com", "C1")}
    db = frappe.db
    pool = Pool()
    pool.usable = lambda doc, user: (user, doc.name) in allowed  # 兜底的人此刻仍能用这条连接（同 `access.usable_by`）

    def require_connection(doc, actor=None, **kwargs):
        actor = actor or frappe.session.user
        if (actor, doc.name) not in allowed:
            raise frappe.PermissionError("Not Permitted")
        return actor

    def read(name, for_update=False):
        if name not in db.rows:
            raise frappe.DoesNotExistError(name)
        return db.rows[name]

    def write(doc):
        if not doc.name:
            doc.name = doc.request_id
        if doc.name not in db.rows and any(row.request_key == doc.request_key for row in db.rows.values()):
            raise frappe.UniqueValidationError(doc.request_key)
        db.rows[doc.name] = doc
        return doc

    access = types.ModuleType("request_access")
    access.REQUEST, access.read, access.write = "Cowork Companion Request", read, write
    execution = types.ModuleType("pearnly_core.execution")
    execution.state = types.SimpleNamespace(store=lambda: state)
    modules = {"frappe": frappe, "frappe.utils": utils, "pearnly_core": types.ModuleType("pearnly_core"),
               "pearnly_core.execution": execution, "pearnly_core.execution.state": execution.state,
               "pearnly_cowork": types.ModuleType("pearnly_cowork"),
               "pearnly_cowork.companion": types.ModuleType("pearnly_cowork.companion"),
               # 建请求后叫醒这条连接上的电脑（`request_wake`，1.12.22）：这里只记下叫了谁
               "pearnly_core.cc_desktop": types.SimpleNamespace(request_wake=types.SimpleNamespace(
                   ring=lambda scopes: rings.append(list(scopes)), take=lambda scope: False),
                   # 替写的切换时刻（`writer_rule.current`）：读这份替身的站点配置
                   writer_rule=types.SimpleNamespace(current=lambda: str(frappe.conf.get("pearnly_writer_rule_since") or ""))),
               "pearnly_core.cc_desktop.wire": types.SimpleNamespace(request_contracts=contracts, route_contracts=route),
               "pearnly_core.cc_desktop.wire.request_contracts": contracts,
               "pearnly_core.cc_desktop.wire.route_contracts": route,
               "pearnly_cowork.companion.request_access": access,
               "pearnly_cowork.connections": types.ModuleType("pearnly_cowork.connections"),
               "pearnly_cowork.connections.access": types.SimpleNamespace(require_connection=require_connection),
               "pearnly_cowork.companion.credentials": types.SimpleNamespace(
                   device_id=lambda credential: pool.devices.get(credential, credential),
                   pool_peers=lambda connection: {name: dict(peer) for name, peer in pool.peers.get(connection, {}).items()}),
               "pearnly_cowork.connections.member": member,
               "pearnly_cowork.connections.pool": pool,
               "pearnly_cowork.targets": types.ModuleType("pearnly_cowork.targets"),
               "pearnly_core.express_rules.targets.identity": identity}
    saved = {name: sys.modules.get(name) for name in list(modules) + ["pearnly_cowork.companion.request_store"]}
    sys.modules.update(modules)
    try:
        store = _load("pearnly_cowork.companion.request_store", APP / "companion/request_store.py")
        modules["pearnly_cowork.companion"].request_contracts = contracts
        modules["pearnly_cowork.companion"].request_store = store
        modules["pearnly_cowork.companion"].credentials = modules["pearnly_cowork.companion.credentials"]
        modules["pearnly_cowork.connections"].access = modules["pearnly_cowork.connections.access"]
        modules["pearnly_cowork.connections"].pool = pool
        service = _load("request_service_under_test", APP / "companion/request_service.py")
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
    service._now = clock
    service.test_pool = pool
    return service, frappe, state, allowed, store


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def _machine(connection="C1", credential="CRED-1"):
    return types.SimpleNamespace(connection=connection, credential_id=credential)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.service, self.frappe, self.state, self.allowed, self.store = _service(self.clock)
        self.db = self.frappe.db

    def _lease(self, connection="C1", kinds=("folder_list", "folder_fetch", "express_read"), version="1.5.0"):
        return self.service.lease_next(_machine(connection), {"version": version, "kinds": list(kinds)})

    def _complete(self, leased, content, *, chunk=4, credential="CRED-1"):
        request = leased["request"]
        replies = []
        for offset in range(0, max(len(content), 1), chunk):
            piece = content[offset:offset + chunk]
            body = {"request": request["id"], "handle": request["handle"], "ok": True, "offset": offset,
                    "content": _b64(piece), "final": offset + chunk >= len(content)}
            if body["final"]:
                body.update(size=len(content), sha256=hashlib.sha256(content).hexdigest(), meta={"name": "a.pdf"})
            replies.append(self.service.complete(_machine(credential=credential), body))
        return replies

    def test_create_is_idempotent_per_key_and_only_for_the_actor(self):
        first = self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "a.pdf"}, "folder_fetch:k1")
        self.assertEqual(first["status"], "requested")
        again = self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "a.pdf"}, "folder_fetch:k1")
        self.assertEqual(again["request"], first["request"])
        self.assertEqual(len(self.db.rows), 1)
        self.frappe.session.user = "other@x.com"
        with self.assertRaises(self.frappe.PermissionError):
            self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "a.pdf"}, "folder_fetch:k1")
        with self.assertRaises(self.frappe.DoesNotExistError):
            self.service.status(first["request"])  # 结果只给发起人
        self.frappe.session.user = "nobody@x.com"
        with self.assertRaises(self.frappe.PermissionError):
            self.service.create("folder_list", "C1", {"root_id": "r"}, "folder_list:k2")

    def test_reading_the_books_is_only_for_express_and_open_requests_are_capped(self):
        with self.assertRaises(self.frappe.ValidationError):
            self.service.create("express_read", "M1", {}, "express_read:k")
        for number in range(contracts.OPEN_PER_ACTOR):
            self.service.create("folder_list", "C1", {"n": number}, f"folder_list:{number}")
        with self.assertRaises(self.frappe.ValidationError) as caught:
            self.service.create("folder_list", "C1", {"n": 99}, "folder_list:99")
        self.assertIn("busy", str(caught.exception))

    def test_an_empty_piece_keeps_a_long_read_alive(self):
        """M25（12-24）：读大账套时电脑隔一阵交一个空块续租；不续就照旧到期，续过的件结果照常从 0 交起。"""
        made = self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "a.pdf"}, "folder_fetch:long")
        request = self._lease()["request"]
        ident = {"request": request["id"], "handle": request["handle"], "ok": True}
        for _ in range(3):
            self.clock.now += timedelta(seconds=contracts.LEASE_SECONDS["folder_fetch"] - 1)
            reply = self.service.complete(_machine(), {**ident, "offset": 0, "content": "", "final": False})
            self.assertEqual(reply, {"status": "leased", "received": 0})
        self.assertEqual(self.service.status(made["request"])["status"], "leased")
        content = b"%PDF"
        self.service.complete(_machine(), {**ident, "offset": 0, "content": _b64(content), "final": True,
                                           "size": len(content), "sha256": hashlib.sha256(content).hexdigest(), "meta": {}})
        self.assertEqual(self.service.result(made["request"])[0], content)

    def test_an_older_computer_keeps_its_own_file_limit_and_a_refusal_says_it(self):
        """M45（12-24）：取一份文件的上限 40 → 44MB。没更新的电脑领到、说出来的都是 40MB，更新了的是 44MB。"""
        for number, (version, mib) in enumerate((("1.12.49", 40), ("1.12.65", 40), ("1.12.66", 44), ("1.13.0", 44))):
            made = self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "big.pdf"}, f"folder_fetch:b{number}")
            request = self._lease(version=version)["request"]
            self.assertEqual(request["max_bytes"], mib * contracts.MIB, version)
            self.assertNotIn("limit_bytes", self.service.status(made["request"]))
            self.service.complete(_machine(), {"request": request["id"], "handle": request["handle"], "ok": False,
                                                 "code": "too_large"})
            self.assertEqual(self.service.status(made["request"])["limit_bytes"], mib * contracts.MIB, version)
        self.assertEqual(contracts.max_bytes("express_read", "1.5.0"), contracts.MAX_BYTES["express_read"])

    def test_lease_complete_result_and_drop(self):
        made = self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "a.pdf"}, "folder_fetch:k1")
        leased = self._lease()
        request = leased["request"]
        self.assertEqual((request["id"], request["kind"], request["params"]), (made["request"], "folder_fetch",
                                                                               {"path": "a.pdf", "root_id": "r"}))
        self.assertEqual((request["chunk_bytes"], request["max_bytes"]),
                         (contracts.CHUNK_BYTES, contracts.max_bytes("folder_fetch", "1.5.0")))
        self.assertEqual(self.service.status(made["request"])["status"], "leased")
        self.assertIsNone(self._lease()["request"])  # 一件只给一次
        content = b"%PDF-1.7 statement"
        replies = self._complete(leased, content)
        self.assertEqual(replies[-1], {"status": "done", "received": len(content)})
        self.assertEqual(self.service.status(made["request"])["status"], "done")
        self.assertEqual(self.service.result(made["request"]), (content, {"name": "a.pdf"}))
        # 做完没取走时再问同一件：还是这一件（不让电脑重读）
        self.assertEqual(self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "a.pdf"},
                                             "folder_fetch:k1")["request"], made["request"])
        path = self.frappe.get_site_path("private", self.store.FOLDER, made["request"])
        self.assertTrue(os.path.exists(path))
        self.service.drop(made["request"])
        self.db.commit()
        self.assertFalse(os.path.exists(path))
        self.assertNotIn(made["request"], self.db.rows)
        # 取走以后再问是新的一件
        self.assertNotEqual(self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "a.pdf"},
                                                "folder_fetch:k1")["request"], made["request"])

    def test_a_resent_chunk_is_answered_with_what_was_received(self):
        self.service.create("folder_fetch", "C1", {"p": 1}, "folder_fetch:k1")
        leased = self._lease()
        request = leased["request"]
        ident = {"request": request["id"], "handle": request["handle"], "ok": True}
        self.assertEqual(self.service.complete(_machine(), {**ident, "offset": 0, "content": _b64(b"abcd"),
                                                            "final": False}), {"status": "leased", "received": 4})
        self.assertEqual(self.service.complete(_machine(), {**ident, "offset": 0, "content": _b64(b"abcd"),
                                                            "final": False}),
                         {"ok": False, "code": "companion.on_demand_offset", "received": 4})
        # 上一块写了文件却没提交（库里仍是 4）：重发时从 4 截断重写
        self.store.write(request["id"], 4, b"zz-uncommitted")
        done = self.service.complete(_machine(), {**ident, "offset": 4, "content": _b64(b"ef"), "final": True,
                                                  "size": 6, "sha256": hashlib.sha256(b"abcdef").hexdigest()})
        self.assertEqual(done["status"], "done")
        self.assertEqual(self.service.result(request["id"])[0], b"abcdef")

    def test_only_the_computer_and_key_that_leased_it_may_complete(self):
        self.service.create("folder_fetch", "C1", {"p": 1}, "folder_fetch:k1")
        request = self._lease()["request"]
        body = {"request": request["id"], "handle": request["handle"], "ok": False, "code": "root_missing"}
        for context, changed in ((_machine(connection="M1"), body), (_machine(credential="CRED-2"), body),
                                 (_machine(), {**body, "handle": "c" * 32})):
            with self.assertRaises(contracts.ContractError) as caught:
                self.service.complete(context, changed)
            self.assertEqual(caught.exception.code, "companion.on_demand_stale")
        self.assertEqual(self.service.complete(_machine(), body), {"status": "failed"})
        current = self.service.status(request["id"])
        self.assertEqual((current["status"], current["code"]), ("failed", "root_missing"))
        with self.assertRaises(contracts.ContractError):
            self.service.complete(_machine(), body)  # 已经交过

    def test_too_large_mismatched_and_late_results_are_refused(self):
        self.service.create("folder_list", "C1", {"p": 1}, "folder_list:k1")
        request = self._lease()["request"]
        ident = {"request": request["id"], "handle": request["handle"], "ok": True}
        too_big = contracts.MAX_BYTES["folder_list"] + 1
        self.db.rows[request["id"]].received_bytes = too_big - 1
        self.store.write(request["id"], 0, b"x" * (too_big - 1))
        self.assertEqual(self.service.complete(_machine(), {**ident, "offset": too_big - 1, "content": _b64(b"xy"),
                                                            "final": False}),
                         {"ok": False, "code": "companion.on_demand_too_large"})
        self.assertEqual(self.service.status(request["id"])["code"], "too_large")
        self.service.create("folder_list", "C1", {"p": 2}, "folder_list:k2")
        request = self._lease()["request"]
        ident = {"request": request["id"], "handle": request["handle"], "ok": True}
        self.assertEqual(self.service.complete(_machine(), {**ident, "offset": 0, "content": _b64(b"abc"),
                                                            "final": True, "size": 3, "sha256": "0" * 64}),
                         {"ok": False, "code": "companion.on_demand_mismatch"})
        self.service.create("folder_list", "C1", {"p": 3}, "folder_list:k3")
        request = self._lease()["request"]
        self.clock.now += timedelta(seconds=contracts.LEASE_SECONDS["folder_list"] + 1)
        with self.assertRaises(contracts.ContractError):
            self.service.complete(_machine(), {"request": request["id"], "handle": request["handle"], "ok": True,
                                               "offset": 0, "content": "", "final": False})
        self.assertEqual(self.service.status(request["id"])["status"], "expired")

    def test_leasing_records_presence_expires_stale_rows_and_skips_actors_without_access(self):
        old = self.service.create("folder_list", "C1", {"p": 0}, "folder_list:old")
        self.clock.now += timedelta(seconds=contracts.CLAIM_SECONDS + 5)
        first = self.service.create("folder_list", "C1", {"p": 1}, "folder_list:k1")
        self.clock.now += timedelta(seconds=1)  # 先来先做：first 在前
        self.frappe.session.user = "other@x.com"
        second = self.service.create("folder_fetch", "C1", {"p": 2}, "folder_fetch:k2")
        self.frappe.session.user = "acc@x.com"
        self.allowed.discard(("acc@x.com", "C1"))  # 发起人此刻已不能用这条连接
        leased = self._lease()
        self.assertEqual(leased["request"]["id"], second["request"])
        self.assertEqual(self.db.rows[first["request"]].error_code, "actor_not_allowed")
        self.assertEqual((self.db.rows[old["request"]].status, self.db.rows[old["request"]].error_code),
                         ("expired", "not_claimed"))
        presence = self.service.presence("C1", "PC1")
        self.assertEqual((presence["seen"], presence["version"]), (True, "1.5.0"))
        self.assertEqual(presence["kinds"], ["folder_list", "folder_fetch", "express_read"])
        # 领到的那件交了（手上没有没做完的）、之后 SEEN_SECONDS 没再来领：离线
        self.service.complete(_machine(), {"request": second["request"], "handle": leased["request"]["handle"],
                                           "ok": False, "code": "root_missing"})
        self.clock.now += timedelta(seconds=contracts.SEEN_SECONDS + 1)
        self.assertFalse(self.service.presence("C1", "PC1")["seen"])
        self.assertEqual(self.service.presence("M1", "PC1"), {"seen": False, "version": "", "kinds": [], "at": None})

    def test_a_thread_that_only_asks_for_remote_control_does_not_narrow_what_the_computer_can_do(self):
        # CC 读大账套时另有一条线程只来领远程控制：这台「会做的种类」不变，读账套不会被判成 CC 太旧
        self._lease()
        before = self.service.presence("C1", "PC1")
        self.service.lease_next(_machine(), {"version": "1.12.78", "kinds": ["remote_control"], "device": "PC1"})
        self.assertEqual(self.service.presence("C1", "PC1"), before)
        self.assertEqual(self.service.waiting("C1", "folder_list"), {})

    def test_the_history_nobody_waits_for_is_read_after_what_somebody_asked(self):
        """D-190：科目历史只供建议，先排上也让有人等着的先读。"""
        rows = self.db.rows
        made = self.service.create("folder_list", "C1", {"p": 1}, "folder_list:first")["request"]
        rows[made].update(kind="account_history")
        self.clock.now += timedelta(seconds=5)
        asked = self.service.create("folder_list", "C1", {"p": 2}, "folder_list:asked")["request"]
        found = self._lease(kinds=("folder_list", "account_history"))
        self.assertEqual(found["request"]["id"], asked)

    def test_waiting_tells_offline_from_needs_an_update(self):
        self.assertEqual(self.service.waiting("C1", "folder_list"), {"status": "waiting_for_cc", "reason": "offline"})
        self.assertEqual(self.service.waiting("C1", "folder_list", "1.5.2"), {"status": "waiting_for_cc", "reason": "offline"})
        self.assertEqual(self.service.waiting("C1", "folder_list", "1.4.4"),
                         {"status": "waiting_for_cc", "reason": "update_needed", "version": "1.4.4",
                          "minimum": contracts.MIN_COMPANION})
        self._lease(kinds=("folder_list",))
        self.assertEqual(self.service.waiting("C1", "folder_list", "1.4.4"), {})  # 正在来领：版本以它报的为准
        self.assertEqual(self.service.waiting("C1", "express_read")["reason"], "update_needed")  # 来领但不会做这种

    def test_a_capable_computer_away_is_offline_not_an_update(self):
        """11-30（同 `cc_desktop.requests.waiting`）：够得到同一份账套的两台，来领的那台不认这种请求、认它的那台此刻没来 →
        离线，不说要更新；全都不认才说要更新。"""
        from unittest import mock

        def ask(machines):
            seen = {name: {"seen": online, "version": version, "kinds": list(kinds), "at": None}
                    for name, (version, online, kinds) in machines.items()}
            with mock.patch.object(self.service, "_candidates",
                                   return_value=({name: version for name, (version, _o, _k) in machines.items()}, True)), \
                    mock.patch.object(self.service, "presence", side_effect=lambda connection, name: seen[name]):
                return self.service.waiting("C1", "express_read", account_key="k")["reason"]

        self.assertEqual(ask({"NEW": ("1.12.26", False, ("express_read",)), "OLD": ("1.4.4", True, ("folder_list",))}),
                         "offline")
        self.assertEqual(ask({"OLD": ("1.4.4", True, ("folder_list",)), "OLDER": ("1.4.0", False, ())}), "update_needed")

    def test_a_computer_busy_with_a_long_request_still_counts_as_online(self):
        """小助手一次只做一件、做完才再来领：传 30MB、读账套的那几分钟里它没来领，但手上有租约没到期，就还算在线。"""
        made = self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "a.pdf"}, "folder_fetch:k1")
        leased = self._lease()
        self.clock.now += timedelta(seconds=contracts.SEEN_SECONDS + 10)
        request = leased["request"]
        self.assertEqual(self.service.complete(_machine(), {"request": request["id"], "handle": request["handle"],
                                                            "ok": True, "offset": 0, "content": _b64(b"abcd"),
                                                            "final": False}), {"status": "leased", "received": 4})
        self.assertTrue(self.service.presence("C1", "PC1")["seen"])
        self.assertEqual(self.service.waiting("C1", "folder_fetch", "1.5.0"), {})
        self.assertEqual(self.service.waiting("C1", "folder_list"), {})  # 别的请求也照常建，等它做完这件再领
        # 原样重调：同一件，接着等
        self.assertEqual(self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "a.pdf"},
                                             "folder_fetch:k1")["request"], made["request"])
        # 记的「来过」丢了（缓存清过）：按手上那一件的版本与种类
        self.state.values.clear()
        presence = self.service.presence("C1", "PC1")
        self.assertEqual((presence["seen"], presence["version"], presence["kinds"]), (True, "1.5.0", ["folder_fetch"]))
        # 租约到期（电脑真的不在了）：离线
        self.clock.now += timedelta(seconds=contracts.LEASE_SECONDS["folder_fetch"] + 1)
        self.assertFalse(self.service.presence("C1", "PC1")["seen"])
        self.assertEqual(self.service.waiting("C1", "folder_fetch", "1.5.0")["reason"], "offline")

    def test_find_returns_the_actors_open_request_without_making_one(self):
        params = {"root_id": "r", "path": "a.pdf"}
        self.assertIsNone(self.service.find("folder_fetch", "C1", "folder_fetch:k1"))
        made = self.service.create("folder_fetch", "C1", params, "folder_fetch:k1")
        self.assertEqual(self.service.find("folder_fetch", "C1", "folder_fetch:k1")["request"], made["request"])
        self.assertIsNone(self.service.find("folder_list", "C1", "folder_fetch:k1"))  # 种类、连接不对不算
        self.assertIsNone(self.service.find("folder_fetch", "M1", "folder_fetch:k1"))
        self.frappe.session.user = "other@x.com"
        self.assertIsNone(self.service.find("folder_fetch", "C1", "folder_fetch:k1"))  # 别人的不给
        self.frappe.session.user = "acc@x.com"
        leased = self._lease()
        self._complete(leased, b"%PDF")
        self.assertEqual(self.service.find("folder_fetch", "C1", "folder_fetch:k1")["status"], "done")
        self.service.drop(made["request"])
        self.assertIsNone(self.service.find("folder_fetch", "C1", "folder_fetch:k1"))
        self.service.create("folder_fetch", "C1", params, "folder_fetch:k2")
        self.clock.now += timedelta(seconds=contracts.CLAIM_SECONDS + 1)
        self.assertIsNone(self.service.find("folder_fetch", "C1", "folder_fetch:k2"))  # 过期的不算
        self.assertEqual(len(self.db.rows), 1)
        with self.assertRaises(self.frappe.ValidationError):
            self.service.find("folder_fetch", "C1", "bad key")

    def test_the_same_key_made_at_the_same_moment_returns_the_first_row(self):
        """两个相同的工具调用同时建同一件：后到的撞唯一键，普通读在可重复读快照里看不到先建成的行，要用加锁读。"""
        first = self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "a.pdf"}, "folder_fetch:k1")
        self.db.snapshot.add("folder_fetch:k1")  # 后到的事务开头时那一行还没提交
        again = self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "a.pdf"}, "folder_fetch:k1")
        self.assertEqual((again["request"], again["status"]), (first["request"], "requested"))
        self.assertEqual(len(self.db.rows), 1)
        self.frappe.session.user = "other@x.com"
        with self.assertRaises(self.frappe.PermissionError):
            self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "a.pdf"}, "folder_fetch:k1")
        self.frappe.session.user = "acc@x.com"
        with mock.patch.object(self.service, "_committed", return_value=None), \
                self.assertRaises(self.frappe.ValidationError) as caught:
            self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "a.pdf"}, "folder_fetch:k1")
        self.assertIn("busy", str(caught.exception))  # 先建成的又被删了：稍后再试

    def test_the_account_history_belongs_to_the_connection_not_to_who_asked(self):
        """科目建议的历史（``SHARED_KINDS``）：同一请求号谁建都是同一件，此刻能用这条连接的人都能看、取、删；
        不能用这条连接的人照样拿不到。回读、取文件仍只给发起人（上面几条）。"""
        self.assertTrue(contracts.shared("account_history"))
        self.assertFalse(contracts.shared("express_read") or contracts.shared("folder_fetch"))
        params = {"account_set": "S:\\EXP69\\DN", "account_root": "S:\\EXP69", "since": "2025-10-15"}
        made = self.service.create("account_history", "C1", params, "account_history:k1")
        self.frappe.session.user = "other@x.com"
        again = self.service.create("account_history", "C1", params, "account_history:k1")
        self.assertEqual(again["request"], made["request"])
        self.assertEqual(len(self.db.rows), 1)
        self.assertEqual(self.service.find("account_history", "C1", "account_history:k1")["request"], made["request"])
        self.assertIsNone(self.service.find("account_history", "M1", "account_history:k1"))  # 连接不对不算
        leased = self._lease(kinds=("account_history",))
        self.assertEqual((leased["request"]["kind"], leased["request"]["max_bytes"]),
                         ("account_history", contracts.MAX_BYTES["account_history"]))
        self._complete(leased, b"history")
        self.assertEqual(self.service.status(made["request"])["status"], "done")
        self.assertEqual(self.service.result(made["request"])[0], b"history")  # 不是发起人也能取
        self.frappe.session.user = "nobody@x.com"  # 不能用这条连接
        with self.assertRaises(self.frappe.DoesNotExistError):
            self.service.status(made["request"])
        with self.assertRaises(self.frappe.DoesNotExistError):
            self.service.result(made["request"])
        self.frappe.session.user = "other@x.com"
        self.service.drop(made["request"])
        self.assertNotIn(made["request"], self.db.rows)
        # 旧版 CC 桌面版没声明这种请求：不交给它
        self.service.create("account_history", "C1", params, "account_history:k2")
        self.assertIsNone(self._lease(kinds=("express_read", "folder_list"))["request"])
        self.assertEqual(self.service.waiting("C1", "account_history")["reason"], "update_needed")

    def test_an_mrerp_folder_member_never_gets_a_books_read(self):
        self.allowed.add(("acc@x.com", "M1"))
        self.db.rows["x" * 32] = Row(name="x" * 32, request_id="x" * 32, request_key="express_read:k",
                                      connection="M1", kind="express_read", actor="acc@x.com", status="requested",
                                      requested_at=NOW, params_json="{}")
        self.assertIsNone(self._lease(connection="M1")["request"])
        self.assertEqual(self.service.presence("M1", "PC1")["kinds"], ["folder_list", "folder_fetch"])

    def test_old_requests_are_swept_with_their_bytes_when_a_new_one_is_made(self):
        made = self.service.create("folder_fetch", "C1", {"p": 1}, "folder_fetch:k1")
        self.store.write(made["request"], 0, b"left over")
        self.clock.now += timedelta(seconds=contracts.KEEP_SECONDS + 1)
        self.service.create("folder_fetch", "C1", {"p": 2}, "folder_fetch:k2")
        self.db.commit()
        self.assertNotIn(made["request"], self.db.rows)
        self.assertIsNone(self.store.read(made["request"]))

    def test_store_refuses_gaps_and_odd_names(self):
        name = "f" * 32
        self.assertEqual(self.store.write(name, 0, b"abc"), 3)
        self.assertEqual(self.store.write(name, 3, b"de"), 5)
        with self.assertRaises(ValueError):
            self.store.write(name, 9, b"x")
        self.assertEqual(self.store.digest(name), (5, hashlib.sha256(b"abcde").hexdigest()))
        for bad in ("../x", "F" * 32, "a" * 31):
            with self.assertRaises(ValueError):
                self.store.read(bad)
        self.store.drop(name)
        self.store.drop(name)
        self.assertIsNone(self.store.read(name))


class DeviceRoutingTests(unittest.TestCase):
    """派给哪台电脑（用户 12-14）：acc 登录了两台（PC1 是他此刻在用的、PC4 是他另一台），PC2 是同事的。模拟电脑走真实的
    领请求 / 交结果接口；「此刻在用的这台」= 心跳报的页面编号（池里的 ``page``）+ 他最后在用的页面（`assistant.attention`）。"""

    KEY = "\\\\nas\\exp\\data\\acme69"

    def setUp(self):
        self.clock = Clock()
        self.service, self.frappe, self.state, self.allowed, self.store = _service(self.clock)
        self.db = self.frappe.db
        self.pool = self.service.test_pool
        self.pool.devices["CRED-4"] = "PC4"
        self.pool.peers["C1"] = {"PC1": {"users": {"acc@x.com"}, "version": "1.12.27", "online": True, "page": "page-1"},
                                 "PC4": {"users": {"acc@x.com"}, "version": "1.12.27", "online": True, "page": ""},
                                 "PC2": {"users": {"other@x.com"}, "version": "1.12.27", "online": True, "page": ""}}
        for device in ("PC1", "PC4", "PC2"):
            self.pool.reach[("C1", device, self.KEY)] = Row(path="S:\\EXP\\DATA\\ACME69", root="S:\\EXP")
        attention = types.SimpleNamespace(last_device=lambda user: self.pages.get(user, ""))
        self.pages = {"acc@x.com": "page-1"}
        self.modules = {"pearnly_core.assistant": types.SimpleNamespace(attention=attention),
                        "pearnly_core.assistant.attention": attention}

    def lease(self, credential, kinds=("express_read", "account_history")):
        with mock.patch.dict(sys.modules, self.modules):
            return self.service.lease_next(_machine(credential=credential),
                                           {"version": "1.12.27", "kinds": list(kinds)})["request"]

    def failed(self, credential, leased, code="account_set_unreadable"):
        with mock.patch.dict(sys.modules, self.modules):
            return self.service.complete(_machine(credential=credential), {"request": leased["id"],
                                                                         "handle": leased["handle"], "ok": False,
                                                                         "code": code})

    def readback(self, key="readback:k1"):
        params = {"account_set": self.KEY, "account_root": "", "period": "2026-12", "docnums": []}
        return self.service.create("express_read", "C1", params, key, account_key=self.KEY)["request"]

    def test_a_readback_goes_to_the_computer_he_is_at_before_his_other_one(self):
        made = self.readback()
        self.assertIsNone(self.lease("CRED-2"))   # 同事的：他名下有在线的，不替（11-17 口径不变）
        self.assertIsNone(self.lease("CRED-4"))   # 他另一台：让给他在用的这台
        self.assertEqual(self.lease("CRED-1")["id"], made)

    def test_from_a_browser_any_of_his_computers_reads_and_after_fifteen_seconds_anyone_able_does(self):
        self.pages["acc@x.com"] = "page-browser"
        made = self.readback()
        self.assertEqual(self.lease("CRED-4")["id"], made)
        self.pages["acc@x.com"] = "page-1"
        later = self.readback("readback:k2")
        self.clock.now += timedelta(seconds=route.PREFER_SECONDS)
        self.assertEqual(self.lease("CRED-4", ("express_read",))["id"], later)  # 那台一直没来：不再让

    def test_a_failed_readback_moves_to_his_other_computer_then_a_stand_in_and_stops_when_all_are_tried(self):
        made = self.readback()
        first = self.lease("CRED-1")
        self.assertEqual(self.failed("CRED-1", first), {"status": "failed"})
        row = self.db.rows[made]
        self.assertEqual((row.status, json.loads(row.tried_devices)), ("requested", ["PC1"]))
        self.assertIsNone(self.lease("CRED-1"))   # 失败过的这台不再领（还有没试过的在线）
        self.assertIsNone(self.lease("CRED-2"))   # 他另一台在线：同事不替
        second = self.lease("CRED-4")
        self.assertEqual(second["id"], made)
        self.failed("CRED-4", second)
        third = self.lease("CRED-2")              # 他名下的都试过：公司里能替他读的接着读（11-17 第 3 步）
        self.assertEqual(third["id"], made)
        self.failed("CRED-2", third)
        self.assertEqual((self.db.rows[made].status, self.db.rows[made].error_code), ("failed", "account_set_unreadable"))

    def test_a_readback_moves_to_a_colleague_that_may_stand_in_when_none_of_his_is_left(self):
        # 审查第 3 条：他名下的都试过 / 不在线，公司里能替他读的同事电脑接着读（11-17 第 3 步）
        made = self.readback()
        self.pool.peers["C1"]["PC4"]["online"] = False
        self.failed("CRED-1", self.lease("CRED-1"))
        self.assertEqual(self.db.rows[made].status, "requested")
        self.assertEqual(self.lease("CRED-2")["id"], made)
        self.assertEqual(self.db.rows[made].reader, "other@x.com")

    def test_a_failure_that_is_the_same_on_every_computer_is_not_retried(self):
        made = self.readback()
        self.failed("CRED-1", self.lease("CRED-1"), code="params_invalid")
        self.assertEqual((self.db.rows[made].status, self.db.rows[made].error_code), ("failed", "params_invalid"))

    def test_a_busy_account_set_goes_back_to_the_queue_for_the_same_computer_until_the_rounds_run_out(self):
        # 用户 12-16：账套被独占（Express 整理 / 压缩账套）是等得来的，系统先自己再读；不记成这台试过，轮数用完才按失败收尾
        made = self.readback()
        for round_ in range(contracts.BUSY_ROUNDS):
            leased = self.lease("CRED-1")
            self.assertEqual(leased["id"], made, round_)
            self.assertEqual(self.failed("CRED-1", leased, code="account_busy"), {"status": "failed"})
            row = self.db.rows[made]
            self.assertEqual((row.status, row.error_code, row.tried_devices or "", row.busy_rounds),
                             ("requested", "", "", round_ + 1))
            self.assertTrue(self.service.view(row)["busy"])
        last = self.lease("CRED-1")
        self.failed("CRED-1", last, code="account_busy")   # 轮数用完：照旧换他另一台读（读失败换台，12-14）
        self.assertEqual((self.db.rows[made].status, json.loads(self.db.rows[made].tried_devices)), ("requested", ["PC1"]))
        self.failed("CRED-4", self.lease("CRED-4"), code="account_busy")
        self.failed("CRED-2", self.lease("CRED-2"), code="account_busy")
        self.assertEqual((self.db.rows[made].status, self.db.rows[made].error_code), ("failed", "account_busy"))

    def test_only_account_reads_go_back_to_the_queue_when_busy(self):
        self.assertTrue(contracts.busy_again("express_masters", "account_busy", 0))
        self.assertFalse(contracts.busy_again("folder_fetch", "account_busy", 0))
        self.assertFalse(contracts.busy_again("express_read", "account_unreadable", 0))
        self.assertFalse(contracts.busy_again("express_read", "account_busy", contracts.BUSY_ROUNDS))
        self.assertFalse(contracts.busy_again("express_read", "account_busy", "x"))

    def test_a_shared_read_moves_to_a_colleagues_computer_after_his_fail(self):
        params = {"account_set": self.KEY, "account_root": "", "since": "2025-12-01"}
        made = self.service.create("account_history", "C1", params, "account_history:k1", account_key=self.KEY)["request"]
        self.assertIsNone(self.lease("CRED-2"))   # 公共资料也先让给他在用的这台
        first = self.lease("CRED-1")
        self.failed("CRED-1", first)
        self.pool.peers["C1"]["PC4"]["online"] = False
        self.assertEqual(self.lease("CRED-2")["id"], made)

    def test_a_readback_whose_computer_went_quiet_moves_on_after_its_lease(self):
        made = self.readback()
        self.lease("CRED-1")
        self.clock.now += timedelta(seconds=contracts.LEASE_SECONDS["express_read"] + 1)
        self.db.rows[made].requested_at = self.clock.now  # 只看租约到期（不是「没人领」）
        self.pool.peers["C1"]["PC1"]["online"] = False
        self.assertEqual(self.lease("CRED-4")["id"], made)
        self.assertEqual(json.loads(self.db.rows[made].tried_devices), ["PC1"])


class PoolRequestTests(unittest.TestCase):
    """多台电脑（ADR-021 第 4 批，方案 2.7）：读文件夹定向给持有根目录的那台；读账套按账套键分派（发起人自己的电脑 →
    常驻 → 其他，排 120 秒谁都行），交出去的位置换成领取那台的写法；在场与「手上有一件」按电脑记。"""

    KEY = "\\\\nas\\exp\\data\\acme69"

    def setUp(self):
        self.clock = Clock()
        self.service, self.frappe, self.state, self.allowed, self.store = _service(self.clock)
        self.db = self.frappe.db
        self.pool = self.service.test_pool
        self.pool.peers["C1"] = {"PC1": {"users": {"acc@x.com"}, "version": "1.6.0"},
                                 "PC2": {"users": {"other@x.com"}, "version": "1.6.0"},
                                 "PC3": {"users": set(), "version": "1.6.0"}}
        # PC1 映射成 S:，PC2 用网络路径，PC3 够不到这份账套
        self.pool.reach[("C1", "PC1", self.KEY)] = Row(path="S:\\EXP\\DATA\\ACME69", root="S:\\EXP")
        self.pool.reach[("C1", "PC2", self.KEY)] = Row(path="\\\\nas\\exp\\data\\acme69", root="\\\\nas\\exp")

    def lease(self, credential, kinds=("folder_list", "folder_fetch", "express_read", "account_history")):
        return self.service.lease_next(_machine(credential=credential), {"version": "1.6.0", "kinds": list(kinds)})

    def test_contract_targets_only_the_matching_kind_and_localizes_a_copy(self):
        self.assertEqual(contracts.target("folder_fetch", "PC1", "K"), ("PC1", ""))
        self.assertEqual(contracts.target("express_read", "PC1", "K"), ("", "K"))
        self.assertEqual(contracts.target("account_history", "", "K"), ("", "K"))
        with self.assertRaises(contracts.ContractError):
            contracts.target("folder_fetch", "x" * 141)
        params = {"account_set": "\\\\nas\\a", "account_root": "\\\\nas", "period": "2026-09"}
        local = contracts.localize(params, "S:\\A", "S:\\")
        self.assertEqual(local, {"account_set": "S:\\A", "account_root": "S:\\", "period": "2026-09"})
        self.assertEqual(params["account_set"], "\\\\nas\\a")  # 原件不动
        self.assertEqual(contracts.localize(params, ""), params)  # 没有写法不编
        self.assertEqual(set(contracts.ACCOUNT_KINDS) | set(contracts.FOLDER_KINDS) | set(contracts.LOG_KINDS)
                         | set(contracts.REMOTE_KINDS), set(contracts.KINDS))
        # 取日志（NLT #9）只认电脑
        self.assertEqual(contracts.target("companion_logs", "PC1", "K"), ("PC1", ""))

    def _logs_module(self, admins):
        logs = types.ModuleType("pearnly_core.cc_desktop.log_access")
        logs.require_admin = lambda: self.frappe.session.user if self.frappe.session.user in admins else (_ for _ in ()).throw(
            PermissionError("Not Permitted"))
        logs.is_admin = lambda user=None: (user or self.frappe.session.user) in admins
        package = types.ModuleType("pearnly_core.cc_desktop")
        package.log_access = logs
        modules = {"pearnly_core.cc_desktop.log_access": logs, "pearnly_core.cc_desktop": package}
        if "pearnly_core" not in sys.modules:
            modules["pearnly_core"] = types.ModuleType("pearnly_core")
        return mock.patch.dict(sys.modules, modules)

    def test_a_logs_request_goes_only_to_the_named_computer_and_only_for_an_admin(self):
        """取日志（NLT #9）：定向给那台电脑、不看连接使用授权而看是不是管理员；领的时候发起人已不是管理员就拒。"""
        admin = self.frappe.session.user
        with self._logs_module({admin}):
            made = self.service.create("companion_logs", "C1", {"hours": 24}, "logs:k1", target_device="PC2")
            self.assertEqual(self.db.rows[made["request"]].target_device, "PC2")
            kinds = ("companion_logs",)
            self.assertIsNone(self.lease("CRED-1", kinds)["request"])  # PC1 领不到
            got = self.lease("CRED-2", kinds)["request"]
            self.assertEqual((got["id"], got["kind"], got["params"]), (made["request"], "companion_logs", {"hours": 24}))
        with self._logs_module(set()):
            with self.assertRaises(PermissionError):
                self.service.create("companion_logs", "C1", {"hours": 6}, "logs:k2", target_device="PC2")
        with self._logs_module({admin}):
            later = self.service.create("companion_logs", "C1", {"hours": 6}, "logs:k3", target_device="PC2")
        with self._logs_module(set()):  # 建好之后被取消管理员：电脑来领时按无权关掉
            self.assertIsNone(self.lease("CRED-2", ("companion_logs",))["request"])
            self.assertEqual(self.db.rows[later["request"]].status, "failed")

    def test_remote_control_goes_only_to_the_linked_computer_while_the_phone_may_still_connect(self):
        """远程控制（ADR-030）：只派给绑过的那台、只叫醒那台；领的时候手机已解绑就不交。发起人由 `pearnly_core.remote` 给。"""
        allowed, asked = [True], []
        module = types.ModuleType("pearnly_core.remote.access")
        module.ready = lambda actor, device, params, now: asked.append((actor, device, params)) or allowed[0]
        package = types.ModuleType("pearnly_core.remote")
        package.access, package.__path__ = module, []
        with mock.patch.dict(sys.modules, {"pearnly_core.remote": package, "pearnly_core.remote.access": module}), \
                mock.patch.object(self.service.request_wake, "ring") as ring:
            made = self.service.create("remote_control", "C1", {"action": "open"}, "remote:k1", target_device="PC2", actor="boss@x")
            ring.assert_called_once_with(["cw:C1:PC2"])
            kinds = ("remote_control",)
            self.assertIsNone(self.lease("CRED-1", kinds)["request"])
            self.assertEqual(self.lease("CRED-2", kinds)["request"]["id"], made["request"])
            self.assertEqual(asked, [("boss@x", "PC2", {"action": "open"})])
            later = self.service.create("remote_control", "C1", {"action": "open"}, "remote:k2", target_device="PC2", actor="boss@x")
            allowed[0] = False
            self.assertIsNone(self.lease("CRED-2", kinds)["request"])
            self.assertEqual(self.db.rows[later["request"]].status, "failed")
            for bad in ({"actor": "boss@x"}, {"target_device": "PC2"}):  # 没说是哪台、没说是谁：不建
                with self.assertRaises(Exception):
                    self.service.create("remote_control", "C1", {}, "remote:k3", **bad)

    def test_a_remote_request_is_taken_beside_a_read_still_in_hand_and_both_are_handed_in(self):
        """CC 读大账套时，同一把密钥另有一条线程只来领远程控制：两件同时在手，各自交回都成；读账套那件的租约与这台的在场不变。"""
        module = types.ModuleType("pearnly_core.remote.access")
        module.ready = lambda actor, device, params, now: True
        package = types.ModuleType("pearnly_core.remote")
        package.access, package.__path__ = module, []
        self.pool.peers["C1"]["PC1"]["online"] = True
        params = {"account_set": self.KEY, "account_root": "\\\\nas\\exp", "period": "2026-09", "docnums": []}
        with mock.patch.dict(sys.modules, {"pearnly_core.remote": package, "pearnly_core.remote.access": module}):
            made = self.service.create("express_read", "C1", params, "readback:k1", account_key=self.KEY.upper())
            reading = self.lease("CRED-1")["request"]
            self.assertEqual(reading["id"], made["request"])
            row = self.db.rows[reading["id"]]
            held = (row.status, row.lease_handle, row.lease_credential, row.lease_device, row.lease_expires_at)
            seen = self.service.presence("C1", "PC1")
            self.clock.now += timedelta(seconds=30)
            asked = self.service.create("remote_control", "C1", {"action": "open"}, "remote:k1", target_device="PC1", actor="boss@x")
            remote = self.lease("CRED-1", ("remote_control",))["request"]
            self.assertEqual(remote["id"], asked["request"])
            row = self.db.rows[reading["id"]]
            self.assertEqual((row.status, row.lease_handle, row.lease_credential, row.lease_device, row.lease_expires_at), held)
            self.assertEqual(self.service.presence("C1", "PC1"), seen)
            for leased, content in ((remote, b"sealed"), (reading, b"books")):  # 后领的先交
                reply = self.service.complete(_machine(), {
                    "request": leased["id"], "handle": leased["handle"], "ok": True, "offset": 0, "content": _b64(content), "final": True,
                    "size": len(content), "sha256": hashlib.sha256(content).hexdigest(), "meta": {}})
                self.assertEqual(reply["status"], "done")
                self.assertEqual(self.db.rows[leased["id"]].status, "done")

    def test_a_folder_request_goes_only_to_the_computer_holding_the_root(self):
        made = self.service.create("folder_list", "C1", {"root_id": "r"}, "folder_list:k1", target_device="PC2")
        self.assertEqual(self.db.rows[made["request"]].target_device, "PC2")
        self.assertIsNone(self.lease("CRED-1")["request"])  # 同一个池里的 PC1 领不到
        self.assertEqual(self.lease("CRED-2")["request"]["id"], made["request"])
        self.assertEqual(self.db.rows[made["request"]].lease_device, "PC2")
        # 部署前建的（没定向）照旧谁领都行
        legacy = self.service.create("folder_list", "C1", {"root_id": "q"}, "folder_list:k2")
        self.assertEqual(self.lease("CRED-1")["request"]["id"], legacy["request"])

    def test_presence_and_the_open_lease_are_kept_per_computer(self):
        made = self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "a.pdf"}, "folder_fetch:k1",
                                   target_device="PC2")
        self.lease("CRED-2")
        self.assertTrue(self.service.presence("C1", "PC2")["seen"])
        self.assertFalse(self.service.presence("C1", "PC1")["seen"])  # PC2 来领不算 PC1 在线
        self.assertEqual(self.service.waiting("C1", "folder_list", device="PC1")["reason"], "offline")
        self.assertEqual(self.service.waiting("C1", "folder_list", device="PC2"), {})
        self.clock.now += timedelta(seconds=contracts.SEEN_SECONDS + 5)
        self.state.values.clear()
        self.assertTrue(self.service.presence("C1", "PC2")["seen"])  # 手上那一件租约没到期：仍在线
        self.assertFalse(self.service.presence("C1", "PC1")["seen"])
        self.assertEqual(self.db.rows[made["request"]].lease_device, "PC2")

    def test_a_readback_is_done_by_the_askers_own_computer_while_it_is_on_with_its_own_writing(self):
        # ADR-021 第 54 条，用户 11-17 定稿：发起人自己的电脑在线时只由它做；同事的电脑不替（替读见下一条）
        self.pool.peers["C1"]["PC1"]["online"] = True
        params = {"account_set": self.KEY, "account_root": "\\\\nas\\exp", "period": "2026-09", "docnums": []}
        made = self.service.create("express_read", "C1", params, "readback:k1", account_key=self.KEY.upper())
        self.assertEqual(self.db.rows[made["request"]].account_key, self.KEY)  # 存规范键
        self.assertIsNone(self.lease("CRED-2")["request"])  # PC2 是同事的电脑、发起人的在线：不替
        self.assertIsNone(self.lease("CRED-3")["request"])  # PC3 够不到这份账套，永远领不到
        leased = self.lease("CRED-1")["request"]  # 发起人自己的电脑
        self.assertEqual(leased["id"], made["request"])
        self.assertEqual((leased["params"]["account_set"], leased["params"]["account_root"]),
                         ("S:\\EXP\\DATA\\ACME69", "S:\\EXP"))  # 换成 PC1 自己的写法
        self.assertEqual(json.loads(self.db.rows[made["request"]].params_json)["account_set"], self.KEY)  # 存着的不改
        self.assertEqual(self.db.rows[made["request"]].reader, "")  # 本人的电脑读：不记替读的人

    def test_account_history_is_shared_so_whichever_computer_reaches_it_first_reads_it(self):
        # 第 54 条：科目历史是账套的公共资料（同一请求号谁建都是同一件），够得到它的电脑谁先来谁读，不等发起人的电脑
        params = {"account_set": self.KEY, "account_root": "", "since": "2025-10-01"}
        made = self.service.create("account_history", "C1", params, "account_history:k1", account_key=self.KEY)
        self.service._remember("C1", "PC1", "1.6.0", ["account_history"], self.clock.now)  # 发起人的电脑也在
        self.assertIsNone(self.lease("CRED-3")["request"])  # PC3 够不到
        leased = self.lease("CRED-2")["request"]
        self.assertEqual(leased["id"], made["request"])
        self.assertEqual(leased["params"]["account_set"], "\\\\nas\\exp\\data\\acme69")

    def test_a_readback_is_read_by_a_colleagues_computer_while_the_askers_own_is_off(self):
        # 用户 11-17 定稿：发起人自己的电脑都不在线（或一台都没有）→ 公司里够得到这本、登录人能用这条连接的电脑替他读，
        # 替读的人记在请求上（领的那一刻判）；发起人照旧是他
        self.allowed.add(("phone@x.com", "C1"))
        self.frappe.session.user = "phone@x.com"
        params = {"account_set": self.KEY, "account_root": "", "period": "2026-09", "docnums": []}
        made = self.service.create("express_read", "C1", params, "readback:phone", account_key=self.KEY)
        self.frappe.session.user = "acc@x.com"
        self.frappe.conf["pearnly_writer_rule_since"] = "2999-01-01T00:00:00Z"  # 旧件闸：切换前建的请求不替读
        self.assertIsNone(self.lease("CRED-2")["request"])
        self.frappe.conf.clear()  # 没配（新开户站点）：全部都能替
        self.assertEqual(self.lease("CRED-2")["request"]["id"], made["request"])
        row = self.db.rows[made["request"]]
        self.assertEqual((row.actor, row.reader), ("phone@x.com", "other@x.com"))
        self.allowed.discard(("other@x.com", "C1"))  # 能替读的人不能用这条连接：不替
        again = self.service.create("express_read", "C1", params, "readback:acc-off", account_key=self.KEY)
        self.pool.peers["C1"]["PC1"]["online"] = False
        self.assertIsNone(self.lease("CRED-2")["request"])
        self.assertEqual(self.db.rows[again["request"]].status, "requested")

    def test_a_readback_goes_to_a_computer_nobody_signed_in_on_during_the_transition(self):
        self.pool.peers["C1"]["PC2"]["users"] = set()
        params = {"account_set": self.KEY, "account_root": "", "period": "2026-09", "docnums": []}
        made = self.service.create("express_read", "C1", params, "readback:k9", account_key=self.KEY)
        self.assertEqual(self.lease("CRED-2")["request"]["id"], made["request"])

    def test_waiting_for_a_books_read_asks_the_computers_that_reach_it(self):
        self.assertEqual(self.service.waiting("C1", "express_read", account_key=self.KEY)["reason"], "offline")
        self.lease("CRED-3")  # 在线但够不到这份账套
        self.assertEqual(self.service.waiting("C1", "express_read", account_key=self.KEY)["reason"], "offline")
        self.lease("CRED-2")
        self.assertEqual(self.service.waiting("C1", "express_read", account_key=self.KEY), {})
        self.assertEqual(self.service.waiting("C1", "express_read", account_key="\\\\nas\\none")["reason"],
                         "offline")  # 没有电脑够得到

    def test_waiting_for_a_readback_asks_only_the_askers_own_computers(self):
        # 回读按替他做的电脑问（他自己的，加上能替他读的同事的，用户 11-17 定稿）
        wait = lambda user, key=self.KEY: self.service.waiting("C1", "express_read", account_key=key, user=user)
        self.assertEqual(wait("acc@x.com")["reason"], "offline")   # 谁的电脑都没来领：离线
        self.lease("CRED-2")
        # 自己的 PC1 此刻没来领，同事够得到这本的电脑在：能读（由它替）
        self.assertEqual(wait("acc@x.com"), {})
        self.assertEqual(wait("other@x.com"), {})
        self.lease("CRED-1")
        self.assertEqual(wait("acc@x.com"), {})
        self.pool.reach.pop(("C1", "PC1", self.KEY))
        # 自己有电脑、却都够不到这份账套：同事够得到的电脑替他读（用户 11-17 定稿）——PC2 在，不用等
        self.assertEqual(wait("acc@x.com"), {})
        self.allowed.discard(("other@x.com", "C1"))  # 同事此刻不能用这条连接：谁都不能兜底 → unreachable
        self.assertEqual(wait("acc@x.com"), {"status": "waiting_for_cc", "reason": "unreachable"})
        # 一台登录过 CC 的电脑都没有、也没有能兜底的人：「CC 桌面版未连接」（missing），不说哪台电脑离线（规则 4）；不给账套时同样
        self.pool.peers["C1"]["PC3"]["users"] = {"third@x.com"}
        self.assertEqual(wait("new@x.com"), {"status": "waiting_for_cc", "reason": "missing"})
        self.assertEqual(wait("new@x.com", None), {"status": "waiting_for_cc", "reason": "missing"})
        self.allowed.add(("other@x.com", "C1"))
        self.assertEqual(wait("new@x.com"), {})  # 同事的 PC2 够得到这本：兜底读
        # 给了定向的电脑（读文件夹）不按人判
        self.assertNotEqual(self.service.waiting("C1", "express_read", device="PC1", user="new@x.com").get("reason"),
                            "missing")

    def test_books_reads_another_computer_cannot_take_do_not_fill_its_scan(self):
        """第 4 批审查 L1：PC1 是唯一够得到账套 X 的电脑；排着的 X 读请求比一次扫描的名额还多时，PC2 照样领得到后面
        定向给它的取文件请求（领取只扫这台够得到的那几份账套）。"""
        self.pool.reach.pop(("C1", "PC2", self.KEY))
        self.allowed.add(("third@x.com", "C1"))
        for index in range(self.service.LEASE_SCAN + 5):
            self.frappe.session.user = ("acc@x.com", "other@x.com", "third@x.com")[index % 3]
            self.service.create("account_history", "C1", {"account_set": self.KEY, "account_root": "", "n": index},
                                f"account_history:x{index}", account_key=self.KEY)
            self.clock.now += timedelta(seconds=1)
        self.frappe.session.user = "acc@x.com"
        mine = self.service.create("folder_fetch", "C1", {"root_id": "r", "path": "a.pdf"}, "folder_fetch:late",
                                   target_device="PC2")
        self.assertEqual(self.lease("CRED-2")["request"]["id"], mine["request"])

    def test_an_unknown_computer_is_never_asked_through_the_old_presence(self):
        """第 4 批审查 L2：认不出电脑（空）时不问部署前按连接记的在场、不算没记电脑的旧租约。"""
        self.service._remember("C1", "", "1.6.0", ["folder_list"], self.clock.now)
        self.assertEqual(self.service.waiting("C1", "folder_list", "1.6.0", device="")["reason"], "offline")
        self.assertEqual(self.service._candidates("C1", ""), ({}, True))

    def test_expiry_scans_without_locks_and_locks_only_what_expired(self):
        old = self.service.create("folder_list", "C1", {"p": 0}, "folder_list:old", target_device="PC1")
        self.clock.now += timedelta(seconds=contracts.CLAIM_SECONDS + 5)
        fresh = self.service.create("folder_list", "C1", {"p": 1}, "folder_list:new", target_device="PC2")
        self.db.locked.clear()
        self.lease("CRED-1")
        self.assertEqual(self.db.rows[old["request"]].status, "expired")
        self.assertEqual(self.db.rows[fresh["request"]].status, "requested")
        self.assertEqual(self.db.locked, [old["request"]])  # 只锁到期的那件，PC2 的那件不碰


class MachineReplyTests(unittest.TestCase):
    """两条机器方法：先提交放锁；业务上的「不行」回 ok: false 与原因（续传另带 received）。"""

    def setUp(self):
        frappe, utils = _frappe()
        frappe.whitelist = lambda **kw: (lambda fn: fn)
        frappe.local = types.SimpleNamespace()
        self.commits = []
        frappe.db.commit = lambda: self.commits.append("commit")
        frappe.db.rollback = lambda save_point=None: self.commits.append("rollback")
        auth = types.ModuleType("http_auth")
        auth.current_request = lambda operation: (types.SimpleNamespace(connection="C1", operation=operation), {"x": 1})
        auth.clear_private_messages = lambda: None
        service = types.ModuleType("request_service")
        companion = types.ModuleType("pearnly_cowork.companion")
        companion.http_auth, companion.request_service, companion.request_contracts = auth, service, contracts
        transaction = types.ModuleType("pearnly_core.transaction")
        names = ("frappe", "pearnly_cowork", "pearnly_cowork.companion", "pearnly_core.transaction",
                 "pearnly_core.transaction.conflicts", "pearnly_core.cc_desktop.wire",
                 "pearnly_core.cc_desktop.wire.request_contracts")
        saved = {name: sys.modules.get(name) for name in names}
        sys.modules.update({"frappe": frappe, "pearnly_cowork": types.ModuleType("pearnly_cowork"),
                            "pearnly_cowork.companion": companion, "pearnly_core.transaction": transaction,
                            # 线上约定在共用层（ADR-025）：被测入口拿到的是这里载入的同一份
                            "pearnly_core.cc_desktop.wire": types.SimpleNamespace(request_contracts=contracts),
                            "pearnly_core.cc_desktop.wire.request_contracts": contracts})
        try:
            # 撞锁整笔重来用真的共用处（`transaction.conflicts`），绑这里的 Frappe 替身
            transaction.conflicts = _load("pearnly_core.transaction.conflicts", Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/transaction/conflicts.py")
            self.api = _load("request_api_under_test", APP / "companion/request_api.py")
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module

    def test_replies(self):
        self.assertEqual(self.api._guarded("request_next", lambda context, body: {"request": None}),
                         {"ok": True, "protocol": self.api.PROTOCOL, "request": None})
        self.assertEqual(self.commits, ["commit", "commit"])  # 先提交放掉连接行锁，做完再提交
        self.assertEqual(self.api._guarded("request_complete", lambda c, b: {"ok": False, "code": "x", "received": 4}),
                         {"ok": False, "code": "x", "received": 4})

        def stale(context, body):
            raise contracts.ContractError("companion.on_demand_stale")

        self.assertEqual(self.api._guarded("request_complete", stale), {"ok": False, "code": "companion.on_demand_stale"})
        self.assertEqual(self.commits[-1], "rollback")


# ── CC 从已授权文件夹列文件、取文件（folder_intake/fetch.py）──────────────────────────────


class FetchServiceTests(unittest.TestCase):
    def setUp(self):
        frappe, utils = _frappe()
        self.frappe = frappe
        folder_contracts = _load("folder_contracts_for_fetch", APP / "folder_intake/contracts.py")
        self.created, self.dropped = [], []
        self.waiting_reply, self.asked = {}, []
        self.results = {}
        self.statuses = {}
        self.open, self.found = {}, []
        self.targets = []
        service = types.SimpleNamespace(
            find=lambda kind, connection, key: self.found.append((kind, connection, key)) or self.open.get(key),
            waiting=lambda connection, kind, version="", device=None: self.asked.append((connection, kind, version))
            or self.devices_asked.append(device) or self.waiting_reply,
            create=lambda kind, connection, params, key, target_device="": (
                self.created.append((kind, connection, params, key)), self.targets.append(target_device))
            and {"request": "r%d" % len(self.created), "status": "requested"},
            status=lambda request: self.statuses[request],
            result=lambda request: self.results[request],
            result_file=self._result_file,
            drop=self.dropped.append)
        self.agent_state = {"version": "1.5.0", "roots": [{"id": "root1", "label": "D:\\Clients", "folders": []}]}
        self.devices_asked = []

        def resolve(value, root_id=None):
            device, connection = folder_contracts.parse_reader(value)
            # 只给连接的旧写法：按根目录认出是 PC1；CX / CY 上没有一台报过这个根目录
            return device or ("" if connection in ("CX", "CY") else "PC1"), connection

        # CX 上有电脑（只是没报过这个根目录），CY 上一台电脑都没有
        readers = types.SimpleNamespace(resolve=resolve, state=lambda device, connection: self.agent_state,
                                        members=lambda connection: {} if connection == "CY" else {"PC1": {}})
        self.checked = []
        rules = types.SimpleNamespace(_require=lambda: self.checked.append("scope"),
                                      _connection=lambda name: self.checked.append(name) or types.SimpleNamespace(name=name))
        companion = types.ModuleType("pearnly_cowork.companion")
        companion.request_contracts, companion.request_service = contracts, service
        folder = types.ModuleType("pearnly_cowork.folder_intake")
        folder.readers, folder.contracts, folder.rules = readers, folder_contracts, rules
        saved = {name: sys.modules.get(name) for name in ("frappe", "pearnly_cowork", "pearnly_cowork.companion",
                                                          "pearnly_cowork.folder_intake")}
        sys.modules.update({"frappe": frappe, "pearnly_cowork": types.ModuleType("pearnly_cowork"),
                            "pearnly_cowork.companion": companion, "pearnly_cowork.folder_intake": folder})
        try:
            self.fetch = _load("folder_fetch_under_test", APP / "folder_intake/fetch.py")
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module

    def test_an_offline_or_old_computer_gets_no_request(self):
        self.waiting_reply = {"status": "waiting_for_cc", "reason": "offline"}
        self.assertEqual(self.fetch.files("C1", "root1"), {"status": "waiting_for_cc", "reason": "offline"})
        self.agent_state["version"] = "1.4.4"  # 文件夹同步报的版本交给通道分辨离线与要升级
        self.fetch.fetch("C1", "root1", "a.pdf")
        self.assertEqual(self.asked, [("C1", "folder_list", "1.5.0"), ("C1", "folder_fetch", "1.4.4")])
        self.assertEqual(self.devices_asked, ["PC1", "PC1"])  # 只问读这个文件夹的那台电脑（ADR-021 第 4 批）
        self.assertEqual(self.created, [])
        self.assertEqual(self.checked[:2], ["scope", "C1"])  # 先核权限

    def test_an_unknown_computer_gets_no_untargeted_request(self):
        """第 4 批审查 L2：这条连接上有电脑、却认不出是哪台（没有一台报过这个根目录）时直接拒，不建池里谁都能领的请求，
        也不按部署前按连接记的在场算在线；一台电脑都没有时照旧回「CC 桌面版离线」。"""
        for call in (lambda: self.fetch.files("CX", "root1"), lambda: self.fetch.fetch("CX", "root1", "a.pdf")):
            with self.assertRaises(self.frappe.ValidationError):
                call()
        self.assertEqual((self.created, self.asked), ([], []))
        self.waiting_reply = {"status": "waiting_for_cc", "reason": "offline"}
        self.assertEqual(self.fetch.files("CY", "root1"), {"status": "waiting_for_cc", "reason": "offline"})
        self.assertEqual(self.devices_asked, [""])
        self.assertEqual(self.created, [])

    def test_an_open_request_is_picked_up_before_asking_whether_the_computer_is_there(self):
        """电脑正忙着传这一件（好一阵没来领）：原样重调接着等这一件，不判离线、不另建。"""
        self.fetch.fetch("C1", "root1", "ACME/a.pdf", scope="sesn_1")
        key = self.created[0][3]
        self.assertEqual(self.found[0], ("folder_fetch", "C1", key))  # 找的是建时用的同一请求号
        self.open[key] = {"request": "r1", "status": "leased", "code": "", "params": {}}
        self.waiting_reply = {"status": "waiting_for_cc", "reason": "offline"}
        self.asked.clear()
        self.assertEqual(self.fetch.fetch("C1", "root1", "ACME\\a.pdf", scope="sesn_1"),
                         {"request": "r1", "status": "leased"})
        self.assertEqual((self.asked, len(self.created)), ([], 1))
        self.fetch.files("C1", "root1", scope="sesn_1")
        list_key = self.found[-1][2]
        self.open[list_key] = {"request": "r9", "status": "done", "code": "", "params": {}}
        self.assertEqual(self.fetch.files("C1", "root1", scope="sesn_1"), {"request": "r9", "status": "done"})
        # 换了一段对话是另一件：照常先问电脑在不在
        self.assertEqual(self.fetch.fetch("C1", "root1", "ACME\\a.pdf", scope="sesn_2"),
                         {"status": "waiting_for_cc", "reason": "offline"})

    def test_requests_carry_checked_params_and_a_stable_key_per_conversation(self):
        made = self.fetch.files("C1", "root1", "ACME/bank", search=" kbank ", extensions=["PDF"], scope="sesn_1")
        self.assertEqual(made, {"request": "r1", "status": "requested"})
        kind, connection, params, key = self.created[0]
        self.assertEqual((kind, connection), ("folder_list", "C1"))
        self.assertEqual(params, {"root_id": "root1", "folder": "ACME\\bank", "search": "kbank", "extensions": [".pdf"],
                                  "limit": 5000})
        self.assertEqual(self.targets[0], "PC1")  # 定向给读这个文件夹的电脑，池里别的电脑领不到
        self.fetch.files("C1", "root1", "ACME/bank", search=" kbank ", extensions=["PDF"], scope="sesn_1")
        self.fetch.files("C1", "root1", "ACME/bank", search=" kbank ", extensions=["PDF"], scope="sesn_2")
        self.assertEqual(self.created[1][3], key)
        self.assertNotEqual(self.created[2][3], key)
        self.fetch.fetch("C1", "root1", "ACME/bank/kbank.pdf", scope="sesn_1")
        self.assertEqual(self.created[-1][:3], ("folder_fetch", "C1", {"root_id": "root1", "path": "ACME\\bank\\kbank.pdf"}))
        for bad in (lambda: self.fetch.fetch("C1", "root1", "..\\x.pdf"), lambda: self.fetch.fetch("C1", "root1", "a.exe"),
                    lambda: self.fetch.fetch("C1", "other", "a.pdf"), lambda: self.fetch.files("C1", "bad id")):
            with self.assertRaises(self.frappe.ValidationError):
                bad()

    def test_a_listing_is_checked_sorted_in_bangkok_time_and_dropped(self):
        payload = {"files": [{"path": "A\\old.pdf", "size": 1, "modified": 1_700_000_000},
                             {"path": "A\\new.xlsx", "size": 2, "modified": 1_760_000_000},
                             {"path": "..\\evil.pdf", "size": 3, "modified": 1_800_000_000}],
                   "truncated": False, "scanned": 3}
        self.results["r1"] = (gzip.compress(json.dumps(payload).encode()), {"format": "json.gz"})
        data = self.fetch.listing("r1")
        self.assertEqual([row["path"] for row in data["files"]], ["A\\new.xlsx", "A\\old.pdf"])
        self.assertEqual(data["files"][0]["modified"], "2025-10-09 15:53")
        self.assertEqual(self.dropped, ["r1"])
        self.results["r2"] = (gzip.compress(b"\0" * (self.fetch.LISTING_MAX_BYTES + 10)), {})
        with self.assertRaises(self.frappe.ValidationError):
            self.fetch.listing("r2")  # 解开过大的不收

    def _result_file(self, request):
        """同 `request_service.result_file`：结果在磁盘上那份（11-12 起取进对话不读进内存，ADR-028 第 2 步）。"""
        import tempfile

        content, meta = self.results[request]
        handle = tempfile.NamedTemporaryFile(delete=False)
        handle.write(content)
        handle.close()
        self.addCleanup(os.remove, handle.name)
        return local_file.LocalFile(handle.name), meta

    def test_content_takes_its_name_from_the_requested_path(self):
        self.statuses["r1"] = {"status": "done", "params": {"root_id": "root1", "path": "ACME\\bank\\kbank.pdf"}}
        self.results["r1"] = (b"%PDF", {"name": "..\\evil.exe"})
        name, content = self.fetch.content("r1")
        self.assertEqual((name, content.read()), ("kbank.pdf", b"%PDF"))
        self.assertEqual(self.dropped, ["r1"])


if __name__ == "__main__":
    unittest.main()
