"""远程控制（`pearnly_core.remote`，ADR-030）的离线检查，走真的共用机器通道（`cc_desktop` 替身）：

- 绑定：票只认同站点同一个人、只用一次；绑定认到这一部手机；
- 连接：走现有的领取通道与唤醒标记；连接信息只给一次；没绑、换了手机、停用、解绑、过时的都不给；
- 断开：手机退出、电脑断开、解绑、停用、账号停用都会叫电脑关掉；
- 解绑别的电脑、别人的手机都不行。
"""
import base64
import hashlib
import pathlib
import sys
import tempfile
import types
import unittest
from datetime import timedelta
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "apps/pearnly_core")]

import cc_desktop_fake as fake  # noqa: E402

frappe = fake.install()

from pearnly_core.cc_desktop import devices, documents as channel_documents, request_wake, requests  # noqa: E402
from pearnly_core.execution import state as execution_state  # noqa: E402
from pearnly_core.remote import access, computers, documents, machine, rules, service, tickets  # noqa: E402

SITE = "testerp.localhost"
clock_now = devices.now
KEY = "a" * 43
OTHER_KEY = "b" * 43
PHONE, OTHER_PHONE = "p" * 43, "q" * 43
PUBLIC = base64.b64encode(b"\x04" + b"k" * 64).decode()
IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 26_1 like Mac OS X)"


class Store:
    def __init__(self):
        self.values = {}

    def make_key(self, key):
        return "site|" + key

    def set(self, key, value, ex=None):
        self.values[key] = value

    def get(self, key):
        return self.values.get(key)

    def smembers(self, key):
        return set(self.values.get(self.make_key(key)) or ())  # 同 RedisWrapper：集合的读写自己加前缀

    def sadd(self, key, value):
        self.values.setdefault(self.make_key(key), set()).add(value.encode())

    def expire(self, key, seconds):
        self.kept = getattr(self, "kept", {}) | {key: seconds}

    def eval(self, _script, _count, key):
        return self.values.pop(key, None)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        fake.reset(self.tmp.name)
        for doctype in documents.DOCTYPES:
            fake.STATE.controllers[doctype] = fake._Controller(channel_documents)
        fake.STATE.users = {name: {"enabled": 1, "full_name": name} for name in ("boss@x", "staff@x")}
        fake.STATE.hooks["pearnly_cc_desktop"] = {"allowed": ["t.allowed"], "kinds": ["express_masters"]}
        fake.STATE.attrs["t.allowed"] = lambda user: True
        self.store = Store()
        self.told = []
        for patcher in (mock.patch.object(execution_state, "store", lambda: self.store),
                        mock.patch.object(frappe, "conf", {"pearnly_remote_relay_url": "https://relay.example", "pearnly_remote_relay_token": "t"},
                                          create=True),
                        mock.patch.object(frappe, "publish_realtime", lambda *a, **k: self.told.append((a, k)), create=True),
                        mock.patch.object(service, "_people", lambda users: {user: user for user in users})):
            patcher.start()
            self.addCleanup(patcher.stop)
        frappe.session.user, frappe.session.sid = "boss@x", "sid"
        self.device = self.computer(KEY)
        self.context = devices.Context(SITE, self.device, "boss@x")

    def computer(self, key):
        device = devices.register("r", key, "OFFICE-PC")["device"]
        frappe.db.set_value(channel_documents.DEVICE, device, "last_seen_at", devices.now())
        return device

    def bind(self, phone=PHONE, user="boss@x"):
        frappe.session.user = user
        return service.bind(service.redeem(service.ticket(KEY)["ticket"]), IPHONE)["computer"]

    def lease(self, context=None):
        return requests.lease_next(context or self.context, {"version": "1.13.0", "kinds": ["remote_control"], "device": "PC"})["request"]

    def answer(self, request, content=b'{"sealed":"x"}'):
        return requests.complete(self.context, {
            "request": request["id"], "handle": request["handle"], "ok": True, "offset": 0, "final": True,
            "content": base64.b64encode(content).decode(), "size": len(content), "sha256": hashlib.sha256(content).hexdigest(), "meta": {}})

    def connected(self):
        binding = self.bind()
        session = service.connect(binding, PHONE, IPHONE, PUBLIC)["session"]
        self.answer(self.lease())
        self.assertEqual(service.offer(session, PHONE)["status"], "ready")
        return binding, session

    def closing(self, session):
        found = self.lease()
        self.assertEqual((found["params"]["action"], found["params"]["session"]), ("close", session))


