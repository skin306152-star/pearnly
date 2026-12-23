"""Zero-IO account boundary tests. HTTP and Frappe persistence are replaced."""
import unittest
import uuid
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from pearnly_control.account import member_api, member_provider, member_service as service
from pearnly_control.billing_auth import tenant_token


class TestMembers(unittest.TestCase):
    def setUp(self):
        self.native = MagicMock()
        self.native.conf = {
            "pearnly_billing_only": True, "pearnly_billing_scoped_tokens": True,
            "pearnly_billing_token": "unit-test-root-only",
            "pearnly_member_identity_ownership_key": "x" * 48,
            "pearnly_member_identity_issuer": "http://keycloak:8080/realms/pearnly-business",
        }
        self.headers = {"X-Pearnly-Billing-Product": "erp",
            "X-Pearnly-Billing-Token": tenant_token("unit-test-root-only", "tenant-a", "erp")}
        self.native.get_request_header.side_effect = self.headers.get
        self.native.db.get_value.return_value = "active"
        for module in (service, member_api, member_provider):
            p = patch.object(module, "frappe", self.native)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(service, "MemberProvider")
        self.provider = p.start().return_value
        self.addCleanup(p.stop)
        self.provider.create.return_value = "member-subject"
        self.provider.realm = "pearnly-business"  # 建号记在登记上的池名
        self.ledger = {}

    def install_db(self, member=None):
        self.member = member
        self.native.db.exists.return_value = None  # 同池里没有别人用这个名字
        self.native.utils.time_diff_in_seconds.return_value = 5  # 刚登记的

        def value(doctype, key, fields=None, **kwargs):
            if doctype == "Pearnly Tenant":
                return "active"
            if doctype == service.IDENTITY:
                return getattr(self.member, fields) if self.member and isinstance(fields, str) else self.member
            if doctype == service.OPERATION:
                row = self.ledger.get(key) if isinstance(key, str) else next((row for row in self.ledger.values()
                    if row.status == key.get("status") and row.member == key.get("member")), None)
                return getattr(row, fields) if row and isinstance(fields, str) else row

        def insert(values):
            row = SimpleNamespace(creation=1000, **values)
            if values["doctype"] == service.OPERATION:
                self.ledger[row.name] = row
            else:
                self.member = row
            return row

        def set_value(doctype, name, field, value, **kwargs):
            setattr(self.member if doctype == service.IDENTITY else self.ledger[name], field, value)

        self.native.db.get_value.side_effect = value
        self.native.db.set_value.side_effect = set_value
        self.native.get_all.side_effect = lambda doctype, filters, **kwargs: [
            key for key, row in self.ledger.items() if all(getattr(row, field) == val for field, val in filters.items())]
        p = patch.object(service, "_insert", side_effect=insert)
        p.start()
        self.addCleanup(p.stop)

    def member_row(self):
        # realm 为空：改动前写入的老登记（按产品默认的池）。
        return SimpleNamespace(tenant="tenant-a", product="erp", email="employee@example.test",
            username="Employee42", subject="member-subject", create_request_hash="wrong-test-fingerprint",
            realm=None)

    def test_scoped_active_erp_auth(self):
        self.assertEqual(service.authorize("tenant-a"), ("tenant-a", "erp"))
        self.native.db.get_value.assert_called_with("Pearnly Tenant", "tenant-a", "status", for_update=True)

    def test_wrong_scope_cross_tenant_root_secret_and_inactive_denied(self):
        cases = [
            ("tenant-b", "erp", self.headers["X-Pearnly-Billing-Token"]),
            ("tenant-a", "dms", tenant_token("unit-test-root-only", "tenant-a", "dms")),
            ("tenant-a", "erp", "unit-test-root-only"),
        ]
        for tenant, product, token in cases:
            self.headers.update({"X-Pearnly-Billing-Product": product, "X-Pearnly-Billing-Token": token})
            with self.assertRaises(member_provider.MemberError):
                service.authorize(tenant)
        self.headers.update({"X-Pearnly-Billing-Product": "erp",
            "X-Pearnly-Billing-Token": tenant_token("unit-test-root-only", "tenant-a", "erp")})
        self.native.db.get_value.return_value = "suspended"
        with self.assertRaises(member_provider.MemberError):
            service.authorize("tenant-a")

    def test_non_private_or_unscoped_rejected(self):
        for field in ("pearnly_billing_only", "pearnly_billing_scoped_tokens"):
            self.native.conf[field] = False
            with self.assertRaises(member_provider.MemberError):
                service.authorize("tenant-a")
            self.native.conf[field] = True

    def test_create_sends_the_first_and_last_name_to_the_provider(self):
        # 员工的名 / 姓（用户 10-30）建到身份服务；没给的老站点沿用用户名（provider 里回落）
        self.install_db()
        service.create("tenant-a", "employee@example.test", "Employee42", "secret-a", first_name=" Somchai ", last_name="Jaidee")
        kwargs = self.provider.create.call_args.kwargs
        self.assertEqual((kwargs["first_name"], kwargs["last_name"]), ("Somchai", "Jaidee"))

    def test_create_recovery_preserves_username_and_never_resets_password(self):
        self.install_db()
        result = service.create("tenant-a", "employee@example.test", "Employee42", "secret-a")
        self.assertEqual(result["subject"], "member-subject")
        self.assertEqual(self.provider.create.call_args.kwargs["username"], "Employee42")
        replay = service.create("tenant-a", "employee@example.test", "Employee42", "secret-a")
        self.assertEqual(replay, result)
        self.provider.create.assert_called_once()
        self.provider.reset_password.assert_not_called()

    def test_create_timeout_cannot_silently_change_password(self):
        self.install_db()
        self.provider.create.side_effect = member_provider.MemberError("unavailable")
        with self.assertRaises(member_provider.MemberError):
            service.create("tenant-a", "employee@example.test", "Employee42", "secret-a")
        self.assertFalse(self.member.subject)
        self.native.db.commit.assert_called()
        with self.assertRaisesRegex(member_provider.MemberError, "conflict"):
            service.create("tenant-a", "employee@example.test", "Employee42", "secret-b")
        self.provider.create.side_effect = None
        result = service.create("tenant-a", "employee@example.test", "Employee42", "secret-a")
        self.assertEqual(result["subject"], "member-subject")

    def test_tampered_mapping_and_username_conflict_before_external_write(self):
        self.install_db(self.member_row())
        with self.assertRaises(member_provider.MemberError):
            service.create("tenant-a", "employee@example.test", "SomeoneElse", "secret")
        self.member.tenant = "tenant-b"
        with self.assertRaises(member_provider.MemberError):
            service.create("tenant-a", "employee@example.test", "Employee42", "secret")
        self.provider.create.assert_not_called()

    def test_existing_other_owner_and_forged_subject_rejected(self):
        row = {"id": "owner-subject", "email": "employee@example.test", "username": "Employee42"}
        with self.assertRaises(member_provider.MemberError):
            member_provider.MemberProvider.verify(row, email=row["email"], username=row["username"], owner="signed")
        row["attributes"] = {"pearnly_member_owner": ["signed"]}
        with self.assertRaises(member_provider.MemberError):
            member_provider.MemberProvider.verify(row, email=row["email"], username=row["username"], owner="signed", subject="forged")
        self.assertEqual(member_provider.MemberProvider.verify(row,
            email=row["email"], username=row["username"], owner="signed"), "owner-subject")

    def test_reset_intent_before_external_write_and_duplicate_noop(self):
        self.install_db(self.member_row())
        self.provider.reset_password.side_effect = lambda *args, **kwargs: self.native.db.commit.assert_called()
        arguments = ("tenant-a", "employee@example.test", "secret", "a" * 32)
        service.reset_password(*arguments)
        service.reset_password(*arguments)
        self.provider.reset_password.assert_called_once()
        self.assertEqual(next(iter(self.ledger.values())).status, "done")
        self.assertNotIn("secret", str(vars(next(iter(self.ledger.values())))))

    def test_lost_reset_response_blocks_new_password_and_recovers_same(self):
        self.install_db(self.member_row())
        self.provider.reset_password.side_effect = member_provider.MemberError("unavailable")
        with self.assertRaises(member_provider.MemberError):
            service.reset_password("tenant-a", "employee@example.test", "secret", "a" * 32)
        with self.assertRaisesRegex(member_provider.MemberError, "reset_pending"):
            service.reset_password("tenant-a", "employee@example.test", "new-secret", "b" * 32)
        self.provider.reset_password.side_effect = None
        service.reset_password("tenant-a", "employee@example.test", "secret", "c" * 32)
        self.assertTrue(all(row.status == "done" for row in self.ledger.values()))
        self.provider.reset_password.assert_called_with("member-subject", "secret",
            email="employee@example.test", username="Employee42",
            owner=service._digest("member-owner-v1", "tenant-a", "erp", "employee@example.test", "employee42"))

    def test_request_id_cannot_be_reused_with_other_password(self):
        self.install_db(self.member_row())
        service.reset_password("tenant-a", "employee@example.test", "secret", "a" * 32)
        with self.assertRaisesRegex(member_provider.MemberError, "conflict"):
            service.reset_password("tenant-a", "employee@example.test", "different", "a" * 32)

    def test_unknown_email_cannot_reset_owner_identity(self):
        self.install_db()
        with self.assertRaisesRegex(member_provider.MemberError, "not_permitted"):
            service.reset_password("tenant-a", "owner@example.test", "secret", "a" * 32)
        self.provider.reset_password.assert_not_called()

    def test_rpc_does_not_expose_exception_or_credentials(self):
        with patch.object(service, "execute", side_effect=RuntimeError("PRIVATE password details")):
            self.assertEqual(member_api.execute(password="secret"), {"ok": False, "error": "unavailable"})
        self.native.log_error.assert_not_called()
        self.native.db.rollback.assert_called_once()


LINE = "U" + "a" * 32


CHANNEL = "2010411313"
ALIAS = "line-2010411313"


LINE_B = "U" + "b" * 32
BUSINESS = "https://auth.example.test/realms/pearnly-business"


def _line_link_sql(rows, query, values=(), as_dict=False):
    """替身 `frappe.db.sql`：命名锁、放锁，以及 member_service 里两句 LINE 关联的加锁读（读到最新的行）。"""
    text = " ".join(query.split()).lower()
    if "get_lock" in text or "release_all_locks" in text:
        return [[1]]
    assert "from `tabpearnly line login link`" in text and text.endswith("for update"), query
    fields = ("realm", "alias", "line_user_id") if len(values) == 3 else ("tenant", "product", "subject", "alias")
    hits = [row for row in rows if all(row.get(field) == value for field, value in zip(fields, values))]
    if len(values) == 3:
        return [[row["name"]] for row in hits[:1]]
    return [SimpleNamespace(line_user_id=row["line_user_id"], realm=row.get("realm")) for row in hits]


class TestLineLinks(unittest.TestCase):
    """LINE 登录登记：只替本租户登记过的身份登记；每个 LINE 在每个池一个专用身份，按池计数释放。"""

    def setUp(self):
        self.native = MagicMock()
        self.native.conf = {"pearnly_billing_only": True, "pearnly_billing_scoped_tokens": True,
                            "pearnly_billing_token": "unit-test-root-only",
                            "pearnly_member_identity_ownership_key": "k" * 48}
        self.headers = {}
        self.native.get_request_header.side_effect = lambda name: self.headers.get(name)
        self.owners = {("tenant-a", "owner-subject"), ("tenant-b", "owner-subject")}
        self.members = {("tenant-a", "member-subject")}
        self.links = {}
        # 另一连接刚提交、本事务的读视图里看不到的关联行（普通读看不到、加锁读看得到）；提交 / 回滚后新事务看得到。
        self.hidden = set()
        self.committed = {}
        self.log = []
        self.on_lock = None  # 拿命名锁那一刻另一路要做的事（只做一次）
        self.lock_result = 1

        def matches(row, filters):
            return all(getattr(row, key, None) == value for key, value in filters.items())

        def visible():
            return {key: row for key, row in self.links.items() if key not in self.hidden}

        def sql(query, values=(), as_dict=False):
            if "get_lock" in query:
                self.log.append("get_lock")
                hook, self.on_lock = self.on_lock, None
                if hook:
                    hook()
                return [[self.lock_result]]
            if "release_all_locks" in query:
                self.log.append("release_all_locks")
                return [[1]]
            self.log.append("locked-read")
            return _line_link_sql([vars(row) for row in self.links.values()], query, values, as_dict)

        def commit():
            self.log.append("commit")
            self.committed = {key: SimpleNamespace(**vars(row)) for key, row in self.links.items()}
            self.hidden.clear()

        def rollback():
            self.log.append("rollback")
            self.links = {key: SimpleNamespace(**vars(row)) for key, row in self.committed.items()}
            self.hidden.clear()

        def exists(doctype, filters=None):
            if doctype == service.LINE_LINK:
                return any(matches(row, filters) for row in visible().values())
            if isinstance(filters, dict):
                pool = self.owners if doctype == service.TENANT_IDENTITY else self.members
                return any(matches(SimpleNamespace(tenant=t, subject=s), filters) for t, s in pool)
            return False

        def get_value(doctype, name, fields=None, **kwargs):
            if doctype == "Pearnly Tenant":
                return "active"
            if doctype == service.LINE_LINK:
                self.log.append("locked-get" if kwargs.get("for_update") else "plain-get")
                row = (self.links if kwargs.get("for_update") else visible()).get(name)
                return SimpleNamespace(**vars(row)) if row else None  # 与 Frappe 一样给副本

        def get_all(doctype, filters=None, fields=None, **kwargs):
            return [row for row in visible().values() if matches(row, filters or {})]

        def delete(doctype, filters):
            self.log.append("delete")
            for key in [k for k, row in self.links.items() if matches(row, filters)]:
                del self.links[key]

        def set_value(doctype, name, values, *args, **kwargs):
            for field, value in values.items():
                setattr(self.links[name], field, value)

        def insert(values):
            self.links[values["name"]] = SimpleNamespace(**values)

        self.native.db.sql.side_effect = sql
        self.native.db.commit.side_effect = commit
        self.native.db.rollback.side_effect = rollback
        self.native.db.exists.side_effect = exists
        self.native.db.get_value.side_effect = get_value
        self.native.get_all.side_effect = get_all
        self.native.db.delete.side_effect = delete
        self.native.db.set_value.side_effect = set_value
        for module in (service, member_api, member_provider):
            p = patch.object(module, "frappe", self.native)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(service, "_insert", side_effect=insert)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(service, "realm_prefix", side_effect=lambda realm: "prefix-of-" + realm)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(service, "MemberProvider")
        self.provider_class = p.start()
        self.addCleanup(p.stop)
        self.provider = self.provider_class.return_value
        self.provider.realm = "pearnly-business"
        self.provider.unlink_line.side_effect = lambda *args: self.log.append("kc-unlink")
        self.provider.release_line_person.side_effect = lambda *args: self.log.append("kc-release")

    def scope(self, product, tenant="tenant-a"):
        self.headers.update({"X-Pearnly-Billing-Product": product,
                             "X-Pearnly-Billing-Token": tenant_token("unit-test-root-only", tenant, product)})

    def link(self, subject, line=LINE, tenant="tenant-a", product="erp", channel=CHANNEL, issuer=""):
        self.scope(product, tenant)
        return service.execute(tenant, "link-line", None, None, subject=subject, line_user_id=line,
                               login_channel=channel, issuer=issuer)

    def unlink(self, subject, tenant="tenant-a", product="erp"):
        self.scope(product, tenant)
        return service.execute(tenant, "unlink-line", None, None, subject=subject, login_channel=CHANNEL)

    def owner_of(self, line):
        return service._digest("line-person-v1", "pearnly-business", ALIAS, line)

    def test_link_puts_the_line_on_its_person_not_on_the_tenant_account(self):
        for product, subject in (("erp", "owner-subject"), ("dms", "member-subject")):
            self.assertEqual(self.link(subject, product=product), {"subject": subject})
            self.provider_class.assert_called_with(product, issuer="")
            self.provider.ensure_line_person.assert_called_with(ALIAS, LINE, self.owner_of(LINE),
                                                                service._old_direct_link)
            # 租户账号自己不再挂 LINE（改造前可能挂着）。
            self.provider.unlink_line.assert_called_with(subject, ALIAS)
        self.assertEqual({row.realm for row in self.links.values()}, {"pearnly-business"})
        self.assertEqual(len(self.links), 2)
        self.provider.release_line_person.assert_not_called()

    def test_site_issuer_picks_the_pool(self):
        # testcowork：Cowork 产品却签到业务池，关联要写进业务池。
        self.link("owner-subject", product="cowork", issuer=BUSINESS)
        self.provider_class.assert_called_with("cowork", issuer=BUSINESS)

    def test_same_line_on_two_tenants_keeps_its_person_until_the_last_unbind(self):
        self.link("owner-subject", tenant="tenant-a")
        self.link("owner-subject", tenant="tenant-b")
        self.unlink("owner-subject", tenant="tenant-a")
        self.provider.release_line_person.assert_not_called()
        self.unlink("owner-subject", tenant="tenant-b")
        self.provider.release_line_person.assert_called_once_with(self.owner_of(LINE))
        self.provider_class.assert_called_with(prefix="prefix-of-pearnly-business")
        self.assertEqual(self.links, {})

    def test_rebinding_another_line_releases_the_old_person(self):
        self.link("owner-subject")
        self.link("owner-subject", line=LINE_B)
        self.provider.release_line_person.assert_called_once_with(self.owner_of(LINE))
        self.assertEqual([row.line_user_id for row in self.links.values()], [LINE_B])
        # 同一个 LINE 再登记一次：幂等，不释放。
        self.link("owner-subject", line=LINE_B)
        self.provider.release_line_person.assert_called_once()

    def test_only_platform_registered_accounts_count_as_old_direct_links(self):
        self.assertTrue(service._old_direct_link("owner-subject"))
        self.assertTrue(service._old_direct_link("member-subject"))
        self.assertFalse(service._old_direct_link("someone-else"))

    def test_unregistered_subject_bad_line_or_channel_rejected(self):
        for subject, line, channel in (("stranger", LINE, CHANNEL), ("owner-subject", "not-a-line-id", CHANNEL),
                                       ("owner-subject", "U" + "A" * 32, CHANNEL), ("owner-subject", LINE, "abc"),
                                       ("owner-subject", LINE, "")):
            with self.assertRaises(member_provider.MemberError):
                self.link(subject, line, channel=channel)
        with self.assertRaises(member_provider.MemberError):
            self.link("member-subject", tenant="tenant-b")
        self.provider.ensure_line_person.assert_not_called()
        self.assertEqual(self.links, {})

    def test_lock_timeout_is_unavailable(self):
        self.lock_result = 0
        with self.assertRaises(member_provider.MemberError) as raised:
            self.link("owner-subject")
        self.assertEqual(raised.exception.code, "unavailable")

    def test_dms_scope_can_link_but_never_create_or_reset(self):
        self.scope("dms")
        for action in ("create", "reset-password"):
            with self.assertRaises(member_provider.MemberError):
                service.execute("tenant-a", action, "x@example.test", "secret", "User1", "a" * 32)
        self.provider.create.assert_not_called()
        self.provider.reset_password.assert_not_called()

    def rpc(self, action, subject="owner-subject", tenant="tenant-a", line=LINE):
        """走账号入口：成功提交、出错回滚，最后放命名锁。"""
        self.scope("erp", tenant)
        return member_api.execute(tenant, action, None, None, subject=subject, line_user_id=line,
                                  login_channel=CHANNEL)

    def bound_elsewhere(self, tenant="tenant-b", line=LINE):
        """另一个租户在这边拿到命名锁之前刚把同一个 LINE 绑上并提交：这边事务的读视图里看不到。"""
        key = service._link_key(tenant, "erp", "owner-subject", ALIAS)
        self.links[key] = SimpleNamespace(name=key, tenant=tenant, product="erp", subject="owner-subject",
                                          alias=ALIAS, line_user_id=line, realm="pearnly-business")
        self.hidden.add(key)
        return key

    def test_unlink_keeps_the_person_another_tenant_just_bound(self):
        # B8：解绑判「池里还有没有站点绑着这个 LINE」用加锁读，看得到别的租户刚提交的绑定，不删对方的专用身份。
        self.assertTrue(self.rpc("link-line")["ok"])
        self.log.clear()
        self.on_lock = self.bound_elsewhere
        self.assertEqual(self.rpc("unlink-line"), {"ok": True, "subject": "owner-subject"})
        self.provider.release_line_person.assert_not_called()
        self.assertEqual([row.tenant for row in self.links.values()], ["tenant-b"])

    def test_rebind_keeps_the_old_person_another_tenant_just_bound(self):
        # 改绑到别的 LINE 时释放旧 LINE 同样按加锁读判；旧绑定也在拿到命名锁之后加锁读。
        self.assertTrue(self.rpc("link-line")["ok"])
        self.log.clear()
        self.on_lock = self.bound_elsewhere
        self.assertTrue(self.rpc("link-line", line=LINE_B)["ok"])
        self.provider.release_line_person.assert_not_called()
        self.assertIn("locked-get", self.log)
        self.assertLess(self.log.index("get_lock"), self.log.index("locked-get"))
        self.assertEqual(sorted(row.line_user_id for row in self.links.values()), [LINE, LINE_B])

    def test_unlink_order_locks_before_rows_and_external_before_commit(self):
        # 命名锁 → 加锁读本站关联 → 库内删 → 身份服务摘关联 / 删专用身份 → 提交 → 放锁（提交不放命名锁）。
        self.assertTrue(self.rpc("link-line")["ok"])
        self.log.clear()
        self.assertTrue(self.rpc("unlink-line")["ok"])
        self.assertEqual(self.log, ["get_lock", "locked-read", "delete", "kc-unlink", "locked-read", "kc-release",
                                    "commit", "release_all_locks"])

    def test_keycloak_failure_rolls_back_and_the_retry_finishes(self):
        # 身份服务失败：整笔回滚，关联行还在（站点留待对账重发），重发照行补删；放锁在回滚之后。
        self.assertTrue(self.rpc("link-line")["ok"])
        self.log.clear()
        self.provider.release_line_person.side_effect = member_provider.MemberError("unavailable")
        self.assertEqual(self.rpc("unlink-line"), {"ok": False, "error": "unavailable"})
        self.assertEqual(self.log[-2:], ["rollback", "release_all_locks"])
        self.assertEqual([row.tenant for row in self.links.values()], ["tenant-a"])
        self.provider.release_line_person.side_effect = None
        self.provider.release_line_person.reset_mock()
        self.assertTrue(self.rpc("unlink-line")["ok"])
        self.provider.release_line_person.assert_called_once_with(self.owner_of(LINE))
        self.assertEqual(self.links, {})

    def own_row_not_in_view(self):
        """本站这一行在这笔事务的读视图里看不到（读视图早于租户行锁时别的请求刚写的），加锁读看得到。"""
        self.hidden.add(service._link_key("tenant-a", "erp", "owner-subject", ALIAS))

    def test_link_with_a_previous_outside_the_locks_asks_to_retry(self):
        # 加锁重读出的旧绑定不在已拿的命名锁里：不在锁着行之后补拿，回 unavailable，没写库、没调身份服务；重发照常改绑。
        self.assertTrue(self.rpc("link-line")["ok"])
        self.provider.ensure_line_person.reset_mock()
        self.own_row_not_in_view()
        self.log.clear()
        self.assertEqual(self.rpc("link-line", line=LINE_B), {"ok": False, "error": "unavailable"})
        self.provider.ensure_line_person.assert_not_called()
        self.assertEqual(self.log, ["plain-get", "get_lock", "locked-get", "rollback", "release_all_locks"])
        self.assertTrue(self.rpc("link-line", line=LINE_B)["ok"])
        self.provider.release_line_person.assert_called_once_with(self.owner_of(LINE))
        self.assertEqual([row.line_user_id for row in self.links.values()], [LINE_B])

    def test_unlink_with_a_row_outside_the_locks_asks_to_retry(self):
        # 同上，解绑：加锁重读多出来的 LINE 回 unavailable，不删行、不摘关联；重发照常解绑。
        self.assertTrue(self.rpc("link-line")["ok"])
        self.own_row_not_in_view()
        self.log.clear()
        self.assertEqual(self.rpc("unlink-line"), {"ok": False, "error": "unavailable"})
        self.assertEqual(self.log, ["locked-read", "rollback", "release_all_locks"])
        self.assertTrue(self.rpc("unlink-line")["ok"])
        self.provider.release_line_person.assert_called_once_with(self.owner_of(LINE))
        self.assertEqual(self.links, {})

    def test_unlink_is_scoped_too(self):
        self.assertEqual(self.unlink("member-subject"), {"subject": "member-subject"})
        self.provider.unlink_line.assert_called_once_with("member-subject", ALIAS)
        with self.assertRaises(member_provider.MemberError):
            self.unlink("stranger")

    def test_register_owner_is_idempotent_and_validated(self):
        with patch.object(service, "_insert") as insert:
            self.native.db.exists.side_effect = [False, True]
            service.register_owner("tenant-a", "owner-subject")
            service.register_owner("tenant-a", "owner-subject")
            insert.assert_called_once()
            self.assertEqual(insert.call_args[0][0]["role"], "owner")
            with self.assertRaises(member_provider.MemberError):
                service.register_owner("tenant-a", "../admin")