class Binding(Base):
    def test_the_ticket_works_once_for_the_same_person_only(self):
        ticket = service.ticket(KEY)["ticket"]
        self.assertNotIn(ticket, str(self.store.values))  # 只存摘要
        frappe.session.user = "staff@x"
        with self.assertRaises(rules.RemoteError):
            service.bind(service.redeem(ticket), IPHONE)
        frappe.session.user = "boss@x"
        with self.assertRaises(rules.RemoteError):
            service.bind(service.redeem(ticket), IPHONE)  # 别人试过一次也作废
        self.assertEqual(service.devices(), [])

    def test_scanning_twice_keeps_one_row_and_lists_the_computer(self):
        first = self.bind()
        self.assertEqual(self.bind(), first)
        shown = service.devices()
        self.assertEqual([(row["id"], row["name"], row["online"]) for row in shown], [(first, "OFFICE-PC", True)])
        self.assertEqual([(row["person"], row["added_by"]) for row in service.computer(KEY)["accounts"]], [("boss@x", "iPhone")])

    def test_scanned_once_every_device_of_the_account_has_it(self):
        # 用户 12-27：绑定只有扫码一种；登录同一账号的手机、电脑看到同一份、都能直接控制，不再确认
        binding = self.bind()
        mac = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
        self.assertEqual([row["id"] for row in service.devices()], [binding])
        made = service.connect(binding, OTHER_PHONE, mac, PUBLIC)
        self.assertIn("session", made)
        self.assertEqual(self.lease()["params"]["phone"], "Mac · Chrome")  # 被控电脑上写明是哪台
        self.assertEqual(service.alive(made["session"], PHONE)["ok"], False)  # 别的设备知道编号也接不走这一次
        self.assertEqual(self.bind(OTHER_PHONE), binding)  # 再扫还是那一行
        self.assertEqual([row["here"] for row in service.devices(KEY)], [True])  # CC 桌面版里标出本机
        service.remove(binding)
        self.assertEqual(service.devices(), [])

    def test_a_computer_nobody_scanned_does_not_show_up(self):
        self.assertEqual(service.devices(), [])
        self.bind()
        frappe.session.user = "staff@x"
        self.assertEqual(service.devices(), [])

    def test_another_person_cannot_use_a_binding(self):
        binding = self.bind()
        frappe.session.user = "staff@x"
        with self.assertRaises(frappe.PermissionError):
            service.connect(binding, PHONE, IPHONE, PUBLIC)

    def test_a_computer_only_drops_its_own_accounts(self):
        binding = self.bind()
        self.computer(OTHER_KEY)
        service.unbind_here(OTHER_KEY, binding)
        self.assertEqual(len(service.devices()), 1)
        service.unbind_here(KEY, binding)
        self.assertEqual(service.devices(), [])

    def test_a_name_is_the_same_everywhere_on_the_account(self):
        binding = self.bind()
        service.rename(binding, "  บัญชี   ชั้น 2 ")
        shown = service.devices()[0]
        self.assertEqual((shown["name"], shown["computer"]), ("บัญชี ชั้น 2", "OFFICE-PC"))
        frappe.session.user = "staff@x"
        for call in (lambda: service.rename(binding, "x"), lambda: service.remove(binding)):
            with self.assertRaises(frappe.PermissionError):
                call()
        frappe.session.user = "boss@x"
        for bad in (None, "x" * 61, 5):
            with self.assertRaises(rules.RemoteError):
                service.rename(binding, bad)
        service.rename(binding, "")
        self.assertEqual(service.devices()[0]["name"], "OFFICE-PC")

    def test_removed_computers_and_offline_ones(self):
        binding = self.bind()
        frappe.db.set_value(channel_documents.DEVICE, self.device, "last_seen_at", devices.now() - timedelta(minutes=10))
        self.assertFalse(service.devices()[0]["online"])
        self.assertEqual(service.connect(binding, PHONE, IPHONE, PUBLIC), {"reason": "offline"})
        frappe.db.set_value(channel_documents.DEVICE, self.device, "retired_at", devices.now())
        self.assertEqual(service.devices(), [])

    def test_an_unknown_computer_gets_no_ticket(self):
        for key in (OTHER_KEY, "short", None):
            with self.assertRaises(Exception):
                service.ticket(key)