class FakeKeycloak:
    """够用的内存 Keycloak：用户、联合身份（LINE 关联）。"""

    def __init__(self):
        self.users, self.links, self.calls = {}, {}, []

    def __call__(self, method, path, params=None, json=None, **kwargs):
        self.calls.append((method, path))
        parts = path.strip("/").split("/")

        def reply(status, body=None):
            return SimpleNamespace(status_code=status, json=lambda: body)

        if path == "/users" and method == "GET":
            if "idpAlias" in params:
                return reply(200, [{"id": uid} for uid, links in self.links.items()
                                   if links.get(params["idpAlias"]) == params["idpUserId"]])
            field, value = next((k, v) for k, v in params.items() if k != "exact")
            return reply(200, [u for u in self.users.values() if u.get(field) == value])
        if path == "/users" and method == "POST":
            if any(u["username"] == json["username"] for u in self.users.values()):
                return reply(409)
            uid = "kc-%d" % (len(self.users) + 1)
            self.users[uid] = {"id": uid, **json}
            self.links[uid] = {}
            return reply(201)
        uid = parts[1]
        if uid not in self.users:
            return reply(404)
        if len(parts) == 2 and method == "GET":
            return reply(200, self.users[uid])
        if len(parts) == 2 and method == "DELETE":
            del self.users[uid], self.links[uid]
            return reply(204)
        if parts[2:] == ["reset-password"] and method == "PUT":
            self.users[uid]["credentials"] = [json]
            return reply(204)
        if parts[2:] == ["federated-identity"] and method == "GET":
            return reply(200, [{"identityProvider": a, "userId": l} for a, l in self.links[uid].items()])
        alias = parts[3]
        if method == "POST":
            if alias in self.links[uid]:
                return reply(409)
            self.links[uid][alias] = json["userId"]
            return reply(204)
        if method == "DELETE":
            return reply(204 if self.links[uid].pop(alias, None) else 404)


COWORK = "https://auth.example.test/realms/pearnly-cowork"


LINE_LINK_DOCTYPE = service.LINE_LINK


class UniqueValidationError(Exception):
    pass


class FakeDb:
    """够用的内存表：成员登记、操作台账、租户状态（字段按 Frappe 的 get_value / get_all 取）。"""

    def __init__(self):
        self.tables = defaultdict(dict)
        self.tenants = {"tenant-a": "active", "tenant-b": "active"}
        self.clock = 1000

    @staticmethod
    def _matches(row, filters):
        return all(row.get(key) == value for key, value in (filters or {}).items())

    @staticmethod
    def _pick(row, fields):
        return SimpleNamespace(**{field: row.get(field) for field in fields})

    def insert(self, values):
        if values["doctype"] == service.IDENTITY:  # 登记表的联合唯一：同一个池里用户名 / 邮箱不分大小写唯一
            for row in self.tables[service.IDENTITY].values():
                for field in ("username", "email"):
                    if row["realm"] and row["realm"] == values["realm"] and row[field].lower() == values[field].lower():
                        raise UniqueValidationError(f"Duplicate entry for key 'unique_realm_{field}'")
        self.tables[values["doctype"]][values["name"]] = {"creation": self.clock, **values}

    def exists(self, doctype, filters):
        return next((name for name, row in self.tables[doctype].items() if all(
            str(row.get(key) or "").lower() == str(value or "").lower() for key, value in filters.items())), None)

    def get_value(self, doctype, name, fields=None, as_dict=False, for_update=False):
        if doctype == "Pearnly Tenant":
            return self.tenants.get(name)
        table = self.tables[doctype]
        row = table.get(name) if isinstance(name, str) else next(
            (row for row in table.values() if self._matches(row, name)), None)
        if row is None:
            return None
        return row.get(fields) if isinstance(fields, str) else self._pick(row, fields)

    def set_value(self, doctype, name, field, value=None, **kwargs):
        values = field if isinstance(field, dict) else {field: value}
        if doctype == "Pearnly Tenant":
            self.tenants[name] = values["status"]
            return
        self.tables[doctype][name].update(values)

    def get_all(self, doctype, filters=None, fields=None, pluck=None, order_by=None, **kwargs):
        rows = [row for _name, row in sorted(self.tables[doctype].items()) if self._matches(row, filters)]
        return [row[pluck] for row in rows] if pluck else [self._pick(row, fields) for row in rows]

    def delete(self, doctype, filters=None):
        table = self.tables[doctype]
        for name in [name for name, row in table.items() if self._matches(row, filters)]:
            del table[name]

    def sql(self, query, values=(), as_dict=False):
        return _line_link_sql(self.tables[LINE_LINK_DOCTYPE].values(), query, values, as_dict)

    def commit(self):
        pass

    def rollback(self):
        pass