class Connecting(Base):
    def test_one_connection_from_tap_to_picture(self):
        binding = self.bind()
        made = service.connect(binding, PHONE, IPHONE, PUBLIC)
        self.assertTrue(request_wake.take(self.device))  # 搭在领单回复里叫醒，不另开查询
        self.assertEqual(service.offer(made["session"], PHONE), {"status": "waiting"})
        request = self.lease()
        self.assertEqual((request["params"]["action"], request["params"]["key"], request["params"]["relay"]["url"]),
                         ("open", PUBLIC, "https://relay.example"))
        self.answer(request)
        self.assertEqual(service.offer(made["session"], PHONE), {"status": "ready", "offer": '{"sealed":"x"}'})
        self.assertEqual(service.offer(made["session"], PHONE)["status"], "failed")  # 只给一次
        self.assertEqual(frappe.get_all(channel_documents.REQUEST), [])  # 取走即删
        self.assertEqual(service.computer(KEY)["active"]["label"], "iPhone")
        self.assertEqual(service.alive(made["session"], PHONE, link="direct", relay_kb=3, direct_kb=900, switches=1), {"ok": True, "relay": True})

    def test_which_way_the_bytes_went_is_kept_and_nonsense_is_not(self):
        _binding, session = self.connected()
        service.alive(session, PHONE, link="relay", relay_kb=10, direct_kb=0, switches=0)
        service.end(session, PHONE, link="direct", relay_kb=12, direct_kb="x", switches=-1)
        row = frappe.db.get_value(documents.SESSION, session, ["link", "relay_kb", "direct_kb", "switches", "status"], as_dict=True)
        self.assertEqual((row.link, row.relay_kb, row.direct_kb, row.switches, row.status), ("direct", 12, 0, 0, "ended"))

    def test_another_computer_never_gets_the_request(self):
        binding = self.bind()
        other = self.computer(OTHER_KEY)
        service.connect(binding, PHONE, IPHONE, PUBLIC)
        self.assertIsNone(self.lease(devices.Context(SITE, other, "boss@x")))

    def test_unbound_disabled_or_stale_before_the_computer_asks(self):
        binding = self.bind()
        service.connect(binding, PHONE, IPHONE, PUBLIC)
        documents.remove(documents.LINK, binding)
        self.assertIsNone(self.lease())
        binding = self.bind()
        session = service.connect(binding, PHONE, IPHONE, PUBLIC)["session"]
        frappe.db.set_value(documents.SESSION, session, "requested_at", devices.now() - timedelta(seconds=rules.CONNECT_SECONDS + 1))
        self.assertIsNone(self.lease())
        self.assertEqual(service.offer(session, PHONE)["status"], "failed")

    def test_the_reason_a_computer_gives_reaches_the_phone(self):
        session = service.connect(self.bind(), PHONE, IPHONE, PUBLIC)["session"]
        request = self.lease()
        requests.complete(self.context, {"request": request["id"], "handle": request["handle"], "ok": False, "code": "remote_off"})
        self.assertEqual(service.offer(session, PHONE), {"status": "failed", "reason": "remote_off"})

    def test_someone_else_controlling_is_not_kicked_but_the_same_person_is_replaced(self):
        binding, session = self.connected()
        theirs = self.bind(OTHER_PHONE, "staff@x")
        self.assertEqual(service.connect(theirs, OTHER_PHONE, IPHONE, PUBLIC), {"reason": "in_use"})
        frappe.session.user = "boss@x"
        self.assertIn("session", service.connect(binding, PHONE, IPHONE, PUBLIC))
        self.assertEqual(service.alive(session, PHONE), {"ok": False, "reason": "replaced"})

    def test_a_phone_that_slept_does_not_take_the_computer_back(self):
        first, session = self.connected()
        frappe.db.set_value(documents.SESSION, session, "alive_at", devices.now() - timedelta(seconds=rules.ALIVE_SECONDS + 60))
        second = self.bind(OTHER_PHONE)
        self.assertEqual(first, second)
        self.assertIn("session", service.connect(second, OTHER_PHONE, IPHONE, PUBLIC))
        self.assertEqual(service.alive(session, PHONE), {"ok": False, "reason": "replaced"})

    def test_everyone_with_an_account_may_use_it_and_a_disabled_one_may_not(self):
        binding, session = self.connected()
        service.connect(binding, PHONE, IPHONE, PUBLIC)
        fake.STATE.attrs["t.allowed"] = lambda user: False  # 不看产品的功能与角色（用户 12-27 定）
        self.assertEqual(access.declared(), {"remote": access.API})
        self.assertEqual(service.alive(session, PHONE)["ok"], False)  # 上面已被新的一次换下，不是因为权限
        self.assertIn("session", service.connect(binding, PHONE, IPHONE, PUBLIC))
        fake.STATE.users["boss@x"]["enabled"] = 0
        self.assertEqual(access.declared(), {})
        self.assertFalse(access.enabled("boss@x"))
        for call in (lambda: service.devices(), lambda: service.connect(binding, PHONE, IPHONE, PUBLIC), lambda: service.alive(session, PHONE)):
            with self.assertRaises(frappe.PermissionError):
                call()

    def test_the_computer_learns_which_connection_is_being_resumed(self):
        binding, session = self.connected()
        service.connect(binding, PHONE, IPHONE, PUBLIC, session)
        self.assertEqual(self.lease()["params"]["after"], session)  # 电脑上刚点了「断开」的那一次，由电脑拒接
        with self.assertRaises(rules.RemoteError):
            service.connect(binding, PHONE, IPHONE, PUBLIC, "../x")

    def test_the_monthly_limit_reaches_the_phone_and_a_silent_meter_does_not_block(self):
        binding = self.bind()
        with mock.patch.object(access, "relay_open", lambda: False):
            made = service.connect(binding, PHONE, IPHONE, PUBLIC)
        self.assertEqual((made["relay"]["url"], made["relay"]["open"]), ("https://relay.example", False))
        self.assertNotIn("open", self.lease()["params"]["relay"])
        frappe.conf["pearnly_remote_relay_usage_url"] = "https://relay.example/usage"
        kept = {}
        cache = types.SimpleNamespace(get_value=kept.get, set_value=lambda key, value, expires_in_sec: kept.update({key: value}))
        with mock.patch.object(frappe, "cache", cache, create=True), mock.patch.object(frappe, "logger", lambda *_a: types.SimpleNamespace(warning=lambda *_a: None), create=True):
            with mock.patch.object(access, "_usage", side_effect=TimeoutError):
                self.assertTrue(access.relay_open())
            kept.clear()
            with mock.patch.object(access, "_usage", return_value={"open": False}) as get:
                self.assertEqual((access.relay_open(), access.relay_open(), get.call_count), (False, False, 1))

    def test_the_phone_and_the_computer_get_a_pass_never_the_key(self):
        frappe.conf["pearnly_remote_relay_token"] = "master-key-of-the-relay"
        made = service.connect(self.bind(), PHONE, IPHONE, PUBLIC)
        given = [made["relay"]["token"], self.lease()["params"]["relay"]["token"]]
        self.assertEqual(given[0], given[1])
        self.assertTrue(given[0].startswith("p1."))
        self.assertNotIn("master-key", given[0])

    def test_no_relay_means_no_entry_and_no_connection(self):
        binding = self.bind()
        self.assertEqual(access.declared(), {"remote": access.API})
        frappe.conf.clear()
        self.assertEqual(access.declared(), {})
        self.assertEqual(service.connect(binding, PHONE, IPHONE, PUBLIC), {"reason": "unavailable"})