class _TwoPools(unittest.TestCase):
    """真实 MemberProvider + 两个内存账号池 + 内存登记表。"""

    def setUp(self):
        self.native = MagicMock()
        self.native.conf = {
            "pearnly_billing_only": True, "pearnly_billing_scoped_tokens": True,
            "pearnly_billing_token": "unit-test-root-only",
            "pearnly_member_identity_ownership_key": "p" * 48,
            # 控制面配内部地址，站点发来公开地址：只比账号池名。
            "pearnly_member_identity_issuer": "http://keycloak:8080/realms/pearnly-business",
            "pearnly_member_identity_admin_client_id": "control-business",
            "pearnly_member_identity_admin_client_secret": "unit-test-only",
            "pearnly_member_identity_cowork_issuer": "http://keycloak:8080/realms/pearnly-cowork",
            "pearnly_member_identity_cowork_admin_client_id": "control-cowork",
            "pearnly_member_identity_cowork_admin_client_secret": "unit-test-only",
        }
        self.headers = {}
        self.native.get_request_header.side_effect = lambda name: self.headers.get(name)
        self.db = FakeDb()
        for name in ("get_value", "set_value", "delete", "commit", "rollback", "exists"):
            setattr(self.native.db, name, getattr(self.db, name))
        self.native.UniqueValidationError = self.native.DuplicateEntryError = UniqueValidationError
        self.native.utils.now.side_effect = lambda: self.db.clock
        self.native.utils.time_diff_in_seconds.side_effect = lambda now, then: now - then
        self.native.get_all.side_effect = self.db.get_all
        for module in (service, member_api, member_provider):
            p = patch.object(module, "frappe", self.native)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(service, "_insert", side_effect=self.db.insert)
        p.start()
        self.addCleanup(p.stop)
        self.pools = {"pearnly-business": FakeKeycloak(), "pearnly-cowork": FakeKeycloak()}
        p = patch.object(member_provider.MemberProvider, "_request",
                         lambda provider, method, path, **kwargs: self.pools[provider.realm](method, path, **kwargs))
        p.start()
        self.addCleanup(p.stop)

    def call(self, action, product, issuer, email="employee@example.test", username="Employee42",
             password="secret-a", tenant="tenant-a"):
        self.headers.update({"X-Pearnly-Billing-Product": product,
                             "X-Pearnly-Billing-Token": tenant_token("unit-test-root-only", tenant, product)})
        return service.execute(tenant, action, email, password, username, uuid.uuid4().hex, issuer=issuer)

    def users(self, realm):
        return {user["username"]: user for user in self.pools[realm].users.values()}

    def row(self, tenant, email, product):
        return self.db.tables[service.IDENTITY].get(service._member_key(tenant, email, product))

    def seed(self, product, realm, pool, tenant="tenant-a", email="employee@example.test",
             username="Employee42", subject=True):
        """一条已有登记：号建在 pool，登记记着 realm（None = 改动前的老登记）。"""
        uid = None
        if subject:
            uid = "kc-seed-%d" % (len(self.pools[pool].users) + 1)
            self.pools[pool].users[uid] = {"id": uid, "email": email, "username": username,
                "attributes": {member_provider.OWNER_ATTRIBUTE: [
                    service._digest("member-owner-v1", tenant, product, email, username.lower())]},
                "credentials": [{"type": "password", "value": "secret-a"}]}
            self.pools[pool].links[uid] = {}
        key = service._member_key(tenant, email, product)
        self.db.insert({"doctype": service.IDENTITY, "name": key, "tenant": tenant, "product": product,
            "email": email, "username": username, "subject": uid, "realm": realm,
            "create_request_hash": service._digest("member-create-v1", key, username.lower(), "secret-a")})
        return uid

    def password(self, realm, username="Employee42"):
        return self.users(realm)[username]["credentials"][0]["value"]


class TestSameNames(_TwoPools):
    """用户名 / 邮箱的唯一范围是一个账号池（用户 2026-12-23：不同产品要能用同一个；绝不能串号）。"""

    def refused(self, field, *args, **kwargs):
        with self.assertRaises(member_provider.MemberError) as caught:
            self.call(*args, **kwargs)
        self.assertEqual((caught.exception.code, caught.exception.field), ("conflict", field))

    def test_two_tenants_of_different_products_may_share_name_and_email(self):
        a = self.call("create", "erp", BUSINESS, password="secret-a")  # scan: fake
        b = self.call("create", "cowork", COWORK, password="secret-b", tenant="tenant-b")  # scan: fake
        c = self.call("create", "cowork", COWORK, email="two@example.test", username="Second")  # 同一家、另一个产品
        self.assertEqual(len({(r, u["id"]) for r in self.pools for u in self.pools[r].users.values()}), 3)
        self.assertTrue(a["subject"] and b["subject"] and c["subject"])
        self.assertEqual((self.password("pearnly-business"), self.password("pearnly-cowork")), ("secret-a", "secret-b"))

    def test_same_tenant_may_use_one_name_in_both_products(self):
        self.call("create", "erp", BUSINESS)
        self.call("create", "cowork", COWORK)
        self.assertEqual(len(self.db.tables[service.IDENTITY]), 2)

    def test_reset_and_purge_touch_only_the_own_person(self):
        self.call("create", "erp", BUSINESS, password="secret-a")  # scan: fake
        self.call("create", "cowork", COWORK, password="secret-b", tenant="tenant-b")  # scan: fake
        self.call("reset-password", "cowork", COWORK, password="new-b", tenant="tenant-b")
        self.assertEqual((self.password("pearnly-business"), self.password("pearnly-cowork")), ("secret-a", "new-b"))
        with self.assertRaises(member_provider.MemberError):  # 这家没有这个人：同名的在别家也不能改
            self.call("reset-password", "erp", BUSINESS, password="stolen", tenant="tenant-b")
        service.prepare_purge("tenant-b")
        service.purge_members("tenant-b")
        self.assertEqual((list(self.users("pearnly-business")), list(self.users("pearnly-cowork"))), (["Employee42"], []))
        self.assertTrue(self.row("tenant-a", "employee@example.test", "erp"))

    def test_same_pool_is_still_refused_and_says_which_field(self):
        self.call("create", "erp", BUSINESS)
        before = len(self.pools["pearnly-business"].calls)
        self.refused("username", "create", "erp", BUSINESS, email="other@example.test", username="EMPLOYEE42", tenant="tenant-b")
        self.refused("email", "create", "erp", BUSINESS, username="Another", tenant="tenant-b")
        self.assertEqual(len(self.pools["pearnly-business"].calls), before)  # 登记里就查到了，没去建号
        self.assertEqual(len(self.db.tables[service.IDENTITY]), 1)

    def test_a_name_of_a_tenant_owner_is_refused_and_another_name_works_right_after(self):
        # 开户管理员只在身份服务里、不在员工登记里；以前被拒后留下半截登记，同一个邮箱换什么名字都「已存在」
        self.pools["pearnly-business"].users["owner"] = {"id": "owner", "username": "boss", "email": "boss@x.test"}
        self.refused("username", "create", "erp", BUSINESS, username="boss")
        self.assertFalse(self.db.tables[service.IDENTITY])
        self.assertTrue(self.call("create", "erp", BUSINESS, username="boss2", password="other")["subject"])
        self.refused("email", "create", "erp", BUSINESS, email="boss@x.test", username="fresh", tenant="tenant-b")

    def test_losing_the_race_for_a_name_is_a_conflict_not_unavailable(self):
        self.call("create", "erp", BUSINESS)
        self.native.db.exists = lambda *args: None  # 查的时候对方还没提交
        self.refused("username", "create", "erp", BUSINESS, email="other@example.test", tenant="tenant-b")
        self.refused("email", "create", "erp", BUSINESS, username="Another", tenant="tenant-b")

    def test_a_name_taken_between_the_check_and_the_create_leaves_no_record(self):
        pool = self.pools["pearnly-business"]
        plain = pool.__call__

        def raced(provider, method, path, **kwargs):
            if method == "POST" and path == "/users":
                pool.users["late"] = {"id": "late", "username": "Employee42", "email": "late@x.test"}
            return plain(method, path, **kwargs)
        with patch.object(member_provider.MemberProvider, "_request", raced):
            self.refused("username", "create", "erp", BUSINESS)
        self.assertFalse(self.db.tables[service.IDENTITY])

    def test_an_old_request_that_never_made_an_account_no_longer_blocks_the_email(self):
        self.seed("erp", "pearnly-business", "pearnly-business", username="Taken", subject=False)
        self.refused("email", "create", "erp", BUSINESS, username="Fresh")  # 刚发出的：结果还不明，不动
        self.db.clock += service.ABANDONED_AFTER
        self.assertTrue(self.call("create", "erp", BUSINESS, username="Fresh", password="new")["subject"])
        self.assertEqual(self.row("tenant-a", "employee@example.test", "erp")["username"], "Fresh")

    def test_an_old_request_whose_account_exists_keeps_its_password(self):
        uid = self.seed("erp", "pearnly-business", "pearnly-business")
        self.db.set_value(service.IDENTITY, service._member_key("tenant-a", "employee@example.test", "erp"), "subject", None)
        self.db.clock += service.ABANDONED_AFTER
        self.refused("email", "create", "erp", BUSINESS, password="other")
        self.assertEqual(self.password("pearnly-business"), "secret-a")
        self.assertEqual(self.call("create", "erp", BUSINESS)["subject"], uid)

    def test_the_rpc_names_the_field_only_for_a_conflict(self):
        self.call("create", "erp", BUSINESS)
        self.headers.update({"X-Pearnly-Billing-Product": "erp",
                             "X-Pearnly-Billing-Token": tenant_token("unit-test-root-only", "tenant-b", "erp")})
        self.assertEqual(member_api.execute("tenant-b", "create", "n@x.test", "p", "employee42", issuer=BUSINESS),
                         {"ok": False, "error": "conflict", "field": "username"})
        self.assertEqual(member_api.execute("tenant-b", "create", "n@x.test", "p", "bad name", issuer=BUSINESS),
                         {"ok": False, "error": "invalid_request"})


class TestMemberPools(_TwoPools):
    """建号按站点实际签到的账号池（2026-10-18：testcowork 是 Cowork 产品却签到业务池），池记在登记上，
    改密码 / 清理按记下的池；老登记（没记池）按产品默认的池。"""

    def test_cowork_site_on_the_business_pool_creates_there_and_records_it(self):
        created = self.call("create", "cowork", BUSINESS + "/")
        self.assertEqual(list(self.users("pearnly-business")), ["Employee42"])
        self.assertEqual(self.users("pearnly-cowork"), {})
        self.assertEqual(created["subject"], self.users("pearnly-business")["Employee42"]["id"])
        row = self.row("tenant-a", "employee@example.test", "cowork")
        self.assertEqual((row["product"], row["realm"], row["subject"]),
                         ("cowork", "pearnly-business", created["subject"]))
        # 同一请求重试照旧续上：不再建第二个号。
        self.assertEqual(self.call("create", "cowork", BUSINESS), created)
        self.assertEqual(len(self.pools["pearnly-business"].users), 1)

    def test_cowork_site_on_the_cowork_pool_creates_there(self):
        created = self.call("create", "cowork", COWORK)
        self.assertEqual(list(self.users("pearnly-cowork")), ["Employee42"])
        self.assertEqual(self.users("pearnly-business"), {})
        self.assertEqual(self.row("tenant-a", "employee@example.test", "cowork")["realm"], "pearnly-cowork")
        self.assertEqual(created["subject"], self.users("pearnly-cowork")["Employee42"]["id"])

    def test_site_without_issuer_uses_the_product_pool(self):
        # 老站点 / 旧客户端不带签发方：与改动前一样按产品选池，也把池记下。
        self.call("create", "cowork", "")
        self.call("create", "erp", "", email="clerk@example.test", username="Clerk7")
        self.assertEqual(list(self.users("pearnly-cowork")), ["Employee42"])
        self.assertEqual(list(self.users("pearnly-business")), ["Clerk7"])
        self.assertEqual(self.row("tenant-a", "employee@example.test", "cowork")["realm"], "pearnly-cowork")
        self.assertEqual(self.row("tenant-a", "clerk@example.test", "erp")["realm"], "pearnly-business")

    def test_reset_and_purge_follow_the_recorded_pool(self):
        subject = self.seed("cowork", "pearnly-business", "pearnly-business")
        self.assertEqual(self.call("reset-password", "cowork", BUSINESS, password="secret-b"),
                         {"email": "employee@example.test"})
        self.assertEqual(self.password("pearnly-business"), "secret-b")
        # 旧客户端不带签发方：照登记上的池改。
        self.call("reset-password", "cowork", "", password="secret-c")
        self.assertEqual(self.password("pearnly-business"), "secret-c")
        self.assertEqual(service.prepare_purge("tenant-a"), {"members": 1, "subjects": [subject]})
        self.assertEqual(service.purge_members("tenant-a"), {"members": 1})
        self.assertEqual(self.pools["pearnly-business"].users, {})
        self.assertIsNone(self.row("tenant-a", "employee@example.test", "cowork"))

    def test_old_record_without_pool_uses_the_product_pool(self):
        erp = self.seed("erp", None, "pearnly-business")
        cowork = self.seed("cowork", None, "pearnly-cowork", tenant="tenant-b",
                           email="staff@example.test", username="Staff9")
        self.call("reset-password", "erp", "", password="secret-b")
        self.call("reset-password", "erp", BUSINESS, password="secret-c")
        self.assertEqual(self.password("pearnly-business"), "secret-c")
        self.call("reset-password", "cowork", "", tenant="tenant-b", email="staff@example.test",
                  username="Staff9", password="secret-d")
        self.assertEqual(self.password("pearnly-cowork", "Staff9"), "secret-d")
        self.assertEqual(service.prepare_purge("tenant-a")["subjects"], [erp])
        service.purge_members("tenant-a")
        self.assertEqual(self.pools["pearnly-business"].users, {})
        self.assertEqual(list(self.pools["pearnly-cowork"].users), [cowork])

    def test_unknown_pool_is_refused_before_any_write(self):
        with self.assertRaises(member_provider.MemberError) as raised:
            self.call("create", "cowork", "https://auth.example.test/realms/master")
        self.assertEqual(raised.exception.code, "not_permitted")
        self.assertFalse(any(self.db.tables.values()))
        self.assertEqual((self.pools["pearnly-business"].users, self.pools["pearnly-cowork"].users), ({}, {}))

    def test_reset_from_a_site_on_another_pool_is_refused(self):
        self.seed("cowork", "pearnly-business", "pearnly-business")
        with self.assertRaises(member_provider.MemberError) as raised:
            self.call("reset-password", "cowork", COWORK, password="secret-b")
        self.assertEqual(raised.exception.code, "not_permitted")
        self.assertEqual(self.password("pearnly-business"), "secret-a")
        self.assertEqual(self.db.tables[service.OPERATION], {})

    def test_retry_from_another_pool_conflicts(self):
        # 建号请求已登记（号还没建出来），换了池的同一请求不能在另一个池里建号。
        self.seed("cowork", "pearnly-business", "pearnly-business", subject=False)
        with self.assertRaises(member_provider.MemberError) as raised:
            self.call("create", "cowork", COWORK)
        self.assertEqual(raised.exception.code, "conflict")
        self.assertEqual((self.pools["pearnly-business"].users, self.pools["pearnly-cowork"].users), ({}, {}))
        self.assertEqual(self.call("create", "cowork", BUSINESS)["subject"],
                         self.users("pearnly-business")["Employee42"]["id"])

    def test_recorded_pool_that_is_not_configured_fails_closed(self):
        self.seed("erp", "pearnly-retired", "pearnly-business")
        with self.assertRaises(member_provider.MemberError) as raised:
            self.call("reset-password", "erp", "", password="secret-b")
        self.assertEqual(raised.exception.code, "unavailable")
        with self.assertRaises(member_provider.MemberError):
            service.prepare_purge("tenant-a")
        self.assertEqual(self.password("pearnly-business"), "secret-a")
        self.assertEqual(self.db.tenants["tenant-a"], "active")