class RemoteOnly(Base):
    """没有写账权限的人：这台电脑只能远程控制（用户 12-27「有 CC 账号的人都能用」，主会话定服务端判死）。"""

    def setUp(self):
        super().setUp()
        fake.STATE.controllers[computers.DOCTYPE] = fake._Controller(channel_documents)
        fake.STATE.attrs["t.allowed"] = lambda user: user == "boss@x"
        frappe.session.user = "staff@x"
        self.request = types.SimpleNamespace(headers={}, cookies={})
        patcher = mock.patch.object(frappe, "request", self.request, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def join(self, key=OTHER_KEY):
        made = service.register(key, "STOCK-PC")
        self.assertEqual(made["status"], "created")
        self.request.headers = {machine.HEADER: made["token"]}
        machine._next("1.13.0")
        return made

    def scan(self, key=OTHER_KEY):
        return service.bind(service.redeem(service.ticket(key)["ticket"]), IPHONE)["computer"]

    def test_from_joining_to_the_picture(self):
        with self.assertRaises(frappe.ValidationError):
            service.ticket(OTHER_KEY)
        made = self.join()
        binding = self.scan()
        self.assertEqual([(row["name"], row["online"]) for row in service.devices()], [("STOCK-PC", True)])
        with mock.patch.object(access, "relay_open", lambda: self.assertEqual(machine._next("1.13.0"), {"request": None}) or True):
            session = service.connect(binding, PHONE, IPHONE, PUBLIC)["session"]
        self.assertEqual(machine._next("1.13.0"), {"request": None})  # 还没提交：电脑这时来取也取不到，不会取到一件查不着的
        frappe.db.commit()
        self.assertEqual(service.offer(session, PHONE)["status"], "waiting")
        asked = machine._next("1.13.0")["request"]
        self.assertEqual((asked["params"]["action"], asked["params"]["session"]), ("open", session))
        self.assertEqual(machine._next("1.13.0"), {"request": None})  # 只给一次
        self.assertFalse(computers.complete("PRC-" + "0" * 20, asked["id"], "x"))  # 别的电脑交不了
        self.assertEqual(machine.complete(asked["id"], '{"v":1}'), {"ok": True})
        self.assertEqual(service.offer(session, PHONE), {"status": "ready", "offer": '{"v":1}'})
        self.assertTrue(service.computer(OTHER_KEY)["own"])  # 页面据此看本机的密钥还在不在
        service.end(session, PHONE)
        frappe.db.commit()
        self.assertEqual(machine._next("1.13.0")["request"]["params"]["action"], "close")
        self.assertNotIn(made["token"], str(self.store.values) + str(fake.STATE.rows if hasattr(fake.STATE, "rows") else ""))

    def test_a_lost_key_is_made_up_for_and_the_phones_stay(self):
        old = self.join()
        binding = self.scan()
        new = self.join()  # 本机的密钥丢了，页面重新登记
        self.assertEqual((old["device"], [row["id"] for row in service.devices()]), (new["device"], [binding]))
        self.request.headers = {machine.HEADER: old["token"]}
        with self.assertRaises(frappe.AuthenticationError):
            machine._next("1.13.0")

    def test_after_a_restart_the_site_is_asked_only_once_it_surely_counts_the_computer_as_gone(self):
        import re
        root = pathlib.Path(__file__).resolve().parents[1]
        seconds = lambda path, pattern: int(re.search(pattern, (root / path).read_text(encoding="utf-8"), re.M).group(1).replace("_", ""))
        wait = seconds("frontend/assistant/src/components/remote/control.tsx", r"^const RESTART_SITE_MS = ([\d_]+);") / 1000
        online = [seconds(path, r"^ONLINE_SECONDS = (\d+)") for path in ("apps/pearnly_core/pearnly_core/cc_desktop/contracts.py", "apps/pearnly_cowork/pearnly_cowork/companion/credentials.py")]
        self.assertGreater(wait, max(*online, rules.SEEN_WRITE_SECONDS * 3) + 15)

    def test_closing_waits_longer_than_a_computer_that_cannot_reach_us(self):
        import re
        source = (pathlib.Path(__file__).resolve().parents[1] / "companion/src/companion/remote_control/line.py").read_text(encoding="utf-8")
        self.assertGreater(rules.CLOSE_SECONDS, 2 * float(re.search(r"^WAIT_MAX_SECONDS = ([0-9.]+)", source, re.M).group(1)))

    def test_it_can_never_get_any_other_work(self):
        made = self.join()
        from pearnly_core.cc_desktop import contracts as core
        self.assertIsNone(core.parse_token(made["token"]))  # 写账那条通道连形状都不认
        with self.assertRaises(frappe.AuthenticationError):
            devices.authenticate(made["token"])
        self.assertNotIn(made["device"], devices.peers())  # 派活、选电脑看的那份名单里没有
        self.assertEqual(frappe.get_all(channel_documents.DEVICE, filters={"name": made["device"]}), [])
        self.request.headers = {machine.HEADER: "pcc_" + "x" * 60}
        for call in (lambda: machine._next("1"), lambda: machine.complete("0" * 20, "x"), machine.leave):
            with self.assertRaises(frappe.AuthenticationError):
                call()

    def test_a_proper_registration_takes_over_without_scanning_again(self):
        self.join()
        binding = self.scan()
        session = service.connect(binding, PHONE, IPHONE, PUBLIC)["session"]
        frappe.session.user = "boss@x"
        proper = self.computer(OTHER_KEY)  # 能写账的人在这台上登录了 CC
        row = frappe.get_all(computers.DOCTYPE, fields=["name"])[0]
        frappe.db.set_value(computers.DOCTYPE, row.name, "last_seen_at", None)
        self.assertEqual(machine._next("1.13.0"), {"leave": True})
        self.assertEqual(frappe.get_all(computers.DOCTYPE), [])
        self.assertEqual((frappe.db.get_value(documents.LINK, binding, "device"), frappe.db.get_value(documents.SESSION, session, "device")), (proper, proper))
        with self.assertRaises(frappe.AuthenticationError):
            machine._next("1.13.0")
        frappe.session.user = "staff@x"
        self.assertEqual([row["id"] for row in service.devices()], [binding])
        self.assertEqual(service.bind(proper, IPHONE)["computer"], binding)  # 换过登记以后再扫：还是那一行，不多出一台
        self.assertEqual(len(service.devices()), 1)

    def test_merging_two_rows_keeps_the_connection_going(self):
        binding, session = self.connected()
        proper = self.computer(OTHER_KEY)
        kept = service.bind(proper, IPHONE)["computer"]
        computers.move(self.device, proper)
        self.assertEqual([row["id"] for row in service.devices()], [kept])
        self.assertTrue(service.alive(session, PHONE)["ok"])

    def test_when_the_registrant_loses_the_right_the_phones_come_back(self):
        binding = self.scan(KEY)
        fake.STATE.attrs["t.allowed"] = lambda user: False
        with self.assertRaises(frappe.ValidationError):
            service.computer(KEY)
        made = service.register(KEY, "OFFICE-PC")
        self.assertEqual(made["status"], "created")
        self.assertEqual(frappe.db.get_value(documents.LINK, binding, "device"), made["device"])

    def test_a_working_or_removed_computer_is_not_registered_again(self):
        self.assertEqual(service.register(KEY, "OFFICE-PC"), {"status": "ready"})
        self.assertFalse(service.computer(KEY)["own"])
        frappe.db.set_value(channel_documents.DEVICE, self.device, "retired_at", clock_now())
        self.assertEqual(service.register(KEY, "OFFICE-PC"), {"status": "removed"})


class DirectPieces(unittest.TestCase):
    def test_the_page_and_the_computer_agree_on_one_piece(self):
        # D-224：页面一段多大、哪句话算「前面还没写到」，两头不一致就传不上去或白白报失败
        root = pathlib.Path(__file__).resolve().parents[1]
        host = (root / "companion/remote-host/direct_files.rs").read_text(encoding="utf-8")
        link = (root / "frontend/assistant/src/lib/remote-link.ts").read_text(encoding="utf-8")
        moves = (root / "frontend/assistant/src/lib/remote-transfers.ts").read_text(encoding="utf-8")
        self.assertIn("pub const MAX_PIECE: u64 = 256 * 1024;", host)
        self.assertIn("const DIRECT_BIG = 256 * 1024;", link)
        for text in (host, moves):
            self.assertIn('"the partial file is too short"', text)
        self.assertIn('flying[0].at === 0 || rest <= whole', moves)  # 第一段、最后一段旁边不许有别的


class PowerCommand(unittest.TestCase):
    def test_success_is_said_only_when_the_program_ends_with_zero(self):
        # D-221：`start /wait … && echo` 不看程序的退出码，没做成手机也写成功
        page = (pathlib.Path(__file__).resolve().parents[1] / "frontend/assistant/src/lib/remote-link.ts").read_text(encoding="utf-8")
        line = next(line for line in page.splitlines() if line.startswith("const powerCommand"))
        self.assertIn("--power ${what} & if not errorlevel 1 if errorlevel 0 echo ${POWER_OK}", line)
        self.assertNotIn("&&", line)


class Telling(Base):
    def test_removing_tells_the_account_signed_in_on_that_computer_too(self):
        # D-219：手机上移除的是老板的账号，那台电脑的 CC 登的是员工：两边开着的页面都要收到
        frappe.session.user = "staff@x"
        service.computer(KEY)
        binding = self.bind()
        self.told.clear()
        service.remove(binding)
        self.assertEqual([k["user"] for _a, k in self.told], ["boss@x", "staff@x"])
        self.assertTrue(all(k["after_commit"] and a[1] == {"device": self.device} for a, k in self.told))
        sets = {key for key, value in self.store.values.items() if isinstance(value, set)}
        self.assertEqual(self.store.kept, {key: 24 * 3600 for key in sets})  # 每个都有期限：这个 Redis 不淘汰


class Ending(Base):
    def test_every_way_out_tells_the_computer(self):
        for leave, reason in ((lambda binding, session: service.end(session, PHONE), "ended"),
                              (lambda binding, session: service.disconnect_here(KEY), "ended"),
                              (lambda binding, session: service.unbind_here(KEY, binding), "removed"),
                              (lambda binding, session: service.disable_here(KEY), "removed"),
                              (lambda binding, session: service.remove(binding), "removed"),
                              (lambda binding, session: service.user_changed(types.SimpleNamespace(name="boss@x", enabled=0)), "removed")):
            binding, session = self.connected()
            leave(binding, session)
            self.closing(session)
            self.assertEqual(service.alive(session, PHONE), {"ok": False, "reason": reason})
            for name in frappe.get_all(channel_documents.REQUEST, pluck="name"):
                requests.drop(name)

    def test_signing_out_ends_what_that_sign_in_opened(self):
        who = {"target": ""}
        package = types.ModuleType("pearnly_core.assistant")
        package.push = types.SimpleNamespace(signed_out_user=lambda: who["target"])
        with mock.patch.dict(sys.modules, {"pearnly_core.assistant": package}):
            frappe.session.sid = "sid-one"
            binding, session = self.connected()
            frappe.session.sid = "sid-two"
            service.signed_out()  # 同一个人在别的设备上退出：不动
            self.assertTrue(service.alive(session, PHONE)["ok"])
            frappe.session.sid = "sid-one"
            service.signed_out()
            self.closing(session)
            self.assertEqual(service.alive(session, PHONE), {"ok": False, "reason": "ended"})
            for name in frappe.get_all(channel_documents.REQUEST, pluck="name"):
                requests.drop(name)
            session = service.connect(binding, PHONE, IPHONE, PUBLIC)["session"]
            frappe.session.user, frappe.session.sid, who["target"] = "admin@x", "sid-admin", "boss@x"
            service.signed_out()  # 管理员替他登出：他的全部断开
            self.assertEqual(frappe.db.get_value(documents.SESSION, session, "end_reason"), "signed_out")

            frappe.session.user, frappe.session.sid = "boss@x", "sid-one"
            session = service.connect(binding, PHONE, IPHONE, PUBLIC)["session"]
            frappe.session.user, frappe.session.sid = "admin@x", "sid-admin"
            for error, raised in ((RuntimeError, False), (frappe.QueryDeadlockError, True)):
                # 正在存那个人的账号：没断成只退回这几步，不提交也不退回外面的；数据库整笔退回了的要让外面知道
                with mock.patch.object(service, "_close", side_effect=error("x")), mock.patch.object(frappe.db, "commit") as commit, \
                        mock.patch.object(frappe.db, "rollback") as rollback, mock.patch.object(frappe, "log_error", create=True):
                    if raised:
                        self.assertRaises(error, service.signed_out)
                        rollback.assert_not_called()
                    else:
                        service.signed_out()
                        rollback.assert_called_once_with(save_point="sign_out_others")
                    commit.assert_not_called()

    def test_a_sign_in_ended_elsewhere_ends_its_connection_too(self):
        # 退出其他设备、身份服务通知、换绑 LINE：都不经退出登录
        frappe.session.sid = "sid-lost-phone"
        _binding, session = self.connected()
        service.logins_ended(["sid-other", None, ""])
        self.assertTrue(service.alive(session, PHONE)["ok"])
        service.logins_ended(["sid-lost-phone"], inside=True)
        self.closing(session)
        self.assertEqual(service.alive(session, PHONE), {"ok": False, "reason": "ended"})

    def test_a_disabled_account_loses_its_phones(self):
        self.bind()
        service.user_changed(types.SimpleNamespace(name="boss@x", enabled=1))
        self.assertEqual(len(service.devices()), 1)
        service.user_changed(types.SimpleNamespace(name="boss@x", enabled=0))
        self.assertEqual(service.devices(), [])

    def test_file_changes_are_noted_by_the_connected_phone_only(self):
        _binding, session = self.connected()
        service.note(session, PHONE, "delete", "C:\\temp\\a.txt")
        self.assertIn("delete C:\\temp\\a.txt", frappe.db.get_value(documents.SESSION, session, "actions"))
        with self.assertRaises(frappe.PermissionError):
            service.note(session, OTHER_PHONE, "delete", "C:\\b")
        with self.assertRaises(rules.RemoteError):
            service.note(session, PHONE, "read", "C:\\b")

    def test_power_and_the_return_after_a_restart_are_on_record(self):
        _binding, session = self.connected()
        for action in ("restart", "resumed"):
            service.note(session, PHONE, action, "OFFICE-PC")
        self.assertEqual([line.split(" ", 2)[2] for line in frappe.db.get_value(documents.SESSION, session, "actions").splitlines()],
                         ["restart OFFICE-PC", "resumed OFFICE-PC"])
        for phone, action in ((OTHER_PHONE, "restart"), (PHONE, "format")):  # 别的手机、不认的动作
            with self.assertRaises((frappe.PermissionError, rules.RemoteError)):
                service.note(session, phone, action, "OFFICE-PC")
        service.unbind_here(KEY, _binding)
        with self.assertRaises(frappe.PermissionError):  # 解绑以后记不下，手机就不会执行
            service.note(session, PHONE, "restart", "OFFICE-PC")

    def test_records_are_kept_ninety_days(self):
        _binding, session = self.connected()
        service.sweep()
        self.assertTrue(frappe.db.get_value(documents.SESSION, session, "name"))
        frappe.db.set_value(documents.SESSION, session, "requested_at", devices.now() - timedelta(days=rules.KEEP_DAYS + 1))
        service.sweep()
        self.assertFalse(frappe.db.get_value(documents.SESSION, session, "name"))


class Rules(unittest.TestCase):
    def test_phone_names(self):
        android = "Mozilla/5.0 (Linux; Android 15; SM-A146P Build/AP3A) AppleWebKit/537.36 Mobile"
        reduced = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 Mobile"
        mac = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
        self.assertEqual([rules.phone_label(value) for value in (mac, mac.replace("Macintosh; Intel Mac OS X 10_15_7", "Windows NT 10.0; Win64; x64") + " Edg/143.0.0.0", "curl/8")],
                         ["Mac · Chrome", "Windows · Edge", ""])
        self.assertEqual(rules.phone_label("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) QtWebEngine/6.11.1 Chrome/140.0.0.0 Safari/537.36"), "Windows · CC")
        self.assertEqual([rules.phone_label(value) for value in (IPHONE, android, reduced, "", None)],
                         ["iPhone", "SM-A146P", "Android", "", ""])

    def test_keys_and_actions(self):
        for bad in ("", None, "x", base64.b64encode(b"\x02" + b"k" * 64).decode()):
            with self.assertRaises(rules.RemoteError):
                rules.public_key(bad)
        self.assertEqual(rules.phone_digest(SITE, "short"), "")
        text = ""
        for index in range(rules.MAX_ACTIONS + 5):
            text = rules.add_action(text, "delete", f"C:\\{index}", devices.now())
        self.assertEqual(len(text.splitlines()), rules.MAX_ACTIONS)
        self.assertFalse(tickets.valid("rcb_short"))


if __name__ == "__main__":
    unittest.main()