class TestMoveMembers(_TwoPools):
    """拆池前开的 Cowork 租户换账号池（2026-10-19 testcowork）：团队里建的号搬进站点新签到的池，回退时找回原来的号。"""

    LINE = "U" + "a" * 32

    def setUp(self):
        super().setUp()
        self.native.db.sql.side_effect = self.db.sql  # 命名锁与 LINE 关联的加锁读

    def person(self, realm, tenant, product, subject, line=None, alias="line-2010411313"):
        """一条 LINE 关联登记 + 该池里这个 LINE 的专用身份。"""
        line = line or self.LINE
        provider = member_provider.MemberProvider(prefix=member_provider.realm_prefix(realm))
        owner = service._person_owner(provider, alias, line)
        username = member_provider.LINE_PERSON_PREFIX + owner[:32]
        uid = "kc-line-%s-%s" % (realm, line[-4:])
        self.pools[realm].users[uid] = {"id": uid, "username": username,
            "email": f"{username}@{member_provider.LINE_PERSON_DOMAIN}",
            "attributes": {member_provider.OWNER_ATTRIBUTE: [owner]}}
        self.pools[realm].links[uid] = {alias: line}
        key = service._link_key(tenant, product, subject, alias)
        self.db.insert({"doctype": service.LINE_LINK, "name": key, "tenant": tenant, "product": product,
                        "subject": subject, "alias": alias, "line_user_id": line, "realm": realm})
        return uid

    def test_members_move_to_the_cowork_pool_without_a_password(self):
        old = self.seed("cowork", "pearnly-business", "pearnly-business")
        planned = service.move_members("tenant-a", "cowork", COWORK, dry_run=True)
        self.assertEqual([m["action"] for m in planned["members"]], ["create"])
        self.assertEqual(self.users("pearnly-cowork"), {})  # 只读：什么也没建
        self.assertEqual(self.row("tenant-a", "employee@example.test", "cowork")["realm"], "pearnly-business")

        moved = service.move_members("tenant-a", "cowork", COWORK)
        new = self.users("pearnly-cowork")["Employee42"]
        self.assertNotIn("credentials", new)  # 老板在团队管理里重设密码
        self.assertEqual(new["attributes"][member_provider.OWNER_ATTRIBUTE],
                         [service._digest("member-owner-v1", "tenant-a", "cowork", "employee@example.test", "employee42")])
        self.assertEqual(moved["realm"], "pearnly-cowork")
        self.assertEqual(moved["members"], [{"email": "employee@example.test", "username": "Employee42",
                                             "subject": new["id"], "action": "created"}])
        row = self.row("tenant-a", "employee@example.test", "cowork")
        self.assertEqual((row["realm"], row["subject"]), ("pearnly-cowork", new["id"]))
        self.assertIn(old, self.pools["pearnly-business"].users)  # 原来的号不删，回退靠它
        # 重跑：沿用，不建第二个
        self.assertEqual(service.move_members("tenant-a", "cowork", COWORK)["members"][0]["action"], "kept")
        self.assertEqual(len(self.pools["pearnly-cowork"].users), 1)
        # 搬过去之后，从 Cowork 池的站点改密码按新池改
        self.call("reset-password", "cowork", COWORK, password="secret-n")
        self.assertEqual(self.password("pearnly-cowork"), "secret-n")
        self.assertEqual(self.password("pearnly-business"), "secret-a")

    def test_rollback_finds_the_original_account_again(self):
        old = self.seed("cowork", "pearnly-business", "pearnly-business")
        service.move_members("tenant-a", "cowork", COWORK)
        back = service.move_members("tenant-a", "cowork", BUSINESS)
        self.assertEqual(back["members"][0]["action"], "adopted")
        row = self.row("tenant-a", "employee@example.test", "cowork")
        self.assertEqual((row["realm"], row["subject"]), ("pearnly-business", old))
        self.assertEqual(len(self.pools["pearnly-business"].users), 1)
        # 再搬过去：Cowork 池里上次建的号按归属证明认回来
        again = service.move_members("tenant-a", "cowork", COWORK)
        self.assertEqual(again["members"][0]["action"], "adopted")
        self.assertEqual(len(self.pools["pearnly-cowork"].users), 1)

    def test_an_account_of_someone_else_in_the_new_pool_is_never_adopted(self):
        self.seed("cowork", "pearnly-business", "pearnly-business")
        self.pools["pearnly-cowork"].users["kc-x"] = {"id": "kc-x", "email": "employee@example.test",
                                                      "username": "someone", "attributes": {}}
        with self.assertRaises(member_provider.MemberError) as raised:
            service.move_members("tenant-a", "cowork", COWORK)
        self.assertEqual(raised.exception.code, "conflict")
        self.assertEqual(self.row("tenant-a", "employee@example.test", "cowork")["realm"], "pearnly-business")

    def test_other_tenants_products_and_unfinished_requests_are_left_alone(self):
        self.seed("cowork", "pearnly-business", "pearnly-business", tenant="tenant-b", email="b@example.test",
                  username="B1")
        self.seed("erp", "pearnly-business", "pearnly-business", email="clerk@example.test", username="Clerk7")
        self.seed("cowork", "pearnly-business", "pearnly-business", email="late@example.test", username="Late1",
                  subject=False)
        moved = service.move_members("tenant-a", "cowork", COWORK)
        self.assertEqual(moved["members"], [{"email": "late@example.test", "username": "Late1", "subject": None,
                                             "action": "incomplete"}])
        self.assertEqual(self.users("pearnly-cowork"), {})
        self.assertEqual(self.row("tenant-b", "b@example.test", "cowork")["realm"], "pearnly-business")
        self.assertEqual(self.row("tenant-a", "clerk@example.test", "erp")["realm"], "pearnly-business")

    def test_old_pool_line_links_are_dropped_and_unused_line_identities_released(self):
        member = self.seed("cowork", "pearnly-business", "pearnly-business")
        shared = self.person("pearnly-business", "tenant-a", "cowork", member)
        # 同一个 LINE 在业务池里还绑着别的租户（testerp）：专用身份留着
        self.db.insert({"doctype": service.LINE_LINK, "name": "other", "tenant": "tenant-b", "product": "erp",
                        "subject": "kc-b", "alias": "line-2010411313", "line_user_id": self.LINE,
                        "realm": "pearnly-business"})
        lonely = self.person("pearnly-business", "tenant-a", "cowork", "owner-sub", line="U" + "b" * 32)
        planned = service.move_members("tenant-a", "cowork", COWORK, dry_run=True)
        self.assertEqual(planned["line_links_released"], 2)
        self.assertEqual(len(self.db.tables[service.LINE_LINK]), 3)  # 只读
        moved = service.move_members("tenant-a", "cowork", COWORK)
        self.assertEqual(moved["line_links_released"], 2)
        self.assertEqual(list(self.db.tables[service.LINE_LINK]), ["other"])
        self.assertIn(shared, self.pools["pearnly-business"].users)
        self.assertNotIn(lonely, self.pools["pearnly-business"].users)

    def record_order(self):
        """记命名锁与删 LINE 关联行的先后。"""
        order = []

        def sql(query, values=(), as_dict=False):
            if "get_lock" in query:
                order.append("get_lock")
            return self.db.sql(query, values, as_dict)

        def delete(doctype, filters=None):
            if doctype == service.LINE_LINK:
                order.append("delete")
            return self.db.delete(doctype, filters)

        self.native.db.sql.side_effect = sql
        self.native.db.delete = delete
        return order

    def test_move_takes_line_locks_before_deleting_rows(self):
        # 换池：先拿齐命名锁再删本租户旧池的关联行（锁着行再等命名锁，会与别的租户的 link / unlink 互等到超时）。
        member = self.seed("cowork", "pearnly-business", "pearnly-business")
        self.person("pearnly-business", "tenant-a", "cowork", member)
        self.person("pearnly-business", "tenant-a", "cowork", "owner-sub", line="U" + "b" * 32)
        order = self.record_order()
        self.assertEqual(service.move_members("tenant-a", "cowork", COWORK)["line_links_released"], 2)
        self.assertEqual(order, ["get_lock", "get_lock", "delete", "delete"])

    def test_purge_takes_line_locks_before_deleting_rows(self):
        # 注销同样先拿齐命名锁再删行。
        self.person("pearnly-business", "tenant-a", "erp", "owner-sub")
        self.person("pearnly-business", "tenant-a", "erp", "member-sub", line="U" + "b" * 32)
        self.db.tenants["tenant-a"] = "deleting"
        order = self.record_order()
        service.purge_members("tenant-a")
        self.assertEqual(order, ["get_lock", "get_lock", "delete"])
        self.assertEqual(self.db.tables[service.LINE_LINK], {})

    def test_only_member_products_and_a_known_pool(self):
        for product, issuer in (("dms", COWORK), ("cowork", ""), ("cowork", "https://auth.example.test/realms/master")):
            with self.assertRaises(member_provider.MemberError) as raised:
                service.move_members("tenant-a", product, issuer)
            self.assertEqual(raised.exception.code, "not_permitted")


class TestProviderLinePerson(unittest.TestCase):
    OWNER = "f" * 64

    def setUp(self):
        self.provider = member_provider.MemberProvider.__new__(member_provider.MemberProvider)
        self.kc = FakeKeycloak()
        self.provider._request = self.kc
        self.tenant_account = "kc-tenant"
        self.kc.users[self.tenant_account] = {"id": self.tenant_account, "username": "owner1",
                                              "email": "owner@example.test"}
        self.kc.links[self.tenant_account] = {}

    def person(self):
        return next(u for u in self.kc.users.values() if u["username"].startswith("pearnly-line-"))

    def test_person_is_created_without_password_and_holds_the_line(self):
        subject = self.provider.ensure_line_person("line-1", LINE, self.OWNER, lambda holder: False)
        person = self.person()
        self.assertEqual(subject, person["id"])
        self.assertEqual(person["username"], "pearnly-line-" + "f" * 32)
        self.assertTrue(person["email"].endswith("@line.invalid") and person["emailVerified"])
        self.assertNotIn("credentials", person)
        self.assertEqual(person["attributes"][member_provider.OWNER_ATTRIBUTE], [self.OWNER])
        self.assertEqual(self.kc.links[subject], {"line-1": LINE})
        # 再来一次：不重复建、不重复挂。
        self.kc.calls.clear()
        self.assertEqual(self.provider.ensure_line_person("line-1", LINE, self.OWNER, lambda h: False), subject)
        self.assertNotIn(("POST", "/users"), self.kc.calls)
        self.assertEqual(len(self.kc.users), 2)

    def test_old_direct_link_is_moved_only_when_removable(self):
        self.kc.links[self.tenant_account]["line-1"] = LINE
        with self.assertRaises(member_provider.MemberError) as raised:
            self.provider.ensure_line_person("line-1", LINE, self.OWNER, lambda holder: False)
        self.assertEqual(raised.exception.code, "conflict")
        self.assertEqual(self.kc.links[self.tenant_account], {"line-1": LINE})
        subject = self.provider.ensure_line_person("line-1", LINE, self.OWNER,
                                                   lambda holder: holder == self.tenant_account)
        self.assertEqual(self.kc.links[self.tenant_account], {})
        self.assertEqual(self.kc.links[subject], {"line-1": LINE})

    def test_a_same_named_account_with_another_owner_is_never_adopted(self):
        self.kc.users["kc-x"] = {"id": "kc-x", "username": "pearnly-line-" + "f" * 32,
                                 "email": "pearnly-line-" + "f" * 32 + "@line.invalid",
                                 "attributes": {member_provider.OWNER_ATTRIBUTE: ["someone-else"]}}
        with self.assertRaises(member_provider.MemberError) as raised:
            self.provider.ensure_line_person("line-1", LINE, self.OWNER, lambda h: True)
        self.assertEqual(raised.exception.code, "conflict")
        self.assertEqual(self.kc.links["kc-x"] if "kc-x" in self.kc.links else {}, {})

    def test_release_deletes_the_person_and_is_idempotent(self):
        subject = self.provider.ensure_line_person("line-1", LINE, self.OWNER, lambda h: False)
        self.provider.release_line_person(self.OWNER)
        self.assertNotIn(subject, self.kc.users)
        self.provider.release_line_person(self.OWNER)
        self.assertIn(self.tenant_account, self.kc.users)

    def test_unlink_absent_is_fine(self):
        self.provider.unlink_line(self.tenant_account, "line-1")
        self.provider.unlink_line("kc-missing", "line-1")


class TestPoolPrefix(unittest.TestCase):
    def setUp(self):
        self.native = MagicMock()
        # 生产：控制面配内部地址，站点发来公开地址（2026-10-04 部署后查实，按完整地址比对全部被拒）。
        self.native.conf = {"pearnly_member_identity_issuer": "http://keycloak:8080/realms/pearnly-business",
                            "pearnly_member_identity_cowork_issuer": "http://keycloak:8080/realms/pearnly-cowork"}
        p = patch.object(member_provider, "frappe", self.native)
        p.start()
        self.addCleanup(p.stop)

    def test_issuer_wins_over_product_and_unknown_issuer_is_refused(self):
        self.assertEqual(member_provider.pool_prefix("cowork"), "pearnly_member_identity_cowork")
        self.assertEqual(member_provider.pool_prefix("cowork", BUSINESS + "/"), "pearnly_member_identity")
        self.assertEqual(member_provider.pool_prefix("erp", "https://auth.example.test/realms/pearnly-cowork"),
                         "pearnly_member_identity_cowork")
        for unknown in ("https://auth.example.test/realms/master", "https://auth.example.test/", "garbage"):
            with self.assertRaises(member_provider.MemberError):
                member_provider.pool_prefix("erp", unknown)
        self.assertEqual(member_provider.realm_prefix("pearnly-cowork"), "pearnly_member_identity_cowork")
        with self.assertRaises(member_provider.MemberError):
            member_provider.realm_prefix("master")


if __name__ == "__main__":
    unittest.main()
